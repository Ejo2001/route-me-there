"""Out-of-the-box gateway defaults, requested-model emulation, requested vs. upstream model in events and logs,
prompt / completion / total token breakdowns, client IP tracking, revoke = delete, flow workspaces and the
visual builder's live "Test Request" simulator."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import ApiKey, RequestLog
from app.db.schema_sync import sync_schema
from app.services.alias import ADMIN_PORT_V1_DISABLED
from app.services.ports import InferenceApp
from app.services.router_engine import _emulate_model_line
from tests.fakes import FakeBackend, default_chunks

REQUESTED = "bonsai-2:27b"
UPSTREAM = "gemma4:e4b"
CHAT = {"model": REQUESTED, "messages": [{"role": "user", "content": "Hello there"}]}


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


async def _remapped(make_backend, make_route, set_online, fake_transport, **route):
    """One server ("gpu-node-1") and a rule mapping bonsai-2:27b -> gemma4:e4b on it."""
    fb = fake_transport.add(FakeBackend("backend-node-1.local", chunks=default_chunks(model=UPSTREAM, n=3, with_usage=True)))
    backend = await make_backend("gpu-node-1", base_url="http://backend-node-1.local:8080")
    await set_online(backend["id"])
    rule = await make_route(public_model_name=REQUESTED, primary_backend_id=backend["id"], primary_upstream_model=UPSTREAM, **route)
    return fb, backend, rule


def _sse_objects(text: str) -> list[dict]:
    return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:") and line[5:].strip() != "[DONE]"]


def _sse_events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        out.append((lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))))
    return out


# ------------------------------------------------------------------ defaults
@pytest.mark.gateway_defaults
async def test_out_of_the_box_defaults(app, client, admin_client, make_backend, set_online, fake_transport):
    body = (await admin_client.get("/api/admin/gateway")).json()
    assert body["allow_v1_on_admin_port"] is False and body["require_api_keys"] is False
    assert body["emulate_requested_model"] is True and body["log_chat_content"] is False
    fake_transport.add(FakeBackend("a.local"))
    await set_online((await make_backend("a", base_url="http://a.local:8080"))["id"])
    # /v1 is not served on the admin port, only on the dedicated inference port, and needs no API key there
    blocked = await client.post("/v1/chat/completions", json={"model": "model-a", "messages": []})
    assert blocked.status_code == 404 and blocked.json() == ADMIN_PORT_V1_DISABLED
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        assert (await api.post("/v1/chat/completions", json={"model": "model-a", "messages": []})).status_code == 200
        assert (await api.get("/v1/models")).status_code == 200
    updated = await admin_client.put("/api/admin/gateway", json={"emulate_requested_model": False})
    assert updated.json()["emulate_requested_model"] is False and app.state.gateway.emulate_requested_model is False


@pytest.mark.gateway_defaults
async def test_admin_port_keeps_serving_v1_without_a_dedicated_inference_listener(app, client, monkeypatch):
    monkeypatch.setenv("API_PORT", "0")
    app.state.settings = Settings()
    try:
        assert app.state.settings.effective_api_port is None
        assert (await client.get("/v1/models")).status_code == 200
    finally:
        monkeypatch.undo()


async def test_schema_sync_upgrades_a_pre_0005_database(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE gateway_settings (id INTEGER PRIMARY KEY, name VARCHAR, allow_v1_on_admin_port BOOLEAN NOT NULL, require_api_keys BOOLEAN NOT NULL)"))
        conn.execute(sa.text("INSERT INTO gateway_settings VALUES (1, 'RMT Gateway', 1, 1)"))
        conn.execute(sa.text("CREATE TABLE api_keys (id INTEGER PRIMARY KEY, name VARCHAR)"))
        conn.execute(sa.text("INSERT INTO api_keys VALUES (1, 'old')"))
        conn.execute(sa.text("CREATE TABLE request_logs (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE model_routes (id INTEGER PRIMARY KEY, public_model_name VARCHAR)"))
        conn.execute(sa.text("INSERT INTO model_routes VALUES (1, 'm')"))
        sync_schema(conn)
        sync_schema(conn)  # idempotent
        row = conn.execute(sa.text("SELECT allow_v1_on_admin_port, require_api_keys, emulate_requested_model FROM gateway_settings")).one()
        # /v1 on the admin port flips off; the admin's API key requirement is never loosened by an upgrade
        assert tuple(bool(v) for v in row) == (False, True, True)
        conn.execute(sa.text("UPDATE gateway_settings SET allow_v1_on_admin_port = 1"))
        sync_schema(conn)  # a later opt-in by the admin survives restarts
        assert bool(conn.execute(sa.text("SELECT allow_v1_on_admin_port FROM gateway_settings")).scalar_one()) is True
        assert conn.execute(sa.text("SELECT workspace FROM model_routes")).scalar_one() == "Default"
        assert json.loads(conn.execute(sa.text("SELECT recent_ips FROM api_keys")).scalar_one()) == []
        assert {"upstream_model", "client_ip"} <= {c["name"] for c in sa.inspect(conn).get_columns("request_logs")}
        assert bool(conn.execute(sa.text("SELECT kiosk_auto_fit FROM gateway_settings")).scalar_one()) is True
        assert conn.execute(sa.text("SELECT topology_max_lanes FROM gateway_settings")).scalar_one() == 5
        assert bool(conn.execute(sa.text("SELECT kiosk_show_tags FROM gateway_settings")).scalar_one()) is False
        assert bool(conn.execute(sa.text("SELECT kiosk_show_hardware FROM gateway_settings")).scalar_one()) is False


def test_schema_sync_turns_hidden_kiosk_users_into_shown_users(tmp_path):
    """0010: the old "hide specific users" list becomes the "show specific users" list (same people on screen)."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR)"))
        conn.execute(sa.text("INSERT INTO users VALUES (1, 'admin'), (2, 'bob'), (3, 'alice')"))
        conn.execute(sa.text("CREATE TABLE gateway_settings (id INTEGER PRIMARY KEY, name VARCHAR, allow_v1_on_admin_port BOOLEAN NOT NULL, require_api_keys BOOLEAN NOT NULL, kiosk_hidden_users JSON NOT NULL DEFAULT '[]')"))
        conn.execute(sa.text("INSERT INTO gateway_settings VALUES (1, 'RMT Gateway', 0, 0, '[2]')"))
        sync_schema(conn)
        assert json.loads(conn.execute(sa.text("SELECT kiosk_shown_users FROM gateway_settings")).scalar_one()) == [1, 3]
        conn.execute(sa.text("UPDATE gateway_settings SET kiosk_shown_users = '[1]'"))
        sync_schema(conn)  # idempotent: the admin's later choice is kept
        assert json.loads(conn.execute(sa.text("SELECT kiosk_shown_users FROM gateway_settings")).scalar_one()) == [1]


