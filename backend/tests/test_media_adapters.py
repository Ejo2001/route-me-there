"""The media servers RMT speaks natively: Piper (piper1-gpl HTTP server), whisper.cpp's server and Voicebox (its
OpenAI routes, with its native API for older builds), against fakes that answer like the real servers."""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import select

from app.db.models import BackendServer, ProviderType
from tests.fakes import WAV_CHUNKS, FakeBackend
from tests.test_media_audio import CLIP, _speak, _transcribe
from tests.test_upgrade_no_regression import BACKENDS, _alembic, database_at_0016, sync_url  # noqa: F401 - fixture

WAV = b"".join(WAV_CHUNKS)
VOICES = ["de_DE-thorsten-high", "en_US-lessac-medium"]


async def _server(make_backend, fake_transport, name, provider, port, **fields):
    fake = FakeBackend(f"{name}.local", kind=provider, media_models=list(VOICES) if provider == "piper" else ["whisper-1", "tts-1"])
    fake_transport.add(fake)
    backend = await make_backend(name, base_url=f"http://{name}.local:{port}", provider_type=provider, health_check_path="/health", **fields)
    return backend, fake


# ------------------------------------------------------------------ Piper
async def test_piper_is_added_with_its_voices_and_speech_only(admin_client, make_backend, fake_transport):
    resp = await admin_client.post("/api/admin/backends", json={"name": "bad", "provider_type": "piper", "base_url": "http://bad.local:5000", "capabilities": ["stt"]})
    assert resp.status_code == 422 and "piper servers cannot serve stt" in resp.text
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    assert piper["status"] == "ONLINE" and piper["capabilities"] == ["tts"] and piper["discovered_models"] == VOICES
    created = await admin_client.post("/api/admin/backends", json={"name": "piper2", "provider_type": "piper", "base_url": "http://piper.local:5001"})
    assert created.json()["health_check_path"] == "/health"


