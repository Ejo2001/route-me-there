"""multipart/form-data uploads for the media endpoints, never held in memory as a whole.

`spool_upload` streams the request body into a `SpooledTemporaryFile` (kept in memory up to `SPOOL_MEMORY_BYTES`,
then on disk) and refuses more than the configured cap (413). The parts are then found by their boundary; only small
text fields are read (`model`, `language`, ...), in a worker thread. `MultipartUpload.encode` re-emits the upload for one upstream
attempt, part by part from the spool, with some text fields replaced, dropped or added: file contents go upstream
exactly as the client sent them, and every attempt (fallback, next group member) gets a fresh body.

The client's boundary is never reused: every encoded body gets a random boundary of RMT's own (`new_boundary`), and
`EncodedBody.verify` checks, before the request is built, that no part contains it (another one is drawn if one does;
400 after `BOUNDARY_TRIES`). Whatever a part carries, a "--<client boundary>" included, is then plain data to the
server, whatever its parser accepts as a delimiter.

A part's headers are never forwarded as received: `encode` writes a Content-Disposition built from the name and
filename RMT parsed, plus the part's Content-Type, so the server reads every part exactly as RMT did (the model ACL and
the rules decide on what RMT read). Headers another parser could read differently are refused with 400 before
anything is routed: a repeated Content-Disposition header or parameter, an RFC 2231 `name*=` / `filename*=`, a control
character, a quote or backslash in a name or filename, and a second `model` field. With no quote and no backslash in
them, the names RMT writes are quoted strings without a single escape, so no parser's quoted-pair rules come into play.

No dependency: the project deliberately avoids `python-multipart` (avatars are raw bodies).
"""
from __future__ import annotations

import asyncio
import re
import secrets
import tempfile
import threading
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import IO, Any

SPOOL_MEMORY_BYTES = 1024 * 1024  # above this the upload moves to a temporary file
READ_CHUNK = 64 * 1024
MAX_PARTS = 64
MAX_HEADER_BYTES = 16 * 1024  # one part's header block
MAX_FIELD_BYTES = 64 * 1024  # one text field's value (a prompt, a language, ...)
_BOUNDARY = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")  # RFC 2046 bchars
BOUNDARY_TRIES = 3  # fresh boundaries drawn for one body before giving up (a collision is a 1 in 2^128 event)
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # control characters but HT: a bare CR / LF above all


class UploadError(Exception):
    """The upload cannot be accepted: rendered as an OpenAI-style error with this status."""

    def __init__(self, status_code: int, message: str, code: str = "invalid_upload"):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


def content_type_params(value: str) -> tuple[str, dict[str, str]]:
    """`type/subtype` (lower case) and the parameters of a Content-Type or Content-Disposition value (the first of a
    repeated parameter)."""
    kind, _, rest = value.partition(";")
    params: dict[str, str] = {}
    for name, param in _param_list(rest):
        params.setdefault(name, param)
    return kind.strip().lower(), params


def _param_list(text: str) -> list[tuple[str, str]]:
    """`; name="value"; other=token` parameters in order, names in lower case, repeats kept; quoted strings may contain
    `;` and backslash escapes."""
    params: list[tuple[str, str]] = []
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
        if name:
            params.append((name, value))
    return params


@dataclass
class Part:
    name: str
    filename: str | None
    content_type: str | None  # the part's own Content-Type, the only header kept from the client's
    start: int  # body offsets in the spool
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start


def new_boundary() -> str:
    """A boundary of RMT's own for one encoded body: random, so no client can have put it in a part."""
    return "rmt-" + secrets.token_hex(16)


@dataclass
class EncodedBody:
    """One attempt's multipart body under a boundary of RMT's own: exact length, read from the spool as it is sent.
    `verify` must run before the request is built (it may change the boundary, hence the Content-Type)."""

    parts: list[tuple[bytes, bytes | tuple[int, int]]]  # each part's header block (blank line included) and its body
    upload: "MultipartUpload" = field(repr=False)
    boundary: str = field(default_factory=lambda: new_boundary())
    verified: bool = False

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    @property
    def length(self) -> int:
        delimiter = len(self.boundary) + 4  # "--" boundary CRLF
        return sum(delimiter + len(head) + _size(body) + 2 for head, body in self.parts) + len(self.boundary) + 6

    async def verify(self) -> None:
        """Keep the boundary only if no part contains it, else draw another; 400 after BOUNDARY_TRIES. The spool is
        read in a worker thread (a large upload is on disk). A boundary cannot straddle a header block and a body, nor
        a body and the CRLF after it: it has no CR or LF."""
        for attempt in range(BOUNDARY_TRIES):
            if attempt:
                self.boundary = new_boundary()
            if not await asyncio.to_thread(self._carries, self.boundary.encode("ascii")):
                self.verified = True
                return
        raise UploadError(400, "RMT could not find a multipart boundary that none of the upload's parts contains.")

    def _carries(self, needle: bytes) -> bool:
        for head, body in self.parts:
            if needle in head or (needle in body if isinstance(body, bytes) else self.upload.contains(needle, *body)):
                return True
        return False

    async def stream(self) -> AsyncIterator[bytes]:
        if not self.verified:
            raise UploadError(500, "the multipart body was sent before its boundary was verified", "upload_failed")
        delimiter = b"--" + self.boundary.encode("ascii")
        for head, body in self.parts:
            yield delimiter + b"\r\n" + head
            if isinstance(body, bytes):
                yield body
            else:
                position, end = body
                while position < end:
                    chunk = self.upload.read_at(position, min(READ_CHUNK, end - position))
                    if not chunk:
                        raise UploadError(500, "the spooled upload ended early", "upload_failed")
                    position += len(chunk)
                    yield chunk
            yield b"\r\n"
        yield delimiter + b"--\r\n"


