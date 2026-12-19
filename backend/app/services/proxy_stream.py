"""Upstream transport. Pure httpx, no vendor SDKs, no telemetry.

* OpenAI-compatible servers (llama.cpp, vLLM, Ollama, Strata, OpenAI, custom): byte-for-byte SSE passthrough.
* Anthropic Claude, Google Gemini and Ollama's native API: request/response translation by
  `app.services.translators` (stateless functions + small streaming state machines) in front of the same
  streaming httpx client. Ollama normally speaks the OpenAI-compatible `/v1` API; the native translator kicks in
  automatically for older Ollama builds that answer 404/405/501 there.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from app.core.security import SecretBox
from app.db.models import BackendServer, ProviderType
from app.services import translators
from app.services.translators import SSE_DONE, TranslationError, Translator

log = logging.getLogger("rmt.proxy")

OPENAI_COMPATIBLE = {
    ProviderType.LLAMACPP,
    ProviderType.VLLM,
    ProviderType.OLLAMA,
    ProviderType.STRATA,
    ProviderType.OPENAI_COMPAT,
    ProviderType.OPENAI,
}
TRANSLATED_PROVIDERS: dict[ProviderType, Translator] = {ProviderType.ANTHROPIC: translators.ANTHROPIC, ProviderType.GEMINI: translators.GEMINI}
OLLAMA_NATIVE_FALLBACK_STATUSES = {404, 405, 501}
DEFAULT_CLOUD_BASES = {
    ProviderType.ANTHROPIC: "https://api.anthropic.com",
    ProviderType.GEMINI: "https://generativelanguage.googleapis.com",
    ProviderType.OPENAI: "https://api.openai.com",
}
ENDPOINT_PATHS = {"chat": "/v1/chat/completions", "completions": "/v1/completions", "embeddings": "/v1/embeddings"}
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
    "transfer-encoding", "upgrade", "content-length", "content-encoding", "host",
}


@dataclass(frozen=True)
class UpstreamOverrides:
    """What a target's Advanced Settings still add to one attempt once `target_settings.resolve` has applied the typed
    parameters: the thinking level (mapped per provider by `translators`), an RFC 7386 merge patch over the final
    upstream body (after translation) and custom headers (sent after RMT's own, which the deny-list keeps them from
    replacing). `client_thinking`: the level is the client's own choice (an emulation's `think`), so an "off" the
    model cannot take is left out (`translators`)."""

    thinking: str | None = None
    extra_body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    client_thinking: bool = False


def merge_patch(target: Any, patch: Any) -> Any:
    """RFC 7386 JSON merge patch: objects merge key by key, null removes a key, anything else replaces. New objects are
    built, so neither argument is changed."""
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    out = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = merge_patch(out.get(key), value)
    return out


class UpstreamError(Exception):
    """Raised when an upstream fails before any payload has been delivered to the client."""

    def __init__(self, message: str, status_code: int = 502, body: Any = None, retriable: bool = True):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.body = body
        self.retriable = retriable

    def __str__(self) -> str:
        return self.message


@dataclass
class UpstreamStart:
    """A successfully started upstream response: either a stream (first chunk already received) or JSON."""

    backend: BackendServer
    upstream_model: str
    status_code: int
    headers: dict[str, str]
    started_at: float
    first_payload_at: float
    first_chunk: bytes | None = None
    body_iter: AsyncIterator[bytes] | None = None
    json_body: dict[str, Any] | None = None
    # RMT added `stream_options.include_usage` itself: the usage-only chunk is recorded but not forwarded.
    usage_injected: bool = False
    # Which target of the rule answered ("primary", "fallback", "b<backend id>"; set by the router engine): a media
    # job reads with that target's current custom headers.
    target_slot: str | None = None
    _close: Callable[[], Awaitable[None]] | None = field(default=None, repr=False)
    closed: bool = False

    @property
    def ttft_ms(self) -> float:
        return (self.first_payload_at - self.started_at) * 1000.0

    @property
    def is_stream(self) -> bool:
        return self.body_iter is not None

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._close is not None:
            try:
                await self._close()
            except Exception as exc:  # pragma: no cover - defensive
                log.debug("error closing upstream stream: %s", exc)

    async def iter_bytes(self) -> AsyncIterator[bytes]:
        """Yield the first chunk and then the remainder of the stream."""
        assert self.body_iter is not None
        try:
            if self.first_chunk:
                yield self.first_chunk
            async for chunk in self.body_iter:
                if chunk:
                    yield chunk
        finally:
            await self.close()


def join_url(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/v1") and path.startswith("/v1/"):
        path = path[3:]
    if base.endswith("/v1beta") and path.startswith("/v1beta/"):
        path = path[7:]
    return f"{base}{path}"


def decrypt_key(box: SecretBox, backend: BackendServer) -> str | None:
    if not backend.encrypted_api_key:
        return None
    return box.decrypt(backend.encrypted_api_key)


def _auth_headers(backend: BackendServer, api_key: str | None) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if backend.provider_type == ProviderType.ANTHROPIC:
        headers["anthropic-version"] = translators.ANTHROPIC_VERSION
    if api_key:
        if backend.provider_type == ProviderType.ANTHROPIC:
            headers["x-api-key"] = api_key
        elif backend.provider_type == ProviderType.GEMINI:
            headers["x-goog-api-key"] = api_key
        else:
            headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _with_custom_headers(headers: dict[str, str], overrides: UpstreamOverrides | None) -> dict[str, str]:
    """RMT's own headers plus the target's custom ones; a custom header replaces a same-named one in any case (e.g.
    Accept). Authentication headers are on the deny-list, so they are never replaced."""
    if overrides is None or not overrides.headers:
        return headers
    custom = {name.lower() for name in overrides.headers}
    return {**{k: v for k, v in headers.items() if k.lower() not in custom}, **overrides.headers}


def _filter_headers(headers: httpx.Headers) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP}


def _is_json_response(response: httpx.Response) -> bool:
    content_type = response.headers.get("content-type", "").lower()
    return "application/json" in content_type and "stream" not in content_type


def json_completion_as_sse(endpoint: str, data: dict[str, Any]) -> list[bytes]:
    """One non-streamed OpenAI completion rewritten as the equivalent SSE events (content, finish + usage, [DONE])."""
    base = {k: data[k] for k in ("id", "created", "model", "system_fingerprint") if k in data}
    chunk_object = "chat.completion.chunk" if endpoint == "chat" else "text_completion"
    events: list[dict[str, Any]] = []
    finals: list[dict[str, Any]] = []
    for index, choice in enumerate(data.get("choices") or []):
        if not isinstance(choice, dict):
            continue
        position = choice.get("index", index)
        if endpoint == "chat":
            message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            delta = {k: v for k, v in message.items() if v is not None}
            delta.setdefault("role", "assistant")
            events.append({"index": position, "delta": delta, "finish_reason": None})
            finals.append({"index": position, "delta": {}, "finish_reason": choice.get("finish_reason") or "stop"})
        else:
            events.append({"index": position, "text": choice.get("text") or "", "finish_reason": None})
            finals.append({"index": position, "text": "", "finish_reason": choice.get("finish_reason") or "stop"})
    out = [{**base, "object": chunk_object, "choices": events}, {**base, "object": chunk_object, "choices": finals}]
    if isinstance(data.get("usage"), dict):
        out[-1]["usage"] = data["usage"]
    lines = [b"data: " + json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n\n" for event in out]
    return [*lines, SSE_DONE]


def _is_sse_payload(chunk: bytes) -> bool:
    return bool(chunk.strip())


async def _raise_for_status(backend: BackendServer, response: httpx.Response) -> None:
    """Consume and close an error response and raise the matching UpstreamError."""
    try:
        raw = await response.aread()
    finally:
        await response.aclose()
    detail: Any
    try:
        detail = json.loads(raw) if raw else None
    except ValueError:
        detail = raw.decode("utf-8", "replace")[:500]
    retriable = response.status_code >= 500 or response.status_code in (408, 429)
    raise UpstreamError(f"{backend.name}: upstream returned HTTP {response.status_code}", response.status_code, detail, retriable)


# ---------------------------------------------------------------------------
# OpenAI-compatible upstreams: native httpx passthrough
# ---------------------------------------------------------------------------
def _request_stream_usage(body: dict[str, Any]) -> bool:
    """Add `stream_options.include_usage` unless the client already decided; True when RMT added it."""
    options = body.get("stream_options")
    if options is None:
        body["stream_options"] = {"include_usage": True}
        return True
    if isinstance(options, dict) and "include_usage" not in options:
        body["stream_options"] = {**options, "include_usage": True}
        return True
    return False


async def start_openai_upstream(
    client: httpx.AsyncClient,
    backend: BackendServer,
    endpoint: str,
    payload: dict[str, Any],
    upstream_model: str,
    api_key: str | None,
    stream: bool,
    on_connect: Callable[[], None] | None = None,
    overrides: UpstreamOverrides | None = None,
) -> UpstreamStart:
    url = join_url(backend.base_url, ENDPOINT_PATHS[endpoint])
    body = dict(payload)
    body["model"] = upstream_model
    if endpoint != "embeddings":
        body["stream"] = stream
    if overrides is not None and overrides.thinking is not None:
        translators.openai_thinking(body, backend.provider_type.value, overrides.thinking, upstream_model, overrides.client_thinking)
    # Streams only report exact token counts when asked to, so ask on the client's behalf.
    usage_injected = stream and endpoint != "embeddings" and _request_stream_usage(body)
    if overrides is not None and overrides.extra_body:
        body = merge_patch(body, overrides.extra_body)
    headers = _with_custom_headers(_auth_headers(backend, api_key), overrides)
    started = time.perf_counter()

    async def send() -> httpx.Response:
        try:
            response = await client.send(client.build_request("POST", url, json=body, headers=headers), stream=True)
        except httpx.HTTPError as exc:
            raise UpstreamError(f"{backend.name}: connection failed ({exc.__class__.__name__}: {exc})", 502) from exc
        if response.status_code >= 400:
            await _raise_for_status(backend, response)
        return response

    try:
        response = await send()
    except UpstreamError as exc:
        # A strict server that rejects the unknown field gets the request exactly as the client sent it.
        if not (usage_injected and exc.status_code in (400, 422) and "stream_options" in json.dumps(exc.body, default=str)):
            raise
        usage_injected = False
        if "stream_options" in payload:
            body["stream_options"] = payload["stream_options"]
        else:
            body.pop("stream_options", None)
        response = await send()
    if on_connect is not None:
        on_connect()  # HTTP 2xx and headers are in: race mode "first ping" decides here

    if stream and endpoint != "embeddings" and _is_json_response(response):
        # Asked to stream but answered with one JSON completion (some servers ignore `stream`): replay it as
        # OpenAI SSE chunks so the client still receives the completion text.
        try:
            raw = await response.aread()
        except httpx.HTTPError as exc:
            raise UpstreamError(f"{backend.name}: failed reading response ({exc})", 502) from exc
        finally:
            await response.aclose()
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise UpstreamError(f"{backend.name}: invalid JSON response", 502) from exc
        if not isinstance(data, dict):
            raise UpstreamError(f"{backend.name}: unexpected JSON payload", 502)
        chunks = json_completion_as_sse(endpoint, data)

        async def replay() -> AsyncIterator[bytes]:
            for chunk in chunks[1:]:
                yield chunk

        return UpstreamStart(
            backend=backend,
            upstream_model=upstream_model,
            status_code=response.status_code,
            headers={k: v for k, v in _filter_headers(response.headers).items() if k.lower() not in ("content-type", "content-length")},
            started_at=started,
            first_payload_at=time.perf_counter(),
            first_chunk=chunks[0],
            body_iter=replay(),
            usage_injected=False,
        )

    if stream and endpoint != "embeddings":
        iterator = response.aiter_bytes()
        try:
            first = b""
            async for chunk in iterator:
                if _is_sse_payload(chunk):
                    first = chunk
                    break
            else:
                raise UpstreamError(f"{backend.name}: stream ended without data", 502)
        except httpx.HTTPError as exc:
            await response.aclose()
            raise UpstreamError(f"{backend.name}: stream failed before first chunk ({exc})", 502) from exc
        except UpstreamError:
            await response.aclose()
            raise
        except asyncio.CancelledError:
            # Race lost while waiting for the first token: close the connection so the upstream aborts generation.
            await response.aclose()
            raise
        return UpstreamStart(
            backend=backend,
            upstream_model=upstream_model,
            status_code=response.status_code,
            headers=_filter_headers(response.headers),
            started_at=started,
            first_payload_at=time.perf_counter(),
            first_chunk=first,
            body_iter=iterator,
            usage_injected=usage_injected,
            _close=response.aclose,
        )

    try:
        raw = await response.aread()
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: failed reading response ({exc})", 502) from exc
    finally:
        await response.aclose()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UpstreamError(f"{backend.name}: invalid JSON response", 502) from exc
    if not isinstance(data, dict):
        raise UpstreamError(f"{backend.name}: unexpected JSON payload", 502)
    return UpstreamStart(
        backend=backend,
        upstream_model=upstream_model,
        status_code=response.status_code,
        headers=_filter_headers(response.headers),
        started_at=started,
        first_payload_at=time.perf_counter(),
        json_body=data,
    )


# ---------------------------------------------------------------------------
# Translated upstreams (Anthropic / Gemini / native Ollama): httpx + app.services.translators
# ---------------------------------------------------------------------------
async def start_translated_upstream(
    client: httpx.AsyncClient,
    backend: BackendServer,
    translator: Translator,
    endpoint: str,
    payload: dict[str, Any],
    upstream_model: str,
    api_key: str | None,
    stream: bool,
    public_model: str,
    on_connect: Callable[[], None] | None = None,
    overrides: UpstreamOverrides | None = None,
) -> UpstreamStart:
    stream = stream and endpoint != "embeddings"
    thinking: dict[str, Any] = {"thinking": overrides.thinking} if overrides is not None and overrides.thinking is not None else {}
    if thinking and overrides is not None and overrides.client_thinking:
        thinking["client_thinking"] = True
    try:
        path, body = translator.build_request(endpoint, payload, upstream_model, stream, **thinking)
    except TranslationError as exc:
        raise UpstreamError(f"{backend.name}: {exc}", 400, None, retriable=False) from exc
    if overrides is not None and overrides.extra_body:
        body = merge_patch(body, overrides.extra_body)  # after translation: the provider's own field names
    base = backend.base_url or DEFAULT_CLOUD_BASES.get(backend.provider_type, "")
    url = join_url(base, path)
    request = client.build_request("POST", url, json=body, headers=_with_custom_headers(_auth_headers(backend, api_key), overrides))
    started = time.perf_counter()
    try:
        response = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: connection failed ({exc.__class__.__name__}: {exc})", 502) from exc
    if response.status_code >= 400:
        await _raise_for_status(backend, response)
    if on_connect is not None:
        on_connect()

    if not stream:
        try:
            raw = await response.aread()
        except httpx.HTTPError as exc:
            raise UpstreamError(f"{backend.name}: failed reading response ({exc})", 502) from exc
        finally:
            await response.aclose()
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise UpstreamError(f"{backend.name}: invalid JSON response", 502) from exc
        if not isinstance(data, dict):
            raise UpstreamError(f"{backend.name}: unexpected JSON payload", 502)
        if data.get("error") and not data.get("candidates") and not data.get("content") and not data.get("message"):
            message = data["error"].get("message") if isinstance(data["error"], dict) else str(data["error"])
            raise UpstreamError(f"{backend.name}: {message}", 502, data)
        return UpstreamStart(
            backend=backend, upstream_model=upstream_model, status_code=200, headers={}, started_at=started,
            first_payload_at=time.perf_counter(), json_body=translator.translate_response(endpoint, data, public_model),
        )

    machine = translator.stream(public_model, endpoint)
    iterator = response.aiter_bytes()
    pending: list[bytes] = []
    try:
        async for raw in iterator:
            pending.extend(machine.feed(raw))
            if pending:
                break
        else:
            pending.extend(machine.finish())
            if not pending or pending == [SSE_DONE]:
                raise UpstreamError(f"{backend.name}: stream ended without data", 502)
    except httpx.HTTPError as exc:
        await response.aclose()
        raise UpstreamError(f"{backend.name}: stream failed before first chunk ({exc})", 502) from exc
    except UpstreamError:
        await response.aclose()
        raise
    except asyncio.CancelledError:
        await response.aclose()
        raise
    first = pending.pop(0)
    exhausted = machine.w.done

    async def rest() -> AsyncIterator[bytes]:
        try:
            for chunk in pending:
                yield chunk
            if exhausted:
                return
            async for raw in iterator:
                for out in machine.feed(raw):
                    yield out
            for out in machine.finish():
                yield out
        finally:
            await response.aclose()

    return UpstreamStart(
        backend=backend,
        upstream_model=upstream_model,
        status_code=200,
        headers={},
        started_at=started,
        first_payload_at=time.perf_counter(),
        first_chunk=first,
        body_iter=rest(),
        _close=response.aclose,
    )


# ---------------------------------------------------------------------------
# Unified entrypoint
# ---------------------------------------------------------------------------
async def start_upstream(
    client: httpx.AsyncClient,
    box: SecretBox,
    backend: BackendServer,
    endpoint: str,
    payload: dict[str, Any],
    upstream_model: str,
    stream: bool,
    public_model: str,
    on_connect: Callable[[], None] | None = None,
    overrides: UpstreamOverrides | None = None,
) -> UpstreamStart:
    """Start one upstream request. `on_connect` is called once the server answered with a 2xx status (before any
    body has been read). `overrides`: the target's Advanced Settings for this attempt (None = none)."""
    api_key = decrypt_key(box, backend)
    translator = TRANSLATED_PROVIDERS.get(backend.provider_type)
    if translator is not None:
        return await start_translated_upstream(client, backend, translator, endpoint, payload, upstream_model, api_key, stream, public_model, on_connect, overrides)
    if backend.provider_type == ProviderType.OLLAMA:
        try:
            return await start_openai_upstream(client, backend, endpoint, payload, upstream_model, api_key, stream, on_connect, overrides)
        except UpstreamError as exc:
            if exc.status_code not in OLLAMA_NATIVE_FALLBACK_STATUSES:
                raise
            log.info("%s: OpenAI-compatible endpoint answered HTTP %s; using the native Ollama API", backend.name, exc.status_code)
            return await start_translated_upstream(client, backend, translators.OLLAMA, endpoint, payload, upstream_model, api_key, stream, public_model, on_connect, overrides)
    return await start_openai_upstream(client, backend, endpoint, payload, upstream_model, api_key, stream, on_connect, overrides)


