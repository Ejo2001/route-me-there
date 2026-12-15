"""Backend capabilities: storage and validation, and the engine only ever sending a server what it serves, in every
routing mode (primary / fallback, race, group, load balancer, the "*" catch-all and smart auto-routing).

Media endpoints come with their own tests; here an embeddings-only server stands in for "a server that lacks the
endpoint's capability", which exercises exactly the same filters."""
from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.db.models import BackendServer, GatewaySettings
from app.db.schema_sync import sync_schema
from app.services.bootstrap import load_gateway_state
from app.services.endpoints import ENDPOINTS, MEDIA_ENDPOINTS, TEXT_ENDPOINTS, capability_of, path_of
from tests.fakes import FakeBackend

CHAT = [{"role": "user", "content": "hi"}]


async def _server(make_backend, fake_transport, name, **fields):
    fake = fake_transport.add(FakeBackend(f"{name}.local"))
    backend = await make_backend(name, base_url=f"http://{name}.local:8080", **fields)
    assert backend["status"] == "ONLINE", backend
    return backend, fake


async def _chat(client, key, auth_header, model):
    return await client.post("/v1/chat/completions", json={"model": model, "messages": CHAT}, headers=auth_header(key["raw_key"]))


async def _embed(client, key, auth_header, model):
    return await client.post("/v1/embeddings", json={"model": model, "input": "x"}, headers=auth_header(key["raw_key"]))


# ------------------------------------------------------------------ the endpoint table
def test_every_endpoint_names_its_capability():
    assert {capability_of(e) for e in TEXT_ENDPOINTS} == {"chat", "completions", "embeddings"}
    assert {capability_of(e) for e in MEDIA_ENDPOINTS} == {"stt", "tts", "image", "video"}
    assert capability_of("audio.translations") == "stt" and path_of("audio.speech") == "/v1/audio/speech"
    assert all(spec.path.startswith("/v1/") for spec in ENDPOINTS.values())


# ------------------------------------------------------------------ storage and validation
async def test_capabilities_default_to_the_provider_and_are_stored_canonically(app, admin_client, make_backend, fake_transport):
    plain, _ = await _server(make_backend, fake_transport, "plain")
    assert plain["capabilities"] == ["chat", "completions", "embeddings"] and plain["manual_models"] is None
    tuned, _ = await _server(make_backend, fake_transport, "tuned", provider_type="openai_compat", capabilities=["tts", "stt", "stt", "chat"], manual_models=[" whisper-1 ", "", "whisper-1", "tts-1"])
    assert tuned["capabilities"] == ["chat", "stt", "tts"] and tuned["manual_models"] == ["whisper-1", "tts-1"]
    async with app.state.db.session_factory() as session:
        rows = {b.name: b for b in (await session.execute(select(BackendServer))).scalars()}
    assert rows["plain"].capabilities is None and rows["plain"].manual_models is None  # nothing stored: the default
    assert rows["tuned"].capabilities == ["chat", "stt", "tts"]

    resp = await admin_client.put(f"/api/admin/backends/{tuned['id']}", json={"capabilities": None, "manual_models": []})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat", "completions", "embeddings"] and resp.json()["manual_models"] is None
    resp = await admin_client.put(f"/api/admin/backends/{tuned['id']}", json={"name": "renamed"})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat", "completions", "embeddings"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"capabilities": []}, "at least one capability"),
        ({"capabilities": ["chat", "telepathy"]}, "unknown capability telepathy"),
        ({"capabilities": "chat"}, "list of names"),
        ({"provider_type": "anthropic", "capabilities": ["chat", "stt"]}, "anthropic servers cannot serve stt"),
        ({"manual_models": ["x" * 256]}, "at most 255"),
        ({"manual_models": [f"m{i}" for i in range(201)]}, "at most 200"),
    ],
)
async def test_invalid_capabilities_and_manual_models_are_rejected(admin_client, fields, message):
    resp = await admin_client.post("/api/admin/backends", json={"name": "bad", "provider_type": "llamacpp", "base_url": "http://bad.local:8080", **fields})
    assert resp.status_code == 422 and message in resp.text, resp.text


