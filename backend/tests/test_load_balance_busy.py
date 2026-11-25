"""Busy-server overflow (per-server concurrency limit), the Group / Intelligent Load Balancer rule and the
evaluation order: exact rules, then a custom "*" catch-all, and Smart Auto-Routing always last."""
from __future__ import annotations

import asyncio

from tests.fakes import FakeBackend, sse
from tests.test_race_mode import _race_setup
from tests.test_routing_and_fallback import CHAT, _setup


def _slow_chunks(name: str, n: int = 3) -> list[bytes]:
    return [sse({"object": "chat.completion.chunk", "model": name, "choices": [{"index": 0, "delta": {"content": f"{name}{i} "}}]}) for i in range(n)] + [b"data: [DONE]\n\n"]


# ------------------------------------------------------------------ busy-server overflow
async def test_busy_primary_overflows_to_the_fallback(client, app, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    slow = FakeBackend("primary.local", chunk_delay=0.25, chunks=_slow_chunks("primary"))
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=slow, primary_overrides={"max_concurrent_requests": 1})
    assert primary["max_concurrent_requests"] == 1
    engine = app.state.router_engine
    headers = auth_header(key["raw_key"])

    async def second():
        async with asyncio.timeout(5):  # wait until the first request holds the primary's only slot (it streams ~0.75 s)
            while engine.load.active(primary["id"]) < 1:
                await asyncio.sleep(0.01)
        assert engine.load.active(primary["id"]) == 1 and engine.load.is_busy(type("B", (), {"id": primary["id"], "max_concurrent_requests": 1})())
        return await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=headers)

    first, overflow = await asyncio.gather(client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=headers), second())
    assert first.headers["x-rmt-routed-backend"] == "primary"
    assert overflow.status_code == 200 and overflow.headers["x-rmt-routed-backend"] == "fallback"
    busy = next(e for e in events() if e["type"] == "BACKEND_BUSY")
    assert busy["backend"] == "primary" and busy["active"] == 1 and busy["limit"] == 1 and busy["overflow_backend"] == "fallback"
    # every request is over: the servers are free again, and the primary answers the next one
    assert engine.load.active(primary["id"]) == 0 and engine.load.active(fb["id"]) == 0
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
    assert resp.headers["x-rmt-routed-backend"] == "primary"


