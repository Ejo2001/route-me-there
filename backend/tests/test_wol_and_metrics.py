"""Phase 3: Wake-on-LAN packets/webhooks, event bus, WebSocket, health worker, Prometheus & Zabbix endpoints."""
from __future__ import annotations

import asyncio
import socket
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import BackendServer, BackendStatus
from app.services import wol_service
from app.services.event_bus import InMemoryEventBus, make_event
from app.services.health_worker import HealthWorker
from tests.fakes import FakeBackend, WSClient

MAC = "AA:BB:CC:DD:EE:FF"
METRIC_NAMES = [
    "rmt_requests_total",
    "rmt_active_connections",
    "rmt_request_duration_seconds",
    "rmt_time_to_first_token_seconds",
    "rmt_race_wins_total",
    "rmt_race_cancelled_total",
    "rmt_tokens_processed_total",
    "rmt_backend_up",
    "rmt_wol_triggers_total",
]


# ------------------------------------------------------------------ WoL
def test_magic_packet_layout():
    packet = wol_service.build_magic_packet("aa-bb-cc-dd-ee-ff")
    assert len(packet) == 102
    assert packet[:6] == b"\xff" * 6
    assert packet[6:] == bytes.fromhex("aabbccddeeff") * 16
    assert wol_service.build_magic_packet(MAC) == packet
    with pytest.raises(ValueError):
        wol_service.build_magic_packet("not-a-mac")


