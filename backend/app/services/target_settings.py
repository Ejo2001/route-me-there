"""Per-target Advanced Settings: what a routing rule adds to the requests it sends to one target (the primary, the
fallback, or a race / group / load balancer member): typed generation parameters, a thinking level, a raw extra body
and custom headers.

They are stored on the rule (`ModelRoute.primary_params` / `fallback_params`, `ModelRouteRaceTarget.params`,
migration 0016) in a versioned shape, header values encrypted with the application's SecretBox:

    {"v": 1, "params": [{"name", "value", "mode"}], "thinking": {"level", "mode"}, "extra_body": {...},
     "headers": [{"name", "value_encrypted"}]}

`resolve` applies them for one upstream attempt only, to a copy of the client's payload, so a fallback, race or
balancer attempt to another target never sees them. Parameters and thinking apply to chat and completions only. Media
requests (speech, transcription, images, video) and classification get the custom headers and, when their body is
JSON, the extra body; embeddings pass untouched. The thinking level is mapped per provider by `proxy_stream` / `translators`; nothing is
ever written into the messages.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core.security import SecretBox
from app.services.endpoints import ADAPTER_ENDPOINTS
from app.services.proxy_stream import HOP_BY_HOP, UpstreamOverrides

log = logging.getLogger("rmt.settings")

SETTINGS_VERSION = 1
ENDPOINTS = ("chat", "completions")
MODES = ("default", "override")
THINKING_LEVELS = ("off", "low", "medium", "high")
# In the order the UI lists them and ROUTE_DECISION reports them.
PARAM_NAMES = (
    "temperature", "top_p", "top_k", "min_p", "max_tokens", "presence_penalty", "frequency_penalty",
    "repetition_penalty", "seed", "stop",
)
MAX_STOP_SEQUENCES = 4
MAX_STOP_LENGTH = 1024
MAX_HEADERS = 20
MAX_HEADER_NAME_LENGTH = 256
MAX_HEADER_VALUE_LENGTH = 4096
MAX_EXTRA_BODY_BYTES = 16 * 1024
# RMT sets these itself; an extra body that replaced them would break routing, streaming or usage accounting.
RESERVED_BODY_KEYS = frozenset({"model", "messages", "prompt", "stream", "stream_options"})
# Headers RMT sends itself (authentication, framing): a custom header may never replace them.
DENIED_HEADERS = frozenset(
    {
        "authorization", "proxy-authorization", "x-api-key", "x-goog-api-key", "anthropic-version", "cookie", "host",
        "content-length", "content-type", "transfer-encoding",
    }
) | frozenset(HOP_BY_HOP)
DENIED_HEADER_PREFIX = "x-rmt-"
# A stored header value is never returned: the API shows this instead, and saving it back keeps the stored value.
# Header values are printable ASCII, so the mask can never be a real value.
MASK = "•" * 8
# Where a masked value is stored: "<route id>:<slot>", slot = primary | fallback | b<backend id> (a member).
REF_PATTERN = r"^\d+:(primary|fallback|b\d+)$"
_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")  # RFC 9110 field name
_VALUE = re.compile(r"^[\t\x20-\x7e]*$")  # visible ASCII, space and tab: httpx sends header values as ASCII
_INT32_MAX = 2**31 - 1
_INT64 = 2**63
_RANGES: dict[str, tuple[float, float]] = {
    "temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "min_p": (0.0, 1.0),
    "presence_penalty": (-2.0, 2.0), "frequency_penalty": (-2.0, 2.0),
}
# Client fields that already decide about thinking: "default" mode leaves the request alone when one is present,
# "override" removes them so only the target's level counts.
CLIENT_THINKING_FIELDS = ("reasoning_effort", "reasoning", "think", "thinking")
TEMPLATE_THINKING_KEYS = ("enable_thinking", "thinking")
# Parameters a provider cannot take are neither sent nor reported as applied: OpenAI answers HTTP 400 to fields it
# does not know, and the Anthropic / Gemini translators have nothing to map them to. (Ollama's /v1 ignores top_k,
# min_p and repetition_penalty, but its native API maps top_k and min_p, so they are sent.)
UNSUPPORTED_PARAMS: dict[str, frozenset[str]] = {
    "openai": frozenset({"top_k", "min_p", "repetition_penalty"}),
    "anthropic": frozenset({"min_p", "seed", "presence_penalty", "frequency_penalty", "repetition_penalty"}),
    "gemini": frozenset({"min_p", "repetition_penalty"}),
}


# ---------------------------------------------------------------------------
# validation (shared by app/api/schemas.py and the engine)
# ---------------------------------------------------------------------------
def param_value(name: str, value: Any) -> Any:
    """The validated value of generation parameter `name`; ValueError with the reason otherwise."""
    if name == "stop":
        if isinstance(value, str):
            sequences = [value]
        elif isinstance(value, list) and 1 <= len(value) <= MAX_STOP_SEQUENCES and all(isinstance(v, str) for v in value):
            sequences = value
        else:
            raise ValueError(f"stop must be a string or a list of 1 to {MAX_STOP_SEQUENCES} strings")
        if any(len(s) > MAX_STOP_LENGTH for s in sequences):
            raise ValueError(f"each stop sequence may be at most {MAX_STOP_LENGTH} characters")
        return value if isinstance(value, str) else list(value)
    if name not in PARAM_NAMES:
        raise ValueError(f"unknown parameter '{name}'")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number")
    if name in ("top_k", "max_tokens", "seed"):
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{name} must be a whole number")
        value = int(value)
        if name == "top_k" and value < 0:
            raise ValueError("top_k must be 0 or more")
        if name == "max_tokens" and not 1 <= value <= _INT32_MAX:
            raise ValueError(f"max_tokens must be between 1 and {_INT32_MAX}")
        if name == "seed" and not -_INT64 <= value < _INT64:
            raise ValueError("seed must fit a 64-bit integer")
        return value
    if name == "repetition_penalty":
        if value <= 0:
            raise ValueError("repetition_penalty must be greater than 0")
        return value
    low, high = _RANGES[name]
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low:g} and {high:g}")
    return value


def header_name_problem(name: str) -> str | None:
    """Why `name` cannot be a custom header, None when it can."""
    if not name or len(name) > MAX_HEADER_NAME_LENGTH or not _TOKEN.match(name):
        return "must be a valid HTTP header name (letters, digits and !#$%&'*+-.^_`|~)"
    lowered = name.lower()
    if lowered in DENIED_HEADERS or lowered.startswith(DENIED_HEADER_PREFIX):
        return f"'{name}' is set by RMT itself and cannot be overridden"
    return None


def header_value_problem(value: str) -> str | None:
    """Why `value` cannot be sent as a header value, None when it can. Never quotes the value."""
    if len(value) > MAX_HEADER_VALUE_LENGTH:
        return f"may be at most {MAX_HEADER_VALUE_LENGTH} characters"
    if "\r" in value or "\n" in value:
        return "may not contain line breaks (CR or LF)"
    if not _VALUE.match(value):
        return "may only contain printable ASCII characters"
    return None


def extra_body_problem(body: dict[str, Any]) -> str | None:
    """Why `body` cannot be a target's extra body, None when it can."""
    reserved = sorted(k for k in body if k in RESERVED_BODY_KEYS)
    if reserved:
        return f"extra body may not set {', '.join(reserved)}: RMT sets {'it' if len(reserved) == 1 else 'them'} itself"
    try:
        size = len(json.dumps(body, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        return "extra body must be plain JSON"
    if size > MAX_EXTRA_BODY_BYTES:
        return f"extra body is {size} bytes; at most {MAX_EXTRA_BODY_BYTES} are allowed"
    return None


def redact_header_values(obj: Any) -> Any:
    """`obj` with the value of every custom header inside it replaced by MASK. Validation errors echo their input, and
    a header value must never come back in an error."""
    if isinstance(obj, dict):
        return {k: (_redact_headers(v) if k == "headers" else redact_header_values(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_header_values(v) for v in obj]
    return obj


def _redact_headers(headers: Any) -> Any:
    if isinstance(headers, list):
        return [{**h, "value": MASK} if isinstance(h, dict) and "value" in h else (h if isinstance(h, dict) else MASK) for h in headers]
    return redact_header_values(headers) if isinstance(headers, dict) else MASK


def redact_validation_error(error: dict[str, Any]) -> dict[str, Any]:
    """One pydantic error with any custom header value in its `input` masked."""
    if "input" not in error:
        return error
    loc = [str(part) for part in error.get("loc") or ()]
    if "headers" in loc:
        # Inside a header (its name, value or the whole entry): nothing of it is echoed.
        return {**error, "input": MASK}
    return {**error, "input": redact_header_values(error["input"])}


# ---------------------------------------------------------------------------
# storage (admin API)
# ---------------------------------------------------------------------------
class MissingStoredHeader(ValueError):
    """A masked header value whose stored value no longer exists (renamed header, deleted rule or target)."""

    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


def encode(settings: dict[str, Any] | None, box: SecretBox, stored_header: Callable[[str | None, str], str | None]) -> dict[str, Any] | None:
    """The stored form of validated API settings (`TargetSettingsIn.model_dump()`): new header values encrypted, masked
    ones taken from where they are stored (`stored_header(ref, name)` returns that ciphertext, None when it is gone).
    Settings that set nothing are stored as NULL."""
    if not settings:
        return None
    out: dict[str, Any] = {"v": SETTINGS_VERSION}
    params = [{"name": p["name"], "value": p["value"], "mode": p["mode"]} for p in settings.get("params") or []]
    if params:
        out["params"] = params
    thinking = settings.get("thinking")
    if thinking:
        out["thinking"] = {"level": thinking["level"], "mode": thinking["mode"]}
    if settings.get("extra_body"):
        out["extra_body"] = settings["extra_body"]
    headers = []
    for header in settings.get("headers") or []:
        if header["value"] == MASK:
            token = stored_header(header.get("ref"), header["name"])
            if token is None:
                raise MissingStoredHeader(header["name"])
        else:
            token = box.encrypt(header["value"])
        headers.append({"name": header["name"], "value_encrypted": token})
    if headers:
        out["headers"] = headers
    return out if len(out) > 1 else None


def stored_header_token(stored: Any, name: str) -> str | None:
    """The ciphertext stored for header `name` (any case) in a target's stored settings."""
    if not isinstance(stored, dict):
        return None
    for header in stored.get("headers") or []:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name.lower():
            token = header.get("value_encrypted")
            return token if isinstance(token, str) and token else None
    return None


def masked(stored: Any, ref: str | None = None) -> dict[str, Any] | None:
    """Stored settings as the API returns them: every header value replaced by MASK, `ref` naming where it is stored."""
    if not isinstance(stored, dict):
        return None
    out = {k: copy.deepcopy(v) for k, v in stored.items() if k != "headers"}
    out["headers"] = [
        {"name": h["name"], "value": MASK, "ref": ref}
        for h in stored.get("headers") or []
        if isinstance(h, dict) and isinstance(h.get("name"), str)
    ]
    return out


# ---------------------------------------------------------------------------
# applying (router engine)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Tuned:
    """One attempt's request after the target's Advanced Settings: its own payload copy, what the transport still has
    to add (thinking mapping, extra body, headers) and what was applied (names only, for ROUTE_DECISION)."""

    payload: dict[str, Any]
    overrides: UpstreamOverrides
    applied: tuple[str, ...]
    header_count: int

    @property
    def event_fields(self) -> dict[str, Any]:
        """ROUTE_DECISION fields: parameter names and how many custom headers, never a header name or value."""
        fields: dict[str, Any] = {}
        if self.applied:
            fields["applied_params"] = list(self.applied)
        if self.header_count:
            fields["applied_headers"] = self.header_count
        return fields


PRIMARY_SLOT, FALLBACK_SLOT = "primary", "fallback"


def member_slot(backend_id: int) -> str:
    """The slot of a race / group / load balancer member, named as header refs name it (REF_PATTERN)."""
    return f"b{backend_id}"


def slot_settings(route: Any, slot: str, backend_id: int) -> dict[str, Any] | None:
    """The settings stored now on `route`'s target `slot` while that target still sends to `backend_id`; None when it
    has none or sends elsewhere (a job read must never carry headers meant for another server)."""
    if slot == PRIMARY_SLOT:
        return route.primary_params if route.primary_backend_id == backend_id else None
    if slot == FALLBACK_SLOT:
        return route.fallback_params if route.fallback_backend_id == backend_id else None
    for target in route.race_targets:
        if slot == member_slot(target.backend_id) and target.backend_id == backend_id:
            return target.params
    return None


def resolve(
    endpoint: str, payload: dict[str, Any], stored: Any, provider: str, box: SecretBox, multipart: bool = False,
    client_thinking: str | None = None,
) -> Tuned | None:
    """Apply a target's stored settings to a deep copy of `payload` for one attempt to a `provider` server. None (the
    request goes exactly as the client sent it) without settings, for an unknown settings version and for embeddings.
    Media endpoints and classification get only the custom headers and, unless the body is a `multipart` upload, the
    extra body. The client's payload is never changed. `client_thinking`: a thinking choice the client made outside
    the body (an emulation's `think`); like one in the body, it makes a thinking setting in `default` mode yield."""
    if not isinstance(stored, dict) or not stored or (endpoint not in ENDPOINTS and endpoint not in ADAPTER_ENDPOINTS):
        return None
    if stored.get("v") != SETTINGS_VERSION:
        log.warning("advanced settings of version %r are not understood by this RMT; the target gets the request unchanged", stored.get("v"))
        return None
    if endpoint in ADAPTER_ENDPOINTS:
        return _resolve_media(payload, stored, provider, box, multipart)
    body = copy.deepcopy(payload)
    applied: list[str] = []
    skipped = UNSUPPORTED_PARAMS.get(provider, frozenset())
    params = {p.get("name"): p for p in stored.get("params") or [] if isinstance(p, dict)}
    for name in PARAM_NAMES:
        setting = params.get(name)
        if setting is None or name in skipped:
            continue
        try:
            value = param_value(name, setting.get("value"))
        except ValueError:
            continue  # hand-edited row: the API never stores such a value
        override = setting.get("mode") != "default"
        if name == "max_tokens":
            if _set_max_tokens(body, value, provider, endpoint, override):
                applied.append(name)
        elif override or body.get(name) is None:
            body[name] = value
            applied.append(name)

    level: str | None = None
    thinking = stored.get("thinking")
    if endpoint == "chat" and isinstance(thinking, dict) and thinking.get("level") in THINKING_LEVELS:
        if thinking.get("mode") != "default" or not (client_thinking is not None or _client_decides_thinking(body)):
            _drop_client_thinking(body)
            level = thinking["level"]
            applied.append("thinking")

    extra_body = _extra_body(stored)
    if extra_body:
        applied.append("extra_body")
    headers = _custom_headers(stored, provider, box)
    return Tuned(body, UpstreamOverrides(thinking=level, extra_body=extra_body, headers=headers), tuple(applied), len(headers))


def _resolve_media(payload: dict[str, Any], stored: dict[str, Any], provider: str, box: SecretBox, multipart: bool) -> Tuned:
    """A media request: custom headers always, the extra body only for a JSON body (an upload's fields are the
    client's); parameters and thinking never."""
    extra_body = None if multipart else _extra_body(stored)
    headers = _custom_headers(stored, provider, box)
    return Tuned(
        copy.deepcopy(payload), UpstreamOverrides(extra_body=extra_body, headers=headers), ("extra_body",) if extra_body else (), len(headers),
    )


def _extra_body(stored: dict[str, Any]) -> dict[str, Any] | None:
    extra = stored.get("extra_body")
    return extra if isinstance(extra, dict) and extra and extra_body_problem(extra) is None else None


def _custom_headers(stored: dict[str, Any], provider: str, box: SecretBox) -> dict[str, str]:
    """The target's custom headers, decrypted; invalid ones are left out (logged without name or value)."""
    headers: dict[str, str] = {}
    for index, header in enumerate(stored.get("headers") or [], start=1):
        # Log lines name neither the header nor its value.
        name = header.get("name") if isinstance(header, dict) else None
        token = header.get("value_encrypted") if isinstance(header, dict) else None
        if not isinstance(name, str) or header_name_problem(name) or not isinstance(token, str):
            log.warning("custom header #%d of a %s target is not valid; it is not sent", index, provider)
            continue
        try:
            value = box.decrypt(token)
        except ValueError:
            log.warning("custom header #%d of a %s target could not be decrypted (RMT_SECRET_KEY changed?); it is not sent", index, provider)
            continue
        if header_value_problem(value):
            log.warning("custom header #%d of a %s target has a value that cannot be sent; it is not sent", index, provider)
            continue
        for existing in [k for k in headers if k.lower() == name.lower()]:
            del headers[existing]
        headers[name] = value
    return headers


def _set_max_tokens(body: dict[str, Any], value: int, provider: str, endpoint: str, override: bool) -> bool:
    """`max_tokens` under the name the server reads: OpenAI chat takes `max_completion_tokens` (its reasoning models
    reject `max_tokens`), everything else `max_tokens`. The client may have sent either spelling."""
    sent = body.get("max_tokens") is not None or body.get("max_completion_tokens") is not None
    if sent and not override:
        return False
    field = "max_completion_tokens" if provider == "openai" and endpoint == "chat" else "max_tokens"
    body.pop("max_tokens" if field == "max_completion_tokens" else "max_completion_tokens", None)
    body[field] = value
    return True


def _client_decides_thinking(body: dict[str, Any]) -> bool:
    if any(body.get(f) is not None for f in CLIENT_THINKING_FIELDS):
        return True
    kwargs = body.get("chat_template_kwargs")
    return isinstance(kwargs, dict) and any(k in kwargs for k in TEMPLATE_THINKING_KEYS)


def _drop_client_thinking(body: dict[str, Any]) -> None:
    for name in CLIENT_THINKING_FIELDS:
        body.pop(name, None)
    kwargs = body.get("chat_template_kwargs")
    if isinstance(kwargs, dict):
        for key in TEMPLATE_THINKING_KEYS:
            kwargs.pop(key, None)
        if not kwargs:
            body.pop("chat_template_kwargs")
