"""The live test's speech answer reaches the browser only as audio it can play: the server's Content-Type must name an
allowed format (WAV, MP3, Ogg, FLAC, WebM, MP4 / M4A) AND the first bytes must be that format; the type handed on is
the one the bytes show. Anything else is a 502 in the result with what was wrong, and no audio. (The image mode's
refusals are 502s the same way.)"""
from __future__ import annotations

import base64

import pytest

from app.api import admin_routes
from tests.fakes import AUDIO_CHUNKS, WAV_CHUNKS
from tests.test_live_test_modes import _media, _result

WAV = b"".join(WAV_CHUNKS)
MP3_ID3 = b"".join(AUDIO_CHUNKS)
MP3_FRAME = b"\xff\xfb\x90\x64" + b"\x00" * 64
OGG = b"OggS\x00\x02" + b"\x00" * 64
FLAC = b"fLaC\x00\x00\x00\x22" + b"\x00" * 64
WEBM = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\xf7\x81\x01\x42\x82\x84webm" + b"\x00" * 32
M4A = b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00" + b"\x00" * 32
HTML = b"<!doctype html><script>alert(1)</script>"
ADTS_AAC = b"\xff\xf1\x50\x80" + b"\x00" * 64  # AAC frames: MPEG sync bits but no layer
MATROSKA = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x88matroska" + b"\x00" * 32


@pytest.mark.parametrize(
    ("claimed", "data", "played_as"),
    [
        ("audio/wav", WAV, "audio/wav"),
        ("audio/x-wav", WAV, "audio/wav"),
        ("audio/mpeg", MP3_ID3, "audio/mpeg"),
        ("audio/mpeg; charset=binary", MP3_FRAME, "audio/mpeg"),
        ("audio/ogg", OGG, "audio/ogg"),
        ("audio/opus", OGG, "audio/ogg"),
        ("audio/flac", FLAC, "audio/flac"),
        ("audio/webm", WEBM, "audio/webm"),
        ("audio/mp4", M4A, "audio/mp4"),
        ("audio/x-m4a", M4A, "audio/mp4"),
    ],
)
def test_allowed_audio_is_handed_on_as_the_format_its_bytes_show(claimed, data, played_as):
    assert admin_routes.playable_audio_type(claimed, data) == played_as


@pytest.mark.parametrize(
    ("claimed", "data", "why"),
    [
        ("text/html", HTML, "the server answered text/html, which the test does not play"),
        ("application/octet-stream", WAV, "the server answered application/octet-stream, which the test does not play"),
        ("", WAV, "the server answered no content type"),
        ("audio/pcm", b"\x01\x02" * 64, "the server answered audio/pcm, which the test does not play"),
        ("audio/mpeg", HTML, "the server's answer says audio/mpeg but is not WAV, MP3, Ogg, FLAC, WebM or MP4 / M4A audio"),
        ("audio/mpeg", ADTS_AAC, "says audio/mpeg but is not"),
        ("audio/webm", MATROSKA, "says audio/webm but is not"),
        ("audio/wav", b"RIFF\x00\x00\x00\x00AVI LIST", "says audio/wav but is not"),
        ("audio/mpeg", WAV, "the server's answer says audio/mpeg but its bytes are WAV audio"),
        ("audio/wav", MP3_ID3, "the server's answer says audio/wav but its bytes are MP3 audio"),
        ("audio/aac", ADTS_AAC, "the server answered audio/aac, which the test does not play"),  # raw AAC frames
        ("audio/aac", M4A, "the server answered audio/aac, which the test does not play"),
    ],
)
def test_anything_else_is_a_502_that_says_what_was_wrong(claimed, data, why):
    with pytest.raises(ValueError) as refused:
        admin_routes.playable_audio_type(claimed, data)
    assert refused.value.status_code == 502 and why in str(refused.value)


async def test_the_tts_test_answers_502_without_the_audio_for_bytes_that_are_not_what_the_server_says(admin_client, make_backend, fake_transport):
    await _media(make_backend, fake_transport, chunks=[HTML])  # an "audio/mpeg" answer that is a web page
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "Hello"}))
    assert result["status_code"] == 502 and "audio" not in result
    assert result["error"] == "the server's answer says audio/mpeg but is not WAV, MP3, Ogg, FLAC, WebM or MP4 / M4A audio"


async def test_the_tts_test_hands_on_the_sniffed_type(admin_client, make_backend, fake_transport):
    await _media(make_backend, fake_transport, chunks=list(WAV_CHUNKS))  # WAV bytes the server calls audio/mpeg
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "Hello"}))
    assert result["status_code"] == 502 and "its bytes are WAV audio" in result["error"]
    fake_transport.backends.clear()
    await _media(make_backend, fake_transport, name="speaks", chunks=list(AUDIO_CHUNKS))
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "Hello"}))
    assert result["status_code"] == 200 and result["audio"]["content_type"] == "audio/mpeg"
    assert base64.b64decode(result["audio"]["b64"]) == MP3_ID3


async def test_an_image_the_test_cannot_show_is_a_502_too(admin_client, make_backend, fake_transport):
    await _media(make_backend, fake_transport, json_body={"data": [{"b64_json": base64.b64encode(b"<svg onload=alert(1)>").decode()}]})
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "image", "prompt": "x"}))
    assert result["status_code"] == 502 and "image" not in result and "not a PNG, JPEG, GIF or WebP" in result["error"]