# ------------------------------------------------------------------ requested-model emulation
def test_emulate_model_line_only_touches_the_model_field():
    line = b'data: {"id":"c1","model":"gemma4:e4b","choices":[{"delta":{"content":"the \\"model\\" is"}}]}'
    out = json.loads(_emulate_model_line(line, REQUESTED)[5:])
    assert out["model"] == REQUESTED and out["choices"][0]["delta"]["content"] == 'the "model" is' and out["id"] == "c1"
    same = b'data: {"model": "bonsai-2:27b", "x": 1}'
    assert _emulate_model_line(same, REQUESTED) is same
    for untouched in (b"data: [DONE]", b": keep-alive", b"", b'data: {"model": broken', b'event: x'):
        assert _emulate_model_line(untouched, REQUESTED) == untouched
    assert _emulate_model_line(b'data: {"model":"x"}\r', REQUESTED).endswith(b"\r")


async def test_emulation_rewrites_model_in_json_and_sse(client, admin_client, make_backend, make_route, make_api_key, set_online, fake_transport, auth_header):
    fb, _, _ = await _remapped(make_backend, make_route, set_online, fake_transport)
    hdr = auth_header((await make_api_key())["raw_key"])

    plain = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert plain.status_code == 200 and plain.json()["model"] == REQUESTED
    assert plain.headers["x-rmt-upstream-model"] == UPSTREAM and plain.headers["x-rmt-requested-model"] == REQUESTED
    assert fb.requests[-1]["body"]["model"] == UPSTREAM

    streamed = await client.post("/v1/chat/completions", json={**CHAT, "stream": True, "stream_options": {"include_usage": True}}, headers=hdr)
    assert streamed.headers["x-rmt-upstream-model"] == UPSTREAM
    chunks = _sse_objects(streamed.text)
    assert len(chunks) == 4 and all(c["model"] == REQUESTED for c in chunks)
    assert "".join(c["choices"][0]["delta"]["content"] for c in chunks if c["choices"]) == "tok0 tok1 tok2 "
    assert chunks[-1]["usage"] == {"prompt_tokens": 11, "completion_tokens": 3}
    assert streamed.text.rstrip().endswith("data: [DONE]") and UPSTREAM not in streamed.text

    assert (await admin_client.put("/api/admin/gateway", json={"emulate_requested_model": False})).status_code == 200
    raw = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert raw.json()["model"] == UPSTREAM and raw.headers["x-rmt-upstream-model"] == UPSTREAM
    raw_stream = await client.post("/v1/chat/completions", json={**CHAT, "stream": True, "stream_options": {"include_usage": True}}, headers=hdr)
    assert raw_stream.content == b"".join(default_chunks(model=UPSTREAM, n=3, with_usage=True))  # byte-for-byte
    assert raw_stream.headers["x-rmt-upstream-model"] == UPSTREAM


