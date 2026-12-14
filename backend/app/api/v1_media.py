"""OpenAI-compatible media endpoints: /v1/audio/transcriptions, /v1/audio/translations, /v1/audio/speech,
/v1/images/generations, /v1/images/edits and (EXPERIMENTAL) /v1/videos jobs.

They share everything with chat: `authenticate_api_key` (keys, expiry, max uses, rpm / rpd and the user's quotas;
reads of a video job use `identify_client`, which checks the key without counting a use), the model ACL, `RouterEngine.handle` (rules, fallbacks, groups, WoL, the gateway queue, capabilities) and the client
disconnect handling. Uploads are spooled (`services/multipart.py`, at most MAX_UPLOAD_MB) and re-sent from the
spool; JSON bodies are read whole, at most MAX_JSON_BODY_KB. Answers stream through with the upstream Content-Type.
Media requests count as requests (rpm / rpd) but carry no tokens, so token quotas never limit them, and nothing of
their content is ever logged.
"""
from __future__ import annotations

import json
import math
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from starlette.requests import ClientDisconnect

from app.api.v1_proxy import (
    CLIENT_CLOSED_REQUEST,
    ClientIdentity,
    TrackedStreamingResponse,
    _route_while_connected,
    authenticate_api_key,
    identify_client,
    openai_error,
)
from app.db.models import BackendServer, MediaJob
from app.services import media_jobs
from app.services.endpoints import spec_of
from app.services.media_transport import open_job, read_json_object
from app.services.multipart import MultipartUpload, UploadError, read_capped, spool_upload
from app.services.proxy_stream import UpstreamError
from app.services.router_engine import ProxyRequest, RoutedResponse, _header_safe

router = APIRouter(prefix="/v1", tags=["openai-gateway"])

# OpenAI's range for /v1/audio/speech `speed`; checked before any adapter sees it (Piper maps it to 1 / speed).
MIN_SPEED, MAX_SPEED = 0.25, 4.0
# On every body passed through from a media server, which carries that server's own Content-Type.
NOSNIFF = {"X-Content-Type-Options": "nosniff"}


class MediaRequestError(Exception):
    def __init__(self, response: JSONResponse):
        self.response = response


def _invalid(message: str, code: str = "invalid_request", status: int = 400) -> MediaRequestError:
    return MediaRequestError(openai_error(status, message, code))


async def _json_body(request: Request) -> dict[str, Any]:
    raw = await read_capped(request, request.app.state.settings.max_json_body_bytes)
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):  # malformed, not UTF-8 / 16 / 32, an oversized integer, or nested too deep
        raise _invalid("Request body must be valid JSON.", "invalid_json") from None
    if not isinstance(payload, dict):
        raise _invalid("Request body must be a JSON object.", "invalid_json")
    return payload


def _check_speech(payload: dict[str, Any]) -> None:
    text = payload.get("input")
    if not isinstance(text, str) or not text.strip():
        raise _invalid("The 'input' field (the text to speak) is required.")
    speed = payload.get("speed")
    if speed is None:
        return
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not MIN_SPEED <= speed <= MAX_SPEED:
        raise _invalid(f"'speed' must be a number from {MIN_SPEED:g} to {MAX_SPEED:g}.", "invalid_speed")


def _check_prompt(payload: dict[str, Any]) -> None:
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise _invalid("The 'prompt' field (what to draw) is required.")


def _wants_stream(payload: dict[str, Any]) -> bool:
    """The client asked for a streamed answer (SSE transcripts / speech): recorded as `streamed` on the log."""
    value = payload.get("stream")
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1")
    return bool(value) or payload.get("stream_format") == "sse"


async def route_media(
    request: Request, identity: ClientIdentity, endpoint: str, payload: dict[str, Any], upload: MultipartUpload | None,
) -> RoutedResponse | Response:
    """Authorise the model and route one media request. The upload is closed however this ends (refused, routed,
    abandoned): once routing is over every attempt has sent its body."""
    try:
        model = payload.get("model")
        if isinstance(model, str) and model.strip() and not identity.model_allowed(model.strip()):
            return openai_error(403, f"The model '{model.strip()}' is not permitted for this API key. Contact admin to request access.", "model_not_permitted", "permission_error")
        proxy_request = ProxyRequest(
            endpoint=endpoint,
            payload=payload,
            stream=_wants_stream(payload),
            api_key_id=identity.api_key_id,
            request_id=uuid.uuid4().hex,
            api_key_name=identity.api_key_name,
            user_id=identity.user_id,
            username=identity.username,
            allowed_backend_ids=identity.allowed_backend_ids,
            client_ip=identity.client_ip,
            upload=upload,
        )
        routed = await _route_while_connected(request, proxy_request)
    finally:
        if upload is not None:
            upload.close()
    if routed is None:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    routed.headers["X-RMT-Request-Id"] = proxy_request.request_id
    return routed