async def test_changing_the_provider_checks_the_stored_capabilities(admin_client, make_backend, fake_transport):
    backend, _ = await _server(make_backend, fake_transport, "mixed", provider_type="openai_compat", capabilities=["chat", "image"])
    resp = await admin_client.put(f"/api/admin/backends/{backend['id']}", json={"provider_type": "gemini", "base_url": "http://mixed.local:8080"})
    assert resp.status_code == 422 and "gemini servers cannot serve image" in resp.text
    resp = await admin_client.put(f"/api/admin/backends/{backend['id']}", json={"provider_type": "gemini", "capabilities": ["chat"]})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat"]


def test_schema_sync_adds_the_capability_columns(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE backend_servers (id INTEGER PRIMARY KEY, name VARCHAR)"))
        conn.execute(sa.text("INSERT INTO backend_servers VALUES (1, 'old')"))
        sync_schema(conn)
        sync_schema(conn)  # idempotent
        assert {"capabilities", "manual_models"} <= {c["name"] for c in sa.inspect(conn).get_columns("backend_servers")}
        assert conn.execute(sa.text("SELECT capabilities, manual_models FROM backend_servers")).one() == (None, None)


# ------------------------------------------------------------------ routing
async def test_primary_without_the_capability_is_skipped_for_the_fallback(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    embedder, fe = await _server(make_backend, fake_transport, "embedder", capabilities=["embeddings"])
    chatter, fc = await _server(make_backend, fake_transport, "chatter")
    await make_route(public_model_name="m", primary_backend_id=embedder["id"], fallback_backend_id=chatter["id"], offline_policy="FAIL_IMMEDIATELY")
    key = await make_api_key()
    events()
    resp = await _chat(client, key, auth_header, "m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "chatter" and resp.headers["x-rmt-routing-mode"] == "fallback"
    assert not fe.requests and len(fc.requests) == 1
    fallback = next(e for e in events() if e["type"] == "FALLBACK")
    assert fallback["reason"] == "primary lacks the 'chat' capability"
    resp = await _embed(client, key, auth_header, "m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "embedder"


async def test_a_fallback_without_the_capability_is_never_used(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    chatter, fc = await _server(make_backend, fake_transport, "chatter", )
    embedder, fe = await _server(make_backend, fake_transport, "embedder", capabilities=["embeddings"])
    await make_route(public_model_name="m", primary_backend_id=chatter["id"], fallback_backend_id=embedder["id"], offline_policy="FALLBACK_MODEL")
    fc.status = 500
    key = await make_api_key()
    resp = await _chat(client, key, auth_header, "m")
    assert resp.status_code == 502 and not fe.requests


async def test_a_rule_none_of_whose_servers_has_the_capability_is_a_clear_400(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _server(make_backend, fake_transport, "embed-a", capabilities=["embeddings"])
    b, fb = await _server(make_backend, fake_transport, "embed-b", capabilities=["embeddings"])
    await make_route(public_model_name="m", primary_backend_id=a["id"], fallback_backend_id=b["id"], offline_policy="FALLBACK_MODEL")
    await make_route(public_model_name="r", routing_mode="RACE_FASTEST", race_targets=[{"backend_id": a["id"], "upstream_model_name": "x"}, {"backend_id": b["id"], "upstream_model_name": "x"}])
    key = await make_api_key()
    for model in ("m", "r"):
        resp = await _chat(client, key, auth_header, model)
        error = resp.json()["error"]
        assert resp.status_code == 400 and error["code"] == "capability_not_supported", resp.text
        assert f"rule '{model}'" in error["message"] and "/v1/chat/completions" in error["message"] and "'chat' capability" in error["message"]
        assert "embed-a, embed-b lack it" in error["message"]
    assert not fa.requests and not fb.requests


@pytest.mark.parametrize("mode", ["RACE_FASTEST", "LOAD_BALANCE", "BALANCER"])
async def test_members_without_the_capability_are_left_out(mode, client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    # The embeddings-only member is the faster, less loaded one: without the filter it would be picked (or raced).
    fast, ff = await _server(make_backend, fake_transport, "fast-embedder", capabilities=["embeddings"])
    slow, fs = await _server(make_backend, fake_transport, "slow-chatter")
    fs.ttfb = 0.05
    await make_route(public_model_name="m", routing_mode=mode, race_targets=[{"backend_id": fast["id"], "upstream_model_name": "x"}, {"backend_id": slow["id"], "upstream_model_name": "x"}])
    key = await make_api_key()
    events()
    resp = await _chat(client, key, auth_header, "m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "slow-chatter"
    assert not ff.requests
    seen = events()
    assert not any(e["type"] == "RACE_STARTED" for e in seen)
    assert all(e.get("backend_id") != fast["id"] for e in seen if e["type"] == "ROUTE_DECISION")
    for selected in (e for e in seen if e["type"] == "GROUP_SELECTED"):
        assert [c["backend"] for c in selected["candidates"]] == ["slow-chatter"]
    resp = await _embed(client, key, auth_header, "m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] in ("fast-embedder", "slow-chatter")


async def test_a_catch_all_without_the_capability_gives_way_to_smart_auto_routing(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    embedder, fe = await _server(make_backend, fake_transport, "embedder", capabilities=["embeddings"])
    chatter, fc = await _server(make_backend, fake_transport, "chatter")
    await make_route(public_model_name="*", primary_backend_id=embedder["id"])
    key = await make_api_key()
    # chatter reported model-a: the catch-all cannot chat, so the auto-pool answers.
    resp = await _chat(client, key, auth_header, "model-a")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "chatter" and resp.headers["x-rmt-routing-mode"] == "auto"
    # It still catches what it can serve.
    resp = await _embed(client, key, auth_header, "anything")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "embedder"
    # Strict mode: there is no auto-pool to give way to, so the catch-all's capability is the answer.
    async with app.state.db.session_factory() as session:
        (await session.get(GatewaySettings, 1)).smart_auto_routing_enabled = False
        await session.commit()
    await load_gateway_state(app)
    resp = await _chat(client, key, auth_header, "model-a")
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "capability_not_supported" and "rule '*'" in resp.text


async def test_the_auto_pool_skips_servers_without_the_capability(client, make_backend, make_api_key, fake_transport, auth_header):
    embedder, fe = await _server(make_backend, fake_transport, "embedder", capabilities=["embeddings"])
    key = await make_api_key()
    resp = await _chat(client, key, auth_header, "model-a")
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "capability_not_supported"
    assert "The servers hosting 'model-a' cannot serve /v1/chat/completions: none has the 'chat' capability." == resp.json()["error"]["message"]
    resp = await _embed(client, key, auth_header, "model-a")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "embedder"
    chatter, fc = await _server(make_backend, fake_transport, "chatter")
    resp = await _chat(client, key, auth_header, "model-a")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "chatter" and not any(r["path"].endswith("/chat/completions") for r in fe.requests)


async def test_manual_models_are_routed_and_listed(client, make_backend, make_api_key, fake_transport, auth_header, admin_client):
    backend, fake = await _server(make_backend, fake_transport, "listed", manual_models=["hand-made", "model-a"])
    key = await make_api_key()
    models = (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).json()["data"]
    assert [m["id"] for m in models] == ["hand-made", "model-a", "model-b"]  # model-a once: discovered and hand-listed
    resp = await _chat(client, key, auth_header, "hand-made")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "listed" and fake.requests[-1]["body"]["model"] == "hand-made"
    assert "hand-made" in (await admin_client.get("/api/admin/backends/models/all")).json()
