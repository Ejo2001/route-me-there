"""The Wyoming wire format with hard limits (github.com/OHF-Voice/wyoming v1.12.0 `wyoming/event.py`, checked
2026-12-18; Home Assistant 2026.12.2 pins wyoming==1.11.0, whose framing is the same).

An event is one JSON header line (`type`, optional `data`, `data_length`, `payload_length`, `version`), then
`data_length` bytes of JSON merged over the header's `data`, then `payload_length` raw bytes (PCM audio). The library
reads both lengths with an unbounded `readexactly`; here the header line is capped by the StreamReader limit and the
lengths by `MAX_DATA_BYTES` / `MAX_PAYLOAD_BYTES`, and every malformed header is a `MalformedEvent` (the connection is
told why and closed). `read_event` is the only reader of a Wyoming connection (a static test keeps it so).
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

# The protocol version written into every header (the library writes its own version; readers ignore it).
WYOMING_VERSION = "1.11.0"
MAX_TYPE_LENGTH = 64
MAX_DATA_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 1024 * 1024


class MalformedEvent(ValueError):
    """A header, data segment or length that breaks the format or the limits."""


@dataclass
class Event:
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    payload: bytes | None = None


def _json_object(raw: bytes, what: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise MalformedEvent(f"the {what} is not JSON") from None
    if not isinstance(value, dict):
        raise MalformedEvent(f"the {what} is not a JSON object")
    return value


def _length(header: dict[str, Any], name: str, limit: int) -> int:
    value = header.get(name)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise MalformedEvent(f"{name} must be a non-negative integer")
    if value > limit:
        raise MalformedEvent(f"{name} {value} is above the limit of {limit} bytes")
    return value


async def read_event(reader: asyncio.StreamReader) -> Event | None:
    """The next event, or None when the peer closed the connection between events."""
    try:
        line = await reader.readuntil(b"\n")
    except asyncio.IncompleteReadError as exc:
        if not exc.partial.strip():
            return None
        raise MalformedEvent("the connection closed inside a header") from None
    except asyncio.LimitOverrunError:
        raise MalformedEvent("the header line is too long") from None
    if not line.strip():
        raise MalformedEvent("an empty header line")
    header = _json_object(line, "header")
    kind = header.get("type")
    if not isinstance(kind, str) or not kind or len(kind) > MAX_TYPE_LENGTH:
        raise MalformedEvent("the header has no valid type")
    data = header.get("data")
    if data is None:
        data = {}
    elif not isinstance(data, dict):
        raise MalformedEvent("the header's data is not a JSON object")
    data_length = _length(header, "data_length", MAX_DATA_BYTES)
    payload_length = _length(header, "payload_length", MAX_PAYLOAD_BYTES)
    try:
        if data_length:
            data = {**data, **_json_object(await reader.readexactly(data_length), "data segment")}
        payload = await reader.readexactly(payload_length) if payload_length else None
    except asyncio.IncompleteReadError:
        raise MalformedEvent("the connection closed inside an event") from None
    return Event(kind, data, payload)


def encode_event(kind: str, data: dict[str, Any] | None = None, payload: bytes | None = None) -> bytes:
    """An event as the library writes it: the header, the data as a segment of its own, then the payload."""
    header: dict[str, Any] = {"type": kind, "version": WYOMING_VERSION}
    segment = json.dumps(data, ensure_ascii=False).encode("utf-8") if data else b""
    if segment:
        header["data_length"] = len(segment)
    if payload:
        header["payload_length"] = len(payload)
    return json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n" + segment + (payload or b"")
