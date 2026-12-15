"""Fake upstream LLM servers driven through a custom httpx transport.

Unlike httpx.ASGITransport (which buffers whole responses), this transport streams chunk by chunk with
configurable delays and records whether RMT cancelled/closed the stream — which is what race-mode tests need.
"""
from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from email import policy
from email.message import Message
from email.parser import BytesParser
from dataclasses import dataclass, field
from typing import Any

import httpx


def sse(obj: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def default_chunks(model: str = "upstream-model", n: int = 3, with_usage: bool = False) -> list[bytes]:
    chunks = [
        sse({"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {"content": f"tok{i} "}}]})
        for i in range(n)
    ]
    if with_usage:
        chunks.append(sse({"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": n}}))
    chunks.append(b"data: [DONE]\n\n")
    return chunks


def anthropic_chunks(text_parts: tuple[str, ...] = ("Hel", "lo"), tool_call: dict | None = None) -> list[bytes]:
    """Anthropic /v1/messages SSE stream (message_start ... message_stop)."""
    def ev(name: str, obj: dict) -> bytes:
        return f"event: {name}\ndata: {json.dumps(obj)}\n\n".encode()

    out = [ev("message_start", {"type": "message_start", "message": {"id": "msg_01", "type": "message", "role": "assistant", "usage": {"input_tokens": 9, "output_tokens": 1}}})]
    out.append(ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}))
    for part in text_parts:
        out.append(ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": part}}))
    out.append(ev("content_block_stop", {"type": "content_block_stop", "index": 0}))
    stop = "end_turn"
    if tool_call:
        out.append(ev("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_1", "name": tool_call["name"], "input": {}}}))
        out.append(ev("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": json.dumps(tool_call["input"])}}))
        out.append(ev("content_block_stop", {"type": "content_block_stop", "index": 1}))
        stop = "tool_use"
    out.append(ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 4}}))
    out.append(ev("message_stop", {"type": "message_stop"}))
    return out


def gemini_speech_answer(audio: str) -> dict[str, Any]:
    """A Gemini generateContent answer to a speech request (responseModalities AUDIO), as its API documents it."""
    if audio == "blocked":
        return {"promptFeedback": {"blockReason": "SAFETY"}}
    if audio == "wav":
        from app.services.media_adapters import wav_file

        inline = {"mimeType": "audio/wav", "data": base64.b64encode(wav_file(GEMINI_PCM)).decode()}
    else:
        inline = {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(GEMINI_PCM).decode()}
    return {
        "candidates": [{"content": {"role": "model", "parts": [{"inlineData": inline}]}, "finishReason": "STOP", "index": 0}],
        "usageMetadata": {"promptTokenCount": 6, "candidatesTokenCount": 120, "totalTokenCount": 126},
        "modelVersion": "gemini-2.5-flash-preview-tts",
    }


def classifier_probs(labels: list[str], text: str) -> list[float]:
    """A fake sequence classifier's probabilities, in class-id order: "bad" texts lean to the first label."""
    lean = 0 if "bad" in text.lower() else len(labels) - 1
    rest = round(0.1 / max(1, len(labels) - 1), 6)
    return [0.9 if i == lean else rest for i in range(len(labels))]


def vllm_classification(model: Any, inputs: Any, labels: list[str]) -> dict[str, Any]:
    """vLLM's POST /classify answer (docs.vllm.ai pooling models, Dec 2026)."""
    texts = [inputs] if isinstance(inputs, str) else list(inputs or [])
    data = []
    for index, text in enumerate(texts):
        probs = classifier_probs(labels, str(text))
        data.append({"index": index, "label": labels[probs.index(max(probs))], "probs": probs, "num_classes": len(labels)})
    tokens = sum(len(str(text).split()) + 2 for text in texts)
    return {
        "id": "classify-7c87cac407b749a6935d8c7ce2a8fba2", "object": "list", "created": 1745383065, "model": model, "data": data,
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens, "completion_tokens": 0, "prompt_tokens_details": None},
    }


