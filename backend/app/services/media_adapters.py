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
from urllib.parse import quote, urlencode

import httpx

from app.db.models import BackendServer, ProviderType
from app.services.endpoints import MEDIA_ENDPOINTS, path_of
from app.services.multipart import EncodedBody, MultipartUpload
from app.services.proxy_stream import UpstreamError, join_url

# A native fallback is tried when the first route answers one of these: the route does not exist on that build.
MISSING_ROUTE_STATUSES = frozenset({404, 405, 501})
# Query parameters a job read passes on (OpenAI's video download takes `variant`: video, thumbnail, spritesheet).
JOB_QUERY_KEYS = ("variant",)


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
    # 2xx statuses that mean "not ready yet" on this route (Voicebox: 202 while a model downloads): retried elsewhere.
    busy_statuses: frozenset[int] = frozenset()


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

    def job_call(self, endpoint: str, upstream_id: str, content: bool, query: Mapping[str, str]) -> UpstreamCall:
        """A read of a job this server started: the job object, or (`content`) the finished file."""
        if endpoint not in self.endpoints:
            raise self.unsupported(endpoint)
        path = f"{path_of(endpoint)}/{quote(upstream_id, safe='')}" + ("/content" if content else "")
        params = {k: v for k, v in query.items() if k in JOB_QUERY_KEYS}
        return UpstreamCall(path + (f"?{urlencode(params)}" if params else ""), method="GET", response="stream" if content else "json")

    def unsupported(self, endpoint: str) -> UpstreamError:
        return UpstreamError(f"{self.name} servers do not serve {path_of(endpoint)}", 400, None, retriable=False)


def wav_only(adapter: str, payload: Mapping[str, Any]) -> None:
    """A server that renders WAV only: any other format (or an SSE stream) is a 400 before anything is sent."""
    response_format = payload.get("response_format")
    if response_format is not None and str(response_format).lower() != "wav":
        raise UpstreamError(f"{adapter} servers return WAV only: send response_format=wav or leave it out", 400, None, retriable=False)
    if payload.get("stream_format") not in (None, "audio"):
        raise UpstreamError(f"{adapter} servers cannot stream speech as events: leave stream_format out", 400, None, retriable=False)


async def _get_json(client: httpx.AsyncClient, backend: BackendServer, path: str, headers: dict[str, str]) -> Any:
    try:
        response = await client.get(join_url(backend.base_url, path), headers=headers, timeout=15.0)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{backend.name}: {exc.__class__.__name__}: {exc}", 502) from exc
    if response.status_code >= 400:
        raise UpstreamError(f"{backend.name}: HTTP {response.status_code}", response.status_code)
    try:
        return response.json()
    except ValueError as exc:
        raise UpstreamError(f"{backend.name}: invalid JSON", 502) from exc


class PiperAdapter(MediaAdapter):
    """OHF-Voice/piper1-gpl's HTTP server (`python3 -m piper_tts.http_server`, port 5000), checked against its source
    (Dec 2026): `POST /synthesize` takes JSON `text`, `voice`, `speaker`, `speaker_id`, `length_scale`, ... and answers
    one WAV file; `GET /voices` is an object keyed by voice name. An unknown voice gets the default voice.

    A Piper voice is a model (discovery lists the voices as the server's models), so the voice sent is always the
    routed upstream model and the client's `voice` is ignored: the model ACL and the routing rules decide which voice
    speaks. OpenAI clients always send a voice (`alloy`, ...) that Piper would not know anyway."""

    name = "piper"
    endpoints = frozenset({"audio.speech"})

    def build(self, endpoint, payload, upload, upstream_model):
        if endpoint not in self.endpoints:
            raise self.unsupported(endpoint)
        wav_only(self.name, payload)
        body: dict[str, Any] = {"text": payload.get("input", ""), "voice": upstream_model}
        speed = payload.get("speed")
        if speed is not None:
            body["length_scale"] = round(1.0 / float(speed), 4)  # Piper's speaking pace: larger is slower
        return UpstreamCall("/synthesize", json=body)

    async def discover(self, client, backend, headers):
        voices = await _get_json(client, backend, "/voices", headers)
        return [str(name) for name in voices] if isinstance(voices, dict) else []


