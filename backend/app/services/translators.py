"""Native request / response translators between the OpenAI wire format RMT speaks to clients and the
provider-specific APIs of Anthropic Claude (`/v1/messages`), Google Gemini (`:generateContent`) and Ollama's
native API (`/api/chat`, `/api/generate`, `/api/embed`).

Only the standard library is used here: no vendor SDKs, no telemetry, no remote configuration. Every translator
is a stateless function (requests / JSON responses) or a small streaming state machine that turns the upstream's
SSE / NDJSON stream into OpenAI-style `data: {...}` chunks terminated by `data: [DONE]`.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Iterable
from typing import Any

SSE_DONE = b"data: [DONE]\n\n"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 4096


class TranslationError(ValueError):
    """The client's request cannot be expressed for this provider (reported as HTTP 400, never retried)."""


# ---------------------------------------------------------------------------
# helpers shared by all providers
# ---------------------------------------------------------------------------
def estimate_tokens(text: str | None) -> int:
    """Rough token estimate (~4 characters per token) used when an upstream reports no usage."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def content_text(content: Any) -> str:
    """Plain text of an OpenAI message `content` (string or list of parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in (None, "text", "input_text") and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    return str(content)


def estimate_prompt_tokens(endpoint: str, payload: dict[str, Any]) -> int:
    if endpoint == "chat":
        total = 0
        for message in payload.get("messages") or []:
            if isinstance(message, dict):
                total += estimate_tokens(content_text(message.get("content"))) + 3
                for call in message.get("tool_calls") or []:
                    total += estimate_tokens(json.dumps(call, default=str))
        return total
    if endpoint == "completions":
        prompt = payload.get("prompt")
        if isinstance(prompt, list):
            return sum(estimate_tokens(str(p)) for p in prompt)
        return estimate_tokens(str(prompt or ""))
    value = payload.get("input")
    if isinstance(value, list):
        return sum(estimate_tokens(str(v)) for v in value)
    return estimate_tokens(str(value or ""))


def _data_url(url: str) -> tuple[str, str] | None:
    """Split a `data:<mime>;base64,<payload>` URL into (mime, payload)."""
    if not url.startswith("data:"):
        return None
    header, _, payload = url.partition(",")
    mime = header[5:].split(";")[0] or "application/octet-stream"
    return mime, payload


def _prompt_as_text(prompt: Any) -> str:
    if isinstance(prompt, list):
        return "\n".join(str(p) for p in prompt)
    return str(prompt or "")


def _json_args(arguments: Any) -> dict[str, Any]:
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str) and arguments.strip():
        try:
            parsed = json.loads(arguments)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except ValueError:
            return {"_raw": arguments}
    return {}


def _usage(prompt: int | None, completion: int | None) -> dict[str, int]:
    p = int(prompt or 0)
    c = int(completion or 0)
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def _openai_tool_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], separators=(",", ":"))}}
        for c in calls
    ]


def _new_call_id() -> str:
    return "call_" + uuid.uuid4().hex[:24]


