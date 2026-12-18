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

import base64
import binascii
import math
import struct
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from app.db.models import BackendServer, ProviderType
from app.services.endpoints import ADAPTER_ENDPOINTS, path_of
from app.services.multipart import EncodedBody, MultipartUpload
from app.services.proxy_stream import UpstreamError, join_url
from app.services.translators import gemini_model_name

# A native fallback is tried when the first route answers one of these: the route does not exist on that build.
MISSING_ROUTE_STATUSES = frozenset({404, 405, 501})
# Query parameters a job read passes on (OpenAI's video download takes `variant`: video, thumbnail, spritesheet).
JOB_QUERY_KEYS = ("variant",)
# A small JSON answer (a video job object) is read whole up to this size; bigger is not one.
MAX_JSON_RESPONSE_BYTES = 1024 * 1024
# A classification answer: a label and one probability per class for every input of a batch.
MAX_CLASSIFY_RESPONSE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class ServerLink:
    """The server an attempt went to, for an adapter that needs more than the answer to map it (TEI's labels)."""

    name: str
    key: str  # identifies the server (and its address) for caches
    get_json: Callable[[str], Awaitable[Any]]  # GET a path of it with RMT's authentication; raises UpstreamError


@dataclass
class UpstreamCall:
    path: str
    method: str = "POST"
    json: dict[str, Any] | None = None
    multipart: EncodedBody | None = None
    # "stream": the answer is passed through byte for byte as it arrives; "json": read whole (video job objects);
    # "transform": a JSON answer read whole and turned into the client's bytes by `transform` (Gemini speech).
    response: str = "stream"
    # A target's Advanced Settings extra_body may be merged into `json` (JSON bodies only).
    extra_body: bool = True
    # 2xx statuses that mean "not ready yet" on this route (Voicebox: 202 while a model downloads): retried elsewhere.
    busy_statuses: frozenset[int] = frozenset()
    # Send the server's API key as `Authorization: Bearer` instead of its provider's own header (Gemini's
    # OpenAI-compatible endpoints take a bearer token; its native API takes `x-goog-api-key`).
    bearer: bool = False
    # response="transform": (server name, decoded JSON answer) -> (Content-Type, body bytes); raises UpstreamError.
    transform: Callable[[str, Any], tuple[str, bytes]] | None = None
    # response="json" / "transform": the most the JSON answer may hold.
    max_json_bytes: int = MAX_JSON_RESPONSE_BYTES
    # response="json": (decoded answer, response headers, the server) -> the answer in RMT's shape (TEI's /predict).
    # Without it the answer must already be a JSON object.
    map_json: Callable[[Any, Mapping[str, str], ServerLink], Awaitable[dict[str, Any]]] | None = None
    # `path` is on the server's root: a base URL ending in /v1 loses that suffix (vLLM's /classify has no /v1).
    root: bool = False


class MediaAdapter:
    """The OpenAI-shaped media API (the default adapter)."""

    name = "openai"
    endpoints: frozenset[str] = ADAPTER_ENDPOINTS

    def build(self, endpoint: str, payload: Mapping[str, Any], upload: MultipartUpload | None, upstream_model: str) -> UpstreamCall:
        if endpoint not in self.endpoints:
            raise self.unsupported(endpoint)
        if endpoint == "classify":
            # RMT's /v1/classify is vLLM's request and answer shape: OpenAI-compatible servers (Infinity v3, custom
            # ones) take it at /v1/classify as it is.
            return UpstreamCall(path_of(endpoint), json={**payload, "model": upstream_model}, response="json", max_json_bytes=MAX_CLASSIFY_RESPONSE_BYTES)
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


# OpenAI's range for /v1/audio/speech `speed`. The endpoint checks it before routing (v1_media); every adapter that
# reads it checks again with `speech_speed`, so no other caller can hand one a value it would choke on.
MIN_SPEED, MAX_SPEED = 0.25, 4.0


def speech_speed(adapter: str, payload: Mapping[str, Any]) -> float | None:
    """A speech request's `speed` as a number in OpenAI's range, None when it is left out. Anything else (text, a
    boolean, 0, a negative number, NaN, infinity, out of range) is a 400 before anything is sent: Piper divides by it."""
    speed = payload.get("speed")
    if speed is None:
        return None
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not MIN_SPEED <= speed <= MAX_SPEED:
        raise UpstreamError(f"{adapter} servers take speed as a number from {MIN_SPEED:g} to {MAX_SPEED:g}, or leave it out", 400, None, retriable=False)
    return float(speed)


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
        speed = speech_speed(self.name, payload)
        if speed is not None:
            body["length_scale"] = round(1.0 / speed, 4)  # Piper's speaking pace: larger is slower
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