class VoiceboxAdapter(MediaAdapter):
    """jamiepine/voicebox (port 17493), checked against its source (Dec 2026). Current builds have OpenAI-compatible
    `POST /v1/audio/speech` (voice = a profile name or id) and `POST /v1/audio/transcriptions`; builds without them get
    the native API instead: `POST /generate/stream` (JSON `profile_id`, `text`; one WAV) and `POST /transcribe`
    (multipart `file`, `language`, `format`; 202 while its model downloads)."""

    name = "voicebox"
    endpoints = frozenset({"audio.speech", "audio.transcriptions"})
    TRANSCRIBE_FORMATS = {"json": "json", "verbose_json": "json", "text": "txt", "srt": "srt", "vtt": "vtt"}

    def native_fallback(self, endpoint, payload, upload, upstream_model, error):
        if error.status_code not in MISSING_ROUTE_STATUSES:
            return None
        if endpoint == "audio.speech":
            wav_only(self.name, payload)
            voice = payload.get("voice")
            if not isinstance(voice, str) or not voice.strip():
                raise UpstreamError(f"{self.name}: this build's native API needs `voice` (a voice profile id)", 400, None, retriable=False)
            return UpstreamCall("/generate/stream", json={"profile_id": voice.strip(), "text": payload.get("input", "")})
        if endpoint == "audio.transcriptions" and upload is not None:
            # Its own model names (turbo, large, ...) differ from OpenAI's: the server picks its loaded one.
            fields = {name: None for name in ("model", "response_format", "temperature", "prompt", "timestamp_granularities[]")}
            fields["format"] = self.TRANSCRIBE_FORMATS.get(str(payload.get("response_format") or "json"), "json")
            return UpstreamCall("/transcribe", multipart=upload.encode(fields), busy_statuses=frozenset({202}))
        return None

    async def discover(self, client, backend, headers):
        try:
            data = await _get_json(client, backend, "/v1/models", headers)
        except UpstreamError as exc:
            if exc.status_code in MISSING_ROUTE_STATUSES:
                return []  # a build without the OpenAI routes: list its models by hand
            raise
        items = data.get("data", []) if isinstance(data, dict) else []
        return [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]


class WhisperCppAdapter(MediaAdapter):
    """whisper.cpp's server (`whisper-server`, port 8080), checked against its source (Dec 2026): `POST /inference`
    takes multipart `file`, `temperature`, `response_format` (json, text, srt, verbose_json, vtt), `language` (its
    default is en), `prompt` and `translate` (to English), ignores `model`, and has no model list (`GET /health`)."""

    name = "whispercpp"
    endpoints = frozenset({"audio.transcriptions", "audio.translations"})

    def build(self, endpoint, payload, upload, upstream_model):
        if endpoint not in self.endpoints or upload is None:
            raise self.unsupported(endpoint)
        fields: dict[str, str | None] = {"model": None, "translate": "true" if endpoint == "audio.translations" else "false"}
        if not (upload.field("language") or "").strip():
            fields["language"] = "auto"  # OpenAI detects the language when none is given; whisper.cpp would assume en
        return UpstreamCall("/inference", multipart=upload.encode(fields))

    async def discover(self, client, backend, headers):
        return []  # one model loaded at start: name it in the server's manual model list


OPENAI_MEDIA = MediaAdapter()
MEDIA_ADAPTERS: dict[ProviderType, MediaAdapter] = {
    ProviderType.PIPER: PiperAdapter(),
    ProviderType.VOICEBOX: VoiceboxAdapter(),
    ProviderType.WHISPERCPP: WhisperCppAdapter(),
}


def adapter_for(provider: ProviderType) -> MediaAdapter:
    return MEDIA_ADAPTERS.get(provider, OPENAI_MEDIA)
