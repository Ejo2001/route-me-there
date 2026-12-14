"""multipart/form-data uploads for the media endpoints, never held in memory as a whole.

`spool_upload` streams the request body into a `SpooledTemporaryFile` (kept in memory up to `SPOOL_MEMORY_BYTES`,
then on disk) and refuses more than the configured cap (413). The parts are then found by their boundary; only small
text fields are read (`model`, `language`, ...). `MultipartUpload.encode` re-emits the upload for one upstream
attempt, part by part from the spool, with some text fields replaced, dropped or added: files go upstream exactly as
the client sent them, and every attempt (fallback, next group member) gets a fresh body.

No dependency: the project deliberately avoids `python-multipart` (avatars are raw bodies).
"""
from __future__ import annotations

import re
import tempfile
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import IO, Any

SPOOL_MEMORY_BYTES = 1024 * 1024  # above this the upload moves to a temporary file
READ_CHUNK = 64 * 1024
MAX_PARTS = 64
MAX_HEADER_BYTES = 16 * 1024  # one part's header block
MAX_FIELD_BYTES = 64 * 1024  # one text field's value (a prompt, a language, ...)
_BOUNDARY = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")  # RFC 2046 bchars
_PLAIN_BOUNDARY = re.compile(r"^[0-9A-Za-z_.\-]+$")


class UploadError(Exception):
    """The upload cannot be accepted: rendered as an OpenAI-style error with this status."""

    def __init__(self, status_code: int, message: str, code: str = "invalid_upload"):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


def content_type_params(value: str) -> tuple[str, dict[str, str]]:
    """`type/subtype` (lower case) and the parameters of a Content-Type or Content-Disposition value."""
    kind, _, rest = value.partition(";")
    return kind.strip().lower(), _params(rest)


def _params(text: str) -> dict[str, str]:
    """`; name="value"; other=token` parameters; quoted strings may contain `;` and backslash escapes."""
    params: dict[str, str] = {}
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i] in " \t;":
            i += 1
        start = i
        while i < n and text[i] not in "=;":
            i += 1
        name = text[start:i].strip().lower()
        if i >= n or text[i] != "=":
            continue
        i += 1
        while i < n and text[i] in " \t":
            i += 1
        if i < n and text[i] == '"':
            i += 1
            chars: list[str] = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    i += 1
                chars.append(text[i])
                i += 1
            i += 1  # closing quote
            value = "".join(chars)
        else:
            start = i
            while i < n and text[i] != ";":
                i += 1
            value = text[start:i].strip()
        if name and name not in params:
            params[name] = value
    return params


@dataclass
class Part:
    name: str
    filename: str | None
    headers: bytes  # the part's header block exactly as received (no trailing blank line)
    start: int  # body offsets in the spool
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start


@dataclass
class EncodedBody:
    """One attempt's multipart body: exact length, read from the spool as it is sent."""

    content_type: str
    length: int
    segments: list[bytes | tuple[int, int]]
    upload: "MultipartUpload" = field(repr=False)

    async def stream(self) -> AsyncIterator[bytes]:
        for segment in self.segments:
            if isinstance(segment, bytes):
                yield segment
                continue
            position, end = segment
            while position < end:
                chunk = self.upload.read_at(position, min(READ_CHUNK, end - position))
                if not chunk:
                    raise UploadError(500, "the spooled upload ended early", "upload_failed")
                position += len(chunk)
                yield chunk


class MultipartUpload:
    def __init__(self, spool: IO[bytes], size: int, boundary: str, parts: list[Part], fields: dict[str, str]):
        self._spool = spool
        self.size = size
        self.boundary = boundary
        self.parts = parts
        self.fields = fields  # text fields (no filename): the first value of each name

    def field(self, name: str) -> str | None:
        return self.fields.get(name)

    def has_file(self, name: str) -> bool:
        return any(p.name == name and p.filename is not None for p in self.parts)

    @property
    def on_disk(self) -> bool:
        return bool(getattr(self._spool, "_rolled", False))

    def read_at(self, position: int, size: int) -> bytes:
        # seek + read with no await in between: concurrent bodies of the same upload never disturb each other.
        self._spool.seek(position)
        return self._spool.read(size)

    def encode(self, fields: Mapping[str, str | None] | None = None) -> EncodedBody:
        """The upload as sent upstream. `fields`: a text field to set (its first part gets the value, repeats are
        dropped, a missing one is appended) or to drop (None). Everything else, files above all, is re-emitted as is."""
        fields = dict(fields or {})
        delimiter = b"--" + self.boundary.encode("ascii")
        for value in fields.values():
            if value is not None and delimiter in value.encode("utf-8"):
                raise UploadError(400, "a field value contains the multipart boundary")
        segments: list[bytes | tuple[int, int]] = []
        written: set[str] = set()
        for part in self.parts:
            head = delimiter + b"\r\n" + part.headers + b"\r\n\r\n"
            if part.name in fields:
                value = fields[part.name]
                if value is None or part.name in written:
                    continue
                written.add(part.name)
                segments.append(head + value.encode("utf-8") + b"\r\n")
                continue
            segments.extend([head, (part.start, part.end), b"\r\n"])
        for name, value in fields.items():
            if value is None or name in written or any(p.name == name for p in self.parts):
                continue
            quoted = name.replace("\\", "\\\\").replace('"', '\\"').encode("utf-8")
            segments.append(delimiter + b'\r\nContent-Disposition: form-data; name="' + quoted + b'"\r\n\r\n' + value.encode("utf-8") + b"\r\n")
        segments.append(delimiter + b"--\r\n")
        length = sum(len(s) if isinstance(s, bytes) else s[1] - s[0] for s in segments)
        return EncodedBody(f"multipart/form-data; boundary={self.content_type_boundary}", length, segments, self)

    @property
    def content_type_boundary(self) -> str:
        """The boundary as a Content-Type parameter: bare when it is a plain token (what clients send), else quoted."""
        return self.boundary if _PLAIN_BOUNDARY.match(self.boundary) else f'"{self.boundary}"'

    def close(self) -> None:
        try:
            self._spool.close()
        except Exception:  # pragma: no cover - best effort
            pass