# ------------------------------------------------------------------ classification servers
class VllmAdapter(MediaAdapter):
    """vLLM (docs.vllm.ai, Dec 2026): the OpenAI-shaped media it serves (transcriptions, translations) pass as for any
    OpenAI server; classification is its pooling API's `POST /classify` on the server root (no /v1 prefix), whose
    request and answer RMT's /v1/classify takes as they are (`input` a string or a list; `data[]` with `index`,
    `label`, `probs`, `num_classes`; `usage`)."""

    name = "vllm"

    def build(self, endpoint, payload, upload, upstream_model):
        if endpoint == "classify":
            return UpstreamCall("/classify", json={**payload, "model": upstream_model}, response="json", root=True, max_json_bytes=MAX_CLASSIFY_RESPONSE_BYTES)
        return super().build(endpoint, payload, upload, upstream_model)


class TeiAdapter(MediaAdapter):
    """Hugging Face text-embeddings-inference (openapi.json of TEI 1.10 and its router source, Dec 2026). Embeddings are
    its OpenAI-compatible /v1/embeddings (the text transport). Classification is `POST /predict`: `inputs` is a string,
    a PAIR of strings or a batch of 1- or 2-element lists, so RMT always sends a batch of single texts
    (`[["a"], ["b"]]`); `raw_scores` returns logits. The answer is, per input, every class as `{label, score}`
    sorted by score, with the token count in the `x-compute-tokens` header. It is mapped to RMT's (vLLM's) shape:
    `probs` in the model's class order (`GET /info` names it: `model_type.classifier.id2label`, cached) and the class
    names alongside in `labels`. `GET /info` also names the model for discovery (TEI has no /v1/models)."""

    name = "tei"
    endpoints = frozenset({"classify"})
    LABELS_TTL_SECONDS = 300.0

    def __init__(self) -> None:
        self._labels: dict[str, tuple[float, list[str] | None]] = {}

    def build(self, endpoint, payload, upload, upstream_model):
        if endpoint not in self.endpoints:
            raise self.unsupported(endpoint)
        value = payload.get("input")
        texts = [value] if isinstance(value, str) else list(value or [])
        body: dict[str, Any] = {"inputs": [[str(text)] for text in texts]}
        if payload.get("use_activation") is False:
            body["raw_scores"] = True  # vLLM's "no activation" = TEI's raw logits
        if payload.get("truncate_prompt_tokens") is not None:
            body["truncate"] = True

        async def mapped(data: Any, headers: Mapping[str, str], server: ServerLink) -> dict[str, Any]:
            return await self.classification(data, headers, server, upstream_model)

        return UpstreamCall("/predict", json=body, response="json", map_json=mapped, max_json_bytes=MAX_CLASSIFY_RESPONSE_BYTES)

    async def class_order(self, server: ServerLink) -> list[str] | None:
        """The classifier's labels in class-id order (from /info), None when the server does not say."""
        cached = self._labels.get(server.key)
        if cached is not None and time.monotonic() - cached[0] < self.LABELS_TTL_SECONDS:
            return cached[1]
        labels: list[str] | None = None
        try:
            info = await server.get_json("/info")
            model_type = info.get("model_type") if isinstance(info, dict) else None
            classifier = model_type.get("classifier") if isinstance(model_type, dict) else None
            id2label = classifier.get("id2label") if isinstance(classifier, dict) else None
            if isinstance(id2label, dict) and id2label and all(str(k).isdigit() for k in id2label):
                labels = [str(id2label[k]) for k in sorted(id2label, key=lambda k: int(k))]
        except UpstreamError:
            labels = None
        self._labels[server.key] = (time.monotonic(), labels)
        return labels

    async def classification(self, data: Any, headers: Mapping[str, str], server: ServerLink, model: str) -> dict[str, Any]:
        if not isinstance(data, list) or not data:
            raise UpstreamError(f"{server.name}: unexpected classification answer", 502)
        batches = data if all(isinstance(item, list) for item in data) else [data]
        order = await self.class_order(server)
        items = []
        for index, predictions in enumerate(batches):
            scores = {
                p["label"]: float(p["score"])
                for p in predictions
                if isinstance(p, dict) and isinstance(p.get("label"), str) and isinstance(p.get("score"), (int, float)) and not isinstance(p.get("score"), bool)
            }
            if not scores:
                raise UpstreamError(f"{server.name}: a classification answer without labels", 502)
            names = order if order and set(scores) <= set(order) else list(scores)  # else TEI's own order (by score)
            items.append({"index": index, "label": max(scores, key=lambda name: scores[name]), "probs": [scores.get(n, 0.0) for n in names], "num_classes": len(names), "labels": names})
        answer: dict[str, Any] = {"id": f"classify-{uuid.uuid4().hex}", "object": "list", "created": int(time.time()), "model": model, "data": items}
        tokens = str(headers.get("x-compute-tokens") or "").strip()
        if tokens.isdigit():
            answer["usage"] = {"prompt_tokens": int(tokens), "total_tokens": int(tokens), "completion_tokens": 0}
        return answer

    async def discover(self, client, backend, headers):
        info = await _get_json(client, backend, "/info", headers)
        if not isinstance(info, dict):
            return []
        names = [str(info[k]).strip() for k in ("model_id", "served_model_name") if isinstance(info.get(k), str) and info[k].strip()]
        return list(dict.fromkeys(names))


