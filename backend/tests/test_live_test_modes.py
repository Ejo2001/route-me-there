"""The live simulator's modes (POST /api/admin/routes/test `mode`, POST /api/admin/routes/test/transcribe): each goes
through the real /v1 endpoint's routing, answers with the same SSE stream as chat plus what the mode returns (labels,
audio, an image, a transcript), keeps the chat test's permissions, never fetches an image URL a server hands out, and
never leaves its content in the request log, whatever chat logging says."""
from __future__ import annotations

import base64
import json

import httpx
import pytest
from sqlalchemy import select

from app.db.models import GatewaySettings, RequestLog
from app.services.bootstrap import load_gateway_state
from tests.fakes import AUDIO_CHUNKS, IMAGE_B64, FakeBackend

CLIP = b"RIFF" + bytes(range(64)) * 32 + b"WAVE"


def _sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        out.append((lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))))
    return out


def _result(resp) -> dict:
    assert resp.status_code == 200, resp.text
    events = _sse(resp.text)
    assert events[-1][0] == "result"
    return events[-1][1]


async def _media(make_backend, fake_transport, name="speaches", capabilities=("stt", "tts", "image"), **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind="media", **fake))
    backend = await make_backend(name, provider_type="openai_compat", base_url=f"http://{name}.local:8000", capabilities=list(capabilities))
    return backend, fb


async def _logging_on(app) -> None:
    async with app.state.db.session_factory() as session:
        (await session.get(GatewaySettings, 1)).log_chat_content = True
        await session.commit()
    await load_gateway_state(app)


async def _logs(app) -> list[RequestLog]:
    async with app.state.db.session_factory() as session:
        return list((await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars())


async def test_classify_mode_returns_the_labels(app, admin_client, make_backend, fake_transport):
    fb = fake_transport.add(FakeBackend("cls.local"))
    await make_backend("cls", provider_type="vllm", base_url="http://cls.local:8000", health_check_path="/health", capabilities=["classify"])
    await _logging_on(app)
    resp = await admin_client.post("/api/admin/routes/test", json={"model": "model-a", "mode": "classify", "prompt": "this is bad"})
    result = _result(resp)
    assert result["status_code"] == 200 and result["endpoint"] == "classify" and result["backend"] == "cls"
    assert result["classification"] == [{"index": 0, "label": "negative", "probs": [0.9, 0.1], "num_classes": 2}]
    assert fb.requests[-1]["path"] == "/classify" and fb.requests[-1]["body"]["input"] == "this is bad"
    route_types = [data["type"] for name, data in _sse(resp.text) if name == "route"]
    assert route_types[0] == "REQUEST_STARTED" and "REQUEST_COMPLETED" in route_types
    [log] = await _logs(app)
    assert log.endpoint == "classify" and log.request_content is None and log.response_content is None  # never stored


async def test_tts_mode_returns_the_audio(app, admin_client, make_backend, fake_transport):
    srv, fb = await _media(make_backend, fake_transport)
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "Hello there", "voice": "nova"}))
    assert result["status_code"] == 200 and result["audio"]["content_type"] == "audio/mpeg"
    assert base64.b64decode(result["audio"]["b64"]) == b"".join(AUDIO_CHUNKS) and result["audio"]["bytes"] == len(b"".join(AUDIO_CHUNKS))
    assert fb.requests[-1]["body"] == {"model": "tts-1", "input": "Hello there", "voice": "nova"}
    _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "Hi"}))
    assert fb.requests[-1]["body"]["voice"] == "alloy"  # OpenAI-shaped servers need one


async def test_image_mode_returns_inline_images_only(admin_client, make_backend, fake_transport):
    srv, fb = await _media(make_backend, fake_transport)
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "image", "prompt": "a cat"}))
    assert result["image"] == {"content_type": "image/png", "b64": IMAGE_B64, "count": 1}
    assert fb.requests[-1]["body"] == {"model": "tts-1", "prompt": "a cat", "n": 1, "response_format": "b64_json"}
    # a server answering with a URL: the test never fetches it and never hands it to the browser
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "image", "prompt": "a cat", "b64": False}))
    assert result["image"] == {"url_withheld": True, "count": 1} and "files/image.png" not in json.dumps(result)
    assert "response_format" not in fb.requests[-1]["body"]
    assert not any(r.get("method") == "GET" and "image" in r.get("path", "") for r in fb.requests)