async def test_udp_magic_packet_is_actually_sent():
    """The real sender (unpatched) delivers a magic packet to a listening UDP socket."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.bind(("127.0.0.1", 0))
    listener.setblocking(False)
    port = listener.getsockname()[1]
    try:
        await wol_service.send_magic_packet(MAC, "127.0.0.1", port)
        data = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(listener, 1024), timeout=2)
    finally:
        listener.close()
    assert data == wol_service.build_magic_packet(MAC)


async def test_manual_wake_uses_magic_packet_and_webhook(admin_client, app, make_backend, fake_transport, wol_calls, events):
    relay = fake_transport.add(FakeBackend("relay.local"))
    backend = await make_backend(
        "sleepy", wol_enabled=True, mac_address=MAC, broadcast_ip="10.0.0.255", wol_port=7,
        wol_webhook_url="http://relay.local/hooks/wake", wol_webhook_token="relay-secret",
    )
    resp = await admin_client.post(f"/api/admin/backends/{backend['id']}/wake")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["methods"] == ["magic_packet", "webhook"]
    assert wol_calls == [(MAC, "10.0.0.255", 7)]
    assert relay.requests == [{"webhook": {"mac": MAC, "backend_name": "sleepy"}, "auth": "Bearer relay-secret"}]
    assert (await admin_client.get(f"/api/admin/backends/{backend['id']}")).json()["status"] == "WAKING"
    evs = events()
    wol_event = next(e for e in evs if e["type"] == "WOL_TRIGGERED")
    assert wol_event["backend"] == "sleepy" and wol_event["methods"] == ["magic_packet", "webhook"]
    assert any(e["type"] == "BACKEND_STATUS" and e["status"] == "WAKING" for e in evs)
    metrics_text = app.state.metrics.render()[0].decode()
    assert 'rmt_wol_triggers_total{backend="sleepy",result="success"} 1.0' in metrics_text
    assert 'rmt_backend_up{backend="sleepy",provider_type="llamacpp"} 2.0' in metrics_text


async def test_wake_webhook_failure_is_reported(admin_client, make_backend, fake_transport, wol_calls):
    fake_transport.add(FakeBackend("relay.local", fail_connect=True))
    backend = await make_backend("hooked", wol_enabled=True, wol_webhook_url="http://relay.local/wake")
    resp = await admin_client.post(f"/api/admin/backends/{backend['id']}/wake")
    assert resp.status_code == 200
    assert resp.json()["ok"] is False and "webhook" in resp.json()["detail"]
    plain = await make_backend("plain")
    assert (await admin_client.post(f"/api/admin/backends/{plain['id']}/wake")).status_code == 422


# ------------------------------------------------------------------ event bus
async def test_in_memory_bus_fanout_and_overflow():
    bus = InMemoryEventBus(maxsize=3)
    a, b = bus.subscribe(), bus.subscribe()
    for i in range(5):
        await bus.publish(make_event("T", n=i))
    assert bus.subscriber_count == 2 and bus.published == 5
    got = [(await a.get())["n"] for _ in range(3)]
    assert got == [2, 3, 4] and a.dropped == 2
    assert b.queue.qsize() == 3
    a.close()
    assert bus.subscriber_count == 1
    bus.publish_nowait(make_event("T", n=99))
    await asyncio.sleep(0)
    assert (await asyncio.wait_for(b.get(), 1))["n"] == 3  # 2 was dropped to make room for 99


# ------------------------------------------------------------------ websocket
async def test_websocket_rejects_unauthenticated(app):
    ws = WSClient(app, "/api/ws/events")
    first = await ws.connect()
    assert first["type"] == "websocket.close" and first["code"] == 1008


async def test_websocket_streams_snapshot_and_events(admin_client, app, make_backend):
    backend = await make_backend("node-a", provider_type="ollama", base_url="http://node-a.local:11434")
    ws = WSClient(app, "/api/ws/events", cookies={"rmt_session": admin_client.cookies.get("rmt_session")})
    assert (await ws.connect())["type"] == "websocket.accept"
    snapshot = await ws.receive_json()
    assert snapshot["type"] == "SNAPSHOT"
    assert snapshot["backends"][0]["name"] == "node-a" and snapshot["backends"][0]["status"] == "OFFLINE"
    await app.state.event_bus.publish(make_event("RACE_STARTED", model="m", candidates=[]))
    event = await ws.receive_json()
    assert event["type"] == "RACE_STARTED" and event["model"] == "m"
    await ws.send_text("snapshot")
    assert (await ws.receive_json())["type"] == "SNAPSHOT"
    await ws.close()
    assert app.state.event_bus.subscriber_count == 0


# ------------------------------------------------------------------ health worker
async def test_health_worker_transitions_and_gauge(admin_client, app, make_backend, fake_transport, events):
    fake_transport.add(FakeBackend("ok.local"))
    fake_transport.add(FakeBackend("busy.local", health_status=503))
    fake_transport.add(FakeBackend("slow.local", health_delay=0.05))
    fake_transport.add(FakeBackend("locked.local", health_status=401))
    ok = await make_backend("ok", base_url="http://ok.local:8080")
    busy = await make_backend("busy", base_url="http://busy.local:8080")
    slow = await make_backend("slow", base_url="http://slow.local:8080")
    locked = await make_backend("locked", base_url="http://locked.local:8080", provider_type="openai", api_key="k")
    gone = await make_backend("gone", base_url="http://gone.local:8080")
    app.state.settings.health_degraded_latency_ms = 20.0

    await app.state.health_worker.run_once()
    statuses = {b["name"]: b for b in (await admin_client.get("/api/admin/backends")).json()}
    assert statuses["ok"]["status"] == "ONLINE" and statuses["ok"]["last_latency_ms"] is not None
    assert statuses["busy"]["status"] == "OFFLINE"
    assert statuses["slow"]["status"] == "DEGRADED"
    assert statuses["locked"]["status"] == "DEGRADED"
    assert statuses["gone"]["status"] == "OFFLINE" and statuses["gone"]["last_checked_at"] is not None

    metrics_text = app.state.metrics.render()[0].decode()
    assert 'rmt_backend_up{backend="ok",provider_type="llamacpp"} 1.0' in metrics_text
    assert 'rmt_backend_up{backend="busy",provider_type="llamacpp"} 0.0' in metrics_text
    assert 'rmt_backend_up{backend="slow",provider_type="llamacpp"} 1.0' in metrics_text
    changed = [e for e in events() if e["type"] == "BACKEND_STATUS" and e["changed"]]
    assert {e["backend"] for e in changed} == {"ok", "slow", "locked"}

    # Steady state: a second cycle emits no BACKEND_STATUS (only latency refreshes)
    await app.state.health_worker.run_once()
    steady = events()
    assert [e for e in steady if e["type"] == "BACKEND_STATUS"] == []
    assert {e["backend"] for e in steady if e["type"] == "BACKEND_LATENCY"} == {"ok", "busy", "slow", "locked", "gone"}

    # ok goes down -> exactly one transition event
    fake_transport.backends["ok.local"].health_status = 500
    await app.state.health_worker.run_once()
    down = [e for e in events() if e["type"] == "BACKEND_STATUS"]
    assert len(down) == 1 and down[0]["backend"] == "ok"
    assert down[0]["status"] == "OFFLINE" and down[0]["previous_status"] == "ONLINE" and down[0]["changed"]


async def test_waking_state_is_preserved_until_timeout(admin_client, app, make_backend, fake_transport, wol_calls):
    fake_transport.add(FakeBackend("w.local", health_status=503))
    created = await make_backend("w", base_url="http://w.local:8080", wol_enabled=True, mac_address=MAC, wol_timeout_seconds=30)
    await admin_client.post(f"/api/admin/backends/{created['id']}/wake")
    await app.state.health_worker.run_once()
    assert (await admin_client.get(f"/api/admin/backends/{created['id']}")).json()["status"] == "WAKING"
    async with app.state.db.session_factory() as session:
        row = await session.get(BackendServer, created["id"])
        row.waking_since = datetime.now(timezone.utc) - timedelta(seconds=120)
        await session.commit()
    await app.state.health_worker.run_once()
    assert (await admin_client.get(f"/api/admin/backends/{created['id']}")).json()["status"] == "OFFLINE"
    fake_transport.backends["w.local"].health_status = 200
    await admin_client.post(f"/api/admin/backends/{created['id']}/wake")
    # The explicit "Test connection" action uses the full HTTP probe and clears WAKING once reachable.
    assert (await admin_client.post(f"/api/admin/backends/{created['id']}/test")).json()["status"] == "ONLINE"
    assert (await admin_client.get(f"/api/admin/backends/{created['id']}")).json()["status"] == "ONLINE"


async def test_health_loop_runs_periodically(app, make_backend, fake_transport):
    fake_transport.add(FakeBackend("loop.local"))
    await make_backend("loop", base_url="http://loop.local:8080")
    fast_settings = app.state.settings.model_copy(update={"health_check_interval_seconds": 0.02})
    worker = HealthWorker(
        fast_settings, app.state.db.session_factory, app.state.http_client, app.state.secret_box, app.state.event_bus, app.state.metrics
    )
    await worker.start()
    await asyncio.sleep(0.15)
    await worker.stop()
    assert worker.cycles >= 2
    async with app.state.db.session_factory() as session:
        assert (await session.execute(select(BackendServer.status))).scalar_one() == BackendStatus.ONLINE


# ------------------------------------------------------------------ observability endpoints
async def test_metrics_endpoint_exposes_all_metrics(client, admin_client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fake_transport.add(FakeBackend("m.local"))
    backend = await make_backend("m", base_url="http://m.local:8080")
    await set_online(backend["id"])
    await make_route(public_model_name="pub", primary_backend_id=backend["id"], primary_upstream_model="up")
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={"model": "pub", "messages": [], "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    metrics = await client.get("/metrics")
    assert metrics.status_code == 200 and metrics.headers["content-type"].startswith("text/plain")
    text = metrics.text
    for name in METRIC_NAMES:
        assert f"# TYPE {name}" in text, name
    assert 'rmt_requests_total{backend="m",fallback_used="false",model="pub",routing_mode="primary",status_code="200"} 1.0' in text
    assert 'rmt_active_connections{backend="m",model="pub"} 0.0' in text
    assert 'rmt_time_to_first_token_seconds_count{backend="m",model="pub"} 1.0' in text
    assert 'rmt_request_duration_seconds_count{backend="m",model="pub"} 1.0' in text


async def test_healthz_and_readyz(client, app):
    assert (await client.get("/healthz")).json() == {"status": "alive"}
    ready = await client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["status"] == "ready" and "db_latency_ms" in ready.json()

    async def broken_ping():
        raise ConnectionError("db down")

    app.state.db.ping = broken_ping
    not_ready = await client.get("/readyz")
    assert not_ready.status_code == 503 and not_ready.json()["status"] == "not_ready"


async def test_status_summary_for_zabbix(client, admin_client, app, make_backend, make_api_key, fake_transport, set_online, auth_header):
    fake_transport.add(FakeBackend("up.local"))
    up = await make_backend("up", base_url="http://up.local:8080")
    await set_online(up["id"])
    await make_backend("down", base_url="http://down.local:8080")
    waking = await make_backend("waking", base_url="http://waking.local:8080", wol_enabled=True, mac_address=MAC)
    await admin_client.post(f"/api/admin/backends/{waking['id']}/wake")
    key = await make_api_key()

    # Admin cookie works
    summary = (await admin_client.get("/api/v1/status/summary")).json()
    assert summary["backends_online"] == 1 and summary["backends_offline"] == 1 and summary["backends_waking"] == 1
    assert summary["active_streams"] == 0 and summary["requests_last_5m"] == 0 and summary["db_latency_ms"] >= 0
    assert [b["name"] for b in summary["backends"]] == ["up", "down", "waking"]
    assert [b["up"] for b in summary["backends"]] == [1, 0, 2]

    # Client API key works (Zabbix HTTP agent), anonymous does not unless made public
    anon = await client.get("/api/v1/status/summary", headers={"Cookie": ""})
    assert anon.status_code == 401
    keyed = await client.get("/api/v1/status/summary", headers={**auth_header(key["raw_key"]), "Cookie": ""})
    assert keyed.status_code == 200 and keyed.json()["backends_total"] == 3
    app.state.settings.status_summary_public = True
    assert (await client.get("/api/v1/status/summary", headers={"Cookie": ""})).status_code == 200


def test_settings_defaults_and_derivations(tmp_path, monkeypatch):
    for var in ("RMT_DATA_DIR", "TLS_ENABLED", "DATABASE_URL", "PORT", "COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)
    s = Settings(RMT_DATA_DIR=str(tmp_path))
    assert s.effective_database_url == f"sqlite+aiosqlite:///{tmp_path.as_posix()}/rmt.db"
    assert s.effective_cert_dir == tmp_path / "certs" and s.secret_key_file == tmp_path / ".secret_key"
    assert s.tls_enabled is True and s.effective_port == 8443 and s.effective_cookie_secure is True
    assert (s.upstream_connect_timeout, s.upstream_read_timeout, s.upstream_write_timeout, s.upstream_pool_timeout) == (10.0, 300.0, 30.0, 10.0)
    pg = Settings(RMT_DATA_DIR=str(tmp_path), DATABASE_URL="postgresql+asyncpg://u:p@db/rmt", TLS_ENABLED="false", CORS_ORIGINS="https://a.example, https://b.example")
    assert pg.effective_database_url.startswith("postgresql+asyncpg://") and not pg.is_sqlite
    assert pg.effective_port == 8080 and pg.cors_origins == ["https://a.example", "https://b.example"]


# ------------------------------------------------------------------ energy-safe health checks
def test_health_worker_has_no_wol_dependency():
    import inspect

    from app.services import health_worker as module

    source = inspect.getsource(module)
    assert "wol_service" not in source and "trigger" not in source.replace("wake-on-lan triggered", "")
    assert not hasattr(HealthWorker, "_wol")


async def test_wol_backends_use_tcp_probe_and_never_wake(admin_client, app, make_backend, fake_transport, wol_calls, events):
    """WoL backends: no HTTP request reaches the inference engine, no magic packet is ever sent by the worker."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    fake_awake = fake_transport.add(FakeBackend("127.0.0.1"))
    try:
        awake = await make_backend("awake-gpu", base_url=f"http://127.0.0.1:{port}", wol_enabled=True, mac_address=MAC, wol_check_interval_seconds=5)
        asleep_fake = fake_transport.add(FakeBackend("sleepy.local", health_status=503))
        asleep = await make_backend("sleepy-gpu", base_url="http://sleepy.local:11434", provider_type="ollama", wol_enabled=True, mac_address="AA:BB:CC:00:00:11")
        # Creating a backend runs one explicit HTTP probe and starts the sleep-safe interval:
        # right afterwards the worker leaves WoL backends alone.
        http_before = fake_awake.health_probes
        asleep_before = asleep_fake.health_probes
        assert await app.state.health_worker.run_once() == 0
        async with app.state.db.session_factory() as session:
            for row in (await session.execute(select(BackendServer))).scalars():
                row.last_checked_at = datetime.now(timezone.utc) - timedelta(seconds=3600)
            await session.commit()
        probed = await app.state.health_worker.run_once()
        assert probed == 2
        statuses = {b["name"]: b for b in (await admin_client.get("/api/admin/backends")).json()}
        assert statuses["awake-gpu"]["status"] == "ONLINE" and statuses["awake-gpu"]["last_latency_ms"] is not None
        assert statuses["sleepy-gpu"]["status"] == "OFFLINE"
        assert fake_awake.health_probes == http_before  # TCP connect only, no GET /v1/models
        assert asleep_fake.health_probes == asleep_before  # sleeping server: no HTTP at all
        assert wol_calls == []
        # Within wol_check_interval_seconds the sleeping server is left alone entirely.
        assert await app.state.health_worker.run_once() == 0
        assert wol_calls == []
    finally:
        listener.close()
    # Port closed -> TCP probe reports OFFLINE once the interval elapses.
    async with app.state.db.session_factory() as session:
        row = await session.get(BackendServer, awake["id"])
        row.last_checked_at = datetime.now(timezone.utc) - timedelta(seconds=120)
        row.wol_check_interval_seconds = 5
        await session.commit()
    app.state.settings.health_check_interval_seconds = 1
    await app.state.health_worker.run_once()
    assert (await admin_client.get(f"/api/admin/backends/{awake['id']}")).json()["status"] == "OFFLINE"
    assert any(e["type"] == "BACKEND_STATUS" and e["backend"] == "awake-gpu" and e["status"] == "OFFLINE" for e in events())
    assert wol_calls == []
    _ = asleep


async def test_tcp_probe_direct():
    from app.services.health_worker import tcp_endpoint, tcp_probe

    assert tcp_endpoint("http://10.0.0.5:8080/v1") == ("10.0.0.5", 8080)
    assert tcp_endpoint("https://api.example.com") == ("api.example.com", 443)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        result = await tcp_probe(f"http://127.0.0.1:{port}")
        assert result.status == BackendStatus.ONLINE and result.method == "tcp" and result.latency_ms is not None
    finally:
        listener.close()
    result = await tcp_probe(f"http://127.0.0.1:{port}", timeout=1)
    assert result.status == BackendStatus.OFFLINE and result.method == "tcp"