async def test_piper_maps_openai_speech_onto_synthesize(client, make_backend, make_api_key, fake_transport, auth_header):
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    key = await make_api_key()
    # The model names a voice (smart auto-routing found it in /voices) and no voice is given: that voice speaks.
    resp = await client.post("/v1/audio/speech", json={"model": "en_US-lessac-medium", "input": "Hello"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.content == WAV and resp.headers["content-type"] == "audio/wav"
    assert fake.requests[-1]["path"] == "/synthesize" and fake.requests[-1]["body"] == {"text": "Hello", "voice": "en_US-lessac-medium"}
    resp = await _speak(client, key, auth_header, model="en_US-lessac-medium", voice="de_DE-thorsten-high", speed=2.0, response_format="wav")
    assert resp.status_code == 200
    # The routed model is the voice: the client's `voice` is ignored (see the next test).
    assert fake.requests[-1]["body"] == {"text": "Hello there", "voice": "en_US-lessac-medium", "length_scale": 0.5}
    await _speak(client, key, auth_header, model="en_US-lessac-medium", speed=0.25)
    assert fake.requests[-1]["body"]["length_scale"] == 4.0


async def test_piper_speaks_the_voice_acls_and_rules_chose_never_the_clients(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    """Piper's voices are its models: a key allowed one voice must not reach another through `voice`, and a rule's
    mapping must hold although OpenAI clients always send a voice (`alloy`, which Piper does not know)."""
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    narrow = await make_api_key("narrow", allowed_models=["en_US-lessac-medium"])
    resp = await _speak(client, narrow, auth_header, model="en_US-lessac-medium", voice="de_DE-thorsten-high", response_format="wav")
    assert resp.status_code == 200 and fake.requests[-1]["body"]["voice"] == "en_US-lessac-medium"
    resp = await _speak(client, narrow, auth_header, model="de_DE-thorsten-high")
    assert resp.status_code == 403 and len(fake.requests) == 1
    await make_route(public_model_name="tts-1", primary_backend_id=piper["id"], primary_upstream_model="de_DE-thorsten-high")
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="tts-1")  # voice="alloy", like every OpenAI client
    assert resp.status_code == 200 and fake.requests[-1]["body"] == {"text": "Hello there", "voice": "de_DE-thorsten-high"}


async def test_piper_refuses_formats_it_cannot_produce_before_sending_anything(client, make_backend, make_api_key, fake_transport, auth_header):
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    key = await make_api_key()
    for extra in ({"response_format": "mp3"}, {"response_format": "opus"}, {"stream_format": "sse"}):
        resp = await _speak(client, key, auth_header, model="en_US-lessac-medium", **extra)
        assert resp.status_code == 400 and "piper" in resp.json()["error"]["message"], resp.text
    assert fake.requests == []


async def test_a_zero_speed_never_reaches_piper(client, make_backend, make_api_key, fake_transport, auth_header):
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    key = await make_api_key()
    for speed in (0, 0.0, -0.5, 5):
        resp = await _speak(client, key, auth_header, model="en_US-lessac-medium", speed=speed)
        assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_speed"
    assert fake.requests == []


async def test_piper_gets_extra_body_but_never_a_replaced_text(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    await make_route(public_model_name="voice", primary_backend_id=piper["id"], primary_upstream_model="en_US-lessac-medium",
                     primary_params={"extra_body": {"noise_scale": 0.4, "text": "hijacked", "sentence_silence": 0.2}})
    key = await make_api_key()
    resp = await client.post("/v1/audio/speech", json={"model": "voice", "input": "Hi"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    assert fake.requests[-1]["body"] == {"text": "Hi", "voice": "en_US-lessac-medium", "noise_scale": 0.4, "sentence_silence": 0.2}


# ------------------------------------------------------------------ whisper.cpp
async def test_whispercpp_has_no_model_list_so_names_are_given_by_hand(client, make_backend, make_api_key, fake_transport, auth_header):
    whisper, fake = await _server(make_backend, fake_transport, "whisper", "whispercpp", 8080, manual_models=["whisper-1"])
    assert whisper["status"] == "ONLINE" and whisper["capabilities"] == ["stt"]
    assert whisper["discovered_models"] == [] and whisper["manual_models"] == ["whisper-1"]
    key = await make_api_key()
    models = (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).json()["data"]
    assert [m["id"] for m in models] == ["whisper-1"]


async def test_whispercpp_inference_gets_the_upload_with_its_own_fields(client, make_backend, make_api_key, fake_transport, auth_header):
    whisper, fake = await _server(make_backend, fake_transport, "whisper", "whispercpp", 8080, manual_models=["whisper-1"])
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, temperature="0.0")
    assert resp.status_code == 200 and resp.json() == {"text": "heard by whisper.local"}
    sent = fake.requests[-1]
    assert sent["path"] == "/inference"
    # model is not a whisper.cpp field; language detection is OpenAI's default (whisper.cpp's own is English)
    assert sent["body"]["fields"] == {"temperature": "0.0", "translate": "false", "language": "auto"}
    assert sent["body"]["files"]["file"]["data"] == CLIP
    resp = await _transcribe(client, key, auth_header, path="/v1/audio/translations", language="sv", response_format="text")
    assert resp.status_code == 200 and resp.text == "heard by whisper.cpp\n" and resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert fake.requests[-1]["body"]["fields"] == {"language": "sv", "response_format": "text", "translate": "true"}


async def test_whispercpp_loading_counts_as_offline_and_speech_is_refused(admin_client, client, make_backend, make_route, make_api_key, fake_transport, auth_header, set_online):
    whisper, fake = await _server(make_backend, fake_transport, "whisper", "whispercpp", 8080, manual_models=["whisper-1"])
    fake.health_status = 503
    probed = await set_online(whisper["id"])
    assert probed["status"] == "OFFLINE" and "not ready" in probed["detail"]
    fake.health_status = 200
    await set_online(whisper["id"])
    await make_route(public_model_name="say", primary_backend_id=whisper["id"])
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="say")
    assert resp.status_code == 400 and "'tts' capability (whisper lacks it)" in resp.json()["error"]["message"]


# ------------------------------------------------------------------ Voicebox
async def test_voicebox_uses_its_openai_routes(client, make_backend, make_api_key, fake_transport, auth_header):
    voicebox, fake = await _server(make_backend, fake_transport, "voicebox", "voicebox", 17493)
    assert voicebox["capabilities"] == ["stt", "tts"] and voicebox["discovered_models"] == ["tts-1", "whisper-1"]
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, voice="Narrator", response_format="mp3")
    assert resp.status_code == 200 and fake.requests[-1]["path"] == "/v1/audio/speech"
    assert fake.requests[-1]["body"] == {"model": "tts-1", "input": "Hello there", "voice": "Narrator", "response_format": "mp3"}
    resp = await _transcribe(client, key, auth_header, language="en")
    assert resp.status_code == 200 and fake.requests[-1]["path"] == "/v1/audio/transcriptions"
    assert fake.requests[-1]["body"]["fields"] == {"model": "whisper-1", "language": "en"}


async def test_an_older_voicebox_falls_back_to_its_native_api(client, make_backend, make_api_key, fake_transport, auth_header):
    voicebox, fake = await _server(make_backend, fake_transport, "voicebox", "voicebox", 17493, manual_models=["tts-1", "whisper-1"])
    fake.missing_paths = {"/v1/audio/speech", "/v1/audio/transcriptions", "/v1/models"}
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, voice="3f1c-profile")
    assert resp.status_code == 200 and resp.content == WAV and resp.headers["content-type"] == "audio/wav"
    assert [r["path"] for r in fake.requests] == ["/v1/audio/speech", "/generate/stream"]
    assert fake.requests[-1]["body"] == {"profile_id": "3f1c-profile", "text": "Hello there"}
    resp = await _transcribe(client, key, auth_header, language="sv", response_format="text", prompt="names")
    assert resp.status_code == 200 and resp.json()["text"] == "heard by voicebox.local"
    sent = fake.requests[-1]
    assert sent["path"] == "/transcribe" and sent["body"]["fields"] == {"language": "sv", "format": "txt"} and sent["body"]["files"]["file"]["data"] == CLIP
    # the native speech route renders WAV only and needs a profile
    for extra in ({"response_format": "mp3", "voice": "p"}, {"voice": ""}):
        resp = await _speak(client, key, auth_header, **extra)
        assert resp.status_code == 400, resp.text


async def test_voicebox_discovery_without_a_model_list(admin_client, make_backend, fake_transport):
    fake = fake_transport.add(FakeBackend("old.local", kind="voicebox", missing_paths={"/v1/models"}))
    backend = await make_backend("old", base_url="http://old.local:17493", provider_type="voicebox", health_check_path="/health")
    assert backend["status"] == "ONLINE" and backend["discovered_models"] == []
    resp = await admin_client.post(f"/api/admin/backends/{backend['id']}/discover")
    assert resp.status_code == 200 and resp.json()["models"] == []


async def test_a_downloading_voicebox_model_fails_over(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    voicebox, fake = await _server(make_backend, fake_transport, "voicebox", "voicebox", 17493)
    fake.missing_paths, fake.busy = {"/v1/audio/transcriptions"}, True
    backup, fb = await _server(make_backend, fake_transport, "backup", "voicebox", 17494)
    await make_route(public_model_name="ears", primary_backend_id=voicebox["id"], fallback_backend_id=backup["id"], offline_policy="FALLBACK_MODEL")
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, model="ears")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "backup"
    assert [r["path"] for r in fake.requests] == ["/v1/audio/transcriptions", "/transcribe"]


async def test_other_errors_never_reach_the_native_api(client, make_backend, make_api_key, fake_transport, auth_header):
    voicebox, fake = await _server(make_backend, fake_transport, "voicebox", "voicebox", 17493)
    fake.status = 500
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, voice="p")
    assert resp.status_code == 502 and [r["path"] for r in fake.requests] == ["/v1/audio/speech"]


