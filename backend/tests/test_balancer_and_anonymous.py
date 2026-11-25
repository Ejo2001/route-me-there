"""The Load Balancer block (BALANCER rules: the servers wired to its BACKENDS port share the load) and the
anonymous traffic bucket (requests without a key or an owner never mix with named users)."""
from __future__ import annotations

from tests.fakes import FakeBackend
from tests.test_auto_routing import _pool

CHAT_A = {"model": "model-a", "messages": [{"role": "user", "content": "hi"}]}


def _members(*backends) -> list[dict]:
    return [{"backend_id": b["id"], "upstream_model_name": "*"} for b in backends]


async def test_balancer_sends_each_request_to_the_least_loaded_fastest_server(client, app, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    fast, slow, fast_b, slow_b = await _pool(make_backend, fake_transport)
    # Incoming Model Request (model-a) ➔ Load Balancer ➔ BACKENDS ➔ fast, slow
    route = await make_route(public_model_name="model-a", routing_mode="BALANCER", race_targets=_members(fast_b, slow_b), balanced_models=["legacy"])
    assert route["routing_mode"] == "BALANCER" and route["balanced_models"] == []
    assert route["primary_backend_id"] is None and [t["backend_id"] for t in route["race_targets"]] == [fast_b["id"], slow_b["id"]]
    engine = app.state.router_engine
    headers = auth_header((await make_api_key())["raw_key"])

    # nothing in flight, no first-token history: the lowest network ping wins
    resp = await client.post("/v1/chat/completions", json=CHAT_A, headers=headers)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "fast"
    assert resp.headers["x-rmt-routing-mode"] == "balancer"
    picked = next(e for e in events() if e["type"] == "GROUP_SELECTED")
    assert picked["balancer"] is True and [c["backend"] for c in picked["candidates"]] == ["fast", "slow"]

    # fewest requests in flight beats a lower ping
    engine.load.acquire(fast_b["id"])
    resp = await client.post("/v1/chat/completions", json=CHAT_A, headers=headers)
    assert resp.headers["x-rmt-routed-backend"] == "slow"
    engine.load.release(fast_b["id"])

    # equal load: the fastest recent time to first token beats a lower ping
    engine.load._ttft_ms.clear()
    engine.load.record_ttft(fast_b["id"], 900.0)
    engine.load.record_ttft(slow_b["id"], 40.0)
    resp = await client.post("/v1/chat/completions", json=CHAT_A, headers=headers)
    assert resp.headers["x-rmt-routed-backend"] == "slow"
    assert engine.load.active(fast_b["id"]) == 0 and engine.load.active(slow_b["id"]) == 0


async def test_balancer_only_uses_its_wired_backends_and_fails_over_between_them(client, app, make_backend, make_route, make_api_key, fake_transport, auth_header):
    fast, slow, fast_b, slow_b = await _pool(make_backend, fake_transport)
    fake_transport.add(FakeBackend("broken.local", status=500))
    broken = await make_backend("broken", base_url="http://broken.local:8080")
    await make_route(public_model_name="model-a", routing_mode="BALANCER", race_targets=_members(broken, slow_b))
    headers = auth_header((await make_api_key())["raw_key"])
    app.state.router_engine.load.acquire(slow_b["id"])  # broken ranks first, fails, the next wired backend answers
    resp = await client.post("/v1/chat/completions", json=CHAT_A, headers=headers)
    app.state.router_engine.load.release(slow_b["id"])
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "slow"
    assert resp.headers["x-rmt-fallback-used"] == "true"
    assert fast.requests == []  # hosts the model, but is not wired to the balancer


async def test_balancer_name_is_the_requested_model(client, admin_client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    _, _, fast_b, slow_b = await _pool(make_backend, fake_transport)
    await make_route(public_model_name="team-model", routing_mode="BALANCER", race_targets=[{"backend_id": fast_b["id"], "upstream_model_name": "model-a"}, {"backend_id": slow_b["id"], "upstream_model_name": "model-a"}])
    headers = auth_header((await make_api_key())["raw_key"])
    listed = {m["id"] for m in (await client.get("/v1/models", headers=headers)).json()["data"]}
    assert "team-model" in listed
    # strict mode: the balancer is a rule like any other
    await admin_client.put("/api/admin/gateway", json={"smart_auto_routing_enabled": False})
    resp = await client.post("/v1/chat/completions", json={**CHAT_A, "model": "team-model"}, headers=headers)
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "balancer"
    assert resp.headers["x-rmt-upstream-model"] == "model-a"
    await admin_client.put("/api/admin/gateway", json={"smart_auto_routing_enabled": True})


async def test_balancer_validation(admin_client, make_backend, fake_transport):
    # a load balancer needs at least one wired backend; the old model list alone is not enough any more
    assert (await admin_client.post("/api/admin/routes", json={"public_model_name": "lb", "routing_mode": "BALANCER"})).status_code == 422
    assert (await admin_client.post("/api/admin/routes", json={"public_model_name": "lb", "routing_mode": "BALANCER", "balanced_models": ["model-a"]})).status_code == 422
    fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080")
    twice = {"public_model_name": "lb", "routing_mode": "BALANCER", "race_targets": _members(box, box)}
    assert (await admin_client.post("/api/admin/routes", json=twice)).status_code == 422
    plain = await admin_client.post("/api/admin/routes", json={"public_model_name": "plain", "balanced_models": ["x"]})
    assert plain.status_code == 201 and plain.json()["balanced_models"] == []


async def test_anonymous_traffic_has_its_own_bucket(client, app, admin_client, make_backend, set_online, make_api_key, fake_transport, auth_header, events):
    await admin_client.put("/api/admin/gateway", json={"require_api_keys": False})
    fake_transport.add(FakeBackend("a.local"))
    await set_online((await make_backend("a", base_url="http://a.local:8080"))["id"])
    for _ in range(2):
        assert (await client.post("/v1/chat/completions", json=CHAT_A)).status_code == 200
    started = [e for e in events() if e["type"] == "REQUEST_STARTED"]
    assert started and all(e["anonymous"] is True and e["user_id"] is None for e in started)

    key = await make_api_key()
    assert (await client.post("/v1/chat/completions", json=CHAT_A, headers=auth_header(key["raw_key"]))).status_code == 200
    keyed = [e for e in events() if e["type"] == "REQUEST_STARTED"][-1]
    assert keyed["anonymous"] is False and keyed["api_key_id"] == key["id"]

    stats = (await admin_client.get("/api/admin/stats")).json()
    # named traffic never eats into the anonymous bucket, anonymous traffic never lands on a named key or user
    assert stats["requests_anonymous"] == 2 and stats["requests_total"] == 3
    assert stats["requests_by_api_key"] == {str(key["id"]): 1}