async def test_emulation_applies_to_translated_providers(client, admin_client, make_backend, make_route, make_api_key, set_online, fake_transport, auth_header):
    fake_transport.add(FakeBackend("claude.local", kind="anthropic"))
    backend = await make_backend("claude", provider_type="anthropic", base_url="http://claude.local")
    await set_online(backend["id"])
    await make_route(public_model_name="my-claude", primary_backend_id=backend["id"], primary_upstream_model="claude-sonnet-4-5")
    hdr = auth_header((await make_api_key())["raw_key"])
    body = {"model": "my-claude", "messages": [{"role": "user", "content": "hi"}]}
    assert (await client.post("/v1/chat/completions", json=body, headers=hdr)).json()["model"] == "my-claude"
    assert all(c["model"] == "my-claude" for c in _sse_objects((await client.post("/v1/chat/completions", json={**body, "stream": True}, headers=hdr)).text))
    await admin_client.put("/api/admin/gateway", json={"emulate_requested_model": False})
    off = await client.post("/v1/chat/completions", json=body, headers=hdr)
    assert off.json()["model"] == "claude-sonnet-4-5" and off.headers["x-rmt-upstream-model"] == "claude-sonnet-4-5"
    assert all(c["model"] == "claude-sonnet-4-5" for c in _sse_objects((await client.post("/v1/chat/completions", json={**body, "stream": True}, headers=hdr)).text))


