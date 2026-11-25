"""The gateway's concurrency limit: a server at `max_concurrent_requests` never gets more requests at once. The others
wait at the gateway, first come first served (`BackendLoad.acquire_slot`), drawn at the gateway on the topology
(REQUEST_QUEUED, no ROUTE_DECISION yet) until a slot frees; a client that hangs up meanwhile leaves the line."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.__main__ import build_servers
from app.core.config import Settings
from app.main import create_app
from app.services.backend_load import BackendLoad
from app.services.router_engine import ProxyRequest
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER
from tests.fakes import FakeBackend, WSClient, sse
from tests.test_routing_and_fallback import CHAT, _logs, _setup
from tests.test_ws_handshake import _free_port


def _server(backend_id: int = 1, limit: int | None = 1) -> SimpleNamespace:
    return SimpleNamespace(id=backend_id, max_concurrent_requests=limit)


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def _set_limit(admin: httpx.AsyncClient, backend_id: int, limit: int | None) -> None:
    resp = await admin.put(f"/api/admin/backends/{backend_id}", json={"max_concurrent_requests": limit})
    assert resp.status_code == 200, resp.text


async def _until(condition, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


# ------------------------------------------------------------------ BackendLoad: the per-server FIFO semaphore
async def test_slots_are_handed_out_first_come_first_served():
    load = BackendLoad()
    server = _server(limit=2)
    order: list[str] = []
    positions: list[int] = []

    async def request(name: str) -> None:
        async def queued(position: int) -> None:
            positions.append(position)

        await load.acquire_slot(server, on_queued=queued)
        order.append(name)

    await request("a")
    await request("b")
    assert load.active(1) == 2 and positions == []  # two free slots: nobody waits
    waiting = [asyncio.create_task(request(name)) for name in ("c", "d", "e")]
    await _settle()
    assert load.queued(1) == 3 and positions == [1, 2, 3] and load.is_busy(server)
    load.release(1)
    newcomer = asyncio.create_task(request("f"))  # arrives before "c" resumed: the slot is already c's
    await _settle()
    assert order == ["a", "b", "c"] and load.active(1) == 2 and load.queued(1) == 3
    for _ in range(3):
        load.release(1)
    await asyncio.wait_for(asyncio.gather(*waiting, newcomer), 1)
    assert order == ["a", "b", "c", "d", "e", "f"] and load.active(1) == 2 and load.queued(1) == 0


async def test_without_a_limit_nothing_ever_waits():
    load = BackendLoad()
    for server in (_server(1, None), _server(2, 0)):
        for _ in range(50):
            await load.acquire_slot(server)
        assert load.active(server.id) == 50 and load.queued(server.id) == 0 and not load.is_busy(server)


async def test_a_cancelled_waiter_leaves_the_line_without_a_leak():
    load = BackendLoad()
    server = _server()
    await load.acquire_slot(server)
    first, second = asyncio.create_task(load.acquire_slot(server)), asyncio.create_task(load.acquire_slot(server))
    await _settle()
    assert load.queued(1) == 2
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    assert load.queued(1) == 1 and load.active(1) == 1
    load.release(1)
    await asyncio.wait_for(second, 1)
    assert load.active(1) == 1 and load.queued(1) == 0
    load.release(1)
    assert load.active(1) == 0


async def test_a_slot_handed_to_a_request_cancelled_at_that_moment_is_passed_on():
    load = BackendLoad()
    server = _server()
    await load.acquire_slot(server)
    first, second = asyncio.create_task(load.acquire_slot(server)), asyncio.create_task(load.acquire_slot(server))
    await _settle()
    load.release(1)  # hands the slot to `first` ...
    first.cancel()  # ... which is cancelled before it could resume
    await asyncio.gather(first, return_exceptions=True)
    await asyncio.wait_for(second, 1)
    assert first.cancelled() and load.active(1) == 1 and load.queued(1) == 0


async def test_raising_or_clearing_the_limit_lets_waiting_requests_go_at_once():
    load = BackendLoad()
    server = _server()
    await load.acquire_slot(server)
    waiting = [asyncio.create_task(load.acquire_slot(server)) for _ in range(3)]
    await _settle()
    load.set_limit(1, 3)
    await asyncio.wait_for(asyncio.gather(*waiting[:2]), 1)
    assert load.active(1) == 3 and load.queued(1) == 1
    load.set_limit(1, None)
    await asyncio.wait_for(waiting[2], 1)
    assert load.active(1) == 4 and load.queued(1) == 0


async def test_queued_requests_count_as_load_for_the_balancer():
    load = BackendLoad()
    long_line, short_line = _server(1, 2), _server(2, 2)
    for server in (long_line, long_line, short_line, short_line):
        await load.acquire_slot(server)
    waiter = asyncio.create_task(load.acquire_slot(long_line))
    await _settle()
    assert load.utilisation(long_line) == 1.5 and load.utilisation(short_line) == 1.0
    assert load.rank_key(short_line) < load.rank_key(long_line)  # both full: the one without a line goes first
    assert load.snapshot()[1] == {"active": 2, "queued": 1, "ttft_ms": None}
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


# ------------------------------------------------------------------ through the gateway
def _chunks(n: int = 3) -> list[bytes]:
    return [sse({"object": "chat.completion.chunk", "model": "m", "choices": [{"index": 0, "delta": {"content": f"t{i} "}}]}) for i in range(n)] + [b"data: [DONE]\n\n"]


async def test_five_requests_on_a_one_slot_server_reach_it_one_at_a_time(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    slow = FakeBackend("primary.local", chunk_delay=0.05, chunks=_chunks())
    primary, _, _, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fallback=False, primary_overrides={"max_concurrent_requests": 1}, fake_primary=slow)
    engine = app.state.router_engine
    pid = primary["id"]
    headers = auth_header(key["raw_key"])
    engine.load.acquire(pid)  # taken until all five stand in line: a deterministic arrival order, whatever the load
    events()
    finished: list[int] = []

    async def send(i: int) -> httpx.Response:
        body = {**CHAT, "messages": [{"role": "user", "content": f"request {i}"}], "stream": True}
        resp = await client.post("/v1/chat/completions", json=body, headers=headers)
        finished.append(i)
        return resp

    tasks = []
    for i in range(5):
        tasks.append(asyncio.create_task(send(i)))
        await _until(lambda n=i + 1: engine.load.queued(pid) == n)
    engine.load.release(pid)
    # five concurrent requests on a one-slot server: one goes to it, four are held at the gateway
    assert engine.load.active(pid) == 1 and engine.load.queued(pid) == 4
    responses = await asyncio.wait_for(asyncio.gather(*tasks), 30)
    assert [r.status_code for r in responses] == [200] * 5
    assert all(r.headers["x-rmt-routed-backend"] == "primary" for r in responses)
    assert slow.peak_active == 1  # never more than one request on the server
    assert [r["body"]["messages"][0]["content"] for r in slow.requests] == [f"request {i}" for i in range(5)]
    assert finished == [0, 1, 2, 3, 4]
    queued = [e for e in events() if e["type"] == "REQUEST_QUEUED"]
    assert [e["position"] for e in queued] == [1, 2, 3, 4, 5] and {e["limit"] for e in queued} == {1}
    assert engine.load.active(pid) == 0 and engine.load.queued(pid) == 0


async def test_a_held_request_stays_at_the_gateway_on_the_topology(app, admin_client, make_backend, set_online, fake_transport, events):
    fake = fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080", max_concurrent_requests=1)
    await set_online(box["id"])
    engine = app.state.router_engine
    engine.load.acquire(box["id"])  # its only slot is taken
    events()
    payload = {"model": "model-a", "messages": [], "stream": True}
    task = asyncio.create_task(engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=True, request_id="r-held")))
    try:
        await _until(lambda: engine.load.queued(box["id"]) == 1)
        seen = [(e["type"], e.get("backend_id")) for e in events() if e.get("request_id") == "r-held"]
        # no ROUTE_DECISION yet: the topology draws it on the client ➔ gateway wire, "Queued"
        assert seen == [("REQUEST_STARTED", None), ("REQUEST_QUEUED", box["id"])]
        assert engine.in_flight.ids() == ["r-held"] and fake.requests == []

        ws = WSClient(app, "/api/ws/events", cookies={"rmt_session": admin_client.cookies.get("rmt_session")})
        assert (await ws.connect())["type"] == "websocket.accept"
        [request] = (await ws.receive_json())["in_flight"]
        assert [e["type"] for e in request["events"]] == ["REQUEST_STARTED", "REQUEST_QUEUED"]
        await ws.close()

        engine.load.release(box["id"])  # the slot frees: now it is routed to the server
        routed = await asyncio.wait_for(task, 5)
        assert [e["type"] for e in events() if e.get("request_id") == "r-held"][:1] == ["ROUTE_DECISION"]
        await routed.body_iter.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(fake.requests) == 1 and engine.load.active(box["id"]) == 0


async def test_a_request_cancelled_while_held_never_reaches_the_server(app, make_backend, set_online, fake_transport, events):
    fake = fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080", max_concurrent_requests=1)
    await set_online(box["id"])
    engine = app.state.router_engine
    engine.load.acquire(box["id"])
    events()
    payload = {"model": "model-a", "messages": [], "stream": True}
    task = asyncio.create_task(engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=True, request_id="r-gone")))
    await _until(lambda: engine.load.queued(box["id"]) == 1)
    task.cancel()  # the client hung up
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and engine.load.queued(box["id"]) == 0 and engine.in_flight.ids() == []
    [completed] = [e for e in events() if e["type"] == "REQUEST_COMPLETED" and e.get("request_id") == "r-gone"]
    assert completed["status_code"] == 499  # the topology drops its wire at once
    assert [log.status_code for log in await _logs(app)] == [499]
    engine.load.release(box["id"])
    await _settle()
    assert fake.requests == [] and engine.load.active(box["id"]) == 0


async def test_queue_time_counts_toward_the_timeout_switch(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    primary, fb, _, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, primary_overrides={"max_concurrent_requests": 1})
    await make_route(public_model_name="impatient", primary_backend_id=primary["id"], offline_policy="FALLBACK_MODEL", fallback_backend_id=fb["id"], timeout_seconds=0.3)
    engine = app.state.router_engine
    engine.load.acquire(primary["id"])  # the primary is full ...
    await _set_limit(client, fb["id"], 1)
    engine.load.acquire(fb["id"])  # ... and so is the fallback: nowhere to overflow to
    events()
    request = asyncio.create_task(client.post("/v1/chat/completions", json={**CHAT, "model": "impatient"}, headers=auth_header(key["raw_key"])))
    await _until(lambda: engine.load.queued(fb["id"]) == 1)  # 0.3 s in the primary's line, then the fallback's
    assert engine.load.queued(primary["id"]) == 0
    assert any(e["type"] == "TIMEOUT" and e["backend"] == "primary" for e in events())
    engine.load.release(fb["id"])
    resp = await asyncio.wait_for(request, 5)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "fallback"
    engine.load.release(primary["id"])


async def test_raising_the_limit_in_the_admin_ui_releases_the_line(client, app, admin_client, make_backend, set_online, fake_transport):
    fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080", max_concurrent_requests=1)
    await set_online(box["id"])
    engine = app.state.router_engine
    engine.load.acquire(box["id"])
    payload = {"model": "model-a", "messages": []}
    task = asyncio.create_task(engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=False, request_id="r-lifted")))
    await _until(lambda: engine.load.queued(box["id"]) == 1)
    await _set_limit(admin_client, box["id"], 0)  # unlimited from now on
    routed = await asyncio.wait_for(task, 5)
    assert routed.status_code == 200 and engine.load.queued(box["id"]) == 0
    engine.load.release(box["id"])


# ------------------------------------------------------------------ a real client hanging up (real Uvicorn listener)
@pytest.fixture
async def live_gateway(settings, monkeypatch, fake_transport):
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", str(_free_port()))
    monkeypatch.setenv("API_PORT", str(_free_port()))
    monkeypatch.setenv("LOG_LEVEL", "warning")
    live = Settings()
    application = create_app(live, http_transport=fake_transport, disable_health_loop=True)
    servers = build_servers(live, application)
    serving = asyncio.gather(*(server._serve() for server in servers))
    try:
        async with asyncio.timeout(20):
            while not all(server.started for server in servers):
                assert not serving.done(), "a listener failed to start"
                await asyncio.sleep(0.05)
        yield live, application
    finally:
        for server in servers:
            server.should_exit = True
        await serving


async def test_a_client_that_hangs_up_while_queued_leaves_the_line(live_gateway, fake_transport):
    live, application = live_gateway
    fake = fake_transport.add(FakeBackend("gpu.local"))
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{live.effective_port}") as admin:
        assert (await admin.post("/api/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})).status_code == 200
        resp = await admin.post("/api/admin/backends", json={"name": "gpu", "provider_type": "llamacpp", "base_url": "http://gpu.local:8080", "max_concurrent_requests": 1})
        assert resp.status_code == 201, resp.text
        box = resp.json()
        assert (await admin.post(f"/api/admin/backends/{box['id']}/test")).status_code == 200
    engine = application.state.router_engine
    engine.load.acquire(box["id"])  # its only slot is busy
    subscription = application.state.event_bus.subscribe()
    try:
        # a plain HTTP/1.1 client on the inference port (no API key needed out of the box), hanging up mid-wait
        reader, writer = await asyncio.open_connection("127.0.0.1", live.effective_api_port)
        body = b'{"model": "model-a", "messages": [{"role": "user", "content": "hi"}], "stream": true}'
        writer.write(
            b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode() + body
        )
        await writer.drain()
        await _until(lambda: engine.load.queued(box["id"]) == 1)
        writer.close()
        await writer.wait_closed()
        await _until(lambda: engine.load.queued(box["id"]) == 0)  # it left the line ...
    finally:
        engine.load.release(box["id"])  # never leaves the listener waiting on a request at shutdown
    await asyncio.sleep(0.1)
    assert fake.requests == [] and engine.load.active(box["id"]) == 0  # ... and never reached the server
    seen = []
    while not subscription.queue.empty():
        seen.append(subscription.queue.get_nowait())
    assert any(e["type"] == "REQUEST_COMPLETED" and e["status_code"] == 499 for e in seen)
    subscription.close()