async def test_image_mode_refuses_what_is_not_an_image(admin_client, make_backend, fake_transport):
    srv, fb = await _media(make_backend, fake_transport, json_body={"data": [{"b64_json": base64.b64encode(b"<svg onload=alert(1)>").decode()}]})
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "image", "prompt": "x"}))
    assert "image" not in result and "not a PNG, JPEG, GIF or WebP" in result["error"]


async def test_transcribe_mode_uploads_the_file_and_never_forwards_the_draft(app, admin_client, make_backend, fake_transport):
    srv, fb = await _media(make_backend, fake_transport)
    await _logging_on(app)
    draft = {"public_model_name": "stt", "primary_backend_id": srv["id"], "primary_upstream_model": "whisper-1"}
    resp = await admin_client.post(
        "/api/admin/routes/test/transcribe", data={"model": "stt", "language": "sv", "route": json.dumps(draft)},
        files={"file": ("clip.wav", CLIP, "audio/wav")},
    )
    result = _result(resp)
    assert result["transcript"] == "heard by speaches.local" and result["endpoint"] == "audio.transcriptions"
    sent = fb.requests[-1]
    assert sent["path"] == "/v1/audio/transcriptions" and sent["body"]["fields"] == {"model": "whisper-1", "language": "sv"}
    assert sent["body"]["files"]["file"]["data"] == CLIP
    [log] = await _logs(app)
    assert log.request_content is None and log.response_content is None


@pytest.mark.parametrize(
    ("data", "files", "status", "message"),
    [
        ({"language": "sv"}, {"file": ("a.wav", b"x", "audio/wav")}, 422, "Name the model"),
        ({"model": "stt"}, None, 422, "Attach the audio file"),
        ({"model": "stt", "route": "{not json"}, {"file": ("a.wav", b"x", "audio/wav")}, 422, "not a valid rule"),
    ],
)
async def test_transcribe_mode_checks_its_upload(admin_client, data, files, status, message):
    resp = await admin_client.post("/api/admin/routes/test/transcribe", data=data, files=files or {"other": ("a.txt", b"x", "text/plain")})
    assert resp.status_code == status and message in resp.text, resp.text


async def test_transcribe_mode_respects_the_upload_cap(app, admin_client):
    app.state.settings.max_upload_mb = 1
    resp = await admin_client.post("/api/admin/routes/test/transcribe", data={"model": "stt"}, files={"file": ("a.wav", b"\0" * (1024 * 1024 + 10), "audio/wav")})
    assert resp.status_code == 413


async def test_every_mode_keeps_the_chat_tests_permissions(app, client, admin_client, make_backend, fake_transport):
    srv, fb = await _media(make_backend, fake_transport)
    created = await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bob-password-1", "role": "user", "allowed_models": ["tts-1"]})
    assert created.status_code == 201, created.text
    await admin_client.post("/api/auth/logout")
    assert (await client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "x"})).status_code == 401
    assert (await client.post("/api/auth/login", json={"username": "bob", "password": "bob-password-1"})).status_code == 200
    assert (await client.post("/api/admin/routes/test", json={"model": "whisper-1", "mode": "tts", "prompt": "x"})).status_code == 403
    draft = {"public_model_name": "tts-1", "primary_backend_id": srv["id"]}
    assert (await client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "x", "route": draft})).status_code == 403
    files = {"file": ("a.wav", CLIP, "audio/wav")}
    assert (await client.post("/api/admin/routes/test/transcribe", data={"model": "whisper-1"}, files=files)).status_code == 403
    assert (await client.post("/api/admin/routes/test/transcribe", data={"model": "tts-1", "route": json.dumps(draft)}, files=files)).status_code == 403
    assert (await client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "x"})).status_code == 200
    assert (await client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "video", "prompt": "x"})).status_code == 422


async def test_a_failing_mode_still_answers_with_a_result(admin_client, make_backend, fake_transport):
    srv, fb = await _media(make_backend, fake_transport, status=500)
    result = _result(await admin_client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "x"}))
    assert result["status_code"] == 502 and "audio" not in result and result["error"]


async def test_the_test_routes_are_not_on_the_inference_port(app, make_backend, fake_transport):
    from app.services.ports import InferenceApp

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        assert (await api.post("/api/admin/routes/test/transcribe", data={"model": "x"})).status_code == 404