def _size(body: bytes | tuple[int, int]) -> int:
    return len(body) if isinstance(body, bytes) else body[1] - body[0]


class MultipartUpload:
    def __init__(self, spool: IO[bytes], size: int, boundary: str, parts: list[Part], fields: dict[str, str]):
        self._spool = spool
        self._lock = threading.Lock()  # one seek + read at a time: bodies streaming on the loop, `verify` in a thread
        self.size = size
        self.boundary = boundary  # the client's: only for reading the upload, never sent
        self.parts = parts
        self.fields = fields  # text fields (no filename): the first value of each name

    def field(self, name: str) -> str | None:
        return self.fields.get(name)

    def has_file(self, name: str) -> bool:
        return any(p.name == name and p.filename is not None for p in self.parts)

    def drop(self, name: str) -> None:
        """Forget every part named `name`: it is never sent upstream (a field meant for RMT itself)."""
        self.parts = [p for p in self.parts if p.name != name]
        self.fields.pop(name, None)

    @property
    def on_disk(self) -> bool:
        return bool(getattr(self._spool, "_rolled", False))

    def read_at(self, position: int, size: int) -> bytes:
        with self._lock:  # concurrent bodies of the same upload, and `verify`'s scan, never move each other's position
            self._spool.seek(position)
            return self._spool.read(size)

    def contains(self, needle: bytes, start: int, end: int) -> bool:
        """Whether `needle` occurs in the spool between `start` and `end` (read in READ_CHUNK windows)."""
        overlap = len(needle) - 1
        position = start
        while end - position >= len(needle):
            window = self.read_at(position, min(READ_CHUNK, end - position))
            if needle in window:
                return True
            if len(window) < len(needle):
                return False
            position += len(window) - overlap
        return False

    def encode(self, fields: Mapping[str, str | None] | None = None) -> EncodedBody:
        """The upload as sent upstream, under a fresh boundary of RMT's own (`EncodedBody.verify` before sending).
        `fields`: a text field to set (its first part gets the value, repeats are dropped, a missing one is appended)
        or to drop (None). Every other part's content, files above all, is re-emitted as is, under headers rebuilt
        from what was parsed (`_part_headers`)."""
        fields = dict(fields or {})
        parts: list[tuple[bytes, bytes | tuple[int, int]]] = []
        written: set[str] = set()
        for part in self.parts:
            head = _part_headers(part.name, part.filename, part.content_type) + b"\r\n\r\n"
            if part.name in fields:
                value = fields[part.name]
                if value is None or part.name in written:
                    continue
                written.add(part.name)
                parts.append((head, value.encode("utf-8")))
                continue
            parts.append((head, (part.start, part.end)))
        for name, value in fields.items():
            if value is None or name in written or any(p.name == name for p in self.parts):
                continue
            parts.append((_part_headers(name) + b"\r\n\r\n", value.encode("utf-8")))
        return EncodedBody(parts, self)

    def close(self) -> None:
        try:
            with self._lock:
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
        # The scan reads the whole spool (from disk above 1 MiB): a worker thread does it, never the event loop. A
        # request cancelled meanwhile closes the spool under it; that thread's read then fails and is discarded.
        parts, fields = await asyncio.to_thread(_parse, spool, size, boundary)
        return MultipartUpload(spool, size, boundary, parts, fields)
    except BaseException:
        spool.close()
        raise


class _InMemoryBody:
    """A request-like source for `spool_upload` (the headers it reads and `stream()`)."""

    def __init__(self, body: bytes, boundary: str):
        self.headers = {"content-type": f"multipart/form-data; boundary={boundary}", "content-length": str(len(body))}
        self._body = body

    async def stream(self):
        yield self._body


