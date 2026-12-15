"""A rule's "Applies to" (`ModelRoute.applies_to`, migration 0019): storage, the API (absent while NULL, kept when an
update leaves it out), and the engine: a rule only matches the endpoint kinds it applies to; everything else for its
name goes on to the "*" rule / smart auto-routing, with a clear 400 when nothing else routes it. NULL = every endpoint,
exactly as before (also proved by test_upgrade_no_regression)."""
from __future__ import annotations

import sqlalchemy as sa

from app.db.models import GatewaySettings
from app.db.schema_sync import apply_0019
from app.services.bootstrap import load_gateway_state
from tests.fakes import AUDIO_CHUNKS, FakeBackend

CHAT = [{"role": "user", "content": "hi"}]


async def _servers(make_backend, fake_transport):
    fl = fake_transport.add(FakeBackend("llm.local"))
    llm = await make_backend("llm", base_url="http://llm.local:8080", manual_models=["assistant"])
    fv = fake_transport.add(FakeBackend("voice.local", kind="media", media_models=["kokoro"]))
    voice = await make_backend("voice", provider_type="openai_compat", base_url="http://voice.local:8000", capabilities=["tts"])
    return (llm, fl), (voice, fv)


def _speak(client, key, auth_header, model="assistant"):
    return client.post("/v1/audio/speech", json={"model": model, "input": "Hello", "voice": "alloy"}, headers=auth_header(key["raw_key"]))


def _chat(client, key, auth_header, model="assistant"):
    return client.post("/v1/chat/completions", json={"model": model, "messages": CHAT}, headers=auth_header(key["raw_key"]))


async def test_the_scope_is_stored_returned_only_when_set_and_kept_by_updates_that_leave_it_out(admin_client, make_backend, make_route, fake_transport):
    (llm, _), (voice, _) = await _servers(make_backend, fake_transport)
    plain = await make_route(public_model_name="plain", primary_backend_id=llm["id"])
    assert "applies_to" not in plain  # a rule for every endpoint looks exactly as it always did
    rule = await make_route(public_model_name="assistant", primary_backend_id=voice["id"], primary_upstream_model="kokoro", applies_to=["tts"])
    assert rule["applies_to"] == ["tts"]
    body = {"public_model_name": "assistant", "primary_backend_id": voice["id"], "primary_upstream_model": "kokoro"}
    resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json=body)  # an older client: no applies_to
    assert resp.status_code == 200 and resp.json()["applies_to"] == ["tts"]
    resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json={**body, "applies_to": ["completions", "chat", "chat"]})
    assert resp.json()["applies_to"] == ["chat", "completions"]  # canonical
    resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json={**body, "applies_to": None})
    assert resp.status_code == 200 and "applies_to" not in resp.json()
    every = ["chat", "completions", "embeddings", "classify", "stt", "tts", "image", "video"]
    resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json={**body, "applies_to": every})
    assert "applies_to" not in resp.json()  # everything = every endpoint = NULL
    for bad, message in (([], "at least one capability"), (["chat", "telepathy"], "unknown capability telepathy"), ("tts", "list of names")):
        resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json={**body, "applies_to": bad})
        assert resp.status_code == 422 and message in resp.text, resp.text
    listed = {r["public_model_name"]: r for r in (await admin_client.get("/api/admin/routes")).json()}
    assert "applies_to" not in listed["plain"] and "applies_to" not in listed["assistant"]


async def test_a_scoped_rule_routes_its_kind_and_leaves_the_rest_to_auto_routing(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    (llm, fl), (voice, fv) = await _servers(make_backend, fake_transport)
    await make_route(public_model_name="assistant", primary_backend_id=voice["id"], primary_upstream_model="kokoro", applies_to=["tts"])
    key = await make_api_key()
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200 and resp.content == b"".join(AUDIO_CHUNKS) and resp.headers["x-rmt-routing-mode"] == "primary"
    assert fv.requests[-1]["body"]["model"] == "kokoro"
    # the same name for chat is not this rule's: the auto-pool sends it to the server that lists it
    resp = await _chat(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm" and resp.headers["x-rmt-routing-mode"] == "auto"
    assert fl.requests[-1]["path"] == "/v1/chat/completions"


async def test_nothing_else_routing_it_is_a_clear_400_in_every_mode(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    (llm, fl), (voice, fv) = await _servers(make_backend, fake_transport)
    await make_route(public_model_name="narrator", primary_backend_id=voice["id"], primary_upstream_model="kokoro", applies_to=["tts"])
    key = await make_api_key()
    resp = await _chat(client, key, auth_header, model="narrator")
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "capability_not_supported", resp.text
    assert resp.json()["error"]["message"] == "Rule 'narrator' applies only to text to speech requests, and nothing else routes /v1/chat/completions for 'narrator'."
    async with app.state.db.session_factory() as session:
        (await session.get(GatewaySettings, 1)).smart_auto_routing_enabled = False
        await session.commit()
    await load_gateway_state(app)
    resp = await _chat(client, key, auth_header, model="narrator")
    assert resp.status_code == 400 and "applies only to text to speech" in resp.json()["error"]["message"]
    resp = await _chat(client, key, auth_header, model="unknown")  # strict mode without any rule: as before
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "model_not_routed"
    assert (await _speak(client, key, auth_header, model="narrator")).status_code == 200


async def test_a_scoped_catch_all_only_catches_its_kind(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    (llm, fl), (voice, fv) = await _servers(make_backend, fake_transport)
    await make_route(public_model_name="*", primary_backend_id=voice["id"], primary_upstream_model="kokoro", applies_to=["tts"])
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="any-voice-name")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "voice"
    resp = await _chat(client, key, auth_header, model="model-a")  # chat is not the catch-all's: smart auto-routing
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm"


async def test_a_draft_tested_with_another_kind_says_so(admin_client, make_backend, fake_transport):
    (llm, fl), (voice, fv) = await _servers(make_backend, fake_transport)
    draft = {"public_model_name": "assistant", "primary_backend_id": voice["id"], "primary_upstream_model": "kokoro", "applies_to": ["tts"]}
    resp = await admin_client.post("/api/admin/routes/test", json={"model": "assistant", "route": draft})
    result = [line for line in resp.text.split("\n") if line.startswith("data:")][-1]
    assert "applies only to text to speech requests, not /v1/chat/completions" in result and '"status_code": 400' in result
    resp = await admin_client.post("/api/admin/routes/test", json={"model": "assistant", "mode": "tts", "prompt": "Hi", "route": draft})
    assert '"status_code": 200' in [line for line in resp.text.split("\n") if line.startswith("data:")][-1]


def test_schema_sync_adds_the_column_once(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE model_routes (id INTEGER PRIMARY KEY, public_model_name VARCHAR(255))"))
        conn.execute(sa.text("INSERT INTO model_routes (public_model_name) VALUES ('old')"))
        apply_0019(conn)
        apply_0019(conn)
        assert "applies_to" in {c["name"] for c in sa.inspect(conn).get_columns("model_routes")}
        assert conn.execute(sa.text("SELECT applies_to FROM model_routes")).scalar_one() is None
    engine.dispose()