def media_response(routed: RoutedResponse | Response) -> Response:
    if isinstance(routed, Response):
        return routed
    headers = dict(routed.headers)
    if routed.body_iter is not None:
        # The upstream's own Content-Type, untouched (a media_type would get a charset appended to text types), and
        # taken as declared: a browser never sniffs a server's bytes into something else (HTML, script).
        headers.update({"content-type": routed.media_type, "Cache-Control": "no-cache", "X-Accel-Buffering": "no", **NOSNIFF})
        return TrackedStreamingResponse(routed.body_iter, status_code=routed.status_code, headers=headers)
    return JSONResponse(content=routed.json_body, status_code=routed.status_code, headers=headers)


async def read_media_request(request: Request, endpoint: str) -> tuple[dict[str, Any], MultipartUpload | None]:
    """The request's JSON body, or its spooled multipart upload and that upload's text fields."""
    body = spec_of(endpoint).body
    content_type = request.headers.get("content-type", "").lower()
    if body == "multipart" or (body == "either" and content_type.startswith("multipart/")):
        upload = await spool_upload(request, request.app.state.settings.max_upload_bytes)
        return dict(upload.fields), upload
    return await _json_body(request), None


async def read_checked(request: Request, endpoint: str, check=None) -> tuple[dict[str, Any], MultipartUpload | None] | Response:
    """The request's body, checked by `check(payload)`; an error response when it cannot be routed."""
    try:
        payload, upload = await read_media_request(request, endpoint)
    except UploadError as exc:
        return openai_error(exc.status_code, exc.message, exc.code)
    except MediaRequestError as exc:
        return exc.response
    except ClientDisconnect:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    try:
        if check is not None:
            check(payload)
    except MediaRequestError as exc:
        if upload is not None:
            upload.close()
        return exc.response
    return payload, upload


async def proxy_media(request: Request, identity: ClientIdentity, endpoint: str, check=None) -> Response:
    read = await read_checked(request, endpoint, check)
    if isinstance(read, Response):
        return read
    return media_response(await route_media(request, identity, endpoint, *read))