async def upload_from_bytes(fields: dict[str, str], name: str, filename: str, content_type: str, data: bytes, max_bytes: int) -> MultipartUpload:
    """An upload built in memory (the Wyoming emulation's recorded audio as a WAV file), read by the same parser as a
    client's upload, so it is re-sent per attempt exactly like one."""
    boundary = new_boundary()
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name={_quoted(key)}\r\n\r\n{value}\r\n'.encode("utf-8")
        for key, value in fields.items()
    ]
    head = f'--{boundary}\r\nContent-Disposition: form-data; name={_quoted(name)}; filename={_quoted(filename)}\r\nContent-Type: {content_type}\r\n\r\n'
    body = b"".join(parts) + head.encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return await spool_upload(_InMemoryBody(body, boundary), max_bytes)


async def read_capped(request: Any, max_bytes: int) -> bytes:
    """A small JSON body (MAX_JSON_BODY_KB), refused with 413 above `max_bytes` while it is read."""
    _check_declared_length(request, max_bytes, _json_too_large)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise _json_too_large(max_bytes)
    return bytes(body)


def _check_declared_length(request: Any, max_bytes: int, too_large=None) -> None:
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > max_bytes:
        raise (too_large or _too_large)(max_bytes)


def _too_large(max_bytes: int) -> UploadError:
    return UploadError(413, f"The upload is larger than the {max_bytes // (1024 * 1024)} MB this gateway accepts (MAX_UPLOAD_MB).", "upload_too_large")


def _json_too_large(max_bytes: int) -> UploadError:
    return UploadError(413, f"The JSON body is larger than the {max_bytes // 1024} KB this gateway accepts (MAX_JSON_BODY_KB).", "body_too_large")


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
    if sum(part.name == "model" for part in parts) > 1:
        raise UploadError(400, "The form field 'model' appears more than once.")
    return parts, fields


def _part(headers: bytes, start: int, end: int) -> Part:
    dispositions: list[str] = []
    content_type = None
    for line in headers.split(b"\r\n"):
        name, sep, value = line.partition(b":")
        if not sep:
            continue
        header = name.strip().lower()
        if header == b"content-disposition":
            dispositions.append(value.decode("utf-8", "replace"))
        elif header == b"content-type" and content_type is None:
            content_type = value.decode("utf-8", "replace").strip() or None
    if not dispositions:
        raise UploadError(400, "A multipart part has no Content-Disposition header.")
    kind, _, rest = dispositions[0].partition(";")
    params = _param_list(rest)
    _refuse_ambiguous(dispositions, params, content_type)
    named = dict(reversed(params))  # the first of a repeated parameter (only reachable with the checks off)
    if kind.strip().lower() != "form-data" or not named.get("name"):
        raise UploadError(400, "A multipart part is not a named form-data field.")
    return Part(name=named["name"], filename=named.get("filename"), content_type=content_type, start=start, end=end)


def _refuse_ambiguous(dispositions: list[str], params: list[tuple[str, str]], content_type: str | None) -> None:
    """400 for part headers that parsers read differently: python-multipart (FastAPI / Starlette servers) lets the
    last of a repeated parameter or header win and folds `name*=` into `name`, other parsers take the first or
    split on a bare line break. RMT would then route (and check the model ACL) on a field the server never reads."""
    if len(dispositions) > 1:
        raise UploadError(400, "A multipart part has more than one Content-Disposition header.")
    seen: set[str] = set()
    for name, _ in params:
        if name.startswith(("name*", "filename*")):
            raise UploadError(400, f"A multipart part's Content-Disposition uses the extended parameter '{name}': send plain name= and filename=.")
        if name in seen:
            raise UploadError(400, f"A multipart part's Content-Disposition repeats the '{name}' parameter.")
        seen.add(name)
    if any(_CONTROL.search(text) for text in [*dispositions, content_type or ""]):
        raise UploadError(400, "A multipart part's headers contain a control character (a bare line break?).")
    for name, value in params:
        if name in ("name", "filename") and ('"' in value or "\\" in value):
            # Re-sent, it would need a quoted-pair escape, which parsers decode differently: python-multipart's
            # email.message rules read `name="x\\"; filename="a; name=model; z="` as name=model.
            raise UploadError(400, f"A multipart part's {name} contains a quote or a backslash: send it without them.")


def _part_headers(name: str, filename: str | None = None, content_type: str | None = None) -> bytes:
    """A part's header block as RMT sends it (no trailing blank line): its Content-Disposition from the parsed name and
    filename (quoted strings with no escape in them) and its Content-Type."""
    disposition = f"Content-Disposition: form-data; name={_quoted(name)}"
    if filename is not None:
        disposition += f"; filename={_quoted(filename)}"
    return (disposition + (f"\r\nContent-Type: {content_type}" if content_type else "")).encode("utf-8")


def _quoted(value: str) -> str:
    if '"' in value or "\\" in value:  # `_refuse_ambiguous` refused these in a client's part; RMT's own names have none
        raise ValueError(f"{value!r} would need an escape in a quoted string")
    return '"' + value + '"'