def boundary_of(content_type: str) -> str:
    kind, params = content_type_params(content_type)
    if kind != "multipart/form-data":
        raise UploadError(400, "This endpoint takes a multipart/form-data upload (a file and form fields).", "invalid_content_type")
    boundary = params.get("boundary", "")
    if not _BOUNDARY.match(boundary) or boundary.endswith(" "):
        raise UploadError(400, "The multipart/form-data Content-Type has no valid boundary.", "invalid_content_type")
    return boundary


async def spool_upload(request: Any, max_bytes: int) -> MultipartUpload:
    """Read `request`'s multipart body into a spool (413 above `max_bytes`) and find its parts."""
    boundary = boundary_of(request.headers.get("content-type", ""))
    _check_declared_length(request, max_bytes)
    spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_MEMORY_BYTES)
    try:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > max_bytes:
                raise _too_large(max_bytes)
            spool.write(chunk)
        parts, fields = _parse(spool, size, boundary)
        return MultipartUpload(spool, size, boundary, parts, fields)
    except BaseException:
        spool.close()
        raise


async def read_capped(request: Any, max_bytes: int) -> bytes:
    """A small (JSON) body, refused with 413 above `max_bytes` while it is read."""
    _check_declared_length(request, max_bytes)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise _too_large(max_bytes)
    return bytes(body)


def _check_declared_length(request: Any, max_bytes: int) -> None:
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > max_bytes:
        raise _too_large(max_bytes)


def _too_large(max_bytes: int) -> UploadError:
    return UploadError(413, f"The upload is larger than the {max_bytes // (1024 * 1024)} MB this gateway accepts (MAX_UPLOAD_MB).", "upload_too_large")


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------
def _find(spool: IO[bytes], needle: bytes, start: int, end: int) -> int:
    """Offset of the first `needle` at or after `start` that ends by `end`, or -1; reads the spool in windows."""
    overlap = len(needle) - 1
    position = start
    while position < end:
        spool.seek(position)
        window = spool.read(min(READ_CHUNK + overlap, end - position))
        if len(window) < len(needle):
            return -1
        hit = window.find(needle)
        if hit != -1:
            return position + hit
        position += len(window) - overlap
    return -1


def _read(spool: IO[bytes], start: int, size: int) -> bytes:
    spool.seek(start)
    return spool.read(size)


def _parse(spool: IO[bytes], size: int, boundary: str) -> tuple[list[Part], dict[str, str]]:
    delimiter = b"--" + boundary.encode("ascii")
    # The first delimiter opens the body, or follows a preamble on a line of its own.
    if _read(spool, 0, len(delimiter)) == delimiter:
        position = 0
    else:
        found = _find(spool, b"\r\n" + delimiter, 0, size)
        if found == -1:
            raise UploadError(400, "The multipart body has no part with the declared boundary.")
        position = found + 2
    parts: list[Part] = []
    fields: dict[str, str] = {}
    while True:
        after = position + len(delimiter)
        if _read(spool, after, 2) == b"--":
            break  # closing delimiter; anything after it is an epilogue
        line_end = _find(spool, b"\r\n", after, min(size, after + 256))
        if line_end == -1 or _read(spool, after, line_end - after).strip(b" \t"):
            raise UploadError(400, "The multipart body is malformed (a delimiter is not followed by a line break).")
        header_start = line_end + 2
        if _read(spool, header_start, 2) == b"\r\n":
            headers, body_start = b"", header_start + 2
        else:
            header_end = _find(spool, b"\r\n\r\n", header_start, min(size, header_start + MAX_HEADER_BYTES + 4))
            if header_end == -1:
                raise UploadError(400, f"A multipart part's headers are missing or longer than {MAX_HEADER_BYTES // 1024} KB.")
            headers, body_start = _read(spool, header_start, header_end - header_start), header_end + 4
        next_delimiter = _find(spool, b"\r\n" + delimiter, body_start, size)
        if next_delimiter == -1:
            raise UploadError(400, "The multipart body is truncated (no closing boundary).")
        part = _part(headers, body_start, next_delimiter)
        parts.append(part)
        if len(parts) > MAX_PARTS:
            raise UploadError(400, f"The multipart body has more than {MAX_PARTS} parts.")
        if part.filename is None and part.name not in fields:
            if part.size > MAX_FIELD_BYTES:
                raise UploadError(400, f"The form field '{part.name}' is longer than {MAX_FIELD_BYTES // 1024} KB.")
            try:
                fields[part.name] = _read(spool, part.start, part.size).decode("utf-8")
            except UnicodeDecodeError:
                raise UploadError(400, f"The form field '{part.name}' is not UTF-8 text.") from None
        position = next_delimiter + 2
    return parts, fields


def _part(headers: bytes, start: int, end: int) -> Part:
    disposition = None
    for line in headers.split(b"\r\n"):
        name, sep, value = line.partition(b":")
        if sep and name.strip().lower() == b"content-disposition":
            disposition = value.decode("utf-8", "replace")
    if disposition is None:
        raise UploadError(400, "A multipart part has no Content-Disposition header.")
    kind, params = content_type_params(disposition)
    if kind != "form-data" or not params.get("name"):
        raise UploadError(400, "A multipart part is not a named form-data field.")
    return Part(name=params["name"], filename=params.get("filename"), headers=headers, start=start, end=end)
