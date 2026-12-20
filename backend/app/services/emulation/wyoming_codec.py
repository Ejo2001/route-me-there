"""The Wyoming wire format with hard limits (github.com/OHF-Voice/wyoming v1.12.0 `wyoming/event.py`, checked
2026-12-18; Home Assistant 2026.12.2 pins wyoming==1.11.0, whose framing is the same).

An event is one JSON header line (`type`, optional `data`, `data_length`, `payload_length`, `version`), then
`data_length` bytes of JSON merged over the header's `data`, then `payload_length` raw bytes (PCM audio). The library
reads both lengths with an unbounded `readexactly`; here the header line is capped by the StreamReader limit and the
lengths by `MAX_DATA_BYTES` / `MAX_PAYLOAD_BYTES`, and every malformed header is a `MalformedEvent` (the connection is
told why and closed). `read_event` is the only reader of a Wyoming connection (a static test keeps it so).

Also here, without I/O: recorded PCM as a WAV file (`wav_file`), a text to speech server's WAV answer read as it
arrives (`WavReader`; compressed audio is refused, never decoded: `refuse_compressed`), streamed text cut into
sentences (`SentenceBuffer`) and the languages of voices and transcriptions.
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import struct
import wave
from dataclasses import dataclass, field
from typing import Any

from app.services.emulation.pcm import PcmFormat, float32_to_s16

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
    # Bytes it took on the wire (header line, data segment, payload): what a queue of read-ahead events holds.
    size: int = 0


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
    return Event(kind, data, payload, len(line) + data_length + payload_length)


def encode_event(kind: str, data: dict[str, Any] | None = None, payload: bytes | None = None) -> bytes:
    """An event as the library writes it: the header, the data as a segment of its own, then the payload."""
    header: dict[str, Any] = {"type": kind, "version": WYOMING_VERSION}
    segment = json.dumps(data, ensure_ascii=False).encode("utf-8") if data else b""
    if segment:
        header["data_length"] = len(segment)
    if payload:
        header["payload_length"] = len(payload)
    return json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n" + segment + (payload or b"")


# --------------------------------------------------------------------------- audio
MAX_WAV_HEADER_BYTES = 64 * 1024
_STREAMING_SIZES = (0, 0xFFFFFFFF)
# What a text to speech server may answer instead of the WAV asked for: refused, never decoded (no codec dependency).
COMPRESSED = (
    (lambda h: h[:3] == b"ID3" or (len(h) > 1 and h[0] == 0xFF and h[1] & 0xF6 == 0xF2), "MP3"),
    (lambda h: h[:4] == b"OggS", "Ogg (Opus / Vorbis)"),
    (lambda h: h[:4] == b"fLaC", "FLAC"),
    (lambda h: len(h) > 1 and h[0] == 0xFF and h[1] & 0xF6 == 0xF0, "AAC"),
    (lambda h: h[4:8] == b"ftyp", "MP4 / M4A"),
)
WAV_TYPES = ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave")


class BadAudio(ValueError):
    """Audio the emulation cannot pass on as PCM (compressed, not WAV, a broken header)."""


def wav_file(pcm: bytes, fmt: PcmFormat) -> bytes:
    """PCM samples as a WAV file (what a transcription server is sent)."""
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(fmt.channels)
        wav.setsampwidth(fmt.width)
        wav.setframerate(fmt.rate)
        wav.writeframes(pcm)
    return out.getvalue()


def refuse_compressed(content_type: str, head: bytes) -> None:
    """Raise BadAudio naming the format when a server answered something other than WAV."""
    kind = content_type.split(";", 1)[0].strip().lower()
    for test, name in COMPRESSED:
        if test(head):
            raise BadAudio(f"The text to speech server answered {name} audio; Wyoming needs WAV (PCM). Use a server or model that can return WAV.")
    if head[:4] != b"RIFF" and kind and kind not in WAV_TYPES and kind != "application/octet-stream":
        raise BadAudio(f"The text to speech server answered {kind}; Wyoming needs WAV (PCM). Use a server or model that can return WAV.")


class WavReader:
    """A WAV answer read as it arrives: the RIFF header (fmt and data chunks, any others skipped) once, then PCM.
    A data size of 0 or 0xFFFFFFFF (a streamed WAV) means "until the end". Float samples come out as 16-bit."""

    def __init__(self):
        self._buffer = b""
        self.format: PcmFormat | None = None
        self._float = False
        self._remaining: int | None = None
        self._carry = b""

    def feed(self, chunk: bytes) -> bytes:
        if self.format is None:
            self._buffer += chunk
            pcm = self._header()
            if pcm is None:
                if len(self._buffer) > MAX_WAV_HEADER_BYTES:
                    raise BadAudio("The text to speech server's WAV header is too long or has no data.")
                return b""
            chunk = pcm
        if self._remaining is not None:
            chunk = chunk[: self._remaining]
            self._remaining -= len(chunk)
        if self._float:
            chunk = self._carry + chunk
            whole = len(chunk) - len(chunk) % 4
            self._carry = chunk[whole:]
            return float32_to_s16(chunk[:whole])
        return chunk

    def _header(self) -> bytes | None:
        data = self._buffer
        if len(data) < 12:
            return None
        if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            refuse_compressed("", data[:16])
            raise BadAudio("The text to speech server's answer is not a WAV file.")
        offset = 12
        fmt: PcmFormat | None = None
        while len(data) >= offset + 8:
            chunk_id, size = data[offset:offset + 4], struct.unpack("<I", data[offset + 4:offset + 8])[0]
            body = offset + 8
            if chunk_id == b"data":
                if fmt is None:
                    raise BadAudio("The text to speech server's WAV has no format before its data.")
                self.format = fmt
                self._remaining = None if size in _STREAMING_SIZES else size
                self._buffer = b""
                return data[body:]
            if len(data) < body + size:
                return None  # this chunk is not all here yet
            if chunk_id == b"fmt ":
                fmt = self._format(data[body:body + size])
            offset = body + size + (size & 1)
        return None

    def _format(self, raw: bytes) -> PcmFormat:
        if len(raw) < 16:
            raise BadAudio("The text to speech server's WAV format chunk is broken.")
        tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", raw[:16])
        if tag == 0xFFFE and len(raw) >= 26:  # WAVE_FORMAT_EXTENSIBLE: the sub-format's first two bytes
            tag = struct.unpack("<H", raw[24:26])[0]
        if tag == 3 and bits == 32:
            self._float = True
            fmt = PcmFormat(rate, 2, channels)  # sent on as 16-bit
        elif tag != 1 or bits not in (8, 16, 24, 32):
            raise BadAudio(f"The text to speech server's WAV is not plain PCM (format {tag}, {bits} bits).")
        else:
            fmt = PcmFormat(rate, bits // 8, channels)
        if not fmt.valid():
            raise BadAudio(f"The text to speech server's WAV has an unusable format ({rate} Hz, {channels} channels).")
        return fmt


# --------------------------------------------------------------------------- text
_SENTENCE_END = re.compile(r"[.!?…。！？](?=\s)|\n")


class SentenceBuffer:
    """Streamed text cut into sentences for speech: at a sentence end once at least `min_chars` are buffered, at a
    space before `max_chars` when a sentence runs longer, and whatever is left on `flush`."""

    def __init__(self, max_chars: int, min_chars: int = 60):
        self.max_chars = max_chars
        self.min_chars = min(min_chars, max_chars)
        self.text = ""

    def add(self, text: str) -> list[str]:
        self.text += text
        out: list[str] = []
        while True:
            cut = None
            for match in _SENTENCE_END.finditer(self.text):
                if match.end() >= self.min_chars:
                    cut = match.end()
                    break
            if (cut is None or cut > self.max_chars) and len(self.text) > self.max_chars:
                space = self.text.rfind(" ", 0, self.max_chars)
                cut = space if space > 0 else self.max_chars
            if cut is None:
                return out
            sentence, self.text = self.text[:cut].strip(), self.text[cut:]
            if sentence:
                out.append(sentence)

    def flush(self) -> list[str]:
        rest, self.text = self.text.strip(), ""
        out: list[str] = []
        while len(rest) > self.max_chars:
            space = rest.rfind(" ", 0, self.max_chars)
            cut = space if space > 0 else self.max_chars
            out.append(rest[:cut].strip())
            rest = rest[cut:].strip()
        return out + ([rest] if rest else [])


_PIPER_LANGUAGE = re.compile(r"^([a-z]{2,3}_[A-Z]{2})[-_]")


def voice_languages(name: str, fallback: list[str]) -> list[str]:
    """A voice's languages: from a Piper-style name (en_US-lessac-medium -> en_US), else the configured ones."""
    match = _PIPER_LANGUAGE.match(name)
    return [match.group(1)] if match else list(fallback)


def transcription_language(language: str | None) -> str | None:
    """What a transcription server takes (ISO 639-1, like OpenAI / whisper): en-US / sv_SE -> en / sv."""
    if not language:
        return None
    return re.split(r"[-_]", language.strip(), maxsplit=1)[0].lower() or None