def gemini_chunks(text_parts: tuple[str, ...] = ("Hel", "lo")) -> list[bytes]:
    """Gemini streamGenerateContent?alt=sse chunks."""
    out = []
    for i, part in enumerate(text_parts):
        obj = {"candidates": [{"content": {"role": "model", "parts": [{"text": part}]}, "index": 0}], "responseId": "resp_1"}
        if i == len(text_parts) - 1:
            obj["candidates"][0]["finishReason"] = "STOP"
            obj["usageMetadata"] = {"promptTokenCount": 7, "candidatesTokenCount": 3, "totalTokenCount": 10}
        out.append(b"data: " + json.dumps(obj).encode() + b"\r\n\r\n")
    return out


def ollama_ndjson(text_parts: tuple[str, ...] = ("Hel", "lo")) -> list[bytes]:
    """Ollama native /api/chat NDJSON stream."""
    out = [json.dumps({"model": "m", "message": {"role": "assistant", "content": part}, "done": False}).encode() + b"\n" for part in text_parts]
    out.append(json.dumps({"model": "m", "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 2}).encode() + b"\n")
    return out


# Media personalities: "media" (OpenAI-shaped), "piper", "voicebox" (OpenAI routes + native API; put the OpenAI paths
# in `missing_paths` for an older build) and "whispercpp".
MEDIA_KINDS = ("media", "piper", "voicebox", "whispercpp")
WAV_CHUNKS = [b"RIFF\x24\x08\x00\x00WAVEfmt ", b"\x10\x00" * 256, b"data" + b"\x01\x02" * 256]
IMAGE_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg=="
# 16-bit mono PCM samples a fake Gemini speaks (its TTS models answer 24 kHz L16, raw or inside a WAV file).
GEMINI_PCM = b"".join(int(v).to_bytes(2, "little", signed=True) for v in range(-512, 512, 3))
VIDEO_CHUNKS = [b"\x00\x00\x00\x18ftypmp42", b"\x00" * 4096, b"moov"]
AUDIO_CHUNKS = [b"ID3\x04\x00", b"\xff\xfb" * 512, b"\x00\x01" * 512, b"TAIL"]


def parse_multipart(content_type: str, raw: bytes) -> dict[str, Any]:
    """A multipart/form-data body as the stdlib's email parser reads it (independent of RMT's own parser): text
    fields (first value of each name), files (name -> filename, content type, bytes) and the order of the parts."""
    message = BytesParser(policy=policy.HTTP).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw)
    fields: dict[str, str] = {}
    files: dict[str, dict[str, Any]] = {}
    names: list[str] = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        names.append(name)
        data = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename is None:
            fields.setdefault(name, data.decode("utf-8"))
        else:
            files[name] = {"filename": filename, "content_type": part.get_content_type(), "data": data}
    return {"fields": fields, "files": files, "names": names}


def starlette_form(content_type: str, raw: bytes) -> list[tuple[str, str]]:
    """The (name, value) pairs a FastAPI / Starlette server reads from an upload, by python-multipart's rules: a part's
    last Content-Disposition header counts, its parameters go through `email.message`'s get_params (an RFC 2231
    `name*` collapses into `name`) and a repeated parameter overrides the earlier one. Values are text."""
    message = BytesParser(policy=policy.compat32).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw)
    pairs: list[tuple[str, str]] = []
    for part in message.get_payload():
        disposition = Message()
        disposition["content-type"] = part.get_all("content-disposition")[-1]
        params: dict[str, str] = {}
        for key, value in disposition.get_params()[1:]:
            params[key.lower()] = value[-1] if isinstance(value, tuple) else value
        pairs.append((params.get("name", ""), (part.get_payload(decode=True) or b"").decode("utf-8", "replace")))
    return pairs


@dataclass
class FakeBackend:
    host: str
    status: int = 200
    # Wire format spoken by this fake: "openai" | "anthropic" | "gemini" | "ollama_legacy" (404 on /v1, native /api)
    kind: str = "openai"
    ttfb: float = 0.0  # delay before response headers
    first_chunk_delay: float = 0.0  # delay before first body chunk (stream only)
    chunk_delay: float = 0.0
    chunks: list[bytes] | None = None
    json_body: dict[str, Any] | None = None
    fail_connect: bool = False
    health_status: int = 200
    health_statuses: list[int] = field(default_factory=list)  # consumed in order, then health_status
    health_delay: float = 0.0
    error_body: dict[str, Any] | None = None
    strict_fields: bool = False  # answer 400 to a body carrying `stream_options`, like a strict old server
    ignore_stream: bool = False  # answer a streamed request with one JSON completion, like servers that ignore `stream`
    # kind="media": the models / voices it lists and the paths it does not have (404), e.g. an older build
    media_models: list[str] = field(default_factory=lambda: ["whisper-1", "tts-1"])
    missing_paths: set[str] = field(default_factory=set)
    busy: bool = False  # voicebox: its native /transcribe answers 202 while its model downloads
    redirect_to: str | None = None  # video job reads answer 302 to this URL (a signed download link, say)
    break_after_chunks: int | None = None  # the connection drops (httpx.ReadError) after this many body chunks
    jobs: list[str] = field(default_factory=list)  # video jobs this server started (its own ids)
    # kind="gemini": how its speech answer carries the audio: "pcm" (raw L16, older models), "wav" (a WAV file, current
    # models) or "blocked" (no candidates, a prompt-feedback block reason)
    gemini_audio: str = "pcm"
    # Classifiers (vLLM /classify, Infinity /v1/classify, kind="tei" /predict): the model's labels in class-id order; a
    # text containing "bad" is the first label, anything else the last. tei_info=False: TEI's /info answers 404.
    classifier_labels: list[str] = field(default_factory=lambda: ["negative", "positive"])
    tei_info: bool = True

    requests: list[dict[str, Any]] = field(default_factory=list)
    health_probes: int = 0
    started: bool = False
    cancelled: bool = False
    closed: bool = False
    chunks_sent: int = 0
    # Inference requests this server is working on right now (until its response is closed) and the most at once.
    active: int = 0
    peak_active: int = 0

    def next_health_status(self) -> int:
        self.health_probes += 1
        if self.health_statuses:
            return self.health_statuses.pop(0)
        return self.health_status


class FakeStream(httpx.AsyncByteStream):
    def __init__(self, backend: FakeBackend):
        self.backend = backend
        self._open = True

    async def __aiter__(self) -> AsyncIterator[bytes]:
        fb = self.backend
        chunks = fb.chunks if fb.chunks is not None else default_chunks()
        try:
            if fb.first_chunk_delay:
                await asyncio.sleep(fb.first_chunk_delay)
            for i, chunk in enumerate(chunks):
                if i and fb.chunk_delay:
                    await asyncio.sleep(fb.chunk_delay)
                if fb.break_after_chunks is not None and i >= fb.break_after_chunks:
                    raise httpx.ReadError("connection reset by peer")
                fb.chunks_sent += 1
                yield chunk
        except asyncio.CancelledError:
            fb.cancelled = True
            raise

    async def aclose(self) -> None:
        self.backend.closed = True
        if self._open:
            self._open = False
            self.backend.active -= 1


class FakeTransport(httpx.AsyncBaseTransport):
    def __init__(self):
        self.backends: dict[str, FakeBackend] = {}

    def add(self, backend: FakeBackend) -> FakeBackend:
        self.backends[backend.host] = backend
        return backend

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Counts the inference requests each fake is serving at once (`active` / `peak_active`)."""
        fb = self.backends.get(request.url.host)
        counted = fb is not None and request.method == "POST" and not request.url.path.endswith("/wake")
        if counted:
            fb.active += 1
            fb.peak_active = max(fb.peak_active, fb.active)
        try:
            response = await self._handle(request)
        except BaseException:
            if counted:
                fb.active -= 1
            raise
        if counted and not isinstance(response.stream, FakeStream):
            fb.active -= 1  # answered in one piece: done (a stream is done when it is closed)
        return response

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        fb = self.backends.get(request.url.host)
        if fb is None or fb.fail_connect:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path
        if fb.kind in MEDIA_KINDS:
            return await self._handle_media(fb, request, path)
        if fb.kind == "tei":
            return await self._handle_tei(fb, request, path)
        if request.method == "GET":
            if fb.health_delay:
                await asyncio.sleep(fb.health_delay)
            status = fb.next_health_status()
            if path.endswith("/api/tags"):
                body = {"models": [{"name": "llama3:8b"}, {"name": "qwen2:7b"}]}
            elif path.endswith("/v1beta/models"):
                body = {"models": [{"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]}, {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}]}
            elif fb.kind == "anthropic":
                body = {"data": [{"id": "claude-sonnet-4-5", "type": "model", "display_name": "Claude Sonnet 4.5"}], "has_more": False}
            else:
                body = {"object": "list", "data": [{"id": "model-a", "owned_by": "fake"}, {"id": "model-b", "owned_by": "fake"}]}
            return httpx.Response(status, json=body if status < 400 else {"error": "unhealthy"}, request=request)

        if fb.kind != "openai" and not path.endswith("/wake"):
            return await self._handle_translated(fb, request, path)

        if path.endswith("/wake"):
            fb.requests.append({"webhook": json.loads(request.content or b"{}"), "auth": request.headers.get("authorization")})
            return httpx.Response(200, json={"ok": True}, request=request)

        payload = json.loads(request.content or b"{}")
        fb.requests.append({"path": path, "body": payload, "auth": request.headers.get("authorization"), "headers": dict(request.headers)})
        try:
            if fb.ttfb:
                await asyncio.sleep(fb.ttfb)
        except asyncio.CancelledError:
            fb.cancelled = True
            raise
        fb.started = True
        if fb.strict_fields and "stream_options" in payload:
            return httpx.Response(400, json={"error": {"message": "unknown field: stream_options"}}, request=request)
        if fb.status >= 400:
            return httpx.Response(fb.status, json=fb.error_body or {"error": {"message": "upstream failure"}}, request=request)
        if path.endswith("/classify"):  # vLLM's /classify, Infinity's and custom servers' /v1/classify
            return httpx.Response(200, json=fb.json_body or vllm_classification(payload.get("model"), payload.get("input"), fb.classifier_labels), request=request)
        if payload.get("stream") and not path.endswith("/embeddings") and not fb.ignore_stream:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=FakeStream(fb), request=request)
        if fb.json_body is not None:
            body = fb.json_body
        elif path.endswith("/embeddings"):
            body = {"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}], "model": payload.get("model"), "usage": {"prompt_tokens": 4, "total_tokens": 4}}
        else:
            body = {
                "id": "cmpl-1",
                "object": "chat.completion",
                "model": payload.get("model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": f"hello from {fb.host}"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            }
        return httpx.Response(200, json=body, request=request)


    async def _handle_tei(self, fb: FakeBackend, request: httpx.Request, path: str) -> httpx.Response:
        """Hugging Face text-embeddings-inference (openapi.json of TEI 1.10): /health, /info, /predict, /v1/embeddings."""
        if request.method == "GET":
            if path == "/health":
                return httpx.Response(fb.next_health_status(), request=request)
            fb.requests.append({"path": path, "method": "GET", "headers": dict(request.headers), "auth": request.headers.get("authorization")})
            if path == "/info" and fb.tei_info:
                labels = fb.classifier_labels
                return httpx.Response(200, json={
                    "model_id": "SamLowe/roberta-base-sentiment", "model_sha": None, "model_dtype": "float16", "served_model_name": "sentiment",
                    "model_type": {"classifier": {"id2label": {str(i): label for i, label in enumerate(labels)}, "label2id": {label: i for i, label in enumerate(labels)}}},
                    "max_concurrent_requests": 512, "max_input_length": 512, "max_batch_tokens": 16384, "max_client_batch_size": 32,
                    "auto_truncate": True, "tokenization_workers": 4, "version": "1.10.1",
                }, request=request)
            return httpx.Response(404, json={"error": "Not Found", "error_type": "not_found"}, request=request)
        payload = json.loads(await request.aread() or b"{}")
        fb.requests.append({"path": path, "body": payload, "headers": dict(request.headers), "auth": request.headers.get("authorization")})
        fb.started = True
        if fb.status >= 400:
            return httpx.Response(fb.status, json=fb.error_body or {"error": "Inference failed", "error_type": "backend"}, request=request)
        if path == "/predict":
            inputs = payload.get("inputs")
            batch = isinstance(inputs, list) and all(isinstance(i, list) for i in inputs)
            texts = [i[0] for i in inputs] if batch else [inputs]
            answers = []
            for text in texts:
                probs = classifier_probs(fb.classifier_labels, str(text))
                ranked = sorted(zip(fb.classifier_labels, probs), key=lambda pair: -pair[1])  # TEI sorts by score
                answers.append([{"label": label, "score": score} for label, score in ranked])
            tokens = sum(len(str(text).split()) + 2 for text in texts)
            return httpx.Response(200, json=answers if batch else answers[0], headers={"x-compute-tokens": str(tokens), "x-compute-type": "gpu+optimized"}, request=request)
        if path == "/v1/embeddings":
            return httpx.Response(200, json={"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": [0.3, 0.4]}], "model": "text-embeddings-inference", "usage": {"prompt_tokens": 3, "total_tokens": 3}}, request=request)
        return httpx.Response(404, json={"error": "Not Found", "error_type": "not_found"}, request=request)

    async def _handle_translated(self, fb: FakeBackend, request: httpx.Request, path: str) -> httpx.Response:
        """Anthropic / Gemini / native-Ollama personalities for the translator tests."""
        payload = json.loads(request.content or b"{}")
        fb.requests.append({"path": path, "url": str(request.url), "body": payload, "auth": request.headers.get("authorization"), "headers": dict(request.headers)})
        fb.started = True
        if fb.strict_fields and "stream_options" in payload:
            return httpx.Response(400, json={"error": {"message": "unknown field: stream_options"}}, request=request)
        if fb.status >= 400:
            return httpx.Response(fb.status, json=fb.error_body or {"error": {"message": "upstream failure"}}, request=request)
        if fb.kind == "anthropic":
            if not path.endswith("/v1/messages"):
                return httpx.Response(404, json={"error": {"type": "not_found_error", "message": f"no route {path}"}}, request=request)
            if payload.get("stream"):
                fb.chunks = fb.chunks if fb.chunks is not None else anthropic_chunks()
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=FakeStream(fb), request=request)
            body = fb.json_body or {
                "id": "msg_01", "type": "message", "role": "assistant", "model": payload.get("model"),
                "content": [{"type": "text", "text": f"claude says hi from {fb.host}"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 9, "output_tokens": 6},
            }
            return httpx.Response(200, json=body, request=request)
        if fb.kind == "gemini":
            if path.endswith("/v1beta/openai/images/generations"):
                # Google's OpenAI-compatible endpoint: OpenAI's request and answer shape
                count = int(payload.get("n") or 1)
                return httpx.Response(200, json={"created": 1765700000, "data": [{"b64_json": IMAGE_B64} for _ in range(count)]}, request=request)
            if "/openai/" in path:
                return httpx.Response(404, json=[{"error": {"code": 404, "message": f"no route {path}", "status": "NOT_FOUND"}}], request=request)
            if ":generateContent" in path and "AUDIO" in ((payload.get("generationConfig") or {}).get("responseModalities") or []):
                return httpx.Response(200, json=gemini_speech_answer(fb.gemini_audio), request=request)
            if ":batchEmbedContents" in path:
                n = len(payload.get("requests", []))
                return httpx.Response(200, json={"embeddings": [{"values": [0.1, 0.2, 0.3]} for _ in range(n)]}, request=request)
            if ":streamGenerateContent" in path:
                fb.chunks = fb.chunks if fb.chunks is not None else gemini_chunks()
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=FakeStream(fb), request=request)
            if ":generateContent" not in path:
                return httpx.Response(404, json={"error": {"code": 404, "message": f"no route {path}"}}, request=request)
            body = fb.json_body or {
                "candidates": [{"content": {"role": "model", "parts": [{"text": f"gemini says hi from {fb.host}"}]}, "finishReason": "STOP", "index": 0}],
                "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 5, "totalTokenCount": 12},
                "responseId": "resp_1",
            }
            return httpx.Response(200, json=body, request=request)
        if fb.kind == "ollama_legacy":
            if path.startswith("/v1/"):
                return httpx.Response(404, text="404 page not found", request=request)
            if path.endswith("/api/embed"):
                inputs = payload.get("input") or []
                return httpx.Response(200, json={"model": payload.get("model"), "embeddings": [[0.5, 0.5] for _ in inputs], "prompt_eval_count": 3}, request=request)
            if payload.get("stream"):
                fb.chunks = fb.chunks if fb.chunks is not None else ollama_ndjson()
                return httpx.Response(200, headers={"content-type": "application/x-ndjson"}, stream=FakeStream(fb), request=request)
            if path.endswith("/api/generate"):
                return httpx.Response(200, json={"model": payload.get("model"), "response": f"ollama generate from {fb.host}", "done": True, "done_reason": "stop", "prompt_eval_count": 4, "eval_count": 3}, request=request)
            return httpx.Response(200, json={"model": payload.get("model"), "message": {"role": "assistant", "content": f"ollama says hi from {fb.host}"}, "done": True, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 2}, request=request)
        return httpx.Response(500, json={"error": f"unknown fake kind {fb.kind}"}, request=request)


    async def _handle_media(self, fb: FakeBackend, request: httpx.Request, path: str) -> httpx.Response:
        """An OpenAI-shaped media server (Speaches, Kokoro-FastAPI, OpenAI): audio, images and video jobs."""
        if request.method == "GET":
            if fb.health_delay:
                await asyncio.sleep(fb.health_delay)
            if path in fb.missing_paths:
                return httpx.Response(404, json={"detail": "Not Found"}, request=request)
            if path.endswith("/health") or (path.endswith("/v1/models") and fb.kind in ("media", "voicebox")):
                status = fb.next_health_status()
                body = {"object": "list", "data": [{"id": m, "owned_by": "fake"} for m in fb.media_models]} if path.endswith("/models") else {"status": "healthy" if fb.kind == "piper" else "ok"}
                return httpx.Response(status, json=body if status < 400 else {"status": "loading model"}, request=request)
            if path == "/voices" and fb.kind == "piper":
                return httpx.Response(200, json={voice: {"audio": {"sample_rate": 22050}} for voice in fb.media_models}, request=request)
            return await self._media_get(fb, request, path)
        raw = await request.aread()
        content_type = request.headers.get("content-type", "")
        body = parse_multipart(content_type, raw) if content_type.startswith("multipart/") else json.loads(raw or b"{}")
        fb.requests.append({"path": path, "body": body, "auth": request.headers.get("authorization"), "headers": dict(request.headers), "size": len(raw), "raw": raw})
        try:
            if fb.ttfb:
                await asyncio.sleep(fb.ttfb)
        except asyncio.CancelledError:
            fb.cancelled = True
            raise
        fb.started = True
        if fb.status >= 400:
            return httpx.Response(fb.status, json=fb.error_body or {"error": {"message": "upstream failure"}}, request=request)
        if path in fb.missing_paths:
            return httpx.Response(404, json={"detail": "Not Found"}, request=request)
        fields = body.get("fields", body) if isinstance(body, dict) else {}
        if fb.json_body is not None:
            return httpx.Response(200, json=fb.json_body, request=request)
        if fb.kind != "media":
            return self._native_media(fb, request, path, body, fields)
        if path.endswith(("/audio/transcriptions", "/audio/translations")):
            if fields.get("response_format") == "text":
                return httpx.Response(200, text=f"heard by {fb.host}", headers={"content-type": "text/plain; charset=utf-8"}, request=request)
            return httpx.Response(200, json={"text": f"heard by {fb.host}", "model": fields.get("model")}, request=request)
        if path.endswith("/audio/speech"):
            kind = {"wav": "audio/wav", "flac": "audio/flac", "pcm": "audio/pcm", "opus": "audio/ogg"}.get(fields.get("response_format"), "audio/mpeg")
            fb.chunks = fb.chunks if fb.chunks is not None else list(AUDIO_CHUNKS)
            return httpx.Response(200, headers={"content-type": kind}, stream=FakeStream(fb), request=request)
        if path.endswith("/v1/videos"):
            fb.jobs.append(f"video_up_{len(fb.jobs) + 1}")
            return httpx.Response(
                200, json={"id": fb.jobs[-1], "object": "video", "model": fields.get("model"), "status": "queued", "progress": 0, "seconds": fields.get("seconds", "4")},
                request=request,
            )
        if path.endswith(("/images/generations", "/images/edits")):
            count = int(fields.get("n") or 1)
            item = {"b64_json": IMAGE_B64} if fields.get("response_format") == "b64_json" else {"url": f"http://{fb.host}:8000/files/image.png"}
            return httpx.Response(200, json={"created": 1765700000, "data": [dict(item) for _ in range(count)], "model": fields.get("model")}, request=request)
        return httpx.Response(404, json={"detail": "Not Found"}, request=request)

    def _native_media(self, fb: FakeBackend, request: httpx.Request, path: str, body: Any, fields: dict[str, Any]) -> httpx.Response:
        """Piper, whisper.cpp and Voicebox as their servers answer (see app/services/media_adapters.py)."""
        def wav() -> httpx.Response:
            fb.chunks = fb.chunks if fb.chunks is not None else list(WAV_CHUNKS)
            return httpx.Response(200, headers={"content-type": "audio/wav"}, stream=FakeStream(fb), request=request)

        if fb.kind == "piper" and path == "/synthesize":
            return wav()
        if fb.kind == "whispercpp" and path == "/inference":
            if fields.get("response_format") == "text":
                return httpx.Response(200, text="heard by whisper.cpp\n", headers={"content-type": "text/plain; charset=utf-8"}, request=request)
            return httpx.Response(200, json={"text": f"heard by {fb.host}"}, request=request)
        if fb.kind == "voicebox":
            if path in ("/v1/audio/speech", "/generate/stream"):
                return wav()
            if path == "/v1/audio/transcriptions":
                return httpx.Response(200, json={"text": f"heard by {fb.host}"}, request=request)
            if path == "/transcribe":
                if fb.busy:
                    return httpx.Response(202, json={"detail": {"message": "model is downloading"}}, request=request)
                return httpx.Response(200, json={"text": f"heard by {fb.host}", "duration": 1.5, "language": "en"}, request=request)
        return httpx.Response(404, json={"detail": "Not Found"}, request=request)

    async def _media_get(self, fb: FakeBackend, request: httpx.Request, path: str) -> httpx.Response:
        """Video job reads: GET /v1/videos/{id} (the job) and GET /v1/videos/{id}/content (the file)."""
        fb.requests.append({"path": path, "method": "GET", "query": dict(request.url.params), "headers": dict(request.headers), "auth": request.headers.get("authorization")})
        if fb.redirect_to:
            return httpx.Response(302, headers={"location": fb.redirect_to}, json={"redirect": fb.redirect_to}, request=request)
        parts = path.split("/")
        if len(parts) >= 4 and parts[1:3] == ["v1", "videos"] and parts[3] in fb.jobs:
            if len(parts) == 4:
                return httpx.Response(200, json={"id": parts[3], "object": "video", "status": "completed", "progress": 100}, request=request)
            if len(parts) == 5 and parts[4] == "content":
                fb.chunks = fb.chunks if fb.chunks is not None else list(VIDEO_CHUNKS)
                kind = "image/webp" if request.url.params.get("variant") == "thumbnail" else "video/mp4"
                return httpx.Response(200, headers={"content-type": kind}, stream=FakeStream(fb), request=request)
        return httpx.Response(404, json={"error": {"message": "video not found"}}, request=request)


class WSClient:
    """Minimal in-loop ASGI WebSocket client (Starlette's TestClient would run on a different event loop)."""

    def __init__(self, app, path: str, cookies: dict[str, str] | None = None, query: str = ""):
        self.app = app
        cookie_header = "; ".join(f"{k}={v}" for k, v in (cookies or {}).items())
        headers = [(b"host", b"testserver")]
        if cookie_header:
            headers.append((b"cookie", cookie_header.encode()))
        self.scope = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        self.to_app: asyncio.Queue = asyncio.Queue()
        self.from_app: asyncio.Queue = asyncio.Queue()
        self.task: asyncio.Task | None = None

    async def _receive(self):
        return await self.to_app.get()

    async def _send(self, message):
        await self.from_app.put(message)

    async def connect(self) -> dict:
        self.task = asyncio.create_task(self.app(self.scope, self._receive, self._send))
        await self.to_app.put({"type": "websocket.connect"})
        return await asyncio.wait_for(self.from_app.get(), timeout=5)

    async def receive_json(self, timeout: float = 5.0) -> dict:
        message = await asyncio.wait_for(self.from_app.get(), timeout=timeout)
        assert message["type"] == "websocket.send", message
        return json.loads(message["text"])

    async def send_text(self, text: str) -> None:
        await self.to_app.put({"type": "websocket.receive", "text": text})

    async def close(self) -> None:
        await self.to_app.put({"type": "websocket.disconnect", "code": 1000})
        if self.task is not None:
            try:
                await asyncio.wait_for(self.task, timeout=5)
            except (asyncio.TimeoutError, Exception):
                self.task.cancel()
