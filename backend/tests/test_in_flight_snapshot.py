"""A topology that connects while requests are running gets them in its opening SNAPSHOT (`in_flight`)."""
from __future__ import annotations

import asyncio

from app.api import ws as ws_module
from app.services.in_flight import REQUEST_TTL_SECONDS, InFlightRequests
from app.services.router_engine import ProxyRequest
from tests.fakes import FakeBackend, WSClient


def test_in_flight_follows_each_request_until_it_ends():
    clock = [100.0]
    tracker = InFlightRequests(clock=lambda: clock[0])
    tracker.observe({"type": "ROUTE_DECISION", "request_id": "never-started"})  # unknown ids are ignored
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "a", "model": "m"})
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "b", "model": "m"})
    clock[0] += 1.5
    tracker.observe({"type": "ROUTE_DECISION", "request_id": "a", "backend_id": 1})
    tracker.observe({"type": "STREAM_STARTED", "request_id": "a", "backend_id": 1})
    snap = tracker.snapshot()
    assert [r["request_id"] for r in snap] == ["a", "b"]
    assert snap[0]["age_ms"] == 1500
    assert [e["type"] for e in snap[0]["events"]] == ["REQUEST_STARTED", "ROUTE_DECISION", "STREAM_STARTED"]

    tracker.observe({"type": "STREAM_FINISHED", "request_id": "a"})
    tracker.observe({"type": "REQUEST_FAILED", "request_id": "b"})
    assert tracker.snapshot() == []


def test_in_flight_drops_requests_whose_end_was_never_seen():
    clock = [0.0]
    tracker = InFlightRequests(clock=lambda: clock[0])
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "lost"})
    clock[0] = REQUEST_TTL_SECONDS + 1
    assert tracker.snapshot() == []


def test_a_request_queued_upstream_outlives_the_ui_ghost_age():
    """Waiting in an upstream's queue publishes nothing: it must still be listed long after the UI's 90 s ghost age."""
    clock = [0.0]
    tracker = InFlightRequests(clock=lambda: clock[0])
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "queued", "user_id": 2})
    tracker.observe({"type": "ROUTE_DECISION", "request_id": "queued", "backend_id": 1})
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "other", "user_id": 3})
    clock[0] = 300.0
    assert tracker.ids() == ["queued", "other"]
    assert tracker.ids(lambda e: e.get("user_id") == 2) == ["queued"]
    tracker.observe({"type": "REQUEST_COMPLETED", "request_id": "queued"})
    assert tracker.ids() == ["other"]


def test_in_flight_snapshot_filters_whole_requests():
    tracker = InFlightRequests()
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "mine", "user_id": 2})
    tracker.observe({"type": "REQUEST_STARTED", "request_id": "theirs", "user_id": 3})
    assert [r["request_id"] for r in tracker.snapshot(lambda e: e.get("user_id") == 2)] == ["mine"]


async def _running_request(app, make_backend, set_online, fake_transport, request_id: str):
    fake_transport.add(FakeBackend("box.local"))
    box = await make_backend("box", base_url="http://box.local:8080")
    await set_online(box["id"])
    payload = {"model": "model-a", "messages": [], "stream": True}
    routed = await app.state.router_engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=True, request_id=request_id))
    return box, routed


async def test_topology_socket_opened_mid_request_receives_it(app, admin_client, make_backend, set_online, fake_transport):
    box, routed = await _running_request(app, make_backend, set_online, fake_transport, "r-running")
    ws = WSClient(app, "/api/ws/events", cookies={"rmt_session": admin_client.cookies.get("rmt_session")})
    assert (await ws.connect())["type"] == "websocket.accept"
    snapshot = await ws.receive_json()
    assert snapshot["type"] == "SNAPSHOT"
    [request] = snapshot["in_flight"]
    assert request["request_id"] == "r-running" and request["age_ms"] >= 0
    types = [e["type"] for e in request["events"]]
    assert types[0] == "REQUEST_STARTED" and "ROUTE_DECISION" in types
    assert any(e.get("backend_id") == box["id"] for e in request["events"])
    await ws.close()

    await routed.body_iter.close()  # the request ends: a socket opened now no longer sees it
    assert app.state.router_engine.in_flight.snapshot() == []


async def test_kiosk_socket_opened_mid_request_receives_it_with_privacy(app, client, admin_client, make_backend, set_online, fake_transport):
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_show_models": False})
    _, routed = await _running_request(app, make_backend, set_online, fake_transport, "r-kiosk")
    passcode = (await client.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200
    cookie_name = f"{app.state.settings.cookie_name}_kiosk"
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={cookie_name: client.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.accept"
    snapshot = await ws.receive_json()
    [request] = snapshot["in_flight"]
    assert request["request_id"] == "r-kiosk"
    assert all(e.get("model") in (None, "model hidden") for e in request["events"])
    await ws.close()
    await routed.body_iter.close()


async def test_kiosk_socket_answers_a_snapshot_request_with_the_requests_still_running(app, client, admin_client, make_backend, set_online, fake_transport):
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    _, routed = await _running_request(app, make_backend, set_online, fake_transport, "r-again")
    passcode = (await client.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200
    cookie_name = f"{app.state.settings.cookie_name}_kiosk"
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={cookie_name: client.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.accept"
    assert [r["request_id"] for r in (await ws.receive_json())["in_flight"]] == ["r-again"]
    await ws.send_text("snapshot")
    again = await ws.receive_json()
    assert again["type"] == "SNAPSHOT" and [r["request_id"] for r in again["in_flight"]] == ["r-again"]
    await ws.close()
    await routed.body_iter.close()


async def test_request_started_is_published_while_the_upstream_still_queues_it(app, make_backend, set_online, fake_transport, events):
    """Every request shows up the moment it reaches the gateway, long before a busy server sends its first byte."""
    fake_transport.add(FakeBackend("slow.local", ttfb=30.0))
    box = await make_backend("slow", base_url="http://slow.local:8080")
    await set_online(box["id"])
    events()
    payload = {"model": "model-a", "messages": [], "stream": True}
    engine = app.state.router_engine
    task = asyncio.create_task(engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=True, request_id="r-queued")))
    try:
        for _ in range(100):
            if "r-queued" in engine.in_flight.ids():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert not task.done()  # still waiting for the upstream
        seen = [(e["type"], e.get("backend_id")) for e in events() if e.get("request_id") == "r-queued"]
        assert seen == [("REQUEST_STARTED", None), ("ROUTE_DECISION", box["id"])]
        assert engine.in_flight.ids() == ["r-queued"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert engine.in_flight.ids() == []


async def test_topology_heartbeat_lists_the_requests_still_open(app, admin_client, make_backend, set_online, fake_transport, monkeypatch):
    monkeypatch.setattr(ws_module, "HEARTBEAT_SECONDS", 0.05)
    _, routed = await _running_request(app, make_backend, set_online, fake_transport, "r-beat")
    ws = WSClient(app, "/api/ws/events", cookies={"rmt_session": admin_client.cookies.get("rmt_session")})
    assert (await ws.connect())["type"] == "websocket.accept"
    assert (await ws.receive_json())["type"] == "SNAPSHOT"
    beat = await ws.receive_json()
    while beat["type"] != "HEARTBEAT":
        beat = await ws.receive_json()
    assert beat["in_flight_ids"] == ["r-beat"]
    await ws.close()
    await routed.body_iter.close()