@router.post("/audio/transcriptions")
async def audio_transcriptions(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await proxy_media(request, identity, "audio.transcriptions")


@router.post("/audio/translations")
async def audio_translations(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await proxy_media(request, identity, "audio.translations")


@router.post("/audio/speech")
async def audio_speech(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await proxy_media(request, identity, "audio.speech", check=_check_speech)


@router.post("/images/generations")
async def images_generations(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await proxy_media(request, identity, "images.generations", check=_check_prompt)


@router.post("/images/edits")
async def images_edits(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await proxy_media(request, identity, "images.edits", check=_check_prompt)


# ------------------------------------------------------------------ video jobs (EXPERIMENTAL)
@router.post("/videos")
async def create_video(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    """Start a video job (JSON, or multipart with an `input_reference` file). The answer is the server's job object
    with RMT's own id: every later read goes to the server that started it."""
    read = await read_checked(request, "videos", _check_prompt)
    if isinstance(read, Response):
        return read
    routed = await route_media(request, identity, "videos", *read)
    if isinstance(routed, Response) or routed.json_body is None:
        return media_response(routed)
    job = dict(routed.json_body)
    upstream_id = job.get("id")
    backend = routed.headers.get("X-RMT-Routed-Backend", "the server")
    if not isinstance(upstream_id, str) or not upstream_id.strip() or routed.backend_id is None:
        return openai_error(502, f"{backend}: the video job it started has no id", "upstream_error", "server_error")
    model = str(read[0].get("model") or "").strip()
    created = await media_jobs.create_job(
        request.app.state.db.session_factory, endpoint="videos", backend_id=routed.backend_id, upstream_id=upstream_id,
        requested_model=model, upstream_model=routed.upstream_model, api_key_id=identity.api_key_id, user_id=identity.user_id,
        route_id=routed.route_id, target_slot=routed.target_slot,
    )
    job["id"] = created.public_id
    return JSONResponse(content=job, status_code=routed.status_code, headers=routed.headers)


async def _readable_job(request: Request, identity: ClientIdentity, video_id: str) -> tuple[MediaJob, BackendServer]:
    """The job, if this caller may read it. Someone else's job is answered exactly like one that does not exist."""
    sessions = request.app.state.db.session_factory
    job = await media_jobs.find_job(sessions, video_id)
    is_admin = identity.user is not None and identity.user.is_admin
    if job is None or not media_jobs.may_read(job, identity.api_key_id, identity.user_id, is_admin):
        raise _invalid(f"No video '{video_id[:80]}' was found.", "video_not_found", 404)
    if not identity.model_allowed(job.requested_model):
        raise _invalid(f"The model '{job.requested_model}' is not permitted for this API key. Contact admin to request access.", "model_not_permitted", 403)
    async with sessions() as session:
        backend = await session.get(BackendServer, job.backend_id)
        if backend is not None:
            session.expunge(backend)
    if backend is None:
        raise _invalid(f"No video '{video_id[:80]}' was found.", "video_not_found", 404)
    allowed = identity.allowed_backend_ids
    if allowed is not None and backend.id not in allowed:
        raise _invalid("The server holding this video is not permitted for this API key. Contact admin to request access.", "backend_not_permitted", 403)
    if not backend.is_enabled:
        raise _invalid(f"The server holding this video ({backend.name}) is disabled.", "backend_unavailable", 503)
    return job, backend


def _job_headers(job: MediaJob, backend: BackendServer) -> dict[str, str]:
    return {
        "X-RMT-Routed-Backend": backend.name,
        "X-RMT-Requested-Model": _header_safe(job.requested_model),
        "X-RMT-Upstream-Model": _header_safe(job.upstream_model or job.requested_model),
    }


async def _open(request: Request, identity: ClientIdentity, video_id: str, content: bool):
    try:
        job, backend = await _readable_job(request, identity, video_id)
    except MediaRequestError as exc:
        return None, None, exc.response
    state = request.app.state
    settings = await media_jobs.current_target_settings(state.db.session_factory, job)
    try:
        response = await open_job(state.http_client, state.secret_box, backend, job, content, request.query_params, settings)
    except UpstreamError as exc:
        if exc.status_code == 404:
            return None, None, openai_error(404, f"{backend.name} no longer has video '{video_id[:80]}'.", "video_not_found")
        status = exc.status_code if 400 <= exc.status_code < 500 else 502
        return None, None, openai_error(status, str(exc), "upstream_error", "server_error" if status >= 500 else "invalid_request_error")
    return job, backend, response


# Reading a job is not inference: `identify_client` checks the key (active, not expired) but a poll or a download is
# never a use of it (max_uses, rpm / rpd), since clients poll every few seconds. Who may read is `_readable_job`'s.
@router.get("/videos/{video_id}")
async def get_video(video_id: str, request: Request, identity: ClientIdentity = Depends(identify_client)):
    job, backend, response = await _open(request, identity, video_id, content=False)
    if job is None:
        return response
    try:
        data = await read_json_object(backend, response)
    except UpstreamError as exc:
        return openai_error(502, str(exc), "upstream_error", "server_error")
    data["id"] = job.public_id
    return JSONResponse(content=data, status_code=response.status_code, headers=_job_headers(job, backend))


class _UpstreamBody:
    """A job download passed through as it arrives; closed (upstream released) however the response ends."""

    def __init__(self, response):
        self._response = response

    async def __aiter__(self):
        async for chunk in self._response.aiter_bytes():
            yield chunk

    async def close(self) -> None:
        await self._response.aclose()


@router.get("/videos/{video_id}/content")
async def get_video_content(video_id: str, request: Request, identity: ClientIdentity = Depends(identify_client)):
    job, backend, response = await _open(request, identity, video_id, content=True)
    if job is None:
        return response
    headers = {**_job_headers(job, backend), "content-type": response.headers.get("content-type", "application/octet-stream"), "Cache-Control": "no-cache", **NOSNIFF}
    if "content-disposition" in response.headers:
        headers["Content-Disposition"] = response.headers["content-disposition"]
    return TrackedStreamingResponse(_UpstreamBody(response), status_code=response.status_code, headers=headers)