def chat_completion(public_model: str, text: str | None, tool_calls: list[dict[str, Any]], finish_reason: str, usage: dict[str, int], response_id: str | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": text if text else None}
    if tool_calls:
        message["tool_calls"] = _openai_tool_calls(tool_calls)
    return {
        "id": response_id or f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": public_model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason, "logprobs": None}],
        "usage": usage,
    }


def text_completion(public_model: str, text: str, finish_reason: str, usage: dict[str, int], response_id: str | None = None) -> dict[str, Any]:
    return {
        "id": response_id or f"cmpl-{uuid.uuid4().hex[:24]}",
        "object": "text_completion",
        "created": int(time.time()),
        "model": public_model,
        "choices": [{"index": 0, "text": text, "finish_reason": finish_reason, "logprobs": None}],
        "usage": usage,
    }


def embedding_list(public_model: str, vectors: list[list[float]], prompt_tokens: int) -> dict[str, Any]:
    return {
        "object": "list",
        "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
        "model": public_model,
        "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
    }


def _embedding_inputs(payload: dict[str, Any]) -> list[str]:
    value = payload.get("input")
    if value is None:
        raise TranslationError("'input' is required for embeddings")
    if isinstance(value, list):
        if value and all(isinstance(v, (int, float)) for v in value):
            raise TranslationError("token-array embedding inputs are not supported by this provider; send text")
        return [str(v) for v in value]
    return [str(value)]


def _response_format_json(payload: dict[str, Any]) -> bool:
    fmt = payload.get("response_format")
    return isinstance(fmt, dict) and fmt.get("type") in ("json_object", "json_schema")


class OpenAIChunkWriter:
    """Builds OpenAI-style SSE chunks (`chat.completion.chunk` / `text_completion`) for one streamed response."""

    def __init__(self, public_model: str, endpoint: str, response_id: str | None = None):
        self.model = public_model
        self.endpoint = endpoint
        self.id = response_id or (f"chatcmpl-{uuid.uuid4().hex[:24]}" if endpoint == "chat" else f"cmpl-{uuid.uuid4().hex[:24]}")
        self.created = int(time.time())
        self.done = False
        self.role_sent = False

    def _envelope(self, choice: dict[str, Any] | None, usage: dict[str, int] | None = None) -> bytes:
        body: dict[str, Any] = {
            "id": self.id,
            "object": "chat.completion.chunk" if self.endpoint == "chat" else "text_completion",
            "created": self.created,
            "model": self.model,
            "choices": [choice] if choice is not None else [],
        }
        if usage is not None:
            body["usage"] = usage
        return b"data: " + json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n\n"

    def role(self) -> list[bytes]:
        if self.role_sent or self.endpoint != "chat":
            return []
        self.role_sent = True
        return [self._envelope({"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None})]

    def text(self, delta: str) -> list[bytes]:
        if not delta:
            return []
        out = self.role()
        if self.endpoint == "chat":
            out.append(self._envelope({"index": 0, "delta": {"content": delta}, "finish_reason": None}))
        else:
            out.append(self._envelope({"index": 0, "text": delta, "finish_reason": None}))
        return out

    def tool_call_start(self, index: int, call_id: str, name: str, arguments: str = "") -> list[bytes]:
        out = self.role()
        out.append(
            self._envelope(
                {"index": 0, "delta": {"tool_calls": [{"index": index, "id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}
            )
        )
        return out

    def tool_call_arguments(self, index: int, partial: str) -> list[bytes]:
        if not partial:
            return []
        return [self._envelope({"index": 0, "delta": {"tool_calls": [{"index": index, "function": {"arguments": partial}}]}, "finish_reason": None})]

    def finish(self, reason: str) -> list[bytes]:
        out = self.role()
        if self.endpoint == "chat":
            out.append(self._envelope({"index": 0, "delta": {}, "finish_reason": reason}))
        else:
            out.append(self._envelope({"index": 0, "text": "", "finish_reason": reason}))
        return out

    def usage(self, prompt: int | None, completion: int | None) -> list[bytes]:
        return [self._envelope(None, _usage(prompt, completion))]

    def error(self, message: str) -> list[bytes]:
        return [b'data: ' + json.dumps({"error": {"message": message, "type": "upstream_error"}}).encode("utf-8") + b"\n\n"]

    def end(self) -> list[bytes]:
        if self.done:
            return []
        self.done = True
        return [SSE_DONE]


class SSEDecoder:
    """Incremental Server-Sent-Events parser -> (event name, data string) pairs."""

    def __init__(self):
        self._buffer = b""
        self._event = ""
        self._data: list[str] = []

    def feed(self, chunk: bytes) -> list[tuple[str, str]]:
        self._buffer += chunk
        out: list[tuple[str, str]] = []
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            line = line.rstrip(b"\r")
            if not line:
                if self._data:
                    out.append((self._event or "message", "\n".join(self._data)))
                self._event = ""
                self._data = []
                continue
            if line.startswith(b":"):
                continue
            field, _, value = line.partition(b":")
            value = value[1:] if value.startswith(b" ") else value
            if field == b"event":
                self._event = value.decode("utf-8", "replace")
            elif field == b"data":
                self._data.append(value.decode("utf-8", "replace"))
        return out

    def flush(self) -> list[tuple[str, str]]:
        if self._data:
            out = [(self._event or "message", "\n".join(self._data))]
            self._event, self._data = "", []
            return out
        return []


class NDJSONDecoder:
    """Incremental newline-delimited JSON parser (Ollama streams)."""

    def __init__(self):
        self._buffer = b""

    def feed(self, chunk: bytes) -> list[Any]:
        self._buffer += chunk
        out: list[Any] = []
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
        return out

    def flush(self) -> list[Any]:
        line = self._buffer.strip()
        self._buffer = b""
        if not line:
            return []
        try:
            return [json.loads(line)]
        except ValueError:
            return []


# ---------------------------------------------------------------------------
# Thinking (per-target Advanced Settings, services/target_settings.py): level off | low | medium | high
# ---------------------------------------------------------------------------
# Each mapping below was checked against the server's documentation or source (December 2026). A model may still
# ignore it (its chat template reads another switch, it cannot think, or it cannot stop thinking); the target's extra
# body is merged over the final upstream body and can send whatever that model needs. Nothing is ever written into
# the messages (no "/no_think" or similar).
TEMPLATE_THINKING_PROVIDERS = frozenset({"vllm", "llamacpp", "strata", "openai_compat"})
# A client's own "off" (an emulation's `think: false`, which Home Assistant sends by default) goes only to a model known
# to take it: an off the model cannot switch to is an HTTP 400, and leaving the field out lets the model answer as it
# would anyway. A target's Advanced Settings are the admin's choice and keep the mappings below unchanged.
# OpenAI (developers.openai.com, Dec 2026): `none` is gpt-5.1's default and gpt-5.5 takes it; gpt-5 stops at
# `minimal`, the o-series cannot stop reasoning, GPT-6 Astra / Sol answer `none` with HTTP 400, and gpt-4o / gpt-4.1
# are not reasoning models.
_OPENAI_OFF = re.compile(r"^gpt-5\.[1-9](?:-\d{4}-\d{2}-\d{2})?$")


def openai_thinking(body: dict[str, Any], provider: str, level: str, model: str = "", client: bool = False) -> None:
    """Set the thinking switch an OpenAI-compatible `provider` (a ProviderType value) understands on `body`. `client`:
    the level is the client's own choice, so an "off" `model` cannot take is left out."""
    off = level == "off"
    if client and off and provider == "openai" and not _OPENAI_OFF.match(model):
        return
    if provider in TEMPLATE_THINKING_PROVIDERS:
        # vLLM and llama.cpp hand `chat_template_kwargs` to the model's Jinja template, and Qwen3-style templates read
        # `enable_thinking` (the generic servers are assumed to follow them). Templates that read another key
        # (Granite and DeepSeek-V3.1 use `thinking`) ignore it.
        kwargs = body.get("chat_template_kwargs")
        body["chat_template_kwargs"] = {**(kwargs if isinstance(kwargs, dict) else {}), "enable_thinking": not off}
        if provider == "vllm" and not off:
            # vLLM passes reasoning_effort to the template as well. "none" is never sent: older vLLM accepted only
            # low / medium / high and answered 400.
            body["reasoning_effort"] = level
        elif provider == "llamacpp" and off:
            # llama.cpp's own per-request off switch (PR #26045, July 2026). It ignores every other effort value
            # (levels need server flags) and older builds ignore the field.
            body["reasoning_effort"] = "none"
    elif provider in ("ollama", "openai"):
        # Ollama's /v1 maps reasoning_effort onto `think` ("none" -> false; a model that can only switch thinking on
        # takes any level as on) and does not read `think` there. OpenAI: a model that cannot switch reasoning off
        # answers "none" with HTTP 400, and a model without reasoning may reject the field.
        body["reasoning_effort"] = "none" if off else level


# Claude models without extended thinking: nothing is sent to them.
_ANTHROPIC_NO_THINKING = re.compile(r"claude-(?:3-5-|3-(?:opus|sonnet|haiku)|2|instant)")
# Claude models that take only a fixed budget (`enabled` + budget_tokens). The newer ones (4.6 and later) take adaptive
# thinking with an effort, and 4.7 and later answer `enabled` with HTTP 400.
_ANTHROPIC_BUDGET_ONLY = re.compile(r"claude-(?:3-7-sonnet|(?:opus|sonnet|haiku)-4-(?:0|1|5)(?![0-9])|(?:opus|sonnet)-4-20\d{6})")
ANTHROPIC_THINKING_BUDGETS = {"low": 2048, "medium": 8192, "high": 16384}
ANTHROPIC_MIN_THINKING_BUDGET = 1024
# Claude models that take `disabled` (the Claude API's thinking table, Dec 2026): 3.7 Sonnet, every 4.x, Opus 5 and
# Sonnet 5, Haiku 5.5 (Opus 5 and Haiku 5.5 at effort high or below, their default when no effort is sent). Sonnet 5.5
# switches thinking off with `between_tools` instead. Opus 5.5, Fable / Mythos 5.x and unknown models: left out.
_ANTHROPIC_DISABLE = re.compile(r"claude-(?:3-7-sonnet|(?:opus|sonnet|haiku)-4(?:-|$)|(?:opus|sonnet)-5(?:$|-\d{8}|@)|haiku-5-5)")
_ANTHROPIC_BETWEEN_TOOLS = re.compile(r"claude-sonnet-5-5")


def _anthropic_thinking(body: dict[str, Any], model: str, level: str, max_tokens_set: bool, client: bool = False) -> None:
    if _ANTHROPIC_NO_THINKING.search(model):
        return
    if level == "off" and client:
        if _ANTHROPIC_BETWEEN_TOOLS.search(model):
            body["thinking"] = {"type": "between_tools"}
        elif _ANTHROPIC_DISABLE.search(model):
            body["thinking"] = {"type": "disabled"}
        return
    if level == "off":
        # Valid on the models where thinking is optional. The always-on models (Opus 5.5, Fable / Mythos 5.x) and
        # Sonnet 5.5 (which offers "between_tools" instead) answer HTTP 400.
        body["thinking"] = {"type": "disabled"}
        return
    if _ANTHROPIC_BUDGET_ONLY.search(model):
        budget = ANTHROPIC_THINKING_BUDGETS[level]
        if not max_tokens_set:
            body["max_tokens"] = max(int(body["max_tokens"]), budget + DEFAULT_MAX_TOKENS)  # room for the answer too
        budget = min(budget, int(body["max_tokens"]) - 1)  # the budget must stay below max_tokens
        if budget < ANTHROPIC_MIN_THINKING_BUDGET:
            return  # the client's answer cap leaves no room for the smallest budget (1,024 tokens)
        body["thinking"] = {"type": "enabled", "budget_tokens": budget}
    else:
        body["thinking"] = {"type": "adaptive"}
        body["output_config"] = {"effort": level}
    # The Messages API refuses temperature and top_k next to thinking, and top_p outside 0.95-1. Thinking blocks are
    # not carried across turns by this translator, so a tool loop with thinking on may be refused.
    body.pop("temperature", None)
    body.pop("top_k", None)
    top_p = body.get("top_p")
    if isinstance(top_p, (int, float)) and not 0.95 <= top_p <= 1:
        body.pop("top_p")


# Gemini 2.5 takes a token budget (it refuses thinkingLevel); Gemini 3 and later take a level (thinkingBudget is
# deprecated there, and both together are an error).
GEMINI_THINKING_BUDGETS = {"off": 0, "low": 1024, "medium": 8192, "high": 24576}
GEMINI_THINKING_LEVELS = {"off": "MINIMAL", "low": "LOW", "medium": "MEDIUM", "high": "HIGH"}


_GEMINI_FLASH = re.compile(r"^gemini-(\d+)(?:\.(\d+))?-flash")


def _gemini_takes_off(name: str) -> bool:
    """A client's "off": budget 0 on 2.5 Flash / Flash-Lite, MINIMAL on the 3.x Flash models before 3.7."""
    match = _GEMINI_FLASH.match(name)
    if match is None:
        return False  # 2.5 Pro, every Pro of 3 and later, unknown models
    version = (int(match.group(1)), int(match.group(2) or 0))
    return version == (2, 5) or (3, 0) <= version < (3, 7)


def _gemini_thinking(config: dict[str, Any], name: str, level: str, client: bool = False) -> None:
    if not name.startswith("gemini-") or name.startswith(("gemini-1.", "gemini-2.0")):
        return  # models without thinking
    if client and level == "off" and not _gemini_takes_off(name):
        return
    if name.startswith("gemini-2.5"):
        # 0 = off on Flash and Flash-Lite; 2.5 Pro cannot switch thinking off and answers 0 with HTTP 400.
        value: dict[str, Any] = {"thinkingBudget": GEMINI_THINKING_BUDGETS[level]}
    else:
        # MINIMAL is near-off, not off. Models without MINIMAL or MEDIUM (3 Pro, 3.1 Pro, 3.7 Flash and later) answer
        # those with HTTP 400.
        value = {"thinkingLevel": GEMINI_THINKING_LEVELS[level]}
    existing = config.get("thinkingConfig")
    config["thinkingConfig"] = {**(existing if isinstance(existing, dict) else {}), **value}


# ---------------------------------------------------------------------------
# Anthropic Claude: /v1/messages
# ---------------------------------------------------------------------------
_ANTHROPIC_STOP = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls", "refusal": "content_filter"}


def _anthropic_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    parts: list[dict[str, Any]] = []
    for part in content or []:
        if isinstance(part, str):
            parts.append({"type": "text", "text": part})
        elif not isinstance(part, dict):
            continue
        elif part.get("type") in ("text", "input_text"):
            if part.get("text"):
                parts.append({"type": "text", "text": str(part["text"])})
        elif part.get("type") in ("image_url", "input_image"):
            url = part.get("image_url", {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("image_url") or part.get("url")
            if not url:
                continue
            data = _data_url(str(url))
            if data:
                parts.append({"type": "image", "source": {"type": "base64", "media_type": data[0], "data": data[1]}})
            else:
                parts.append({"type": "image", "source": {"type": "url", "url": str(url)}})
    return parts


def anthropic_messages(payload: dict[str, Any], endpoint: str) -> tuple[str | None, list[dict[str, Any]]]:
    """OpenAI messages -> (system prompt, Anthropic messages)."""
    if endpoint == "completions":
        return None, [{"role": "user", "content": _prompt_as_text(payload.get("prompt"))}]
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role in ("system", "developer"):
            text = content_text(message.get("content"))
            if text:
                system_parts.append(text)
        elif role == "tool":
            out.append(
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": str(message.get("tool_call_id") or ""), "content": content_text(message.get("content"))}],
                }
            )
        elif role == "assistant":
            blocks = _anthropic_parts(message.get("content"))
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                blocks.append({"type": "tool_use", "id": str(call.get("id") or _new_call_id()), "name": str(fn.get("name") or ""), "input": _json_args(fn.get("arguments"))})
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        else:
            blocks = _anthropic_parts(message.get("content"))
            if blocks:
                out.append({"role": "user", "content": blocks})
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(continue)"}]})
    return ("\n\n".join(system_parts) or None), out


def anthropic_request(
    endpoint: str, payload: dict[str, Any], model: str, stream: bool, thinking: str | None = None, client_thinking: bool = False,
) -> tuple[str, dict[str, Any]]:
    if endpoint == "embeddings":
        raise TranslationError("Anthropic does not provide an embeddings API")
    system, messages = anthropic_messages(payload, endpoint)
    if not messages:
        raise TranslationError("at least one user message is required")
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": int(payload.get("max_completion_tokens") or payload.get("max_tokens") or DEFAULT_MAX_TOKENS),
        "stream": stream,
    }
    if system:
        body["system"] = system
    for src, dst in (("temperature", "temperature"), ("top_p", "top_p"), ("top_k", "top_k")):
        if payload.get(src) is not None:
            body[dst] = payload[src]
    stop = payload.get("stop")
    if stop:
        body["stop_sequences"] = [stop] if isinstance(stop, str) else [str(s) for s in stop]
    if payload.get("user"):
        body["metadata"] = {"user_id": str(payload["user"])}
    tools = payload.get("tools")
    if tools:
        body["tools"] = [
            {"name": t["function"]["name"], "description": t["function"].get("description", ""), "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}}
            for t in tools
            if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name")
        ]
        choice = payload.get("tool_choice")
        if choice == "required":
            body["tool_choice"] = {"type": "any"}
        elif choice == "none":
            body.pop("tools", None)
        elif isinstance(choice, dict) and isinstance(choice.get("function"), dict) and choice["function"].get("name"):
            body["tool_choice"] = {"type": "tool", "name": choice["function"]["name"]}
        elif choice == "auto" or choice is None:
            body["tool_choice"] = {"type": "auto"}
    if thinking is not None:
        _anthropic_thinking(body, model, thinking, bool(payload.get("max_completion_tokens") or payload.get("max_tokens")), client_thinking)
    return "/v1/messages", body


def anthropic_response(endpoint: str, data: dict[str, Any], public_model: str) -> dict[str, Any]:
    text_parts: list[str] = []
    calls: list[dict[str, Any]] = []
    for block in data.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text_parts.append(str(block.get("text") or ""))
        elif block.get("type") == "tool_use":
            calls.append({"id": str(block.get("id") or _new_call_id()), "name": str(block.get("name") or ""), "arguments": block.get("input") or {}})
    usage_in = data.get("usage") or {}
    usage = _usage(usage_in.get("input_tokens"), usage_in.get("output_tokens"))
    finish = _ANTHROPIC_STOP.get(str(data.get("stop_reason")), "stop")
    text = "".join(text_parts)
    if endpoint == "completions":
        return text_completion(public_model, text, finish, usage, data.get("id"))
    return chat_completion(public_model, text, calls, finish, usage, data.get("id"))


class AnthropicStream:
    """Anthropic SSE events -> OpenAI chunks."""

    def __init__(self, public_model: str, endpoint: str):
        self.w = OpenAIChunkWriter(public_model, endpoint)
        self.sse = SSEDecoder()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.tool_index: dict[int, int] = {}
        self.finished = False

    def feed(self, chunk: bytes) -> list[bytes]:
        out: list[bytes] = []
        for event, data in self.sse.feed(chunk):
            out.extend(self._event(event, data))
        return out

    def finish(self) -> list[bytes]:
        out: list[bytes] = []
        for event, data in self.sse.flush():
            out.extend(self._event(event, data))
        if not self.finished:
            out.extend(self.w.finish("stop"))
            out.extend(self.w.usage(self.prompt_tokens, self.completion_tokens))
        out.extend(self.w.end())
        return out

    def _event(self, event: str, raw: str) -> list[bytes]:
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []
        kind = data.get("type") or event
        if kind == "message_start":
            message = data.get("message") or {}
            if message.get("id"):
                self.w.id = str(message["id"])
            self.prompt_tokens = int((message.get("usage") or {}).get("input_tokens") or 0)
            return self.w.role()
        if kind == "content_block_start":
            block = data.get("content_block") or {}
            if block.get("type") == "tool_use":
                index = len(self.tool_index)
                self.tool_index[int(data.get("index", 0))] = index
                return self.w.tool_call_start(index, str(block.get("id") or _new_call_id()), str(block.get("name") or ""))
            if block.get("type") == "text" and block.get("text"):
                return self.w.text(str(block["text"]))
            return []
        if kind == "content_block_delta":
            delta = data.get("delta") or {}
            if delta.get("type") == "text_delta":
                return self.w.text(str(delta.get("text") or ""))
            if delta.get("type") == "input_json_delta":
                index = self.tool_index.get(int(data.get("index", 0)), 0)
                return self.w.tool_call_arguments(index, str(delta.get("partial_json") or ""))
            return []
        if kind == "message_delta":
            delta = data.get("delta") or {}
            self.completion_tokens = int((data.get("usage") or {}).get("output_tokens") or self.completion_tokens)
            self.finished = True
            out = self.w.finish(_ANTHROPIC_STOP.get(str(delta.get("stop_reason")), "stop"))
            out.extend(self.w.usage(self.prompt_tokens, self.completion_tokens))
            return out
        if kind == "message_stop":
            return self.w.end()
        if kind == "error":
            message = (data.get("error") or {}).get("message") or "upstream error"
            self.finished = True
            return self.w.error(str(message)) + self.w.end()
        return []


# ---------------------------------------------------------------------------
# Google Gemini: /v1beta/models/{model}:generateContent
# ---------------------------------------------------------------------------
_GEMINI_FINISH = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter", "BLOCKLIST": "content_filter", "PROHIBITED_CONTENT": "content_filter", "SPII": "content_filter", "MALFORMED_FUNCTION_CALL": "stop"}


def gemini_model_name(model: str) -> str:
    return model.removeprefix("models/")


def _gemini_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"text": content}] if content else []
    parts: list[dict[str, Any]] = []
    for part in content or []:
        if isinstance(part, str):
            parts.append({"text": part})
        elif not isinstance(part, dict):
            continue
        elif part.get("type") in ("text", "input_text"):
            if part.get("text"):
                parts.append({"text": str(part["text"])})
        elif part.get("type") in ("image_url", "input_image"):
            url = part.get("image_url", {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("image_url") or part.get("url")
            if not url:
                continue
            data = _data_url(str(url))
            if data:
                parts.append({"inlineData": {"mimeType": data[0], "data": data[1]}})
            else:
                parts.append({"fileData": {"fileUri": str(url)}})
    return parts


def gemini_contents(payload: dict[str, Any], endpoint: str) -> tuple[str | None, list[dict[str, Any]]]:
    if endpoint == "completions":
        return None, [{"role": "user", "parts": [{"text": _prompt_as_text(payload.get("prompt"))}]}]
    system_parts: list[str] = []
    contents: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role in ("system", "developer"):
            text = content_text(message.get("content"))
            if text:
                system_parts.append(text)
        elif role == "assistant":
            parts = _gemini_parts(message.get("content"))
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                name = str(fn.get("name") or "")
                call_names[str(call.get("id") or "")] = name
                parts.append({"functionCall": {"name": name, "args": _json_args(fn.get("arguments"))}})
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            name = call_names.get(str(message.get("tool_call_id") or ""), str(message.get("name") or "tool"))
            text = content_text(message.get("content"))
            try:
                response: Any = json.loads(text) if text else {}
            except ValueError:
                response = {"result": text}
            if not isinstance(response, dict):
                response = {"result": response}
            part = {"functionResponse": {"name": name, "response": response}}
            if contents and contents[-1]["role"] == "user" and all("functionResponse" in p for p in contents[-1]["parts"]):
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
        else:
            parts = _gemini_parts(message.get("content"))
            if parts:
                contents.append({"role": "user", "parts": parts})
    return ("\n\n".join(system_parts) or None), contents


def gemini_request(
    endpoint: str, payload: dict[str, Any], model: str, stream: bool, thinking: str | None = None, client_thinking: bool = False,
) -> tuple[str, dict[str, Any]]:
    name = gemini_model_name(model)
    if endpoint == "embeddings":
        inputs = _embedding_inputs(payload)
        body = {"requests": [{"model": f"models/{name}", "content": {"parts": [{"text": text}]}} for text in inputs]}
        return f"/v1beta/models/{name}:batchEmbedContents", body
    system, contents = gemini_contents(payload, endpoint)
    if not contents:
        raise TranslationError("at least one user message is required")
    body: dict[str, Any] = {"contents": contents}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    config: dict[str, Any] = {}
    if payload.get("temperature") is not None:
        config["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        config["topP"] = payload["top_p"]
    if payload.get("top_k") is not None:
        config["topK"] = payload["top_k"]
    max_tokens = payload.get("max_completion_tokens") or payload.get("max_tokens")
    if max_tokens:
        config["maxOutputTokens"] = int(max_tokens)
    if payload.get("n"):
        config["candidateCount"] = int(payload["n"])
    stop = payload.get("stop")
    if stop:
        config["stopSequences"] = [stop] if isinstance(stop, str) else [str(s) for s in stop]
    if payload.get("seed") is not None:
        config["seed"] = payload["seed"]
    if payload.get("presence_penalty") is not None:
        config["presencePenalty"] = payload["presence_penalty"]
    if payload.get("frequency_penalty") is not None:
        config["frequencyPenalty"] = payload["frequency_penalty"]
    if _response_format_json(payload):
        config["responseMimeType"] = "application/json"
        schema = (payload.get("response_format") or {}).get("json_schema", {}).get("schema")
        if schema:
            config["responseSchema"] = schema
    if thinking is not None:
        _gemini_thinking(config, name, thinking, client_thinking)
    if config:
        body["generationConfig"] = config
    tools = payload.get("tools")
    if tools:
        declarations = [
            {"name": t["function"]["name"], "description": t["function"].get("description", ""), "parameters": t["function"].get("parameters") or {"type": "object", "properties": {}}}
            for t in tools
            if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name")
        ]
        if declarations:
            body["tools"] = [{"functionDeclarations": declarations}]
        choice = payload.get("tool_choice")
        if choice == "none":
            body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
        elif choice == "required":
            body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
        elif isinstance(choice, dict) and isinstance(choice.get("function"), dict) and choice["function"].get("name"):
            body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [choice["function"]["name"]]}}
    path = f"/v1beta/models/{name}:streamGenerateContent?alt=sse" if stream else f"/v1beta/models/{name}:generateContent"
    return path, body


def _gemini_candidate(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str | None]:
    """(text, function calls, finishReason) of the first candidate."""
    candidates = data.get("candidates") or []
    if not candidates:
        return "", [], None
    candidate = candidates[0] or {}
    text_parts: list[str] = []
    calls: list[dict[str, Any]] = []
    for part in ((candidate.get("content") or {}).get("parts") or []):
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str) and not part.get("thought"):
            text_parts.append(part["text"])
        elif isinstance(part.get("functionCall"), dict):
            fc = part["functionCall"]
            calls.append({"id": _new_call_id(), "name": str(fc.get("name") or ""), "arguments": fc.get("args") or {}})
    return "".join(text_parts), calls, candidate.get("finishReason")


def _gemini_usage(data: dict[str, Any]) -> dict[str, int] | None:
    meta = data.get("usageMetadata")
    if not isinstance(meta, dict):
        return None
    prompt = int(meta.get("promptTokenCount") or 0)
    completion = int(meta.get("candidatesTokenCount") or 0) + int(meta.get("thoughtsTokenCount") or 0)
    return _usage(prompt, completion)


def gemini_response(endpoint: str, data: dict[str, Any], public_model: str) -> dict[str, Any]:
    if endpoint == "embeddings":
        vectors = [list(e.get("values") or []) for e in (data.get("embeddings") or [])]
        if not vectors and isinstance(data.get("embedding"), dict):
            vectors = [list(data["embedding"].get("values") or [])]
        return embedding_list(public_model, vectors, 0)
    text, calls, finish_reason = _gemini_candidate(data)
    usage = _gemini_usage(data) or _usage(0, estimate_tokens(text))
    if not data.get("candidates"):
        block = (data.get("promptFeedback") or {}).get("blockReason")
        finish = "content_filter" if block else "stop"
    else:
        finish = "tool_calls" if calls else _GEMINI_FINISH.get(str(finish_reason), "stop")
    if endpoint == "completions":
        return text_completion(public_model, text, finish, usage, data.get("responseId"))
    return chat_completion(public_model, text, calls, finish, usage, data.get("responseId"))


class GeminiStream:
    """Gemini `alt=sse` chunks -> OpenAI chunks."""

    def __init__(self, public_model: str, endpoint: str):
        self.w = OpenAIChunkWriter(public_model, endpoint)
        self.sse = SSEDecoder()
        self.calls = 0
        self.finished = False
        self.usage: dict[str, int] | None = None
        self.text_len = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        out: list[bytes] = []
        for _, data in self.sse.feed(chunk):
            out.extend(self._chunk(data))
        return out

    def finish(self) -> list[bytes]:
        out: list[bytes] = []
        for _, data in self.sse.flush():
            out.extend(self._chunk(data))
        if not self.finished:
            out.extend(self.w.finish("tool_calls" if self.calls else "stop"))
        out.extend(self.w.usage(*(self.usage["prompt_tokens"], self.usage["completion_tokens"]) if self.usage else (0, estimate_tokens(" " * self.text_len))))
        out.extend(self.w.end())
        return out

    def _chunk(self, raw: str) -> list[bytes]:
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []
        out: list[bytes] = []
        if data.get("responseId") and not self.w.role_sent:
            self.w.id = str(data["responseId"])
        text, calls, finish_reason = _gemini_candidate(data)
        if text:
            self.text_len += len(text)
            out.extend(self.w.text(text))
        for call in calls:
            out.extend(self.w.tool_call_start(self.calls, call["id"], call["name"], json.dumps(call["arguments"], separators=(",", ":"))))
            self.calls += 1
        usage = _gemini_usage(data)
        if usage:
            self.usage = usage
        if finish_reason and not self.finished:
            self.finished = True
            out.extend(self.w.finish("tool_calls" if self.calls else _GEMINI_FINISH.get(str(finish_reason), "stop")))
        if not data.get("candidates") and (data.get("promptFeedback") or {}).get("blockReason") and not self.finished:
            self.finished = True
            out.extend(self.w.finish("content_filter"))
        return out


# ---------------------------------------------------------------------------
# Ollama native API: /api/chat, /api/generate, /api/embed
# ---------------------------------------------------------------------------
_OLLAMA_OPTIONS = {"temperature": "temperature", "top_p": "top_p", "top_k": "top_k", "seed": "seed", "presence_penalty": "presence_penalty", "frequency_penalty": "frequency_penalty", "num_ctx": "num_ctx", "min_p": "min_p"}


def _ollama_options(payload: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for src, dst in _OLLAMA_OPTIONS.items():
        if payload.get(src) is not None:
            options[dst] = payload[src]
    max_tokens = payload.get("max_completion_tokens") or payload.get("max_tokens")
    if max_tokens:
        options["num_predict"] = int(max_tokens)
    stop = payload.get("stop")
    if stop:
        options["stop"] = [stop] if isinstance(stop, str) else [str(s) for s in stop]
    return options


def ollama_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        if role == "developer":
            role = "system"
        entry: dict[str, Any] = {"role": role, "content": content_text(message.get("content"))}
        images: list[str] = []
        if isinstance(message.get("content"), list):
            for part in message["content"]:
                if isinstance(part, dict) and part.get("type") in ("image_url", "input_image"):
                    url = part.get("image_url", {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("image_url") or part.get("url")
                    data = _data_url(str(url)) if url else None
                    if data:
                        images.append(data[1])
        if images:
            entry["images"] = images
        if message.get("tool_calls"):
            entry["tool_calls"] = [
                {"function": {"name": str((c.get("function") or {}).get("name") or ""), "arguments": _json_args((c.get("function") or {}).get("arguments"))}}
                for c in message["tool_calls"]
                if isinstance(c, dict)
            ]
        if role == "tool" and message.get("name"):
            entry["tool_name"] = str(message["name"])
        out.append(entry)
    return out


def ollama_request(
    endpoint: str, payload: dict[str, Any], model: str, stream: bool, thinking: str | None = None, client_thinking: bool = False,
) -> tuple[str, dict[str, Any]]:
    if endpoint == "embeddings":
        return "/api/embed", {"model": model, "input": _embedding_inputs(payload)}
    body: dict[str, Any] = {"model": model, "stream": stream}
    options = _ollama_options(payload)
    if options:
        body["options"] = options
    if payload.get("keep_alive") is not None:
        body["keep_alive"] = payload["keep_alive"]
    if _response_format_json(payload):
        schema = (payload.get("response_format") or {}).get("json_schema", {}).get("schema")
        body["format"] = schema or "json"
    if endpoint == "completions":
        body["prompt"] = _prompt_as_text(payload.get("prompt"))
        return "/api/generate", body
    body["messages"] = ollama_messages(payload)
    if not body["messages"]:
        raise TranslationError("at least one message is required")
    if payload.get("tools") and payload.get("tool_choice") != "none":
        body["tools"] = payload["tools"]
    if thinking is not None:
        # Ollama's `think`: false, or a level name. A model that can only switch thinking on takes a level as on, and
        # an unknown level falls back to the model's default. A model without thinking ignores false (ChatHandler
        # refuses only true), so a client's off (`client_thinking`) is sent as is.
        body["think"] = False if thinking == "off" else thinking
    return "/api/chat", body


def _ollama_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for call in message.get("tool_calls") or []:
        fn = (call or {}).get("function") or {}
        calls.append({"id": str(call.get("id") or _new_call_id()), "name": str(fn.get("name") or ""), "arguments": _json_args(fn.get("arguments"))})
    return calls


def _ollama_finish(data: dict[str, Any], calls: list[dict[str, Any]]) -> str:
    if calls:
        return "tool_calls"
    return "length" if data.get("done_reason") == "length" else "stop"


def ollama_response(endpoint: str, data: dict[str, Any], public_model: str) -> dict[str, Any]:
    if endpoint == "embeddings":
        vectors = data.get("embeddings") or ([data["embedding"]] if data.get("embedding") else [])
        return embedding_list(public_model, [list(v) for v in vectors], int(data.get("prompt_eval_count") or 0))
    usage = _usage(data.get("prompt_eval_count"), data.get("eval_count"))
    if endpoint == "completions":
        return text_completion(public_model, str(data.get("response") or ""), _ollama_finish(data, []), usage)
    message = data.get("message") or {}
    calls = _ollama_calls(message)
    return chat_completion(public_model, str(message.get("content") or ""), calls, _ollama_finish(data, calls), usage)


class OllamaStream:
    """Ollama NDJSON stream -> OpenAI chunks."""

    def __init__(self, public_model: str, endpoint: str):
        self.w = OpenAIChunkWriter(public_model, endpoint)
        self.nd = NDJSONDecoder()
        self.calls = 0
        self.finished = False
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        out: list[bytes] = []
        for obj in self.nd.feed(chunk):
            out.extend(self._object(obj))
        return out

    def finish(self) -> list[bytes]:
        out: list[bytes] = []
        for obj in self.nd.flush():
            out.extend(self._object(obj))
        if not self.finished:
            out.extend(self.w.finish("stop"))
            out.extend(self.w.usage(self.prompt_tokens, self.completion_tokens))
        out.extend(self.w.end())
        return out

    def _object(self, data: Any) -> list[bytes]:
        if not isinstance(data, dict):
            return []
        if data.get("error"):
            self.finished = True
            return self.w.error(str(data["error"])) + self.w.end()
        out: list[bytes] = []
        if self.w.endpoint == "chat":
            message = data.get("message") or {}
            out.extend(self.w.text(str(message.get("content") or "")))
            for call in _ollama_calls(message):
                out.extend(self.w.tool_call_start(self.calls, call["id"], call["name"], json.dumps(call["arguments"], separators=(",", ":"))))
                self.calls += 1
        else:
            out.extend(self.w.text(str(data.get("response") or "")))
        if data.get("done"):
            self.finished = True
            self.prompt_tokens = int(data.get("prompt_eval_count") or 0)
            self.completion_tokens = int(data.get("eval_count") or 0)
            out.extend(self.w.finish("tool_calls" if self.calls else ("length" if data.get("done_reason") == "length" else "stop")))
            out.extend(self.w.usage(self.prompt_tokens, self.completion_tokens))
            out.extend(self.w.end())
        return out


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------
class Translator:
    """Bundle of the three functions a provider needs. Instances are stateless and shared."""

    def __init__(self, name: str, request, response, stream_factory):
        self.name = name
        self.build_request = request
        self.translate_response = response
        self.stream_factory = stream_factory

    def stream(self, public_model: str, endpoint: str):
        return self.stream_factory(public_model, endpoint)


ANTHROPIC = Translator("anthropic", anthropic_request, anthropic_response, AnthropicStream)
GEMINI = Translator("gemini", gemini_request, gemini_response, GeminiStream)
OLLAMA = Translator("ollama", ollama_request, ollama_response, OllamaStream)


def extract_response_text(endpoint: str, body: dict[str, Any]) -> str:
    """Assistant text of a complete OpenAI-format JSON response (for optional chat logging); for classification the
    labels it answered, as a JSON list."""
    if endpoint == "classify":
        items = body.get("data") if isinstance(body.get("data"), list) else []
        return json.dumps([item.get("label") for item in items if isinstance(item, dict)], ensure_ascii=False)
    choices = body.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    choice = choices[0]
    if endpoint == "completions":
        return str(choice.get("text") or "")
    message = choice.get("message") or {}
    text = content_text(message.get("content"))
    if message.get("tool_calls"):
        text += ("\n" if text else "") + json.dumps({"tool_calls": message["tool_calls"]}, ensure_ascii=False)
    return text


def extract_delta_text(obj: dict[str, Any]) -> str:
    """Text carried by one streamed OpenAI chunk (chat delta or completion text)."""
    choices = obj.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    choice = choices[0]
    delta = choice.get("delta")
    if isinstance(delta, dict):
        content = delta.get("content")
        return content if isinstance(content, str) else ""
    text = choice.get("text")
    return text if isinstance(text, str) else ""


# Where reasoning models put their thinking: llama.cpp / vLLM / DeepSeek `reasoning_content`, Ollama / OpenRouter
# `reasoning`, some servers `thinking`.
REASONING_FIELDS = ("reasoning_content", "reasoning", "thinking")


def extract_reasoning_text(obj: dict[str, Any]) -> str:
    """Reasoning ("thought") text of one streamed chunk or one complete response, "" when there is none."""
    choices = obj.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    part = choices[0].get("delta")
    if not isinstance(part, dict):
        part = choices[0].get("message")
    if not isinstance(part, dict):
        return ""
    return "".join(part[key] for key in REASONING_FIELDS if isinstance(part.get(key), str))


def delta_chars(obj: dict[str, Any]) -> int:
    """Characters generated by one streamed OpenAI chunk: content, reasoning and tool-call arguments."""
    choices = obj.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return 0
    choice = choices[0]
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        text = choice.get("text")
        return len(text) if isinstance(text, str) else 0
    total = sum(len(delta[key]) for key in ("content", "reasoning_content", "reasoning") if isinstance(delta.get(key), str))
    for call in delta.get("tool_calls") or []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict):
            total += sum(len(function[key]) for key in ("name", "arguments") if isinstance(function.get(key), str))
    return total


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, int(value))


def stream_usage(obj: dict[str, Any]) -> dict[str, int] | None:
    """Exact token counts carried by a streamed chunk: OpenAI `usage`, Ollama `prompt_eval_count` / `eval_count`
    or llama.cpp `timings`. None when the chunk reports nothing."""
    usage = obj.get("usage")
    pairs: list[tuple[Any, Any]] = []
    if isinstance(usage, dict):
        pairs.append((usage.get("prompt_tokens"), usage.get("completion_tokens")))
    pairs.append((obj.get("prompt_eval_count"), obj.get("eval_count")))
    timings = obj.get("timings")
    if isinstance(timings, dict):
        pairs.append((timings.get("prompt_n"), timings.get("predicted_n")))
    for prompt, completion in pairs:
        prompt, completion = _count(prompt), _count(completion)
        if prompt is not None or completion is not None:
            return {"prompt_tokens": prompt or 0, "completion_tokens": completion or 0}
    return None


def request_content_summary(endpoint: str, payload: dict[str, Any]) -> str:
    """Compact JSON of what the client sent (messages / prompt / input) for optional chat logging."""
    if endpoint == "chat":
        value: Any = payload.get("messages")
    elif endpoint == "completions":
        value = payload.get("prompt")
    else:
        value = payload.get("input")
    return json.dumps(value, ensure_ascii=False, default=str)


__all__: Iterable[str] = (
    "ANTHROPIC",
    "GEMINI",
    "OLLAMA",
    "Translator",
    "TranslationError",
    "SSEDecoder",
    "NDJSONDecoder",
    "OpenAIChunkWriter",
    "estimate_tokens",
    "estimate_prompt_tokens",
    "extract_response_text",
    "extract_delta_text",
    "request_content_summary",
    "content_text",
    "openai_thinking",
)
