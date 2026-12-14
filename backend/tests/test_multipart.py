"""The multipart spooler, parser and re-encoder behind the media uploads (`app/services/multipart.py`): any chunking,
exact re-emission of files, field replacement, the upload cap, spilling to disk and malformed bodies."""
from __future__ import annotations

import asyncio
import hashlib
import os
import threading

import httpx
import pytest

from app.services import multipart
from app.services.multipart import MultipartUpload, UploadError, read_capped, spool_upload
from tests.fakes import parse_multipart

AUDIO = bytes(range(256)) * 40 + b"\r\n--not-the-boundary\r\n" + os.urandom(3000)


class FakeRequest:
    """What spool_upload reads: headers and a body stream delivered in `chunk`-sized pieces."""

    def __init__(self, body: bytes, content_type: str, chunk: int = 4096, declare_length: bool = True):
        self.headers = {"content-type": content_type}
        if declare_length:
            self.headers["content-length"] = str(len(body))
        self.body = body
        self.chunk = chunk
        self.read = 0

    async def stream(self):
        for i in range(0, len(self.body), self.chunk):
            self.read += 1
            yield self.body[i : i + self.chunk]


def _form(data: dict | None = None, files: dict | None = None) -> tuple[bytes, str]:
    request = httpx.Request("POST", "http://rmt.local/v1/audio/transcriptions", data=data, files=files)
    return request.read(), request.headers["content-type"]


async def _spool(body: bytes, content_type: str, cap: int = 10 * 1024 * 1024, **kwargs) -> MultipartUpload:
    return await spool_upload(FakeRequest(body, content_type, **kwargs), cap)


async def _bytes(upload: MultipartUpload, fields=None) -> tuple[bytes, str, int]:
    encoded = upload.encode(fields)
    out = b"".join([chunk async for chunk in encoded.stream()])
    return out, encoded.content_type, encoded.length


@pytest.mark.parametrize("chunk", [1, 3, 17, 4096, 1 << 20])
async def test_fields_and_files_survive_any_chunking(chunk):
    body, content_type = _form({"model": "whisper-1", "language": "sv", "prompt": "Hej då"}, {"file": ("röst 1.wav", AUDIO, "audio/wav")})
    upload = await _spool(body, content_type, chunk=chunk)
    try:
        assert upload.fields == {"model": "whisper-1", "language": "sv", "prompt": "Hej då"}
        assert upload.has_file("file") and not upload.has_file("model")
        [file_part] = [p for p in upload.parts if p.filename is not None]
        assert file_part.filename == "röst 1.wav" and file_part.size == len(AUDIO)
        sent, sent_type, length = await _bytes(upload)
        assert sent == body and length == len(body) and sent_type == content_type  # nothing changed: byte for byte
    finally:
        upload.close()


async def test_encode_replaces_drops_and_adds_fields_and_keeps_files_exact():
    body, content_type = _form({"model": "whisper-1", "language": "sv", "temperature": "0.2"}, {"file": ("a.wav", AUDIO, "audio/wav")})
    upload = await _spool(body, content_type)
    sent, sent_type, length = await _bytes(upload, {"model": "large-v3", "language": None, "translate": "true"})
    upload.close()
    assert len(sent) == length
    parsed = parse_multipart(sent_type, sent)
    assert parsed["fields"] == {"model": "large-v3", "temperature": "0.2", "translate": "true"}
    assert parsed["names"] == ["model", "temperature", "file", "translate"]
    assert parsed["files"]["file"] == {"filename": "a.wav", "content_type": "audio/wav", "data": AUDIO}


async def test_repeated_fields_are_kept_unless_replaced():
    body, content_type = _form({"timestamp_granularities[]": ["word", "segment"], "model": "m"}, {"file": ("a.wav", b"RIFF", "audio/wav")})
    upload = await _spool(body, content_type)
    assert upload.fields["timestamp_granularities[]"] == "word"
    sent, sent_type, _ = await _bytes(upload, {"model": "x"})
    assert sent.count(b'name="timestamp_granularities[]"') == 2
    sent, sent_type, _ = await _bytes(upload, {"timestamp_granularities[]": "segment"})
    assert sent.count(b'name="timestamp_granularities[]"') == 1 and parse_multipart(sent_type, sent)["fields"]["timestamp_granularities[]"] == "segment"
    upload.close()


