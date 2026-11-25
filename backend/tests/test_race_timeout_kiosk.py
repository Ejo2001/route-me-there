"""Race win conditions, the timeout switch, strict mode without Smart Auto-Routing, reasoning text in the Test
Request block and the passcode-locked, privacy-filtered kiosk display."""
from __future__ import annotations

import json
import time

from app.api.kiosk import HIDDEN_MODEL, KioskPrivacy
from app.db.models import GatewaySettings
from tests.conftest import ADMIN_PASSWORD
from tests.fakes import FakeBackend, WSClient, sse
from tests.test_emulation_ips_workspaces import _sse_events
from tests.test_race_mode import CHAT, _race_setup
from tests.test_routing_and_fallback import CHAT as RULE_CHAT, _setup


def _chunks(name: str, n: int = 3) -> list[bytes]:
    out = [sse({"object": "chat.completion.chunk", "model": name, "choices": [{"index": 0, "delta": {"role": "assistant"}}]})]
    out += [sse({"object": "chat.completion.chunk", "model": name, "choices": [{"index": 0, "delta": {"content": f"{name}{i} "}}]}) for i in range(n)]
    return out + [b"data: [DONE]\n\n"]


async def _race(client, auth_header, make_route, route, key, strategy: str):
    body = {k: v for k, v in route.items() if k in ("public_model_name", "routing_mode", "offline_policy", "race_targets")}
    resp = await client.put(f"/api/admin/routes/{route['id']}", json={**body, "race_strategy": strategy})
    assert resp.status_code == 200 and resp.json()["race_strategy"] == strategy, resp.text
    return await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))


# ------------------------------------------------------------------ race win conditions
async def test_complete_answer_beats_first_token(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    # "early" starts at once but needs ~1.2s for its answer; "steady" starts later and is done after ~0.25s.
    early = FakeBackend("early.local", first_chunk_delay=0.02, chunk_delay=0.3, chunks=_chunks("early", 3)[1:])
    steady = FakeBackend("steady.local", first_chunk_delay=0.25, chunks=_chunks("steady", 3))
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [early, steady])
    assert route["race_strategy"] == "complete"  # the default

    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "steady"
    assert "steady2 " in resp.text and resp.text.rstrip().endswith("data: [DONE]")
    assert early.cancelled is True and early.closed is True

    early.cancelled = early.closed = False
    resp = await _race(admin_client, auth_header, make_route, route, key, "token")
    assert resp.headers["x-rmt-routed-backend"] == "early"
    assert all(f"early{i} " in resp.text for i in range(3))  # the whole answer still streams after the first token


async def test_first_ping_wins_on_headers(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    # "pinger" answers HTTP 200 at once but is slow to produce text; "talker" answers later but writes immediately.
    pinger = FakeBackend("pinger.local", first_chunk_delay=0.5, chunks=_chunks("pinger", 1))
    talker = FakeBackend("talker.local", ttfb=0.15, chunks=_chunks("talker", 1))
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [pinger, talker])

    started = time.perf_counter()
    resp = await _race(admin_client, auth_header, make_route, route, key, "ping")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "pinger"
    assert "pinger0 " in resp.text
    assert talker.cancelled is True  # cancelled while still waiting for its headers
    assert time.perf_counter() - started < 1.5
    winner = next(e for e in events() if e["type"] == "RACE_WINNER")
    assert winner["strategy"] == "ping" and winner["cancelled"] == ["talker"]

    resp = await _race(admin_client, auth_header, make_route, route, key, "token")
    assert resp.headers["x-rmt-routed-backend"] == "talker"


async def test_complete_race_survives_a_candidate_that_breaks_mid_stream(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    broken = FakeBackend("broken.local", chunks=[sse({"choices": [{"index": 0, "delta": {"content": "half"}}]})])  # no [DONE], ends early: still complete
    ok = FakeBackend("ok.local", first_chunk_delay=0.1, chunks=_chunks("ok", 1))
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [broken, ok])
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "broken"
    assert "half" in resp.text


async def test_unknown_race_strategy_is_rejected(admin_client):
    resp = await admin_client.post("/api/admin/routes", json={"public_model_name": "x", "routing_mode": "RACE_FASTEST", "race_strategy": "loudest"})
    assert resp.status_code == 422


