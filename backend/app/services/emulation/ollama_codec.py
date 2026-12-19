"""Ollama API ⇄ RMT's OpenAI-shaped requests, both directions, without I/O.

Sources (checked 2026-12-18): github.com/ollama/ollama v0.40.24 `api/types.go` (ChatRequest L140, Message L206,
ChatResponse L665, ShowResponse L946, Options L714-742, Duration.UnmarshalJSON), `server/routes.go`
(`streamResponse` L2676, `writeChatResponse` L3033, `PullHandler` L1500, `waitForStream` L2649), `server/images.go`
(`PullModel` L1199-1344), `server/download.go` L527; ollama-python 0.6.2 `_types.py` (what a client validates).
The reverse direction (`translators.ollama_request` / `OllamaStream`) is RMT talking to a real Ollama; this module
is RMT being one.

Mapping of a chat / generate request (what is not listed is ignored, as Ollama's own decoder ignores unknown fields):

* messages: `role` lowercased, missing `content` = "" (ollama-python drops empty content), `images` (base64) become
  `image_url` data-URL parts (PNG / JPEG / GIF / WebP by their magic bytes), assistant `tool_calls` get an id
  (`call_<n>` unless given) and JSON-string arguments, a `tool` message answers the oldest unanswered call unless it
  names one (`tool_call_id`; `tool_name` becomes `name`); assistant `thinking` is dropped.
* `tools` pass through (left out when empty: ollama-python always sends `[]`), `format` "json" / a JSON schema ->
  `response_format`, `stream` defaults to true (Ollama's default), `think` false/true/low/medium/high/max -> the
  request's thinking choice off/medium/low/medium/high/high (never a body field; mapped per provider by the engine,
  which sends an "off" only to a model that can switch thinking off).
* options: temperature, top_p, seed, stop, presence_penalty, frequency_penalty as they are; num_predict -> max_tokens
  (-1 / -2 = no limit); top_k, min_p and repeat_penalty (-> repetition_penalty) are soft: left out for providers that
  reject them. Ignored: num_ctx (set the context size on the upstream server), num_keep, num_batch, num_gpu,
  main_gpu, use_mmap, num_thread, repeat_last_n, typical_p, mirostat*, tfs_z, penalize_newline, numa, low_vram,
  f16_kv, draft_num_predict. Also ignored: keep_alive, truncate, shift, runner, logprobs / top_logprobs, and
  generate's context / template.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from app.services.translators import (
    SSEDecoder,
    _json_args,
    delta_chars,
    estimate_prompt_tokens,
    extract_delta_text,
    extract_reasoning_text,
)

# The Ollama API version this emulation follows (what /api/version reports).
OLLAMA_API_VERSION = "0.40.24"
NDJSON = "application/x-ndjson"
LATEST = ":latest"
THINK_LEVELS = {False: "off", True: "medium", "low": "low", "medium": "medium", "high": "high", "max": "high"}
DIRECT_OPTIONS = {"temperature": float, "top_p": float, "presence_penalty": float, "frequency_penalty": float, "seed": int}
SOFT_OPTIONS = {"top_k": ("top_k", int), "min_p": ("min_p", float), "repeat_penalty": ("repetition_penalty", float)}
SOFT_PARAMS = frozenset(name for name, _ in SOFT_OPTIONS.values())
IMAGE_TYPES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"))


class OllamaBadRequest(ValueError):
    """A request Ollama itself would answer with 400; the message is shown to the client."""


def created_at() -> str:
    """RFC 3339 in UTC, like Go's time.Time in JSON."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


# --------------------------------------------------------------------------- model names
def has_tag(name: str) -> bool:
    return ":" in name.rsplit("/", 1)[-1]


def listed_name(name: str) -> str:
    """How Ollama lists a model: always with a tag (`name:latest` for one without)."""
    return name if has_tag(name) else name + LATEST


