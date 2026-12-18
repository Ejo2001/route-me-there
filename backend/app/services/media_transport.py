"""Upstream transport for the media endpoints (speech, transcription, images, video jobs). Pure httpx.

`start_media_upstream` sends one attempt as its `MediaAdapter` builds it and returns an `UpstreamStart` once the
first byte of the answer has arrived (so the timeout switch measures time to first byte). The answer is then passed
through byte for byte with the upstream Content-Type: nothing is buffered or rewritten (no model emulation), except
video job objects, which are read whole so RMT can hand out its own job id.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

import httpx

from app.core.security import SecretBox
from app.db.models import BackendServer, MediaJob
from app.services.media_adapters import MAX_JSON_RESPONSE_BYTES, ServerLink, UpstreamCall, _get_json, adapter_for
from app.services.multipart import MultipartUpload
from app.services.proxy_stream import (
    DEFAULT_CLOUD_BASES,
    UpstreamError,
    UpstreamOverrides,
    UpstreamStart,
    _auth_headers,
    _filter_headers,
    _raise_for_status,
    _with_custom_headers,
    decrypt_key,
    join_url,
    merge_patch,
)
from app.services.target_settings import resolve as resolve_settings

log = logging.getLogger("rmt.media")

# What a request is about stays the client's: a target's extra_body never replaces these (`contents`: Gemini's,
# `inputs`: TEI's).
PROTECTED_BODY_KEYS = frozenset({"model", "input", "text", "prompt", "contents", "inputs"})


def media_headers(backend: BackendServer, api_key: str | None, overrides: UpstreamOverrides | None, call: UpstreamCall | None = None) -> dict[str, str]:
    """RMT's authentication for the server, the body's framing, then the target's custom headers (which the
    Advanced Settings deny-list keeps from replacing authentication, Content-Type or Content-Length)."""
    headers = _auth_headers(backend, api_key)
    if call is not None and call.bearer:
        # This route takes the key as a bearer token (Gemini's OpenAI-compatible endpoints), not the provider's header.
        headers = {k: v for k, v in headers.items() if k.lower() not in ("x-goog-api-key", "x-api-key")}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    headers["Accept"] = "*/*"
    if call is not None and call.multipart is not None:
        headers["Content-Type"] = call.multipart.content_type
        headers["Content-Length"] = str(call.multipart.length)
    elif call is None or call.json is None:
        headers.pop("Content-Type", None)
    return _with_custom_headers(headers, overrides)


def base_url_of(backend: BackendServer, root: bool = False) -> str:
    """The server's base URL; `root`: without a trailing /v1 (for a route that is not under it)."""
    base = backend.base_url or DEFAULT_CLOUD_BASES.get(backend.provider_type, "")
    return base.rstrip("/").removesuffix("/v1") if root else base


async def start_media_upstream(
    client: httpx.AsyncClient,
    box: SecretBox,
    backend: BackendServer,
    endpoint: str,
    payload: Mapping[str, Any],
    upload: MultipartUpload | None,
    upstream_model: str,
    on_connect: Callable[[], None] | None = None,
    overrides: UpstreamOverrides | None = None,
) -> UpstreamStart:
    """Start one media attempt. `payload`: the JSON body or the upload's text fields; `upload`: the spooled
    multipart body (None for JSON endpoints)."""
    adapter = adapter_for(backend.provider_type)
    api_key = decrypt_key(box, backend)
    call = adapter.build(endpoint, payload, upload, upstream_model)
    try:
        return await _start(client, backend, call, api_key, upstream_model, on_connect, overrides)
    except UpstreamError as exc:
        alternative = adapter.native_fallback(endpoint, payload, upload, upstream_model, exc)
        if alternative is None:
            raise
        log.info("%s: %s answered HTTP %s; using the native API (%s)", backend.name, call.path, exc.status_code, alternative.path)
        return await _start(client, backend, alternative, api_key, upstream_model, on_connect, overrides)


