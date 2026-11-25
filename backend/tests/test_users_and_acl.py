"""Multi-user RBAC, feature/resource ACLs, request & token quotas, fine-grained API key ACLs, optional API key
mode, privacy-first chat logging, catch-all routes and the inline backend connection test."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select

from app.db.models import RequestLog
from tests.fakes import FakeBackend, WSClient, default_chunks

CHAT = {"model": "model-a", "messages": [{"role": "user", "content": "Hello there"}]}


async def _login(app, username: str, password: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    resp = await c.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return c


async def _settle() -> None:
    """Let background request-log tasks commit."""
    for _ in range(5):
        await asyncio.sleep(0.01)


async def _servers(make_backend, set_online, fake_transport):
    fake_transport.add(FakeBackend("a.local"))
    fake_transport.add(FakeBackend("b.local"))
    a = await make_backend("a", base_url="http://a.local:8080")
    b = await make_backend("b", base_url="http://b.local:8080")
    await set_online(a["id"])
    await set_online(b["id"])
    return a, b


# ------------------------------------------------------------------ users & RBAC
async def test_admin_manages_users_and_standard_user_is_scoped(app, client, admin_client, make_backend, set_online, fake_transport, auth_header):
    a, b = await _servers(make_backend, set_online, fake_transport)
    me = (await admin_client.get("/api/auth/me")).json()
    assert me["role"] == "admin" and me["is_active"] is True

    created = await admin_client.post("/api/admin/users", json={
        "username": "bob", "password": "bobs-password-1", "role": "user", "allowed_backends": [str(a["id"])], "allowed_models": ["model-a"],
        "can_manage_routes": False, "can_manage_backends": False, "token_limit_day": 40,
    })
    assert created.status_code == 201, created.text
    bob = created.json()
    assert bob["role"] == "user" and bob["allowed_backends"] == [str(a["id"])] and bob["usage"]["requests_total"] == 0
    assert (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1"})).status_code == 409
    assert (await admin_client.post("/api/admin/users", json={"username": "x y", "password": "bobs-password-1"})).status_code == 422
    listed = (await admin_client.get("/api/admin/users")).json()
    assert [u["username"] for u in listed] == ["admin", "bob"]

    bob_client = await _login(app, "bob", "bobs-password-1")
    assert (await bob_client.get("/api/auth/me")).json()["role"] == "user"
    # Admin-only + feature ACLs
    denied = await bob_client.get("/api/admin/users")
    assert denied.status_code == 403 and "Contact admin to request access" in denied.json()["detail"]
    assert (await bob_client.put("/api/admin/gateway", json={"name": "x"})).status_code == 403
    assert (await bob_client.get("/api/admin/gateway")).status_code == 200  # read-only, for the endpoint banner
    denied = await bob_client.post("/api/admin/backends", json={"name": "c", "provider_type": "llamacpp", "base_url": "http://c.local:8080"})
    assert denied.status_code == 403 and denied.json()["detail"] == "Contact admin to request access"
    assert (await bob_client.post("/api/admin/routes", json={"public_model_name": "m", "primary_backend_id": a["id"]})).status_code == 403
    assert (await bob_client.get("/api/admin/routes")).status_code == 200
    # Resource ACL: only server "a" is visible
    assert [s["name"] for s in (await bob_client.get("/api/admin/backends")).json()] == ["a"]
    assert (await bob_client.get(f"/api/admin/backends/{b['id']}")).status_code == 404
    assert (await bob_client.post(f"/api/admin/backends/{b['id']}/test")).status_code == 404
    assert (await bob_client.get("/api/admin/backends/models/all")).json() == ["model-a", "model-b"]

    # Granting the feature ACL unlocks route management
    assert (await admin_client.patch(f"/api/admin/users/{bob['id']}", json={"can_manage_routes": True})).json()["can_manage_routes"] is True
    rule = await bob_client.post("/api/admin/routes", json={"public_model_name": "bobs-alias", "primary_backend_id": a["id"], "primary_upstream_model": "model-a"})
    assert rule.status_code == 201

    # Keys: bob creates his own; admin sees everything with ownership; bob only his
    bob_key = await bob_client.post("/api/admin/keys", json={"name": "bob-key"})
    assert bob_key.status_code == 201 and bob_key.json()["user_id"] == bob["id"] and bob_key.json()["username"] == "bob"
    admin_key = (await admin_client.post("/api/admin/keys", json={"name": "admin-key"})).json()
    for_bob = await admin_client.post("/api/admin/keys", json={"name": "made-by-admin", "user_id": bob["id"]})
    assert for_bob.status_code == 201 and for_bob.json()["user_id"] == bob["id"]
    assert (await bob_client.post("/api/admin/keys", json={"name": "sneaky", "user_id": me["id"]})).status_code == 403
    assert sorted(k["name"] for k in (await bob_client.get("/api/admin/keys")).json()) == ["bob-key", "made-by-admin"]
    assert len((await admin_client.get("/api/admin/keys")).json()) == 3
    assert (await bob_client.patch(f"/api/admin/keys/{admin_key['id']}", json={"name": "hijack"})).status_code == 404
    assert (await bob_client.delete(f"/api/admin/keys/{admin_key['id']}")).status_code == 404

    # Traffic with bob's key: allowed model on allowed server works, others are refused with 403
    hdr = auth_header(bob_key.json()["raw_key"])
    ok = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert ok.status_code == 200 and ok.headers["x-rmt-routed-backend"] == "a"
    forbidden = await client.post("/v1/chat/completions", json={**CHAT, "model": "model-b"}, headers=hdr)
    assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "model_not_permitted"
    assert [m["id"] for m in (await client.get("/v1/models", headers=hdr)).json()["data"]] == ["model-a"]
    assert (await admin_client.patch(f"/api/admin/users/{bob['id']}", json={"allowed_backends": []})).status_code == 200
    no_server = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert no_server.status_code == 403 and no_server.json()["error"]["code"] == "backend_not_permitted"
    assert (await admin_client.patch(f"/api/admin/users/{bob['id']}", json={"allowed_backends": [str(a["id"])]})).status_code == 200
    await _settle()

    # Logs & stats are scoped to bob (ACL-refused calls never reach the router, so only the served one is logged)
    admin_logs = (await admin_client.get("/api/admin/logs")).json()
    assert admin_logs["total"] == 1 and admin_logs["items"][0]["username"] == "bob"
    assert admin_logs["items"][0]["api_key_name"] == "bob-key" and admin_logs["items"][0]["request_content"] is None
    await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(admin_key["raw_key"]))
    await _settle()
    bob_logs = (await bob_client.get("/api/admin/logs")).json()
    assert bob_logs["total"] == 1 and all(l["user_id"] == bob["id"] for l in bob_logs["items"])
    assert (await bob_client.get("/api/admin/logs", params={"user_id": me["id"]})).json()["total"] == 1  # filter ignored for users
    assert (await admin_client.get("/api/admin/logs", params={"user_id": bob["id"]})).json()["total"] == 1
    assert (await admin_client.get("/api/admin/logs", params={"api_key_id": admin_key["id"]})).json()["total"] == 1
    bob_stats = (await bob_client.get("/api/admin/stats")).json()
    assert bob_stats["requests_total"] == 1 and bob_stats["backends_total"] == 1 and bob_stats["tokens_total"] == 17
    admin_stats = (await admin_client.get("/api/admin/stats")).json()
    assert admin_stats["requests_total"] == 2 and admin_stats["requests_by_user"][str(bob["id"])] == 1 and admin_stats["requests_by_backend"][str(a["id"])] >= 1
    usage = (await admin_client.get(f"/api/admin/users/{bob['id']}/usage")).json()
    assert usage["requests_total"] == 1 and usage["tokens_last_day"] == 17 and usage["api_keys"] == 2

    # User token quota (40/day): 17 -> 34 -> 51 tokens are served (the check runs before each call); then 429
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    await _settle()
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    await _settle()
    quota = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert quota.status_code == 429 and quota.json()["error"]["code"] == "token_quota_exceeded" and "bob" in quota.json()["error"]["message"]

    # Deactivating bob blocks login, his keys and his session
    assert (await admin_client.patch(f"/api/admin/users/{bob['id']}", json={"is_active": False})).json()["is_active"] is False
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 401
    assert (await bob_client.get("/api/auth/me")).status_code == 401
    assert (await client.post("/api/auth/login", json={"username": "bob", "password": "bobs-password-1"})).status_code == 401
    # Admin safety rails
    assert (await admin_client.patch(f"/api/admin/users/{me['id']}", json={"role": "user"})).status_code == 409
    assert (await admin_client.delete(f"/api/admin/users/{me['id']}")).status_code == 409
    assert (await admin_client.post(f"/api/admin/users/{bob['id']}/password", json={"password": "another-password-2"})).status_code == 200
    assert (await admin_client.delete(f"/api/admin/users/{bob['id']}")).status_code == 204
    assert (await admin_client.get(f"/api/admin/users/{bob['id']}")).status_code == 404
    assert len((await admin_client.get("/api/admin/keys")).json()) == 1  # bob's keys cascaded
    await bob_client.aclose()


async def test_user_changes_own_password_and_rate_limits(app, client, admin_client, make_backend, set_online, fake_transport, auth_header):
    await _servers(make_backend, set_online, fake_transport)
    bob = (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1", "role": "user", "rate_limit_rpm": 2})).json()
    bob_client = await _login(app, "bob", "bobs-password-1")
    assert (await bob_client.put("/api/auth/password", json={"current_password": "wrong", "new_password": "new-password-123"})).status_code == 400
    assert (await bob_client.put("/api/auth/password", json={"current_password": "bobs-password-1", "new_password": "new-password-123"})).status_code == 200
    assert (await client.post("/api/auth/login", json={"username": "bob", "password": "new-password-123"})).status_code == 200
    hdr = auth_header((await bob_client.post("/api/admin/keys", json={"name": "k"})).json()["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    limited = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert limited.status_code == 429 and "bob" in limited.json()["error"]["message"] and limited.headers["retry-after"]
    assert bob["rate_limit_rpm"] == 2
    await bob_client.aclose()


async def test_websocket_scopes_events_to_the_user(app, admin_client, make_backend, set_online, fake_transport):
    a, b = await _servers(make_backend, set_online, fake_transport)
    bob = (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1", "role": "user", "allowed_backends": [str(a["id"])]})).json()
    bob_client = await _login(app, "bob", "bobs-password-1")
    ws = WSClient(app, "/api/ws/events", cookies={"rmt_session": bob_client.cookies.get("rmt_session")})
    assert (await ws.connect())["type"] == "websocket.accept"
    snapshot = await ws.receive_json()
    assert snapshot["type"] == "SNAPSHOT" and [x["name"] for x in snapshot["backends"]] == ["a"] and snapshot["role"] == "user"
    from app.services.event_bus import make_event

    bus = app.state.event_bus
    await bus.publish(make_event("STREAM_STARTED", model="m", backend_id=a["id"], backend="a", user_id=999, username="other", request_id="r1"))
    await bus.publish(make_event("BACKEND_STATUS", backend_id=b["id"], backend="b", status="OFFLINE", previous_status="ONLINE", changed=True))
    await bus.publish(make_event("STREAM_STARTED", model="m", backend_id=a["id"], backend="a", user_id=bob["id"], username="bob", request_id="r2"))
    await bus.publish(make_event("BACKEND_STATUS", backend_id=a["id"], backend="a", status="OFFLINE", previous_status="ONLINE", changed=True))
    first = await ws.receive_json()
    second = await ws.receive_json()
    assert first["type"] == "STREAM_STARTED" and first["request_id"] == "r2"
    assert second["type"] == "BACKEND_STATUS" and second["backend_id"] == a["id"]
    await ws.close()
    await bob_client.aclose()


# ------------------------------------------------------------------ API key ACLs, limits, lifecycle
async def test_api_key_acls_expiry_max_uses_and_quotas(client, admin_client, make_backend, make_api_key, set_online, fake_transport, auth_header, app):
    a, b = await _servers(make_backend, set_online, fake_transport)

    restricted = await make_api_key("restricted", allowed_models=["model-b"], allowed_backends=[str(b["id"])])
    assert restricted["full_access"] is False and restricted["allowed_models"] == ["model-b"]
    hdr = auth_header(restricted["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 403
    ok = await client.post("/v1/chat/completions", json={**CHAT, "model": "model-b"}, headers=hdr)
    assert ok.status_code == 200 and ok.headers["x-rmt-routed-backend"] == "b"
    assert [m["id"] for m in (await client.get("/v1/models", headers=hdr)).json()["data"]] == ["model-b"]
    widened = await admin_client.patch(f"/api/admin/keys/{restricted['id']}", json={"allowed_models": ["*"], "allowed_backends": ["*"]})
    assert widened.json()["full_access"] is True
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200

    expired = await make_api_key("expired", expires_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    assert expired["expired"] is True
    gone = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(expired["raw_key"]))
    assert gone.status_code == 401 and gone.json()["error"]["code"] == "api_key_expired"
    future = await make_api_key("future", expires_at=(datetime.now(timezone.utc) + timedelta(days=7)).isoformat())
    assert future["expired"] is False and (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(future["raw_key"]))).status_code == 200

    limited = await make_api_key("two-uses", max_uses=2)
    hdr = auth_header(limited["raw_key"])
    assert (await client.get("/v1/models", headers=hdr)).status_code == 200  # listing models does not consume a use
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    spent = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert spent.status_code == 429 and spent.json()["error"]["code"] == "usage_limit_exceeded"
    row = next(k for k in (await admin_client.get("/api/admin/keys")).json() if k["id"] == limited["id"])
    assert row["uses_count"] == 2 and row["max_uses"] == 2
    assert (await admin_client.patch(f"/api/admin/keys/{limited['id']}", json={"reset_uses": True})).json()["uses_count"] == 0
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200

    daily = await make_api_key("daily", rate_limit_rpd=1)
    hdr = auth_header(daily["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    await _settle()
    capped = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert capped.status_code == 429 and capped.json()["error"]["code"] == "rate_limit_exceeded" and capped.headers["retry-after"] == "3600"

    tokens = await make_api_key("tokens", token_limit_day=20)
    hdr = auth_header(tokens["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200  # 17 tokens
    await _settle()
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200  # 34 > 20 after this one
    await _settle()
    over = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert over.status_code == 429 and over.json()["error"]["code"] == "token_quota_exceeded"
    row = next(k for k in (await admin_client.get("/api/admin/keys")).json() if k["id"] == tokens["id"])
    assert row["tokens_last_day"] == 34 and row["tokens_last_month"] == 34

    disabled = await make_api_key("disabled", is_active=False)
    assert disabled["is_active"] is False
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(disabled["raw_key"]))).status_code == 401
    assert (await admin_client.patch(f"/api/admin/keys/{disabled['id']}", json={"is_active": True})).json()["is_active"] is True
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(disabled["raw_key"]))).status_code == 200
    assert (await admin_client.delete(f"/api/admin/keys/{disabled['id']}/permanent")).status_code == 204
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(disabled["raw_key"]))).status_code == 401


async def test_streams_record_total_tokens_and_estimates(client, app, admin_client, make_backend, make_api_key, set_online, fake_transport, auth_header, events):
    fb = fake_transport.add(FakeBackend("a.local", chunks=default_chunks(n=4)))  # no usage in the stream
    a = await make_backend("a", base_url="http://a.local:8080")
    await set_online(a["id"])
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and fb.chunks_sent == 5
    await _settle()
    async with app.state.db.session_factory() as session:
        log = (await session.execute(select(RequestLog))).scalar_one()
    # "tok0 tok1 tok2 tok3 " = 20 characters -> 5 tokens at ~4 characters per token
    assert log.completion_tokens == 5 and log.prompt_tokens > 0 and log.total_tokens == log.prompt_tokens + 5
    assert log.tokens_estimated is True and log.api_key_id == key["id"] and log.user_id is not None and log.request_id
    seen = events()
    completed = [e for e in seen if e["type"] == "REQUEST_COMPLETED"][-1]
    assert completed["total_tokens"] == log.total_tokens and completed["api_key"] == "test-key" and completed["request_id"] == log.request_id
    started = [e for e in seen if e["type"] == "STREAM_STARTED"]
    assert started and started[-1]["request_id"] == log.request_id and started[-1]["user_id"] == log.user_id


# ------------------------------------------------------------------ authentication mode & privacy
async def test_optional_api_keys_homelab_mode(client, admin_client, make_backend, set_online, fake_transport, app):
    await _servers(make_backend, set_online, fake_transport)
    assert (await client.post("/v1/chat/completions", json=CHAT)).status_code == 401
    assert (await admin_client.put("/api/admin/gateway", json={"require_api_keys": False})).json()["require_api_keys"] is False
    anon = await client.post("/v1/chat/completions", json=CHAT)
    assert anon.status_code == 200 and anon.headers["x-rmt-routed-backend"]
    assert (await client.get("/v1/models")).status_code == 200
    bogus = await client.post("/v1/chat/completions", json=CHAT, headers={"Authorization": "Bearer rmt-sk-not-a-key"})
    assert bogus.status_code == 401  # a presented key is still validated
    await _settle()
    async with app.state.db.session_factory() as session:
        log = (await session.execute(select(RequestLog))).scalar_one()
    assert log.api_key_id is None and log.user_id is None and log.status_code == 200
    assert (await admin_client.put("/api/admin/gateway", json={"require_api_keys": True})).status_code == 200
    assert (await client.post("/v1/chat/completions", json=CHAT)).status_code == 401


async def test_chat_logging_is_off_by_default_and_opt_in(client, admin_client, make_backend, make_api_key, set_online, fake_transport, auth_header, app):
    fb = fake_transport.add(FakeBackend("a.local"))
    a = await make_backend("a", base_url="http://a.local:8080")
    await set_online(a["id"])
    hdr = auth_header((await make_api_key())["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    assert (await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=hdr)).status_code == 200
    await _settle()
    page = (await admin_client.get("/api/admin/logs")).json()
    assert page["total"] == 2 and all(i["request_content"] is None and i["response_content"] is None and i["has_content"] is False for i in page["items"])
    async with app.state.db.session_factory() as session:
        assert all(r.request_content is None and r.response_content is None for r in (await session.execute(select(RequestLog))).scalars())

    assert (await admin_client.put("/api/admin/gateway", json={"log_chat_content": True})).json()["log_chat_content"] is True
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    fb.chunks = default_chunks(n=3)
    assert (await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=hdr)).status_code == 200
    assert (await client.post("/v1/completions", json={"model": "model-a", "prompt": "Once upon"}, headers=hdr)).status_code == 200
    await _settle()
    with_content = (await admin_client.get("/api/admin/logs", params={"has_content": True})).json()
    assert with_content["total"] == 3
    by_kind = {(i["endpoint"], i["streamed"]): i for i in with_content["items"]}
    plain = by_kind[("chat", False)]
    assert "Hello there" in plain["request_content"] and plain["response_content"] == "hello from a.local" and plain["has_content"] is True
    assert by_kind[("chat", True)]["response_content"] == "tok0 tok1 tok2 "
    assert by_kind[("completions", False)]["request_content"] == '"Once upon"'
    assert (await admin_client.get("/api/admin/logs", params={"has_content": False})).json()["total"] == 2
    assert (await admin_client.put("/api/admin/gateway", json={"log_chat_content": False})).status_code == 200
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).status_code == 200
    await _settle()
    assert (await admin_client.get("/api/admin/logs", params={"has_content": False})).json()["total"] == 3


# ------------------------------------------------------------------ catch-all rule & backend connection test
async def test_catch_all_rule_routes_any_model(client, admin_client, make_backend, make_route, make_api_key, set_online, fake_transport, auth_header):
    fb = fake_transport.add(FakeBackend("a.local"))
    fake_transport.add(FakeBackend("b.local"))
    a = await make_backend("a", base_url="http://a.local:8080")
    b = await make_backend("b", base_url="http://b.local:8080")
    await set_online(a["id"])
    await set_online(b["id"])
    hdr = auth_header((await make_api_key())["raw_key"])
    unknown = await client.post("/v1/chat/completions", json={**CHAT, "model": "totally-new-model"}, headers=hdr)
    assert unknown.status_code == 404
    rule = await make_route(public_model_name="*", primary_backend_id=a["id"], primary_upstream_model="*", fallback_backend_id=b["id"], fallback_upstream_model="*", offline_policy="FALLBACK_MODEL")
    assert rule["public_model_name"] == "*"
    routed = await client.post("/v1/chat/completions", json={**CHAT, "model": "totally-new-model"}, headers=hdr)
    assert routed.status_code == 200 and routed.headers["x-rmt-routed-backend"] == "a"
    assert fb.requests[-1]["body"]["model"] == "totally-new-model"  # the requested name is passed through
    assert routed.json()["model"] == "totally-new-model"
    # explicit rules and the catch-all never appear in the public model list; discovered models still do
    ids = [m["id"] for m in (await client.get("/v1/models", headers=hdr)).json()["data"]]
    assert "*" not in ids and "model-a" in ids
    # a specific rule still beats the catch-all
    await make_route(public_model_name="special", primary_backend_id=b["id"], primary_upstream_model="model-b")
    special = await client.post("/v1/chat/completions", json={**CHAT, "model": "special"}, headers=hdr)
    assert special.headers["x-rmt-routed-backend"] == "b"


async def test_backend_test_config_endpoint(admin_client, fake_transport, make_backend):
    fake_transport.add(FakeBackend("new.local"))
    ok = await admin_client.post("/api/admin/backends/test-config", json={"provider": "llamacpp", "base_url": "http://new.local:8080/", "health_check_path": "/health"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["ok"] is True and body["status"] == "ONLINE" and body["detail"].startswith("Connected (") and body["detail"].endswith("2 models discovered")
    assert body["discovered_models"] == ["model-a", "model-b"] and body["latency_ms"] is not None
    bad = await admin_client.post("/api/admin/backends/test-config", json={"provider_type": "ollama", "base_url": "http://nowhere.local:11434"})
    assert bad.status_code == 200 and bad.json()["ok"] is False and "ConnectError" in bad.json()["detail"]
    assert (await admin_client.post("/api/admin/backends/test-config", json={"provider": "ollama", "base_url": "nowhere"})).status_code == 422
    assert (await admin_client.get("/api/admin/backends")).json() == []  # nothing was saved
    # reuse the stored key of an existing server when the field is left blank
    fake_transport.add(FakeBackend("keyed.local"))
    existing = await make_backend("keyed", base_url="http://keyed.local:8080", api_key="sk-stored")
    reuse = await admin_client.post("/api/admin/backends/test-config", json={"provider": "llamacpp", "base_url": "http://keyed.local:8080", "backend_id": existing["id"]})
    assert reuse.json()["ok"] is True