async def read_until(start: UpstreamStart, stop: Callable[[bytes], bool] | None = None) -> UpstreamStart:
    """Read a started stream ahead until `stop(line)` is true for one of its lines, or to the end when `stop` is
    None (race mode "first token" / "complete answer"). Returns a start that replays what was read and then
    continues where reading stopped; a fully read stream is closed at once. A stream failing while being read
    raises UpstreamError, and a cancelled read closes the upstream connection."""
    if start.body_iter is None:
        return start
    read: list[bytes] = [start.first_chunk] if start.first_chunk else []
    pending = start.first_chunk or b""
    iterator = start.body_iter
    hit = stop is not None and any(stop(line) for line in pending.split(b"\n")[:-1])
    try:
        while not hit:
            try:
                chunk = await iterator.__anext__()
            except StopAsyncIteration:
                break
            if not chunk:
                continue
            read.append(chunk)
            pending += chunk
            if stop is not None and b"\n" in pending:
                *lines, pending = pending.split(b"\n")
                hit = any(stop(line) for line in lines)
    except httpx.HTTPError as exc:
        await start.close()
        raise UpstreamError(f"{start.backend.name}: stream failed ({exc})", 502) from exc
    except BaseException:
        await start.close()
        raise
    if not hit:
        await start.close()

        async def nothing() -> AsyncIterator[bytes]:
            return
            yield b""

        rest: AsyncIterator[bytes] = nothing()
    else:
        rest = iterator
    return replace(start, first_chunk=b"".join(read), body_iter=rest, first_payload_at=time.perf_counter() if stop is not None else start.first_payload_at)