def resolve_model(requested: str, visible: set[str]) -> str | None:
    """The RMT model a client's name means: the exact name, else `name:latest` <-> `name` (how /api/tags lists an
    untagged name, and how a client may type it)."""
    if requested in visible:
        return requested
    if requested.endswith(LATEST) and requested[: -len(LATEST)] in visible:
        return requested[: -len(LATEST)]
    if not has_tag(requested) and requested + LATEST in visible:
        return requested + LATEST
    return None


def digest(name: str) -> str:
    """A stable stand-in for a model digest (RMT has no model files): sha256 of the listed name."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def tag_entry(name: str, created: int) -> dict[str, Any]:
    listed = listed_name(name)
    return {
        "name": listed, "model": listed,
        "modified_at": datetime.fromtimestamp(created, timezone.utc).isoformat().replace("+00:00", "Z"),
        "size": 0, "digest": digest(listed), "details": details(),
    }


def details() -> dict[str, Any]:
    return {"parent_model": "", "format": "", "family": "", "families": None, "parameter_size": "", "quantization_level": ""}


def show_capabilities(capabilities: list[str]) -> list[str]:
    """Ollama's capability names for what RMT routes the model for (types/model/capability.go)."""
    out = []
    if "chat" in capabilities or "completions" in capabilities:
        out += ["completion", "tools"]
    if "embeddings" in capabilities:
        out.append("embedding")
    return out


def pull_progress(name: str) -> list[dict[str, Any]]:
    """What Ollama streams for a pull of a model it already has (images.go PullModel: every layer a cache hit, so
    each is one `pulling <digest[7:19]>` line with total = completed; RMT has one stand-in layer and omits the sizes,
    which Go leaves out at 0)."""
    layer = digest(listed_name(name))
    return [
        {"status": "pulling manifest"},
        {"status": f"pulling {layer[:12]}", "digest": f"sha256:{layer}"},
        {"status": "verifying sha256 digest"},
        {"status": "writing manifest"},
        {"status": "success"},
    ]


# --------------------------------------------------------------------------- requests
def _number(name: str, value: Any, kind: type) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OllamaBadRequest(f"option \"{name}\" must be a number")
    if kind is int:
        if value != int(value):
            raise OllamaBadRequest(f"option \"{name}\" must be an integer")
        return int(value)
    return float(value)


def map_options(options: Any) -> tuple[dict[str, Any], frozenset[str]]:
    """Ollama `options` -> OpenAI body fields, and which of them are soft (left out where a provider rejects them)."""
    if options is None:
        return {}, frozenset()
    if not isinstance(options, dict):
        raise OllamaBadRequest("options must be an object")
    out: dict[str, Any] = {}
    soft: set[str] = set()
    for name, kind in DIRECT_OPTIONS.items():
        if options.get(name) is not None:
            out[name] = _number(name, options[name], kind)
    for name, (field, kind) in SOFT_OPTIONS.items():
        if options.get(name) is not None:
            out[field] = _number(name, options[name], kind)
            soft.add(field)
    if options.get("num_predict") is not None:
        predict = _number("num_predict", options["num_predict"], int)
        if predict > 0:
            out["max_tokens"] = predict
    stop = options.get("stop")
    if stop is not None:
        if isinstance(stop, str):
            stop = [stop]
        if not isinstance(stop, list) or not all(isinstance(s, str) for s in stop):
            raise OllamaBadRequest("option \"stop\" must be a list of strings")
        if stop:
            out["stop"] = stop
    return out, frozenset(soft)


def map_think(value: Any) -> str | None:
    if value is None:
        return None
    if value in THINK_LEVELS and (isinstance(value, bool) or isinstance(value, str)):
        return THINK_LEVELS[value]
    raise OllamaBadRequest(f"invalid think value: {json.dumps(value)} (true, false, \"low\", \"medium\", \"high\" or \"max\")")


def map_format(value: Any) -> dict[str, Any] | None:
    if value in (None, ""):
        return None
    if value == "json":
        return {"type": "json_object"}
    if isinstance(value, dict):
        return {"type": "json_schema", "json_schema": {"name": "response", "schema": value}}
    raise OllamaBadRequest("format must be \"json\" or a JSON schema")