async def test_preamble_epilogue_quoted_names_and_empty_parts():
    boundary = "b0und'ary"
    body = (
        b"this is a preamble\r\n"
        b"--b0und'ary\r\nContent-Disposition: form-data; name=\"we\\\"ird\"; filename=\"x;y.wav\"\r\nContent-Type: audio/wav\r\n\r\nDATA\r\n"
        b"--b0und'ary\r\ncontent-disposition: form-data; name=empty\r\n\r\n\r\n"
        b"--b0und'ary  \r\nContent-Disposition: form-data; name=\"model\"\r\n\r\nm\r\n"
        b"--b0und'ary--\r\nepilogue"
    )
    upload = await _spool(body, f'multipart/form-data; boundary="{boundary}"')
    assert [(p.name, p.filename, p.size) for p in upload.parts] == [('we"ird', "x;y.wav", 4), ("empty", None, 0), ("model", None, 1)]
    assert upload.fields == {"empty": "", "model": "m"}
    sent, sent_type, _ = await _bytes(upload, {"model": "n"})
    parsed = parse_multipart(sent_type, sent)
    assert parsed["fields"] == {"empty": "", "model": "n"} and parsed["files"]['we"ird']["data"] == b"DATA"
    upload.close()


@pytest.mark.parametrize(
    ("content_type", "body", "message"),
    [
        ("application/json", b"{}", "takes a multipart/form-data upload"),
        ("multipart/form-data", b"", "no valid boundary"),
        ("multipart/form-data; boundary=" + "x" * 71, b"", "no valid boundary"),
        ("multipart/form-data; boundary=zz", b"--yy\r\n\r\n", "no part with the declared boundary"),
        ("multipart/form-data; boundary=zz", b'--zz\r\nContent-Disposition: form-data; name="a"\r\n\r\nvalue', "truncated"),
        ("multipart/form-data; boundary=zz", b"--zz\r\nContent-Type: text/plain\r\n\r\nv\r\n--zz--", "no Content-Disposition"),
        ("multipart/form-data; boundary=zz", b'--zz\r\nContent-Disposition: attachment; name="a"\r\n\r\nv\r\n--zz--', "not a named form-data field"),
        ("multipart/form-data; boundary=zz", b'--zzjunk\r\nContent-Disposition: form-data; name="a"\r\n\r\nv\r\n--zz--', "malformed"),
        ("multipart/form-data; boundary=zz", b'--zz\r\nContent-Disposition: form-data; name="a"\r\n\r\n\xff\xfe\r\n--zz--', "not UTF-8"),
        ("multipart/form-data; boundary=zz", b"--zz\r\nX-Big: " + b"h" * (17 * 1024) + b"\r\n\r\nv\r\n--zz--", "headers are missing or longer"),
        ("multipart/form-data; boundary=zz", b'--zz\r\nContent-Disposition: form-data; name="p"\r\n\r\n' + b"p" * (65 * 1024) + b"\r\n--zz--", "longer than 64 KB"),
        ("multipart/form-data; boundary=zz", b"".join(b'--zz\r\nContent-Disposition: form-data; name="f%d"\r\n\r\nv\r\n' % i for i in range(65)) + b"--zz--", "more than 64 parts"),
    ],
)
async def test_malformed_uploads_are_refused(content_type, body, message):
    with pytest.raises(UploadError) as caught:
        await _spool(body, content_type)
    assert caught.value.status_code == 400 and message in caught.value.message


async def test_the_cap_refuses_a_declared_length_before_reading():
    body, content_type = _form({"model": "m"}, {"file": ("a.wav", b"x" * 5000, "audio/wav")})
    request = FakeRequest(body, content_type)
    with pytest.raises(UploadError) as caught:
        await spool_upload(request, 4096)
    assert caught.value.status_code == 413 and caught.value.code == "upload_too_large" and request.read == 0


