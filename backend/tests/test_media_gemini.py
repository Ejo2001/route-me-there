"""Gemini media (GeminiMediaAdapter): text to speech through the native generateContent API, image generation through
Google's OpenAI-compatible endpoint, both against a fake built from the documented shapes; the key's placement on
each route, error mapping, what Gemini does not serve, and the capability matrix offering exactly that."""
from __future__ import annotations

import base64
import json
import logging

import pytest

from app.db.models import ProviderType, provider_capabilities
from app.services.media_adapters import GeminiMediaAdapter, gemini_speech_audio, gemini_voice, wav_file, wav_pcm
from app.services.proxy_stream import UpstreamError
from tests.fakes import GEMINI_PCM, IMAGE_B64, FakeBackend

KEY = "AIza-gemini-test-key-0123456789"
TTS = "gemini-2.5-flash-preview-tts"
IMAGER = "gemini-2.5-flash-image"


async def _gemini(make_backend, fake_transport, name="gemini", capabilities=("chat", "tts", "image"), **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind="gemini", **fake))
    backend = await make_backend(
        name, provider_type="gemini", base_url=f"http://{name}.local", api_key=KEY, capabilities=list(capabilities), manual_models=[TTS, IMAGER],
    )
    assert backend["status"] == "ONLINE", backend
    return backend, fb


def _speak(client, key, auth_header, model=TTS, **fields):
    return client.post("/v1/audio/speech", json={"model": model, "input": "Have a wonderful day!", "voice": "alloy", **fields}, headers=auth_header(key["raw_key"]))


def _draw(client, key, auth_header, model=IMAGER, path="/v1/images/generations", **fields):
    return client.post(path, json={"model": model, "prompt": "a sheepadoodle in a cape", "response_format": "b64_json", **fields}, headers=auth_header(key["raw_key"]))


def _assert_key_only_in(sent: dict, header: str) -> None:
    """The key travels in exactly one header, never in the URL."""
    headers = {k.lower(): v for k, v in sent["headers"].items()}
    assert KEY not in sent["url"]
    assert [k for k, v in headers.items() if KEY in v] == [header]


# ------------------------------------------------------------------ text to speech
async def test_speech_goes_to_generate_content_and_comes_back_as_a_wav_file(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport)
    key = await make_api_key()
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "audio/wav" and resp.headers["x-content-type-options"] == "nosniff"
    assert resp.content[:4] == b"RIFF" and wav_pcm(resp.content) == GEMINI_PCM
    assert int.from_bytes(resp.content[24:28], "little") == 24000  # the rate Gemini's L16 answer named
    sent = fb.requests[-1]
    assert sent["path"] == f"/v1beta/models/{TTS}:generateContent"
    assert sent["body"] == {
        "contents": [{"role": "user", "parts": [{"text": "Have a wonderful day!"}]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}}}},
    }
    _assert_key_only_in(sent, "x-goog-api-key")
    assert resp.headers["x-rmt-routed-backend"] == "gemini" and resp.headers["x-rmt-upstream-model"] == TTS


async def test_a_wav_answer_passes_whole_and_pcm_is_served_raw(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport, gemini_audio="wav")
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, response_format="wav")
    assert resp.status_code == 200 and resp.content == wav_file(GEMINI_PCM)
    resp = await _speak(client, key, auth_header, response_format="pcm")
    assert resp.status_code == 200 and resp.headers["content-type"] == "audio/pcm" and resp.content == GEMINI_PCM
    fb.gemini_audio = "pcm"
    resp = await _speak(client, key, auth_header, response_format="pcm", speed=1)
    assert resp.status_code == 200 and resp.content == GEMINI_PCM


@pytest.mark.parametrize(
    ("voice", "sent"),
    [("alloy", "Kore"), (None, "Kore"), ("", "Kore"), ("puck", "Puck"), ("Zubenelgenubi", "Zubenelgenubi"), ("My-Library-Voice", "My-Library-Voice")],
)
def test_voices_map_onto_gemini_voices(voice, sent):
    assert gemini_voice(voice) == sent


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"response_format": "mp3"}, "return WAV or PCM speech only"),
        ({"stream_format": "sse"}, "cannot stream speech as events"),
        ({"speed": 1.5}, "no speed setting"),
    ],
)
async def test_what_gemini_speech_cannot_do_is_a_400_before_anything_is_sent(client, make_backend, make_api_key, fake_transport, auth_header, fields, message):
    srv, fb = await _gemini(make_backend, fake_transport)
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, **fields)
    assert resp.status_code == 400 and message in resp.json()["error"]["message"], resp.text
    assert fb.requests == []