def image_part(data: Any) -> dict[str, Any]:
    if not isinstance(data, str) or not data:
        raise OllamaBadRequest("images must be base64-encoded strings")
    try:
        head = base64.b64decode(data[:24] + "=" * (-len(data[:24]) % 4), validate=False)
    except (binascii.Error, ValueError):
        raise OllamaBadRequest("an image is not valid base64") from None
    mime = next((m for magic, m in IMAGE_TYPES if head.startswith(magic)), None)
    if mime is None and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        mime = "image/webp"
    if mime is None:
        raise OllamaBadRequest("an image is not PNG, JPEG, GIF or WebP")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def map_messages(messages: Any) -> list[dict[str, Any]]:
    if not isinstance(messages, list):
        raise OllamaBadRequest("messages must be a list")
    out: list[dict[str, Any]] = []
    unanswered: deque[str] = deque()
    count = 0
    for message in messages:
        if not isinstance(message, dict):
            raise OllamaBadRequest("each message must be an object")
        role = str(message.get("role") or "user").lower()
        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise OllamaBadRequest("message content must be a string")
        entry: dict[str, Any] = {"role": role, "content": content}
        images = message.get("images") or []
        if images:
            if not isinstance(images, list):
                raise OllamaBadRequest("images must be a list")
            entry["content"] = ([{"type": "text", "text": content}] if content else []) + [image_part(i) for i in images]
        calls = message.get("tool_calls")
        if role == "assistant" and calls:
            if not isinstance(calls, list):
                raise OllamaBadRequest("tool_calls must be a list")
            mapped = []
            for call in calls:
                function = (call or {}).get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                    raise OllamaBadRequest("each tool call needs a function name")
                call_id = str(call.get("id") or f"call_{count}")
                count += 1
                arguments = function.get("arguments")
                mapped.append({
                    "id": call_id, "type": "function",
                    "function": {"name": function["name"], "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments or {}, ensure_ascii=False)},
                })
                unanswered.append(call_id)
            entry["tool_calls"] = mapped
        if role == "tool":
            call_id = message.get("tool_call_id")
            if isinstance(call_id, str) and call_id:
                if call_id in unanswered:
                    unanswered.remove(call_id)
            elif unanswered:
                call_id = unanswered.popleft()
            if call_id:
                entry["tool_call_id"] = call_id
            if isinstance(message.get("tool_name"), str) and message["tool_name"]:
                entry["name"] = message["tool_name"]
        out.append(entry)
    return out


class Mapped:
    """One Ollama request as RMT routes it."""

    def __init__(self, endpoint: str, payload: dict[str, Any], stream: bool, thinking: str | None = None, soft: frozenset[str] = frozenset()):
        self.endpoint = endpoint
        self.payload = payload
        self.stream = stream
        self.thinking = thinking
        self.soft = soft


def _stream(body: dict[str, Any]) -> bool:
    value = body.get("stream")
    return True if value is None else bool(value)


def _common(body: dict[str, Any], payload: dict[str, Any], stream: bool) -> frozenset[str]:
    options, soft = map_options(body.get("options"))
    payload.update(options)
    response_format = map_format(body.get("format"))
    if response_format is not None:
        payload["response_format"] = response_format
    payload["stream"] = stream
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return soft


def map_chat(body: dict[str, Any], model: str) -> Mapped:
    stream = _stream(body)
    payload: dict[str, Any] = {"model": model, "messages": map_messages(body.get("messages"))}
    tools = body.get("tools")
    if tools:
        if not isinstance(tools, list):
            raise OllamaBadRequest("tools must be a list")
        payload["tools"] = tools
    soft = _common(body, payload, stream)
    return Mapped("chat", payload, stream, map_think(body.get("think")), soft)


def map_generate(body: dict[str, Any], model: str) -> Mapped:
    stream = _stream(body)
    prompt = body.get("prompt") or ""
    if not isinstance(prompt, str):
        raise OllamaBadRequest("prompt must be a string")
    system = body.get("system")
    raw = bool(body.get("raw"))
    if raw and (system or body.get("template") or body.get("context")):
        raise OllamaBadRequest("raw mode does not support template, system, or context")
    suffix = body.get("suffix")
    if raw or suffix:
        payload: dict[str, Any] = {"model": model, "prompt": prompt}
        if suffix:
            payload["suffix"] = str(suffix)
        soft = _common(body, payload, stream)
        return Mapped("completions", payload, stream, None, soft)
    user: dict[str, Any] = {"role": "user", "content": prompt}
    if body.get("images"):
        user = map_messages([{**user, "images": body["images"]}])[0]
    messages = ([{"role": "system", "content": str(system)}] if system else []) + [user]
    payload = {"model": model, "messages": messages}
    soft = _common(body, payload, stream)
    return Mapped("chat", payload, stream, map_think(body.get("think")), soft)


def embed_inputs(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise OllamaBadRequest("input must be a string or a list of strings (images and audio are not supported here)")


def map_embed(body: dict[str, Any], model: str, inputs: list[str]) -> Mapped:
    payload: dict[str, Any] = {"model": model, "input": inputs}
    dimensions = body.get("dimensions")
    if dimensions is not None:
        payload["dimensions"] = _number("dimensions", dimensions, int)
    return Mapped("embeddings", payload, False)


# --------------------------------------------------------------------------- responses
def ns(seconds: float) -> int:
    return max(0, int(seconds * 1e9))


def metrics(started: float, ttft_ms: float | None, prompt_tokens: int, completion_tokens: int) -> dict[str, Any]:
    total = time.perf_counter() - started
    first = min(total, (ttft_ms or 0) / 1000.0)
    return {
        "total_duration": ns(total), "load_duration": 0, "prompt_eval_count": prompt_tokens,
        "prompt_eval_duration": ns(first), "eval_count": completion_tokens, "eval_duration": ns(total - first),
    }


def done_reason(finish_reason: Any) -> str:
    return "length" if finish_reason == "length" else "stop"


def ollama_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": call["id"], "function": {"index": index, "name": call["name"], "arguments": _json_args(call["arguments"])}}
        for index, call in enumerate(calls)
    ]


def _usage_counts(usage: Any) -> tuple[int, int] | None:
    if not isinstance(usage, dict):
        return None
    try:
        return max(0, int(usage.get("prompt_tokens") or 0)), max(0, int(usage.get("completion_tokens") or 0))
    except (TypeError, ValueError):
        return None


def openai_to_chat(body: dict[str, Any], model: str, generate: bool, started: float, ttft_ms: float | None, prompt_estimate: int) -> dict[str, Any]:
    """A non-streamed OpenAI answer (chat or completions) as Ollama's single object (`stream: false`)."""
    choice = (body.get("choices") or [{}])[0] if isinstance(body.get("choices"), list) else {}
    choice = choice if isinstance(choice, dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    text = str(message.get("content") or choice.get("text") or "")
    thinking = extract_reasoning_text(body)
    calls = [
        {"id": str(c.get("id") or f"call_{i}"), "name": str((c.get("function") or {}).get("name") or ""), "arguments": (c.get("function") or {}).get("arguments")}
        for i, c in enumerate(message.get("tool_calls") or []) if isinstance(c, dict)
    ]
    counts = _usage_counts(body.get("usage")) or (prompt_estimate, max(1, len(text) // 4) if text else 0)
    out: dict[str, Any] = {"model": model, "created_at": created_at()}
    if generate:
        out["response"] = text
        if thinking:
            out["thinking"] = thinking
    else:
        out["message"] = {"role": "assistant", "content": text, **({"thinking": thinking} if thinking else {}), **({"tool_calls": ollama_calls(calls)} if calls else {})}
    return {**out, "done": True, "done_reason": done_reason(choice.get("finish_reason")), **metrics(started, ttft_ms, *counts)}


def openai_to_embed(body: dict[str, Any], model: str, started: float) -> dict[str, Any]:
    data = sorted((d for d in body.get("data") or [] if isinstance(d, dict)), key=lambda d: d.get("index") or 0)
    counts = _usage_counts(body.get("usage")) or (0, 0)
    return {
        "model": model, "embeddings": [list(d.get("embedding") or []) for d in data],
        "total_duration": ns(time.perf_counter() - started), "load_duration": 0, "prompt_eval_count": counts[0],
    }


def line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


class NdjsonWriter:
    """RMT's OpenAI SSE answer -> Ollama's NDJSON stream: one line per piece of text or thinking, complete tool calls
    in a line of their own (`done: false`, as Ollama sends them), then the final `done: true` line with the metrics.
    An error inside the stream becomes one `{"error": ...}` line (the HTTP status is already 200, as in Ollama)."""

    def __init__(self, model: str, generate: bool, started: float, payload: dict[str, Any], endpoint: str):
        self.model = model
        self.generate = generate
        self.started = started
        self.first_at: float | None = None
        self.sse = SSEDecoder()
        self.calls: dict[int, dict[str, Any]] = {}
        self.finish_reason: Any = None
        self.usage: tuple[int, int] | None = None
        self.chars = 0
        self.failed = False
        self.prompt_estimate = estimate_prompt_tokens(endpoint, payload)

    def _chunk(self, text: str, thinking: str) -> bytes:
        out: dict[str, Any] = {"model": self.model, "created_at": created_at()}
        if self.generate:
            out["response"] = text
            if thinking:
                out["thinking"] = thinking
        else:
            out["message"] = {"role": "assistant", "content": text, **({"thinking": thinking} if thinking else {})}
        out["done"] = False
        return line(out)

    def feed(self, chunk: bytes) -> list[bytes]:
        return self._events(self.sse.feed(chunk))

    def _events(self, events: list[tuple[str, str]]) -> list[bytes]:
        out: list[bytes] = []
        for _, data in events:
            if self.failed or data.strip() == "[DONE]":
                continue
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("error") is not None:
                error = obj["error"]
                message = error.get("message") if isinstance(error, dict) else error
                self.failed = True
                out.append(line({"error": str(message or "upstream error")}))
                continue
            usage = _usage_counts(obj.get("usage"))
            if usage is not None:
                self.usage = usage
            self.chars += delta_chars(obj)
            choices = obj.get("choices") or []
            choice = choices[0] if choices and isinstance(choices[0], dict) else {}
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]
            delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
            for fragment in delta.get("tool_calls") or []:
                if not isinstance(fragment, dict):
                    continue
                index = fragment.get("index") if isinstance(fragment.get("index"), int) else len(self.calls)
                call = self.calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                call["id"] = call["id"] or str(fragment.get("id") or "")
                function = fragment.get("function") if isinstance(fragment.get("function"), dict) else {}
                call["name"] += str(function.get("name") or "")
                call["arguments"] += str(function.get("arguments") or "")
            text, thinking = extract_delta_text(obj), extract_reasoning_text(obj)
            if text or thinking:
                if self.first_at is None:
                    self.first_at = time.perf_counter()
                out.append(self._chunk(text, thinking))
        return out

    def finish(self) -> list[bytes]:
        out = self._events(self.sse.flush())
        if self.failed:
            return out
        if self.calls:
            calls = [{**c, "id": c["id"] or f"call_{i}"} for i, c in sorted(self.calls.items())]
            out.append(line({"model": self.model, "created_at": created_at(), "message": {"role": "assistant", "content": "", "tool_calls": ollama_calls(calls)}, "done": False}))
        ttft = (self.first_at - self.started) * 1000.0 if self.first_at is not None else None
        counts = self.usage or (self.prompt_estimate, max(1, self.chars // 4) if self.chars else 0)
        final: dict[str, Any] = {"model": self.model, "created_at": created_at()}
        if self.generate:
            final["response"] = ""
        else:
            final["message"] = {"role": "assistant", "content": ""}
        out.append(line({**final, "done": True, "done_reason": done_reason(self.finish_reason), **metrics(self.started, ttft, *counts)}))
        return out