# ------------------------------------------------------------------ Google Gemini
# Gemini's prebuilt voices (Gemini API speech generation docs, Dec 2026). Names are matched without regard to case.
GEMINI_VOICES = (
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe", "Enceladus", "Iapetus",
    "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar", "Alnilam", "Schedar",
    "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi", "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
)
GEMINI_DEFAULT_VOICE = "Kore"
# OpenAI's voice names, which OpenAI clients always send: they mean "a voice", so Gemini's default speaks.
OPENAI_VOICES = frozenset({"alloy", "ash", "ballad", "cedar", "coral", "echo", "fable", "marin", "nova", "onyx", "sage", "shimmer", "verse"})
# Gemini speech is 16-bit mono PCM at 24 kHz (as raw L16, or as a WAV file on current models).
GEMINI_PCM_RATE = 24000
# A speech answer carries the audio as base64 inside JSON: a few MB per minute of speech.
MAX_GEMINI_SPEECH_JSON_BYTES = 64 * 1024 * 1024


def gemini_voice(voice: Any) -> str:
    """The Gemini voice for a request's `voice`: a prebuilt voice by name (any case), Gemini's default for none or an
    OpenAI voice name, anything else as given (Gemini's extended voice library)."""
    name = voice.strip() if isinstance(voice, str) else ""
    if not name or name.lower() in OPENAI_VOICES:
        return GEMINI_DEFAULT_VOICE
    return next((v for v in GEMINI_VOICES if v.lower() == name.lower()), name)


def wav_file(pcm: bytes, rate: int = GEMINI_PCM_RATE, channels: int = 1, bits: int = 16) -> bytes:
    """A canonical 44-byte-header WAV file around little-endian PCM."""
    block = channels * bits // 8
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * block, block, bits)
    return header + b"data" + struct.pack("<I", len(pcm)) + pcm


def wav_pcm(wav: bytes) -> bytes | None:
    """The PCM samples of a WAV file (the `data` chunk), None when it is not one."""
    if len(wav) < 12 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return None
    offset = 12
    while offset + 8 <= len(wav):
        chunk, size = wav[offset : offset + 4], struct.unpack("<I", wav[offset + 4 : offset + 8])[0]
        if chunk == b"data":
            return wav[offset + 8 : offset + 8 + size]
        offset += 8 + size + (size & 1)
    return None


def _pcm_rate(mime_type: str) -> int:
    """The sample rate of an `audio/L16;codec=pcm;rate=24000` style MIME type (24 kHz when it does not say)."""
    for param in mime_type.split(";")[1:]:
        key, _, value = param.strip().partition("=")
        if key.lower() == "rate" and value.isdigit():
            return int(value)
    return GEMINI_PCM_RATE