async def _start(
    client: httpx.AsyncClient,
    backend: BackendServer,
    call: UpstreamCall,
    api_key: str | None,
    upstream_model: str,
    on_connect: Callable[[], None] | None,
    overrides: UpstreamOverrides | None,
) -> UpstreamStart:
    body = call.json
    if body is not None and call.extra_body and overrides is not None and overrides.extra_body:
        patch = {k: v for k, v in overrides.extra_body.items() if k not in PROTECTED_BODY_KEYS}
        if patch:
            body = merge_patch(body, patch)  # after the adapter's mapping: the server's own field names
    if call.multipart is not None:
        await call.multipart.verify()  # settles the boundary (and so the Content-Type) before the headers are built
    request = client.build_request(
        call.method, join_url(base_url_of(backend, call.root), call.path), json=body,
        content=call.multipart.stream() if call.multipart is not None else None,
        headers=media_headers(backend, api_key, overrides, call),
    )
    started = time.perf_counter()
    try:
        response = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: connection failed ({exc.__class__.__name__}: {exc})", 502) from exc
    if response.status_code >= 400:
        await _raise_for_status(backend, response)
    if response.status_code in call.busy_statuses:
        await response.aclose()
        raise UpstreamError(f"{backend.name}: not ready yet (HTTP {response.status_code})", 503)
    if on_connect is not None:
        on_connect()
    if call.response == "json":
        if call.map_json is not None:
            # The server answers in its own shape (TEI's /predict): mapped to RMT's, asking the server more if need be.
            auth = _auth_headers(backend, api_key)
            server = ServerLink(backend.name, f"{backend.id}:{base_url_of(backend)}", lambda path: _get_json(client, backend, path, auth))
            data = await call.map_json(await read_json_value(backend, response, call.max_json_bytes), response.headers, server)
        else:
            data = await read_json_object(backend, response, call.max_json_bytes)
        return UpstreamStart(
            backend=backend, upstream_model=upstream_model, status_code=response.status_code, headers=_filter_headers(response.headers),
            started_at=started, first_payload_at=time.perf_counter(), json_body=data,
        )
    if call.response == "transform":
        # A JSON answer that carries the client's bytes (Gemini speech: base64 audio): read whole, converted, then
        # handed on like any media body.
        assert call.transform is not None
        content_type, body = call.transform(backend.name, await read_json_value(backend, response, call.max_json_bytes))
        return UpstreamStart(
            backend=backend, upstream_model=upstream_model, status_code=response.status_code, headers={"content-type": content_type},
            started_at=started, first_payload_at=time.perf_counter(), first_chunk=body, body_iter=_nothing(),
        )
    iterator = response.aiter_bytes()
    first = b""
    try:
        async for chunk in iterator:
            if chunk:
                first = chunk
                break
    except httpx.HTTPError as exc:
        await response.aclose()
        raise UpstreamError(f"{backend.name}: response failed before its first byte ({exc})", 502) from exc
    except asyncio.CancelledError:
        await response.aclose()  # timed out or the client left: the server stops working on it
        raise
    return UpstreamStart(
        backend=backend, upstream_model=upstream_model, status_code=response.status_code, headers=_filter_headers(response.headers),
        started_at=started, first_payload_at=time.perf_counter(), first_chunk=first, body_iter=iterator, _close=response.aclose,
    )


async def _nothing() -> AsyncIterator[bytes]:
    """The rest of a body that came whole in its first chunk: nothing."""
    for chunk in ():
        yield chunk


async def read_json_value(backend: BackendServer, response: httpx.Response, limit: int = MAX_JSON_RESPONSE_BYTES) -> Any:
    """A JSON answer read whole (at most `limit` bytes) and closed."""
    raw = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            raw += chunk
            if len(raw) > limit:
                raise UpstreamError(f"{backend.name}: answer is larger than {limit // 1024} KB", 502)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: failed reading response ({exc})", 502) from exc
    finally:
        await response.aclose()
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise UpstreamError(f"{backend.name}: invalid JSON response", 502) from exc


async def read_json_object(backend: BackendServer, response: httpx.Response, limit: int = MAX_JSON_RESPONSE_BYTES) -> dict[str, Any]:
    """A small JSON object answer (a job), read whole and closed."""
    data = await read_json_value(backend, response, limit)
    if not isinstance(data, dict):
        raise UpstreamError(f"{backend.name}: unexpected JSON payload", 502)
    return data


async def open_job(
    client: httpx.AsyncClient, box: SecretBox, backend: BackendServer, job: MediaJob, content: bool, query: Mapping[str, str],
    settings: Any = None,
) -> httpx.Response:
    """Read a job on the server that started it (the job object, or the finished file with `content`), with that
    server's own job id and the custom headers in `settings` (what the target that started it has now). The caller
    reads and closes the response; an upstream error is raised as UpstreamError."""
    call = adapter_for(backend.provider_type).job_call(job.endpoint, job.upstream_id, content, query)
    tuned = resolve_settings(job.endpoint, {}, settings, backend.provider_type.value, box) if settings else None
    request = client.build_request(
        call.method, join_url(base_url_of(backend), call.path),
        headers=media_headers(backend, decrypt_key(box, backend), tuned.overrides if tuned else None, call),
    )
    try:
        response = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: connection failed ({exc.__class__.__name__}: {exc})", 502) from exc
    if response.status_code >= 400:
        await _raise_for_status(backend, response)
    if 300 <= response.status_code < 400:
        # Never followed (a host nobody configured) and never handed on (a URL of the server's own network).
        await response.aclose()
        raise UpstreamError(f"{backend.name}: answered a redirect (HTTP {response.status_code}), which RMT does not follow or pass on", 502)
    return response
