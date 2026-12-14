"""Media adapters: how one kind of server is asked for a media endpoint, and how its models are listed.

The chat translators (`translators.py`) turn one JSON format into another and parse token streams. Media requests
need something else: a path, a JSON body or a multipart upload, a binary answer passed through as it arrives. So
media has its own small interface, `MediaAdapter`, one instance per provider type (`MEDIA_ADAPTERS`):

* `build(endpoint, payload, upload, upstream_model)` returns the `UpstreamCall` for one attempt, or raises a
  non-retriable `UpstreamError` (400) when the server cannot honour the request (e.g. a format it cannot produce);
* `native_fallback(...)` may return a second call to try when the first route is missing (404/405/501), the way
  Ollama falls back to its native API for chat;
* `discover(...)` lists the server's models (or voices) when it has no OpenAI `/v1/models`.

OpenAI-shaped servers (Speaches, faster-whisper-server, openedai-speech, Kokoro-FastAPI, LocalAI, vLLM, OpenAI)
need nothing but the default: the same path, `model` set to the upstream name, everything else passed through.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.db.models import BackendServer, ProviderType
from app.services.endpoints import MEDIA_ENDPOINTS, path_of
from app.services.multipart import EncodedBody, MultipartUpload
from app.services.proxy_stream import UpstreamError

# A native fallback is tried when the first route answers one of these: the route does not exist on that build.
MISSING_ROUTE_STATUSES = frozenset({404, 405, 501})


@dataclass
class UpstreamCall:
    path: str
    method: str = "POST"
    json: dict[str, Any] | None = None
    multipart: EncodedBody | None = None
    # "stream": the answer is passed through byte for byte as it arrives; "json": read whole (video job objects).
    response: str = "stream"
    # A target's Advanced Settings extra_body may be merged into `json` (JSON bodies only).
    extra_body: bool = True


class MediaAdapter:
    """The OpenAI-shaped media API (the default adapter)."""

    name = "openai"
    endpoints: frozenset[str] = MEDIA_ENDPOINTS

    def build(self, endpoint: str, payload: Mapping[str, Any], upload: MultipartUpload | None, upstream_model: str) -> UpstreamCall:
        if endpoint not in self.endpoints:
            raise self.unsupported(endpoint)
        response = "json" if endpoint == "videos" else "stream"
        if upload is not None:
            return UpstreamCall(path_of(endpoint), multipart=upload.encode({"model": upstream_model}), response=response)
        return UpstreamCall(path_of(endpoint), json={**payload, "model": upstream_model}, response=response)

    def native_fallback(
        self, endpoint: str, payload: Mapping[str, Any], upload: MultipartUpload | None, upstream_model: str, error: UpstreamError,
    ) -> UpstreamCall | None:
        return None

    async def discover(self, client: httpx.AsyncClient, backend: BackendServer, headers: dict[str, str]) -> list[str] | None:
        """Model (or voice) names, or None to use the OpenAI `/v1/models` list."""
        return None

    def unsupported(self, endpoint: str) -> UpstreamError:
        return UpstreamError(f"{self.name} servers do not serve {path_of(endpoint)}", 400, None, retriable=False)


OPENAI_MEDIA = MediaAdapter()
MEDIA_ADAPTERS: dict[ProviderType, MediaAdapter] = {}


def adapter_for(provider: ProviderType) -> MediaAdapter:
    return MEDIA_ADAPTERS.get(provider, OPENAI_MEDIA)