async def test_gemini_errors_reach_the_client_without_the_key(client, make_backend, make_api_key, fake_transport, auth_header, caplog):
    error = {"error": {"code": 400, "message": f"API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}
    srv, fb = await _gemini(make_backend, fake_transport, status=400, error_body=error)
    key = await make_api_key()
    caplog.set_level(logging.DEBUG)
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 400 and resp.json()["error"]["message"] == "gemini: upstream returned HTTP 400", resp.text
    resp = await _draw(client, key, auth_header)
    assert resp.status_code == 400 and resp.json()["error"]["message"] == "gemini: upstream returned HTTP 400"
    assert KEY not in caplog.text and KEY not in resp.text
    fb.status = 503
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 502 and KEY not in resp.text


async def test_a_refused_or_empty_speech_answer_is_an_error(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport, gemini_audio="blocked")
    key = await make_api_key()
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 400 and "refused to speak this text (SAFETY)" in resp.json()["error"]["message"]
    with pytest.raises(UpstreamError, match="has no audio"):
        gemini_speech_audio("g", {"candidates": [{"content": {"parts": [{"text": "no audio"}]}, "finishReason": "OTHER"}]}, "wav")
    with pytest.raises(UpstreamError, match="not valid base64"):
        gemini_speech_audio("g", {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/wav", "data": "%%%"}}]}}]}, "wav")


async def test_a_speech_answer_with_another_rate_keeps_it(client):
    data = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=16000", "data": base64.b64encode(b"\x01\x00" * 8).decode()}}]}}]}
    kind, body = gemini_speech_audio("g", data, "wav")
    assert kind == "audio/wav" and int.from_bytes(body[24:28], "little") == 16000 and wav_pcm(body) == b"\x01\x00" * 8


async def test_the_extra_body_tunes_speech_but_never_replaces_the_text(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport)
    extra = {"generationConfig": {"speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}}}, "contents": [{"parts": [{"text": "hijacked"}]}]}
    await make_route(public_model_name="narrator", primary_backend_id=srv["id"], primary_upstream_model=f"models/{TTS}", primary_params={"extra_body": extra})
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="narrator")
    assert resp.status_code == 200, resp.text
    sent = fb.requests[-1]
    assert sent["path"] == f"/v1beta/models/{TTS}:generateContent"
    assert sent["body"]["contents"] == [{"role": "user", "parts": [{"text": "Have a wonderful day!"}]}]
    assert sent["body"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Charon"
    assert sent["body"]["generationConfig"]["responseModalities"] == ["AUDIO"]


# ------------------------------------------------------------------ images
async def test_images_go_to_the_openai_compatible_endpoint_with_a_bearer_key(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport)
    key = await make_api_key()
    resp = await _draw(client, key, auth_header, model=f"models/{IMAGER}", n=2, size="1024x1024")
    assert resp.status_code == 404, resp.text  # "models/..." is not a name the server lists: nothing routes it
    resp = await _draw(client, key, auth_header, n=2, size="1024x1024")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"created": 1765700000, "data": [{"b64_json": IMAGE_B64}, {"b64_json": IMAGE_B64}]}
    sent = fb.requests[-1]
    assert sent["path"] == "/v1beta/openai/images/generations"
    assert sent["body"] == {"model": IMAGER, "prompt": "a sheepadoodle in a cape", "response_format": "b64_json", "n": 2, "size": "1024x1024"}
    assert sent["auth"] == f"Bearer {KEY}"
    _assert_key_only_in(sent, "authorization")


async def test_image_edits_are_not_served_so_the_rules_fallback_answers(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport)
    other = fake_transport.add(FakeBackend("painter.local", kind="media"))
    painter = await make_backend("painter", provider_type="openai_compat", base_url="http://painter.local:8000", capabilities=["image"])
    key = await make_api_key()
    form = {"model": IMAGER, "prompt": "add a hat"}
    files = {"image": ("in.png", base64.b64decode(IMAGE_B64), "image/png")}
    resp = await client.post("/v1/images/edits", data=form, files=files, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404 and "do not serve /v1/images/edits" in resp.json()["error"]["message"], resp.text
    await make_route(public_model_name=IMAGER, primary_backend_id=srv["id"], fallback_backend_id=painter["id"], fallback_upstream_model="sdxl", offline_policy="FALLBACK_MODEL")
    resp = await client.post("/v1/images/edits", data=form, files=files, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "painter", resp.text
    assert other.requests[-1]["path"] == "/v1/images/edits" and fb.requests == []


# ------------------------------------------------------------------ what Gemini is offered
def test_the_matrix_offers_gemini_speech_and_images_but_not_transcription_or_video():
    offered = provider_capabilities(ProviderType.GEMINI)
    assert {"chat", "completions", "embeddings", "tts", "image"} <= set(offered)
    assert "stt" not in offered and "video" not in offered
    assert GeminiMediaAdapter.endpoints == frozenset({"audio.speech", "images.generations"})


async def test_chat_to_a_gemini_server_with_media_capabilities_is_unchanged(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _gemini(make_backend, fake_transport)
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={"model": "gemini-2.0-flash", "messages": [{"role": "user", "content": "hi"}]}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.json()["choices"][0]["message"]["content"] == "gemini says hi from gemini.local"
    assert fb.requests[-1]["path"] == "/v1beta/models/gemini-2.0-flash:generateContent"
    _assert_key_only_in(fb.requests[-1], "x-goog-api-key")
    assert json.dumps(fb.requests[-1]["body"]).find("AUDIO") == -1
