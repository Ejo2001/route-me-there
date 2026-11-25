"""Smart auto-routing (no explicit rule), per-step Wake-on-LAN holds and the unioned /v1/models list."""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import select

from app.db.models import BackendServer, RequestLog
from tests.fakes import FakeBackend

CHAT = {"model": "model-a", "messages": [{"role": "user", "content": "hi"}]}


async def _logs(app):
    async with app.state.db.session_factory() as session:
        return (await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars().all()


async def _backend(app, backend_id):
    async with app.state.db.session_factory() as session:
        return await session.get(BackendServer, backend_id)


async def _pool(make_backend, fake_transport, *, fast_delay=0.0, slow_delay=0.05, slow_overrides=None):
    """Two online servers that both report model-a / model-b; `slow` answers health probes slower."""
    fast = fake_transport.add(FakeBackend("fast.local", health_delay=fast_delay))
    slow = fake_transport.add(FakeBackend("slow.local", health_delay=slow_delay))
    fast_b = await make_backend("fast", base_url="http://fast.local:8080")
    slow_b = await make_backend("slow", base_url="http://slow.local:8080", **(slow_overrides or {}))
    assert fast_b["status"] == "ONLINE" and slow_b["status"] == "ONLINE"
    assert fast_b["discovered_models"] == ["model-a", "model-b"] == slow_b["discovered_models"]
    assert fast_b["last_latency_ms"] < slow_b["last_latency_ms"]
    return fast, slow, fast_b, slow_b


async def test_auto_routes_to_lowest_latency_server_without_any_rule(client, app, admin_client, make_backend, make_api_key, fake_transport, auth_header, events):
    fast, slow, *_ = await _pool(make_backend, fake_transport)
    assert (await admin_client.get("/api/admin/routes")).json() == []  # nothing on the canvas
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routing-mode"] == "auto" and resp.headers["x-rmt-routed-backend"] == "fast"
    assert resp.headers["x-rmt-fallback-used"] == "false"
    assert fast.requests[0]["body"]["model"] == "model-a" and slow.requests == []
    logs = await _logs(app)
    assert logs[0].routing_mode == "auto" and logs[0].routed_backend_name == "fast" and logs[0].fallback_used is False
    started = [e for e in events() if e["type"] == "REQUEST_STARTED"]
    assert started[0]["routing_mode"] == "AUTO"


async def test_auto_fails_over_to_next_online_server(client, app, make_backend, make_api_key, fake_transport, auth_header, events):
    fast, slow, *_ = await _pool(make_backend, fake_transport)
    fast.status = 503
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "slow"
    assert resp.headers["x-rmt-fallback-used"] == "true" and resp.headers["x-rmt-routing-mode"] == "auto"
    assert any(e["type"] == "FALLBACK" and e["backend"] == "slow" for e in events())
    fast.fail_connect = True
    slow.status = 502
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 502 and resp.json()["error"]["code"] == "upstream_failed"


async def test_auto_passes_4xx_through_without_failover(client, make_backend, make_api_key, fake_transport, auth_header):
    fast, slow, *_ = await _pool(make_backend, fake_transport)
    fast.status = 400
    fast.error_body = {"error": {"message": "context too long"}}
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400 and slow.requests == []


async def test_auto_unknown_model_404_and_offline_pool_503(client, make_backend, make_api_key, fake_transport, auth_header, set_online):
    fast, slow, fast_b, slow_b = await _pool(make_backend, fake_transport)
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "nope"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "model_not_found"
    fast.health_status = slow.health_status = 503
    await set_online(fast_b["id"])
    await set_online(slow_b["id"])
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert time.perf_counter() - started < 0.5
    assert resp.status_code == 503 and resp.json()["error"]["code"] == "backend_unavailable"
    assert "fast: OFFLINE" in resp.json()["error"]["message"]


async def test_auto_wakes_sleeping_wol_server_and_holds_request(client, app, make_backend, make_api_key, fake_transport, auth_header, set_online, wol_calls, events):
    sleepy = fake_transport.add(FakeBackend("sleepy.local"))
    created = await make_backend("sleepy", base_url="http://sleepy.local:8080", wol_enabled=True, mac_address="AA:BB:CC:DD:EE:10")
    assert created["status"] == "ONLINE" and created["discovered_models"] == ["model-a", "model-b"]
    sleepy.health_status = 503
    assert (await set_online(created["id"]))["status"] == "OFFLINE"  # went to sleep; model list is remembered
    sleepy.health_statuses = [503, 503, 200]
    sleepy.health_status = 200
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routed-backend"] == "sleepy" and resp.headers["x-rmt-routing-mode"] == "auto"
    assert wol_calls == [("AA:BB:CC:DD:EE:10", "255.255.255.255", 9)]
    assert (await _backend(app, created["id"])).status.value == "ONLINE"
    logs = await _logs(app)
    assert logs[0].wol_triggered is True and logs[0].routing_mode == "auto"
    types = [e["type"] for e in events()]
    assert "WAKING" in types and "WOL_TRIGGERED" in types


async def test_auto_wake_timeout_returns_504(client, make_backend, make_api_key, fake_transport, auth_header, set_online, wol_calls):
    sleepy = fake_transport.add(FakeBackend("sleepy.local"))
    created = await make_backend("sleepy", base_url="http://sleepy.local:8080", wol_enabled=True, mac_address="AA:BB:CC:DD:EE:11", wol_timeout_seconds=1)
    sleepy.health_status = 503
    await set_online(created["id"])
    key = await make_api_key()
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 504 and 0.9 < time.perf_counter() - started < 3.0
    assert len(wol_calls) == 1


async def test_explicit_rule_beats_auto_pool(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    fast, slow, fast_b, slow_b = await _pool(make_backend, fake_transport)
    await make_route(public_model_name="model-a", primary_backend_id=slow_b["id"], primary_upstream_model="model-b")
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "slow"
    assert resp.headers["x-rmt-routing-mode"] == "primary" and slow.requests[0]["body"]["model"] == "model-b"
    assert fast.requests == []
    # model-b still auto-routes to the fastest server
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "model-b"}, headers=auth_header(key["raw_key"]))
    assert resp.headers["x-rmt-routed-backend"] == "fast" and resp.headers["x-rmt-routing-mode"] == "auto"