async def test_the_cap_stops_an_undeclared_stream_as_soon_as_it_is_crossed():
    body, content_type = _form({"model": "m"}, {"file": ("a.wav", b"x" * 50_000, "audio/wav")})
    request = FakeRequest(body, content_type, chunk=1000, declare_length=False)
    with pytest.raises(UploadError) as caught:
        await spool_upload(request, 10_000)
    assert caught.value.status_code == 413 and request.read == 11  # stopped at the chunk that crossed the cap
    upload = await spool_upload(FakeRequest(body, content_type, declare_length=False), len(body))  # exactly the cap
    upload.close()
    assert await read_capped(FakeRequest(b'{"a": 1}', "application/json"), 8) == b'{"a": 1}'
    with pytest.raises(UploadError):
        await read_capped(FakeRequest(b'{"a": 1}', "application/json", declare_length=False), 7)


async def test_large_uploads_spill_to_disk_and_stream_back_in_small_reads(monkeypatch):
    big = os.urandom(3 * 1024 * 1024 + 11)
    body, content_type = _form({"model": "m"}, {"file": ("big.wav", big, "audio/wav")})
    upload = await _spool(body, content_type, chunk=100_000)
    assert upload.on_disk  # beyond the 1 MiB spool threshold nothing stays in memory
    reads: list[int] = []
    original = upload.read_at
    monkeypatch.setattr(upload, "read_at", lambda position, size: (reads.append(size), original(position, size))[1])
    first = upload.encode({"model": "x"})
    second = upload.encode({"model": "x"})
    one, two = [], []

    async def drain(encoded, out):
        async for chunk in encoded.stream():
            out.append(chunk)
            await asyncio.sleep(0)  # interleave the two readers

    await asyncio.gather(drain(first, one), drain(second, two))
    assert b"".join(one) == b"".join(two) and len(b"".join(one)) == first.length
    assert max(reads) <= multipart.READ_CHUNK
    parsed = parse_multipart(first.content_type, b"".join(one))
    assert hashlib.sha256(parsed["files"]["file"]["data"]).digest() == hashlib.sha256(big).digest()
    upload.close()


async def test_a_value_carrying_the_boundary_is_refused():
    body, content_type = _form({"model": "m"}, {"file": ("a.wav", b"RIFF", "audio/wav")})
    upload = await _spool(body, content_type)
    with pytest.raises(UploadError):
        upload.encode({"model": "--" + upload.boundary})
    upload.close()


def _one_part(part_headers: bytes, value: bytes = b"v") -> bytes:
    return b"--zz\r\n" + part_headers + b"\r\n\r\n" + value + b"\r\n--zz--\r\n"


@pytest.mark.parametrize(
    ("part_headers", "message"),
    [
        (b'Content-Disposition: form-data; name="x"; name="model"', "repeats the 'name' parameter"),
        (b'Content-Disposition: form-data; name="x"; NAME=model', "repeats the 'name' parameter"),
        (b'Content-Disposition: form-data; name="f"; filename="a.wav"; filename="b.wav"', "repeats the 'filename' parameter"),
        (b"Content-Disposition: form-data; name=\"x\"; name*=UTF-8''model", "extended parameter 'name*'"),
        (b"Content-Disposition: form-data; name=\"f\"; filename*=UTF-8''a.wav", "extended parameter 'filename*'"),
        (b'Content-Disposition: form-data; name*0="mo"; name*1="del"', "extended parameter 'name*0'"),
        (b'Content-Disposition: form-data; name="x"\r\nContent-Disposition: form-data; name="model"', "more than one Content-Disposition"),
        (b'content-disposition: form-data; name="x"\r\nCONTENT-DISPOSITION : form-data; name="x"', "more than one Content-Disposition"),
        (b'Content-Disposition: form-data; name="f"; filename="a.wav"\r\nContent-Type: audio/wav\nContent-Disposition: form-data; name="model"', "control character"),
        (b'Content-Disposition: form-data; name="mo\ndel"', "control character"),
        (b'Content-Disposition: form-data; name="f"; filename="a\rb.wav"', "control character"),
    ],
)
async def test_ambiguous_part_headers_are_refused(part_headers, message):
    """What RMT reads from a part's headers is what the server gets: anything another parser could read differently
    (a repeated or RFC 2231 parameter, two Content-Disposition headers, a bare line break) is a 400."""
    with pytest.raises(UploadError) as caught:
        await _spool(_one_part(part_headers), "multipart/form-data; boundary=zz")
    assert caught.value.status_code == 400 and message in caught.value.message, caught.value.message