# ------------------------------------------------------------------ requested vs. upstream model, client IPs
async def test_events_and_logs_carry_requested_and_upstream_model_and_client_ip(client, app, admin_client, make_backend, make_route, make_api_key, set_online, fake_transport, auth_header, events):
    _, backend, _ = await _remapped(make_backend, make_route, set_online, fake_transport)
    key = await make_api_key("Test2")
    hdr = auth_header(key["raw_key"])
    events()
    # the test client's peer (127.0.0.1) is a trusted proxy by default (FORWARDED_ALLOW_IPS): its X-Forwarded-For counts
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers={**hdr, "X-Forwarded-For": "192.168.1.77"})
    assert resp.status_code == 200
    await _settle()
    seen = {e["type"]: e for e in events()}
    # STREAM_FINISHED goes out with the final [DONE] chunk, before the request log is written (REQUEST_COMPLETED).
    assert list(seen) == ["REQUEST_STARTED", "ROUTE_DECISION", "STREAM_STARTED", "STREAM_FINISHED", "REQUEST_COMPLETED"]
    for name in ("ROUTE_DECISION", "STREAM_STARTED", "STREAM_FINISHED", "REQUEST_COMPLETED"):
        event = seen[name]
        assert event["requested_model"] == REQUESTED and event["model"] == REQUESTED and event["upstream_model"] == UPSTREAM, name
        assert event["backend"] == "gpu-node-1" and event["backend_id"] == backend["id"] and event["api_key"] == "Test2"
    done = seen["REQUEST_COMPLETED"]
    assert (done["prompt_tokens"], done["completion_tokens"], done["total_tokens"]) == (11, 3, 14)

    # a second caller address through the socket peer (no proxy header)
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    await _settle()
    async with app.state.db.session_factory() as session:
        logs = (await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars().all()
        row = await session.get(ApiKey, key["id"])
    assert [(log.public_model_name, log.upstream_model) for log in logs] == [(REQUESTED, UPSTREAM)] * 2
    assert logs[0].client_ip == "192.168.1.77" and logs[1].client_ip == "127.0.0.1"
    assert row.last_ip == "127.0.0.1" and [e["ip"] for e in row.recent_ips] == ["127.0.0.1", "192.168.1.77"]

    # repeat traffic from a known address moves it to the front instead of duplicating it
    await client.post("/v1/chat/completions", json=CHAT, headers={**hdr, "X-Forwarded-For": "192.168.1.77"})
    await _settle()
    listed = (await admin_client.get("/api/admin/keys")).json()[0]
    assert listed["last_ip"] == "192.168.1.77" and [e["ip"] for e in listed["recent_ips"]] == ["192.168.1.77", "127.0.0.1"]
    assert all(e["last_seen"] for e in listed["recent_ips"])
    items = (await admin_client.get("/api/admin/logs")).json()["items"]
    assert items[0]["client_ip"] == "192.168.1.77" and items[0]["requested_model"] == REQUESTED and items[0]["upstream_model"] == UPSTREAM


async def test_failed_requests_log_no_upstream_model(client, admin_client, make_backend, make_route, make_api_key, fake_transport, auth_header, app):
    fake_transport.add(FakeBackend("backend-node-1.local", health_status=503))
    backend = await make_backend("gpu-node-1", base_url="http://backend-node-1.local:8080")
    await make_route(public_model_name=REQUESTED, primary_backend_id=backend["id"], primary_upstream_model=UPSTREAM)
    hdr = auth_header((await make_api_key())["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 503
    async with app.state.db.session_factory() as session:
        log = (await session.execute(select(RequestLog))).scalar_one()
    assert log.upstream_model is None and log.public_model_name == REQUESTED and log.client_ip == "127.0.0.1"


# ------------------------------------------------------------------ prompt / completion / total everywhere
async def test_token_breakdown_for_users_keys_stats_and_summary(client, admin_client, make_backend, make_route, make_api_key, set_online, fake_transport, auth_header):
    await _remapped(make_backend, make_route, set_online, fake_transport)
    key = await make_api_key("spender")
    hdr = auth_header(key["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200  # 12 + 5
    assert (await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=hdr)).status_code == 200  # 11 + 3
    await _settle()
    expected = {"prompt": 23, "completion": 8, "total": 31}

    row = (await admin_client.get("/api/admin/keys")).json()[0]
    assert (row["prompt_tokens_total"], row["completion_tokens_total"], row["tokens_total"], row["requests_total"]) == (23, 8, 31, 2)
    admin = (await admin_client.get("/api/admin/users")).json()[0]
    usage = admin["usage"]
    assert (usage["prompt_tokens_total"], usage["completion_tokens_total"], usage["tokens_total"]) == (23, 8, 31)
    stats = (await admin_client.get("/api/admin/stats")).json()
    assert (stats["prompt_tokens_total"], stats["completion_tokens_total"], stats["tokens_total"]) == (23, 8, 31)
    assert stats["tokens_by_api_key"] == {str(key["id"]): expected} and stats["tokens_by_user"] == {str(admin["id"]): expected}
    summary = (await admin_client.get("/api/v1/status/summary")).json()
    assert (summary["prompt_tokens_total"], summary["completion_tokens_total"], summary["tokens_total"]) == (23, 8, 31)
    logs = (await admin_client.get("/api/admin/logs")).json()["items"]
    assert all(i["total_tokens"] == i["prompt_tokens"] + i["completion_tokens"] for i in logs)

    # deleting the key keeps its request logs (and the user's spend) but drops the per-key rows
    assert (await admin_client.delete(f"/api/admin/keys/{key['id']}")).status_code == 204
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 401
    assert (await admin_client.get("/api/admin/stats")).json()["tokens_by_api_key"] == {}
    assert (await admin_client.get("/api/admin/users")).json()[0]["usage"]["tokens_total"] == 31
    assert all(i["api_key_id"] is None for i in (await admin_client.get("/api/admin/logs")).json()["items"])


# ------------------------------------------------------------------ workspaces
async def test_flow_rules_belong_to_a_workspace(admin_client, make_backend, make_route):
    backend = await make_backend("a")
    default = await make_route(public_model_name="m1", primary_backend_id=backend["id"])
    coding = await make_route(public_model_name="m2", primary_backend_id=backend["id"], workspace="  Coding ")
    assert default["workspace"] == "Default" and coding["workspace"] == "Coding"
    moved = await admin_client.put(f"/api/admin/routes/{default['id']}", json={"public_model_name": "m1", "primary_backend_id": backend["id"], "workspace": "Big-Little"})
    assert moved.json()["workspace"] == "Big-Little"
    blank = await admin_client.put(f"/api/admin/routes/{default['id']}", json={"public_model_name": "m1", "primary_backend_id": backend["id"], "workspace": " "})
    assert blank.json()["workspace"] == "Default"
    assert sorted(r["workspace"] for r in (await admin_client.get("/api/admin/routes")).json()) == ["Coding", "Default"]
    too_long = await admin_client.post("/api/admin/routes", json={"public_model_name": "m3", "workspace": "x" * 65})
    assert too_long.status_code == 422


# ------------------------------------------------------------------ live test request
async def test_route_simulator_streams_route_events_text_and_result(app, client, admin_client, make_backend, make_route, set_online, fake_transport):
    fb, backend, _ = await _remapped(make_backend, make_route, set_online, fake_transport)
    resp = await admin_client.post("/api/admin/routes/test", json={"model": REQUESTED})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    assert fb.requests[-1]["body"]["model"] == UPSTREAM and fb.requests[-1]["body"]["stream"] is True
    assert fb.requests[-1]["body"]["messages"] == [{"role": "user", "content": "Reply with a short greeting."}]
    parsed = _sse_events(resp.text)
    route_types = [data["type"] for name, data in parsed if name == "route"]
    assert route_types == ["REQUEST_STARTED", "ROUTE_DECISION", "STREAM_STARTED", "STREAM_FINISHED", "REQUEST_COMPLETED"]
    decision = next(data for name, data in parsed if name == "route" and data["type"] == "ROUTE_DECISION")
    assert decision["backend_id"] == backend["id"] and decision["upstream_model"] == UPSTREAM
    assert "".join(data["text"] for name, data in parsed if name == "delta") == "tok0 tok1 tok2 "
    name, result = parsed[-1]
    assert name == "result" and result["status_code"] == 200 and result["backend"] == "gpu-node-1"
    assert result["requested_model"] == REQUESTED and result["upstream_model"] == UPSTREAM and "error" not in result
    assert (result["prompt_tokens"], result["completion_tokens"], result["total_tokens"]) == (11, 3, 14)
    assert result["duration_ms"] >= 0 and result["ttft_ms"] is not None and result["fallback_used"] is False
    # works without any API key even though keys are required on /v1, and is logged against the caller
    await _settle()
    async with app.state.db.session_factory() as session:
        log = (await session.execute(select(RequestLog))).scalar_one()
    assert log.api_key_id is None and log.user_id is not None and log.upstream_model == UPSTREAM
    assert app.state.event_bus.subscriber_count == 0


async def test_route_simulator_reports_fallback_and_failures(app, admin_client, make_backend, make_route, set_online, fake_transport):
    fake_transport.add(FakeBackend("primary.local", status=503))
    fake_transport.add(FakeBackend("backup.local", chunks=default_chunks(model="small", n=2)))
    primary = await make_backend("primary", base_url="http://primary.local:8080")
    backup = await make_backend("backup", base_url="http://backup.local:8080")
    await set_online(primary["id"])
    await set_online(backup["id"])
    await make_route(public_model_name="big", primary_backend_id=primary["id"], primary_upstream_model="big-q8",
                     fallback_backend_id=backup["id"], fallback_upstream_model="small", offline_policy="FALLBACK_MODEL")
    parsed = _sse_events((await admin_client.post("/api/admin/routes/test", json={"model": "big", "prompt": "ping"})).text)
    routes = [data for name, data in parsed if name == "route"]
    assert [e["type"] for e in routes] == ["REQUEST_STARTED", "ROUTE_DECISION", "FALLBACK", "ROUTE_DECISION", "STREAM_STARTED", "STREAM_FINISHED", "REQUEST_COMPLETED"]
    assert [e["backend"] for e in routes if e["type"] == "ROUTE_DECISION"] == ["primary", "backup"]
    result = parsed[-1][1]
    assert result["backend"] == "backup" and result["upstream_model"] == "small" and result["fallback_used"] is True and result["status_code"] == 200

    missing = _sse_events((await admin_client.post("/api/admin/routes/test", json={"model": "no-such-model"})).text)
    assert [name for name, _ in missing] == ["result"]
    assert missing[0][1]["status_code"] == 404 and "does not exist" in missing[0][1]["error"]

    fake_transport.backends["backup.local"].status = 503
    failed = _sse_events((await admin_client.post("/api/admin/routes/test", json={"model": "big"})).text)
    assert failed[-1][0] == "result" and failed[-1][1]["status_code"] == 502 and failed[-1][1]["error"] and failed[-1][1]["backend"] is None
    assert (await admin_client.post("/api/admin/routes/test", json={"model": " "})).status_code == 422
    assert app.state.event_bus.subscriber_count == 0


async def test_route_simulator_follows_an_unsaved_draft_rule(app, admin_client, make_backend, make_route, set_online, fake_transport):
    saved_fb, _, _ = await _remapped(make_backend, make_route, set_online, fake_transport)
    draft_fb = fake_transport.add(FakeBackend("draft.local", chunks=default_chunks(model="draft-model", n=2, with_usage=True)))
    other = await make_backend("Draftbox", base_url="http://draft.local:8080")
    await set_online(other["id"])
    # the saved rule sends bonsai-2:27b to gpu-node-1; the draft on the canvas sends it to Draftbox as draft-model
    draft = {"public_model_name": REQUESTED, "primary_backend_id": other["id"], "primary_upstream_model": "draft-model"}
    parsed = _sse_events((await admin_client.post("/api/admin/routes/test", json={"model": REQUESTED, "route": draft})).text)
    result = parsed[-1][1]
    assert result["status_code"] == 200 and result["backend"] == "Draftbox" and result["upstream_model"] == "draft-model"
    assert draft_fb.requests[-1]["body"]["model"] == "draft-model" and saved_fb.requests == []
    # a catch-all draft passes the requested name through; nothing was stored
    star = {"public_model_name": "*", "primary_backend_id": other["id"]}
    parsed = _sse_events((await admin_client.post("/api/admin/routes/test", json={"model": "anything", "route": star})).text)
    assert parsed[-1][1]["backend"] == "Draftbox" and draft_fb.requests[-1]["body"]["model"] == "anything"
    assert len((await admin_client.get("/api/admin/routes")).json()) == 1
    # an invalid draft is rejected like a save would be
    assert (await admin_client.post("/api/admin/routes/test", json={"model": REQUESTED, "route": {**draft, "primary_backend_id": 9999}})).status_code == 422
    # trying out a draft needs the permission to manage routes
    assert (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1"})).status_code == 201
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as bob:
        assert (await bob.post("/api/auth/login", json={"username": "bob", "password": "bobs-password-1"})).status_code == 200
        assert (await bob.post("/api/admin/routes/test", json={"model": REQUESTED, "route": draft})).status_code == 403
        assert (await bob.post("/api/admin/routes/test", json={"model": REQUESTED})).status_code == 200


async def test_route_simulator_respects_the_callers_acl(app, admin_client, make_backend, make_route, set_online, fake_transport):
    await _remapped(make_backend, make_route, set_online, fake_transport)
    assert (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1", "allowed_models": ["other"]})).status_code == 201
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as bob:
        assert (await bob.post("/api/admin/routes/test", json={"model": REQUESTED})).status_code == 401
        assert (await bob.post("/api/auth/login", json={"username": "bob", "password": "bobs-password-1"})).status_code == 200
        assert (await bob.post("/api/admin/routes/test", json={"model": REQUESTED})).status_code == 403