async def test_models_endpoint_is_union_of_discovered_models_and_rules(client, admin_client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    fake_transport.add(FakeBackend("ollama.local"))
    fast, slow, fast_b, slow_b = await _pool(make_backend, fake_transport)
    ollama = await make_backend("ollama", provider_type="ollama", base_url="http://ollama.local:11434")
    await make_route(public_model_name="my-custom-model", routing_mode="RACE_FASTEST", race_targets=[
        {"backend_id": fast_b["id"], "upstream_model_name": "model-a"}, {"backend_id": slow_b["id"], "upstream_model_name": "model-b"},
    ])
    await make_route(public_model_name="hidden", primary_backend_id=fast_b["id"], is_enabled=False)
    key = await make_api_key()
    ids = [m["id"] for m in (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).json()["data"]]
    assert ids == ["llama3:8b", "model-a", "model-b", "my-custom-model", "qwen2:7b"]
    assert (await client.get("/v1/models/my-custom-model", headers=auth_header(key["raw_key"]))).status_code == 200
    assert (await admin_client.put(f"/api/admin/backends/{ollama['id']}", json={"is_enabled": False})).status_code == 200
    ids = [m["id"] for m in (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).json()["data"]]
    assert ids == ["model-a", "model-b", "my-custom-model"]
    # a disabled server is also out of the auto pool
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "llama3:8b"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404


async def test_fallback_step_can_wake_sleeping_backup(client, app, make_backend, make_route, make_api_key, fake_transport, auth_header, set_online, wol_calls):
    primary = fake_transport.add(FakeBackend("primary.local", health_status=503))
    backup = fake_transport.add(FakeBackend("backup.local"))
    p = await make_backend("primary", base_url="http://primary.local:8080")
    b = await make_backend("backup", base_url="http://backup.local:8080", wol_enabled=True, mac_address="AA:BB:CC:DD:EE:12")
    backup.health_status = 503
    assert (await set_online(b["id"]))["status"] == "OFFLINE"
    bad = await (await _admin(client)).post("/api/admin/routes", json={
        "public_model_name": "big", "primary_backend_id": p["id"], "offline_policy": "FALLBACK_MODEL",
        "fallback_backend_id": p["id"], "fallback_upstream_model": "x", "fallback_wake_if_sleeping": True,
    })
    assert bad.status_code == 422  # primary has no WoL
    await make_route(
        public_model_name="big", primary_backend_id=p["id"], primary_upstream_model="big-q4", offline_policy="FALLBACK_MODEL",
        fallback_backend_id=b["id"], fallback_upstream_model="small-q4", fallback_wake_if_sleeping=True,
    )
    backup.health_statuses = [503, 200]
    backup.health_status = 200
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "big"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routing-mode"] == "fallback" and resp.headers["x-rmt-routed-backend"] == "backup"
    assert backup.requests[0]["body"]["model"] == "small-q4" and primary.requests == []
    assert wol_calls == [("AA:BB:CC:DD:EE:12", "255.255.255.255", 9)]
    logs = await _logs(app)
    assert logs[0].wol_triggered is True and logs[0].fallback_used is True


async def _admin(client):
    return client


async def test_race_target_wake_if_sleeping_holds_without_route_policy(client, make_backend, make_route, make_api_key, fake_transport, auth_header, set_online, wol_calls):
    a = fake_transport.add(FakeBackend("a.local"))
    b = fake_transport.add(FakeBackend("b.local", health_status=503))
    ab = await make_backend("a", base_url="http://a.local:8080", wol_enabled=True, mac_address="AA:BB:CC:DD:EE:13")
    bb = await make_backend("b", base_url="http://b.local:8080")
    a.health_status = 503
    await set_online(ab["id"])
    await make_route(public_model_name="racer", routing_mode="RACE_FASTEST", offline_policy="FAIL_IMMEDIATELY", race_targets=[
        {"backend_id": ab["id"], "upstream_model_name": "a-model", "wake_if_sleeping": True},
        {"backend_id": bb["id"], "upstream_model_name": "b-model"},
    ])
    a.health_statuses = [503, 200]
    a.health_status = 200
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "racer"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routed-backend"] == "a" and a.requests[0]["body"]["model"] == "a-model"
    assert len(wol_calls) == 1 and b.requests == []
    await asyncio.sleep(0.01)