async def test_busy_primary_without_fallback_waits_at_the_gateway(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    fake = FakeBackend("primary.local")
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fallback=False, primary_overrides={"max_concurrent_requests": 1}, fake_primary=fake)
    engine = app.state.router_engine
    engine.load.acquire(primary["id"])  # someone else is using its only slot
    events()
    request = asyncio.create_task(client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"])))
    for _ in range(200):
        if engine.load.queued(primary["id"]):
            break
        await asyncio.sleep(0.01)
    # nowhere else to go: it waits at the gateway, the primary never sees more than its one request
    assert engine.load.queued(primary["id"]) == 1 and not request.done() and fake.requests == []
    [queued] = [e for e in events() if e["type"] == "REQUEST_QUEUED"]
    assert queued["backend"] == "primary" and queued["position"] == 1 and queued["active"] == 1 and queued["limit"] == 1
    engine.load.release(primary["id"])  # the slot frees: the request goes on to the primary
    resp = await request
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "primary"
    assert engine.load.active(primary["id"]) == 0 and engine.load.queued(primary["id"]) == 0


async def test_concurrency_limit_is_editable_and_clearable(admin_client, make_backend, fake_transport):
    fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080")
    assert box["max_concurrent_requests"] is None  # unlimited by default
    resp = await admin_client.put(f"/api/admin/backends/{box['id']}", json={"max_concurrent_requests": 4})
    assert resp.status_code == 200 and resp.json()["max_concurrent_requests"] == 4
    resp = await admin_client.put(f"/api/admin/backends/{box['id']}", json={"max_concurrent_requests": None})
    assert resp.json()["max_concurrent_requests"] is None
    resp = await admin_client.put(f"/api/admin/backends/{box['id']}", json={"max_concurrent_requests": 0})
    assert resp.status_code == 200 and resp.json()["max_concurrent_requests"] is None  # 0 = unlimited
    assert (await admin_client.put(f"/api/admin/backends/{box['id']}", json={"max_concurrent_requests": -1})).status_code == 422


async def test_race_leaves_a_busy_candidate_out(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    a, b = FakeBackend("alpha.local"), FakeBackend("beta.local", first_chunk_delay=0.2)
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [a, b], backend_overrides={"alpha": {"max_concurrent_requests": 1}})
    engine = app.state.router_engine
    engine.load.acquire(ids["alpha"])
    resp = await client.post("/v1/chat/completions", json={"model": "racer", "messages": [{"role": "user", "content": "hi"}], "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.headers["x-rmt-routed-backend"] == "beta" and a.started is False
    assert any(e["type"] == "BACKEND_BUSY" and e["backend"] == "alpha" for e in events())
    engine.load.release(ids["alpha"])
    assert engine.load.active(ids["beta"]) == 0


# ------------------------------------------------------------------ group / intelligent load balancer
async def _group(make_backend, make_route, make_api_key, fake_transport, fakes, **route_extra):
    ids = {}
    for fake in fakes:
        name = fake.host.split(".")[0]
        fake_transport.add(fake)
        ids[name] = (await make_backend(name, base_url=f"http://{fake.host}:8080"))["id"]
    route = await make_route(
        public_model_name="pool",
        routing_mode="LOAD_BALANCE",
        race_targets=[{"backend_id": ids[f.host.split(".")[0]], "upstream_model_name": "pool"} for f in fakes],
        **route_extra,
    )
    return ids, route, await make_api_key()


async def test_group_sends_each_request_to_the_least_loaded_most_responsive_member(client, app, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    ids, route, key = await _group(make_backend, make_route, make_api_key, fake_transport, [FakeBackend("one.local"), FakeBackend("two.local"), FakeBackend("three.local")])
    assert route["routing_mode"] == "LOAD_BALANCE" and len(route["race_targets"]) == 3
    engine = app.state.router_engine
    headers = auth_header(key["raw_key"])
    pool = {"model": "pool", "messages": [{"role": "user", "content": "hi"}]}

    # busy members go last: one and two carry requests, three is idle
    engine.load.acquire(ids["one"])
    engine.load.acquire(ids["two"])
    resp = await client.post("/v1/chat/completions", json=pool, headers=headers)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "three"
    assert resp.headers["x-rmt-routing-mode"] == "group"
    picked = next(e for e in events() if e["type"] == "GROUP_SELECTED")
    assert picked["backend"] == "three" and [c["backend"] for c in picked["candidates"]][0] == "three"
    engine.load.release(ids["one"])
    engine.load.release(ids["two"])

    # equal load: the fastest recent first token wins
    engine.load.record_ttft(ids["one"], 900.0)
    engine.load.record_ttft(ids["two"], 40.0)
    engine.load.record_ttft(ids["three"], 600.0)
    resp = await client.post("/v1/chat/completions", json=pool, headers=headers)
    assert resp.headers["x-rmt-routed-backend"] == "two"
    assert all(engine.load.active(i) == 0 for i in ids.values())


async def test_group_fails_over_to_the_next_member_then_the_fallback(client, app, make_backend, make_route, make_api_key, fake_transport, auth_header):
    broken = FakeBackend("broken.local", status=500)
    ok = FakeBackend("ok.local")
    ids, route, key = await _group(make_backend, make_route, make_api_key, fake_transport, [broken, ok])
    app.state.router_engine.load.record_ttft(ids["broken"], 1.0)  # ranked first...
    resp = await client.post("/v1/chat/completions", json={"model": "pool", "messages": [{"role": "user", "content": "hi"}]}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "ok"  # ...but failed: the next one answers
    assert resp.headers["x-rmt-fallback-used"] == "true"


async def test_group_rule_round_trips_and_ignores_a_rule_level_wake_policy(admin_client, make_backend, fake_transport):
    fake_transport.add(FakeBackend("solo.local"))
    solo = await make_backend("solo", base_url="http://solo.local:8080")
    resp = await admin_client.post("/api/admin/routes", json={"public_model_name": "lb", "routing_mode": "LOAD_BALANCE", "offline_policy": "WAKE_ON_DEMAND", "race_targets": [{"backend_id": solo["id"], "upstream_model_name": "lb"}]})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["routing_mode"] == "LOAD_BALANCE" and body["offline_policy"] == "FAIL_IMMEDIATELY" and body["race_targets"][0]["backend_id"] == solo["id"]
    dup = await admin_client.post("/api/admin/routes", json={"public_model_name": "lb2", "routing_mode": "LOAD_BALANCE", "race_targets": [{"backend_id": solo["id"], "upstream_model_name": "a"}, {"backend_id": solo["id"], "upstream_model_name": "b"}]})
    assert dup.status_code == 422


# ------------------------------------------------------------------ evaluation order
async def test_smart_auto_routing_is_always_evaluated_last(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    fake_transport.add(FakeBackend("exact.local"))
    fake_transport.add(FakeBackend("star.local"))
    exact = await make_backend("exact", base_url="http://exact.local:8080")
    star = await make_backend("star", base_url="http://star.local:8080")
    await make_route(public_model_name="*", primary_backend_id=star["id"])
    await make_route(public_model_name="llama3:8b", primary_backend_id=exact["id"])
    key = await make_api_key()
    headers = auth_header(key["raw_key"])
    # "llama3:8b" is discovered on both servers (auto-routing could serve it), but the exact rule wins
    resp = await client.post("/v1/chat/completions", json={"model": "llama3:8b", "messages": [{"role": "user", "content": "hi"}]}, headers=headers)
    assert resp.headers["x-rmt-routed-backend"] == "exact" and resp.headers["x-rmt-routing-mode"] == "primary"
    # a discovered model without an exact rule: the custom catch-all rule is a user rule, so it beats auto-routing
    resp = await client.post("/v1/chat/completions", json={"model": "qwen2:7b", "messages": [{"role": "user", "content": "hi"}]}, headers=headers)
    assert resp.headers["x-rmt-routed-backend"] == "star" and resp.headers["x-rmt-routing-mode"] != "auto"
