"""Every endpoint RMT routes, with the capability a server needs to answer it.

The engine, the transport, the per-target Advanced Settings and the /v1 handlers all read this table: a new endpoint
is one entry here plus its handler. A server's capabilities are `BackendServer.effective_capabilities` (NULL in the
database = what its provider serves by default, chat / completions / embeddings for every provider RMT had before the
media endpoints), so a server is only ever sent requests it was declared able to answer.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.db.models import CAPABILITIES


@dataclass(frozen=True)
class EndpointSpec:
    name: str  # stored in RequestLog.endpoint and carried by every request event
    path: str  # the OpenAI-compatible path under /v1 (and /api/<slug>/v1)
    capability: str  # what a server needs to be sent this request
    body: str  # "json" | "multipart" | "either" (a JSON body or a multipart upload)

    @property
    def media(self) -> bool:
        return self.capability in MEDIA_CAPABILITIES


TEXT_CAPABILITIES = ("chat", "completions", "embeddings")
MEDIA_CAPABILITIES = ("stt", "tts", "image", "video")

ENDPOINTS: dict[str, EndpointSpec] = {
    spec.name: spec
    for spec in (
        EndpointSpec("chat", "/v1/chat/completions", "chat", "json"),
        EndpointSpec("completions", "/v1/completions", "completions", "json"),
        EndpointSpec("embeddings", "/v1/embeddings", "embeddings", "json"),
        EndpointSpec("classify", "/v1/classify", "classify", "json"),
        EndpointSpec("audio.transcriptions", "/v1/audio/transcriptions", "stt", "multipart"),
        EndpointSpec("audio.translations", "/v1/audio/translations", "stt", "multipart"),
        EndpointSpec("audio.speech", "/v1/audio/speech", "tts", "json"),
        EndpointSpec("images.generations", "/v1/images/generations", "image", "json"),
        EndpointSpec("images.edits", "/v1/images/edits", "image", "multipart"),
        EndpointSpec("videos", "/v1/videos", "video", "either"),
    )
}
# Chat, completions and embeddings: the endpoints every server had before capabilities existed (translators, SSE).
TEXT_ENDPOINTS = frozenset(name for name, spec in ENDPOINTS.items() if spec.capability in TEXT_CAPABILITIES)
# Speech, transcription, images and video: binary or upload bodies, passed through untouched, never tokens or content.
MEDIA_ENDPOINTS = frozenset(name for name, spec in ENDPOINTS.items() if spec.media)
# Endpoints sent through a per-provider adapter (`media_adapters.MediaAdapter`, `media_transport`): the media ones
# and classification (a JSON answer, mapped to RMT's shape where a server speaks another, e.g. TEI's /predict).
ADAPTER_ENDPOINTS = MEDIA_ENDPOINTS | {"classify"}
# Endpoints whose tokens are counted (from upstream usage, else estimated from the input).
TOKEN_ENDPOINTS = TEXT_ENDPOINTS | {"classify"}
assert {spec.capability for spec in ENDPOINTS.values()} <= set(CAPABILITIES)


def spec_of(endpoint: str) -> EndpointSpec:
    return ENDPOINTS[endpoint]


def capability_of(endpoint: str) -> str:
    """The capability a server needs for `endpoint`; unknown names (none are routed) count as chat."""
    spec = ENDPOINTS.get(endpoint)
    return spec.capability if spec is not None else "chat"


def is_media(endpoint: str) -> bool:
    return endpoint in MEDIA_ENDPOINTS


def uses_adapter(endpoint: str) -> bool:
    """Sent through the provider's media adapter (and balanced, never raced, by a race rule)."""
    return endpoint in ADAPTER_ENDPOINTS


def path_of(endpoint: str) -> str:
    spec = ENDPOINTS.get(endpoint)
    return spec.path if spec is not None else f"/v1/{endpoint}"