# ------------------------------------------------------------------ timeout switch
async def test_timeout_switch_fails_over_to_the_backup(client, app, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    slow = FakeBackend("primary.local", first_chunk_delay=3.0)
    primary, fb, route, key, fp, ffb = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=slow)
    body = {k: route[k] for k in ("public_model_name", "primary_backend_id", "primary_upstream_model", "fallback_backend_id", "fallback_upstream_model", "offline_policy")}
    updated = await admin_client.put(f"/api/admin/routes/{route['id']}", json={**body, "timeout_seconds": 0.3})
    assert updated.status_code == 200 and updated.json()["timeout_seconds"] == 0.3

    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json={**RULE_CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    elapsed = time.perf_counter() - started
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routed-backend"] == "fallback" and resp.headers["x-rmt-fallback-used"] == "true"
    assert 0.25 < elapsed < 2.0
    assert slow.cancelled is True and slow.closed is True
    timeout = next(e for e in events() if e["type"] == "TIMEOUT")
    assert timeout["backend"] == "primary" and timeout["timeout_seconds"] == 0.3


async def test_timeout_without_backup_is_a_504(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    slow = FakeBackend("primary.local", ttfb=3.0)
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=slow, fallback=False)
    body = {k: route[k] for k in ("public_model_name", "primary_backend_id", "primary_upstream_model", "offline_policy")}
    await admin_client.put(f"/api/admin/routes/{route['id']}", json={**body, "timeout_seconds": 0.2})
    resp = await client.post("/v1/chat/completions", json=RULE_CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 504 and resp.json()["error"]["code"] == "upstream_timeout"
    assert "no response within 0.2s" in resp.json()["error"]["message"]


# ------------------------------------------------------------------ smart auto-routing as a deletable default rule
async def test_strict_mode_without_smart_auto_routing(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080")
    await set_online(box["id"])
    await make_route(public_model_name="ruled", primary_backend_id=box["id"], primary_upstream_model="model-a")
    key = await make_api_key()
    unruled = {"model": "model-b", "messages": [{"role": "user", "content": "hi"}]}
    assert (await admin_client.get("/api/admin/gateway")).json()["smart_auto_routing_enabled"] is True
    assert (await client.post("/v1/chat/completions", json=unruled, headers=auth_header(key["raw_key"]))).status_code == 200

    assert (await admin_client.put("/api/admin/gateway", json={"smart_auto_routing_enabled": False})).json()["smart_auto_routing_enabled"] is False
    resp = await client.post("/v1/chat/completions", json=unruled, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404
    assert resp.json()["error"]["message"] == "Model 'model-b' is not routed (Smart Auto-Routing is disabled)."
    assert resp.json()["error"]["code"] == "model_not_routed"
    ruled = await client.post("/v1/chat/completions", json={**unruled, "model": "ruled"}, headers=auth_header(key["raw_key"]))
    assert ruled.status_code == 200
    listed = [m["id"] for m in (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).json()["data"]]
    assert listed == ["ruled"]

    # restoring the default rule brings the discovered models back
    await admin_client.put("/api/admin/gateway", json={"smart_auto_routing_enabled": True})
    assert (await client.post("/v1/chat/completions", json=unruled, headers=auth_header(key["raw_key"]))).status_code == 200


# ------------------------------------------------------------------ test request: reasoning models
async def test_route_test_sends_no_token_cap_and_returns_reasoning(admin_client, make_backend, make_route, set_online, fake_transport):
    chunks = [
        sse({"choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "Let me think. "}}]}),
        sse({"choices": [{"index": 0, "delta": {"reasoning": "Greeting it is."}}]}),
        sse({"choices": [{"index": 0, "delta": {"content": "Hello!"}}]}),
        b"data: [DONE]\n\n",
    ]
    fb = fake_transport.add(FakeBackend("thinker.local", chunks=chunks))
    backend = await make_backend("thinker", base_url="http://thinker.local:8080")
    await set_online(backend["id"])
    await make_route(public_model_name="qwen3.8", primary_backend_id=backend["id"])
    parsed = _sse_events((await admin_client.post("/api/admin/routes/test", json={"model": "qwen3.8"})).text)
    assert "max_tokens" not in fb.requests[-1]["body"]
    assert "".join(d["text"] for name, d in parsed if name == "reasoning") == "Let me think. Greeting it is."
    assert "".join(d["text"] for name, d in parsed if name == "delta") == "Hello!"
    assert parsed[-1][0] == "result" and parsed[-1][1]["status_code"] == 200

    await admin_client.post("/api/admin/routes/test", json={"model": "qwen3.8", "max_tokens": 2048})
    assert fb.requests[-1]["body"]["max_tokens"] == 2048


# ------------------------------------------------------------------ kiosk
async def _users_and_keys(admin_client):
    alice = (await admin_client.post("/api/admin/users", json={"username": "alice", "password": "alice-password-1", "role": "user"})).json()
    bob = (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bob-password-12", "role": "user"})).json()
    k1 = (await admin_client.post("/api/admin/keys", json={"name": "Test2", "user_id": alice["id"]})).json()
    k2 = (await admin_client.post("/api/admin/keys", json={"name": "secret-key", "user_id": bob["id"]})).json()
    return alice, bob, k1, k2


async def _kiosk_unlock(client) -> str:
    """As the signed-in admin: generate a passcode and unlock this browser with it (ends the admin session here)."""
    passcode = (await client.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200
    return passcode


async def test_kiosk_is_off_by_default_and_locked_by_a_passcode(app, client, admin_client):
    status = (await client.get("/api/kiosk/status")).json()
    assert status == {"enabled": False, "passcode_set": False, "unlocked": False, "gateway_name": "RMT Gateway"}
    settings = (await admin_client.get("/api/admin/gateway")).json()
    assert settings["kiosk_enabled"] is False and settings["kiosk_show_keys"] is False and settings["kiosk_show_users"] is True
    assert (await client.get("/api/kiosk/topology")).status_code == 403
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": "0000000000"})).status_code == 403

    generated = (await admin_client.post("/api/admin/gateway/kiosk-passcode")).json()
    passcode = generated["passcode"]
    assert len(passcode) == 10 and passcode.isdigit()
    async with app.state.db.session_factory() as session:
        stored = (await session.get(GatewaySettings, 1)).kiosk_passcode_hash
    assert stored and passcode not in stored  # only the hash is kept
    assert (await admin_client.get("/api/admin/gateway")).json()["kiosk_passcode_set"] is True
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})

    assert (await client.post("/api/auth/kiosk-login", json={"passcode": "1234567890"})).status_code == 401
    resp = await client.post("/api/auth/kiosk-login", json={"passcode": passcode})
    assert resp.status_code == 200
    # the admin session in this browser is gone: the kiosk can never be turned back into the admin UI
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await client.get("/api/admin/backends")).status_code == 401
    assert (await client.get("/api/admin/gateway")).status_code == 401
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is True
    assert (await client.get("/api/kiosk/topology")).status_code == 200

    # a new passcode ends every kiosk session
    await client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    await client.post("/api/admin/gateway/kiosk-passcode")
    await client.post("/api/auth/logout")
    assert (await client.get("/api/kiosk/topology")).status_code == 401


async def test_kiosk_login_is_rate_limited(app, client, admin_client):
    await admin_client.post("/api/admin/gateway/kiosk-passcode")
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    codes = [(await client.post("/api/auth/kiosk-login", json={"passcode": f"{i:010d}"})).status_code for i in range(12)]
    assert codes[0] == 401 and codes[-1] == 429


async def test_admin_session_never_unlocks_the_kiosk_without_the_passcode(client, admin_client):
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    # no passcode-less hand-over: the old admin shortcut is gone and an admin cookie is not a kiosk session
    assert (await client.post("/api/auth/kiosk-lock")).status_code in (404, 405)
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is False
    assert (await client.get("/api/kiosk/topology")).status_code == 401
    # without a generated passcode nothing can unlock it
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": "0000000000"})).status_code == 401

    await _kiosk_unlock(client)
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await client.get("/api/kiosk/topology")).status_code == 200
    assert (await client.post("/api/auth/kiosk-logout")).status_code == 200
    assert (await client.get("/api/kiosk/topology")).status_code == 401


async def test_kiosk_login_accepts_exactly_the_ten_digits(client, admin_client):
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    passcode = (await admin_client.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]
    for wrong in (passcode[:9], passcode + "0", f"{passcode[:5]}-{passcode[5:]}"):  # below the rate limit
        assert (await client.post("/api/auth/kiosk-login", json={"passcode": wrong})).status_code == 401, wrong
    assert (await client.get("/api/kiosk/topology")).status_code in (401, 403)
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200


async def test_kiosk_token_is_void_once_the_passcode_is_cleared(app, client, admin_client):
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    await _kiosk_unlock(client)
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is True
    async with app.state.db.session_factory() as session:
        row = await session.get(GatewaySettings, 1)
        row.kiosk_passcode_hash = None
        await session.commit()
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is False
    assert (await client.get("/api/kiosk/topology")).status_code == 401


async def test_kiosk_topology_shows_only_the_ticked_users(app, client, admin_client, make_backend, set_online, fake_transport):
    fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080", wol_enabled=True, mac_address="AA:BB:CC:00:00:09")
    alice, bob, k1, k2 = await _users_and_keys(admin_client)
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_shown_users": [1, alice["id"]], "kiosk_show_keys": True, "kiosk_hidden_keys": [k2["id"]]})
    await _kiosk_unlock(client)
    body = (await client.get("/api/kiosk/topology")).json()
    assert [u["username"] for u in body["users"]] == ["admin", "alice"]
    assert [k["name"] for k in body["keys"]] == ["Test2"]
    assert "mac_address" not in json.dumps(body) and "AA:BB:CC" not in json.dumps(body)
    assert body["models_by_backend"][str(box["id"])] == ["model-a", "model-b"]

    # model names off, keys off (the default)
    await client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    await client.put("/api/admin/gateway", json={"kiosk_show_keys": False, "kiosk_show_models": False})
    await _kiosk_unlock(client)
    body = (await client.get("/api/kiosk/topology")).json()
    assert body["keys"] == [] and body["models_by_backend"] == {} and body["show_models"] is False



async def test_kiosk_never_opens_without_the_passcode_and_carries_auto_fit_and_tags(client, admin_client):
    await admin_client.post("/api/admin/gateway/kiosk-passcode")
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    # enabled is not unlocked: a browser without the kiosk cookie sees the lock screen and no data
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is False
    assert (await client.get("/api/kiosk/topology")).status_code == 401
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": "123"})).status_code == 401

    settings = (await admin_client.get("/api/admin/gateway")).json()
    assert settings["kiosk_auto_fit"] is True  # Auto-Fit to Screen is on by default
    assert settings["kiosk_show_tags"] is False  # Show Cable Labels on Kiosk is off by default
    await admin_client.put("/api/admin/gateway", json={"kiosk_auto_fit": False, "kiosk_show_tags": True})
    settings = (await admin_client.get("/api/admin/gateway")).json()
    assert settings["kiosk_auto_fit"] is False and settings["kiosk_show_tags"] is True
    await client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    await _kiosk_unlock(client)
    snapshot = (await client.get("/api/kiosk/topology")).json()
    assert snapshot["auto_fit"] is False and snapshot["show_tags"] is True

def test_kiosk_event_filter():
    row = GatewaySettings(kiosk_show_users=True, kiosk_shown_users=[1], kiosk_show_keys=False, kiosk_hidden_keys=[], kiosk_show_models=False)
    privacy = KioskPrivacy(row)
    event = {"type": "ROUTE_DECISION", "user_id": 2, "username": "bob", "api_key_id": 7, "api_key": "secret-key", "model": "bonsai-2:27b", "upstream_model": "gemma", "backend": "box", "mac_address": "AA"}
    out = privacy.event(event)
    assert out["user_id"] is None and out["username"] is None and out["api_key"] is None and out["api_key_id"] is None
    assert out["model"] == HIDDEN_MODEL and out["upstream_model"] == HIDDEN_MODEL and out["backend"] == "box" and "mac_address" not in out
    visible = KioskPrivacy(GatewaySettings(kiosk_show_users=True, kiosk_shown_users=[2], kiosk_show_keys=True, kiosk_hidden_keys=[], kiosk_show_models=True))
    assert visible.event(event)["username"] == "bob" and visible.event(event)["api_key"] == "secret-key"


async def test_kiosk_stream_needs_the_kiosk_cookie_and_filters_events(app, client, admin_client):
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_show_models": False, "kiosk_shown_users": [1]})
    ws = WSClient(app, "/api/kiosk/topology/stream")
    assert (await ws.connect())["type"] == "websocket.close"
    await ws.close()

    await _kiosk_unlock(client)
    cookie_name = f"{app.state.settings.cookie_name}_kiosk"
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={cookie_name: client.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.accept"
    assert (await ws.receive_json())["type"] == "SNAPSHOT"
    await app.state.event_bus.publish({"type": "REQUEST_STARTED", "model": "bonsai-2:27b", "user_id": 1, "username": "admin", "api_key_id": None, "api_key": None})
    event = await ws.receive_json()
    assert event["type"] == "REQUEST_STARTED" and event["model"] == HIDDEN_MODEL and event["username"] == "admin"
    await ws.close()


# ------------------------------------------------------------------ abandoned streams never stay "in flight"
async def test_stream_body_nobody_read_is_completed_and_closed(app, client, make_backend, make_route, make_api_key, fake_transport, set_online, events):
    from app.services.router_engine import ProxyRequest

    fb = fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080")
    await set_online(box["id"])
    events()
    routed = await app.state.router_engine.handle(ProxyRequest(endpoint="chat", payload={"model": "model-a", "messages": [], "stream": True}, stream=True, request_id="r-gone"))
    await routed.body_iter.close()  # what the HTTP layer does when the client disconnected before the body was read
    completed = [e for e in events() if e["type"] == "REQUEST_COMPLETED"]
    assert completed and completed[0]["request_id"] == "r-gone" and completed[0]["status_code"] == 499
    assert fb.closed is True


async def test_kiosk_ignores_the_admin_session(app, client, admin_client):
    """Strict isolation: an admin cookie never unlocks the kiosk, an admin login ends a kiosk session and a browser
    that carries both cookies is shown the keypad."""
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    await admin_client.post("/api/admin/gateway/kiosk-passcode")
    # a signed-in admin is not a kiosk
    assert (await admin_client.get("/api/kiosk/status")).json()["unlocked"] is False
    assert (await admin_client.get("/api/kiosk/topology")).status_code == 401
    admin_cookie = app.state.settings.cookie_name
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={admin_cookie: admin_client.cookies[admin_cookie]})
    assert (await ws.connect())["type"] == "websocket.close"
    await ws.close()

    # unlocked with the keypad, then an admin signs in in the same browser: the kiosk cookie is gone
    await _kiosk_unlock(client)
    kiosk_cookie = f"{admin_cookie}_kiosk"
    stale = client.cookies[kiosk_cookie]
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is True
    login = await client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert login.status_code == 200 and kiosk_cookie not in client.cookies
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is False

    # even a kiosk token sent next to an admin cookie stays locked
    client.cookies.set(kiosk_cookie, stale)
    assert (await client.get("/api/kiosk/status")).json()["unlocked"] is False
    assert (await client.get("/api/kiosk/topology")).status_code == 401
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={kiosk_cookie: stale, admin_cookie: client.cookies[admin_cookie]})
    assert (await ws.connect())["type"] == "websocket.close"
    await ws.close()


async def test_topology_lane_cap_setting_reaches_the_kiosk(client, admin_client):
    settings = (await admin_client.get("/api/admin/gateway")).json()
    assert settings["topology_max_lanes"] == 5
    assert (await admin_client.put("/api/admin/gateway", json={"topology_max_lanes": 0})).status_code == 422
    assert (await admin_client.put("/api/admin/gateway", json={"topology_max_lanes": 21})).status_code == 422
    await admin_client.put("/api/admin/gateway", json={"topology_max_lanes": 3, "kiosk_enabled": True})
    assert (await admin_client.get("/api/admin/gateway")).json()["topology_max_lanes"] == 3
    await _kiosk_unlock(client)
    assert (await client.get("/api/kiosk/topology")).json()["max_lanes"] == 3