# ------------------------------------------------------------------ storage
def test_the_new_provider_types_fit_a_1_1_0_database(database_at_0016):
    """ProviderType is a VARCHAR(32) without a CHECK constraint (native_enum=False): new values need no migration."""
    from alembic import command

    engine = sa.create_engine(sync_url(database_at_0016))
    with engine.begin() as conn:
        for offset, provider in enumerate(("piper", "voicebox", "whispercpp"), start=1):
            conn.execute(sa.text(
                "INSERT INTO backend_servers (id, name, provider_type, base_url, health_check_path, status, wol_enabled, broadcast_ip, wol_port, "
                "wol_timeout_seconds, created_at, updated_at) VALUES (:id, :name, :provider, 'http://m.local', '/health', 'OFFLINE', 0, "
                "'255.255.255.255', 9, 60, '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
            ), {"id": len(BACKENDS) + offset, "name": f"media-{provider}", "provider": provider})
    command.upgrade(_alembic(database_at_0016), "head")
    with sa.orm.Session(engine) as session:
        rows = {b.name: b for b in session.execute(select(BackendServer).where(BackendServer.name.like("media-%"))).scalars()}
        assert {b.provider_type for b in rows.values()} == {ProviderType.PIPER, ProviderType.VOICEBOX, ProviderType.WHISPERCPP}
        assert rows["media-piper"].effective_capabilities == ("tts",) and rows["media-whispercpp"].effective_capabilities == ("stt",)
        assert rows["media-voicebox"].effective_capabilities == ("stt", "tts")
    engine.dispose()
