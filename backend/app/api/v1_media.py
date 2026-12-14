"""OpenAI-compatible media endpoints: /v1/audio/transcriptions, /v1/audio/translations, /v1/audio/speech,
/v1/images/generations and /v1/images/edits.

They share everything with chat: `authenticate_api_key` (keys, expiry, max uses, rpm / rpd and the user's quotas),
the model ACL, `RouterEngine.handle` (rules, fallbacks, groups, WoL, the gateway queue, capabilities) and the client
disconnect handling. Uploads are spooled (`services/multipart.py`, at most MAX_UPLOAD_MB) and re-sent from the
spool; answers stream through with the upstream Content-Type. Media requests count as requests (rpm / rpd) but carry
no tokens, so token quotas never limit them, and nothing of their content is ever logged.
"""
from __future__ import annotations

import json
import math
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from starlette.requests import ClientDisconnect

from app.api.v1_proxy import CLIENT_CLOSED_REQUEST, ClientIdentity, TrackedStreamingResponse, _route_while_connected, authenticate_api_key, openai_error
from app.services.endpoints import spec_of
from app.services.multipart import MultipartUpload, UploadError, read_capped, spool_upload
from app.services.router_engine import ProxyRequest, RoutedResponse

router = APIRouter(prefix="/v1", tags=["openai-gateway"])

# OpenAI's range for /v1/audio/speech `speed`; checked before any adapter sees it (Piper maps it to 1 / speed).
MIN_SPEED, MAX_SPEED = 0.25, 4.0


class MediaRequestError(Exception):
    def __init__(self, response: JSONResponse):
        self.response = response


def _invalid(message: str, code: str = "invalid_request", status: int = 400) -> MediaRequestError:
    return MediaRequestError(openai_error(status, message, code))


async def _json_body(request: Request) -> dict[str, Any]:
    raw = await read_capped(request, request.app.state.settings.max_upload_bytes)
    try:
        payload = json.loads(raw)
    except ValueError:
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
    """Authorise the model and route one media request. The upload is closed once routing is over: by then every
    attempt has sent its body."""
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
    try:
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
        # The upstream's own Content-Type, untouched (a media_type would get a charset appended to text types).
        headers.update({"content-type": routed.media_type, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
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


async def proxy_media(request: Request, identity: ClientIdentity, endpoint: str, check=None) -> Response:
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
    return media_response(await route_media(request, identity, endpoint, payload, upload))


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