def gemini_speech_audio(backend_name: str, data: Any, response_format: str) -> tuple[str, bytes]:
    """The audio of a Gemini `generateContent` speech answer as the client asked for it: a WAV file (default) or raw
    16-bit PCM (`pcm`, OpenAI's raw format: 24 kHz mono little-endian)."""
    candidates = data.get("candidates") if isinstance(data, dict) else None
    if not candidates:
        reason = ((data or {}).get("promptFeedback") or {}).get("blockReason") if isinstance(data, dict) else None
        if reason:
            raise UpstreamError(f"{backend_name}: Gemini refused to speak this text ({reason})", 400, None, retriable=False)
        raise UpstreamError(f"{backend_name}: the speech answer has no audio", 502)
    first = candidates[0] if isinstance(candidates[0], dict) else {}
    parts = (first.get("content") or {}).get("parts") or []
    for part in parts:
        inline = part.get("inlineData") or part.get("inline_data") if isinstance(part, dict) else None
        if not isinstance(inline, dict) or not inline.get("data"):
            continue
        try:
            audio = base64.b64decode(inline["data"], validate=True)
        except (binascii.Error, ValueError, TypeError):
            raise UpstreamError(f"{backend_name}: the speech answer's audio is not valid base64", 502) from None
        mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
        pcm = wav_pcm(audio)
        if response_format == "pcm":
            return "audio/pcm", pcm if pcm is not None else audio
        if pcm is not None:
            return "audio/wav", audio  # current models answer a whole WAV file
        return "audio/wav", wav_file(audio, _pcm_rate(mime))  # raw L16 PCM: wrapped in a WAV header
    reason = first.get("finishReason")
    raise UpstreamError(f"{backend_name}: the speech answer has no audio{f' (finish reason {reason})' if reason else ''}", 502)


class GeminiMediaAdapter(MediaAdapter):
    """Google's Gemini API (generativelanguage.googleapis.com), checked against its docs (Dec 2026):

    * images: Google's OpenAI-compatible `POST /v1beta/openai/images/generations` (Gemini image models such as
      gemini-2.5-flash-image; `prompt`, `model`, `n`, `size`, `response_format` b64_json), so the answer is already
      OpenAI's shape. That endpoint takes the key as `Authorization: Bearer`. Image edits are not served there.
    * speech: the native `POST /v1beta/models/{model}:generateContent` with `responseModalities: ["AUDIO"]` and a
      prebuilt voice (Gemini's TTS models, e.g. gemini-2.5-flash-preview-tts), key in `x-goog-api-key`. The audio comes
      back base64 in the JSON (16-bit mono PCM at 24 kHz, as raw L16 or as a WAV file) and is handed to the client as
      `audio/wav` (or raw `pcm`). There is no speed setting.

    Gemini has no speech-to-text endpoint (transcription is a chat prompt there) and no video generation on an endpoint
    RMT speaks, so those capabilities are not offered for Gemini servers."""

    name = "gemini"
    endpoints = frozenset({"audio.speech", "images.generations"})
    SPEECH_FORMATS = ("wav", "pcm")

    def build(self, endpoint, payload, upload, upstream_model):
        if endpoint == "images.edits":
            # Within the image capability but not served here: a missing route, so the rule's next server answers.
            raise UpstreamError(f"{self.name} servers do not serve {path_of(endpoint)} (Gemini edits images through chat)", 404, None, retriable=False)
        if endpoint not in self.endpoints:
            raise self.unsupported(endpoint)
        model = gemini_model_name(upstream_model)
        if endpoint == "images.generations":
            return UpstreamCall("/v1beta/openai/images/generations", json={**payload, "model": model}, bearer=True)
        response_format = str(payload.get("response_format") or "wav").lower()
        if response_format not in self.SPEECH_FORMATS:
            raise UpstreamError(f"{self.name} servers return WAV or PCM speech only: send response_format=wav or pcm, or leave it out", 400, None, retriable=False)
        if payload.get("stream_format") not in (None, "audio"):
            raise UpstreamError(f"{self.name} servers cannot stream speech as events: leave stream_format out", 400, None, retriable=False)
        speed = speech_speed(self.name, payload)
        if speed is not None and speed != 1.0:
            raise UpstreamError(f"{self.name} speech has no speed setting: leave speed out or send 1", 400, None, retriable=False)
        body = {
            "contents": [{"role": "user", "parts": [{"text": str(payload.get("input", ""))}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": gemini_voice(payload.get("voice"))}}},
            },
        }
        return UpstreamCall(
            f"/v1beta/models/{quote(model, safe='')}:generateContent", json=body, response="transform",
            transform=lambda server, data: gemini_speech_audio(server, data, response_format), max_json_bytes=MAX_GEMINI_SPEECH_JSON_BYTES,
        )


OPENAI_MEDIA = MediaAdapter()
MEDIA_ADAPTERS: dict[ProviderType, MediaAdapter] = {
    ProviderType.PIPER: PiperAdapter(),
    ProviderType.VOICEBOX: VoiceboxAdapter(),
    ProviderType.WHISPERCPP: WhisperCppAdapter(),
    ProviderType.GEMINI: GeminiMediaAdapter(),
    ProviderType.VLLM: VllmAdapter(),
    ProviderType.TEI: TeiAdapter(),
}


def adapter_for(provider: ProviderType) -> MediaAdapter:
    return MEDIA_ADAPTERS.get(provider, OPENAI_MEDIA)