# ---------------------------------------------------------------------------
# Model discovery
# ---------------------------------------------------------------------------
async def discover_backend_models(
    client: httpx.AsyncClient, backend: BackendServer, box: SecretBox
) -> list[dict[str, Any]]:
    api_key = decrypt_key(box, backend)
    headers = _auth_headers(backend, api_key)
    from app.services.media_adapters import adapter_for  # media servers list their models (voices) their own way

    listed = await adapter_for(backend.provider_type).discover(client, backend, headers)
    if listed is not None:
        return [{"id": name, "owned_by": backend.provider_type.value, "raw": None} for name in sorted(set(listed))]
    if backend.provider_type == ProviderType.OLLAMA:
        url = join_url(backend.base_url, "/api/tags")
    elif backend.provider_type == ProviderType.GEMINI:
        url = join_url(backend.base_url or DEFAULT_CLOUD_BASES[ProviderType.GEMINI], "/v1beta/models")
    else:
        url = join_url(backend.base_url or DEFAULT_CLOUD_BASES.get(backend.provider_type, ""), "/v1/models")
    try:
        response = await client.get(url, headers=headers, timeout=15.0)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: {exc.__class__.__name__}: {exc}", 502) from exc
    if response.status_code >= 400:
        raise UpstreamError(f"{backend.name}: HTTP {response.status_code}", response.status_code)
    try:
        data = response.json()
    except ValueError as exc:
        raise UpstreamError(f"{backend.name}: invalid JSON", 502) from exc

    models: list[dict[str, Any]] = []
    if backend.provider_type == ProviderType.OLLAMA:
        for item in data.get("models", []):
            name = item.get("name") or item.get("model")
            if name:
                models.append({"id": name, "owned_by": "ollama", "raw": item})
    elif backend.provider_type == ProviderType.GEMINI:
        for item in data.get("models", []):
            name = str(item.get("name", "")).removeprefix("models/")
            methods = item.get("supportedGenerationMethods") or []
            if name and (not methods or "generateContent" in methods or "embedContent" in methods):
                models.append({"id": name, "owned_by": "google", "raw": item})
    else:
        items = data.get("data", []) if isinstance(data, dict) else data
        for item in items or []:
            if isinstance(item, dict) and item.get("id"):
                models.append({"id": item["id"], "owned_by": item.get("owned_by") or ("anthropic" if backend.provider_type == ProviderType.ANTHROPIC else None), "raw": item})
    models.sort(key=lambda m: m["id"])
    return models