@pytest.mark.parametrize(
    "second",
    [b'Content-Disposition: form-data; name="model"', b'Content-Disposition: form-data; name="model"; filename="m.txt"\r\nContent-Type: text/plain'],
)
async def test_a_second_model_field_is_refused(second):
    body = b'--zz\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n--zz\r\n' + second + b"\r\n\r\nother\r\n--zz--\r\n"
    with pytest.raises(UploadError) as caught:
        await _spool(body, "multipart/form-data; boundary=zz")
    assert caught.value.status_code == 400 and "'model' appears more than once" in caught.value.message


async def test_encode_rebuilds_every_parts_headers_from_what_was_parsed():
    """The client's header blocks are never forwarded: each part gets a Content-Disposition built from the parsed name
    and filename, plus its original Content-Type. Everything else in the client's headers is dropped."""
    body = (
        b'--zz\r\ncontent-disposition:form-data;name=model;foo="bar"\r\nX-Smuggle: name="model"\r\n\r\nwhisper-1\r\n'
        b"--zz\r\nContent-Disposition: form-data; name=language\r\nX-Note: hi\r\n\r\nsv\r\n"
        b'--zz\r\nContent-Type: audio/wav\r\nContent-Disposition: form-data; name="file"; filename="a\\"b\\\\c.wav"\r\n'
        b"Content-Transfer-Encoding: binary\r\n\r\nRIFF\r\n"
        b"--zz--\r\n"
    )
    upload = await _spool(body, "multipart/form-data; boundary=zz")
    assert [(p.name, p.filename, p.content_type) for p in upload.parts] == [("model", None, None), ("language", None, None), ("file", 'a"b\\c.wav', "audio/wav")]
    sent, sent_type, length = await _bytes(upload, {"model": "large-v3", "prompt": "Hej"})
    upload.close()
    assert sent == (
        b'--zz\r\nContent-Disposition: form-data; name="model"\r\n\r\nlarge-v3\r\n'
        b'--zz\r\nContent-Disposition: form-data; name="language"\r\n\r\nsv\r\n'
        b'--zz\r\nContent-Disposition: form-data; name="file"; filename="a\\"b\\\\c.wav"\r\nContent-Type: audio/wav\r\n\r\nRIFF\r\n'
        b'--zz\r\nContent-Disposition: form-data; name="prompt"\r\n\r\nHej\r\n'
        b"--zz--\r\n"
    ) and length == len(sent)
    parsed = parse_multipart(sent_type, sent)
    assert parsed["fields"] == {"model": "large-v3", "language": "sv", "prompt": "Hej"} and parsed["files"]["file"]["filename"] == 'a"b\\c.wav'


async def test_the_boundary_scan_runs_off_the_event_loop(monkeypatch):
    """Finding the parts reads the whole spool, from disk for a big upload: a worker thread does it, so every other
    request's stream keeps flowing meanwhile."""
    threads: list[int] = []
    original = multipart._parse

    def spy(*args):
        threads.append(threading.get_ident())
        return original(*args)

    monkeypatch.setattr(multipart, "_parse", spy)
    body, content_type = _form({"model": "m"}, {"file": ("a.wav", AUDIO, "audio/wav")})
    upload = await _spool(body, content_type)
    upload.close()
    assert len(threads) == 1 and threads[0] != threading.get_ident()


async def test_a_request_cancelled_during_the_scan_still_closes_its_spool(monkeypatch):
    started, release = threading.Event(), threading.Event()
    spools = []
    original = multipart._parse

    def slow(spool, *args):
        spools.append(spool)
        started.set()
        release.wait(5)
        return original(spool, *args)

    monkeypatch.setattr(multipart, "_parse", slow)
    body, content_type = _form({"model": "m"}, {"file": ("a.wav", AUDIO, "audio/wav")})
    task = asyncio.ensure_future(_spool(body, content_type))
    while not started.is_set():
        await asyncio.sleep(0.005)  # the loop is free while the scan runs
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    assert spools[0].closed
