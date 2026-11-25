"""The gateway host's CPU / memory on the live topology: read with psutil on demand (mocked here, see
`conftest.fake_hardware`), sent per socket as SNAPSHOT `hardware` and HARDWARE frames, and on the kiosk only while
"Show Hardware Metrics on Kiosk" is on."""
from __future__ import annotations

from app.api import kiosk as kiosk_module
from app.api import ws as ws_module
from app.db.models import GatewaySettings
from app.services.hardware import HardwareMonitor
from tests.conftest import GIB
from tests.fakes import WSClient
from tests.test_race_timeout_kiosk import _kiosk_unlock

SAMPLE = {"cpu_percent": 12.5, "cpu_count": 8, "memory_percent": 37.5, "memory_used_bytes": 6 * GIB, "memory_total_bytes": 16 * GIB}


async def _next(ws: WSClient, kind: str, limit: int = 50) -> dict:
    for _ in range(limit):
        frame = await ws.receive_json()
        if frame["type"] == kind:
            return frame
    raise AssertionError(f"no {kind} frame")


def test_monitor_reads_cpu_and_memory_and_caches_them_for_a_second(fake_hardware):
    clock = [100.0]
    monitor = HardwareMonitor(clock=lambda: clock[0])
    assert monitor.sample() == SAMPLE  # used = total - available, so it agrees with the percentage
    fake_hardware.cpu = 80.0
    fake_hardware.available = 4 * GIB
    assert monitor.sample()["cpu_percent"] == 12.5  # any number of sockets: one reading per second
    clock[0] += 1.0
    assert monitor.sample() == {**SAMPLE, "cpu_percent": 80.0, "memory_percent": 75.0, "memory_used_bytes": 12 * GIB}


async def test_topology_socket_carries_the_gateway_hardware(app, admin_client, monkeypatch):
    monkeypatch.setattr(ws_module, "HARDWARE_SECONDS", 0.05)
    ws = WSClient(app, "/api/ws/events", cookies={"rmt_session": admin_client.cookies.get("rmt_session")})
    assert (await ws.connect())["type"] == "websocket.accept"
    snapshot = await ws.receive_json()
    assert snapshot["type"] == "SNAPSHOT" and snapshot["hardware"] == SAMPLE  # shown at once, before the first tick
    frame = await _next(ws, "HARDWARE")
    assert {k: frame[k] for k in SAMPLE} == SAMPLE
    await ws.close()


async def test_kiosk_gets_the_hardware_only_while_the_admin_allows_it(app, client, admin_client, monkeypatch):
    monkeypatch.setattr(kiosk_module, "HARDWARE_SECONDS", 0.05)
    monkeypatch.setattr(kiosk_module, "HEARTBEAT_SECONDS", 0.1)
    settings = (await admin_client.get("/api/admin/gateway")).json()
    assert settings["kiosk_show_hardware"] is False  # off by default
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    await _kiosk_unlock(client)
    assert (await client.get("/api/kiosk/topology")).json()["show_hardware"] is False
    cookie_name = f"{app.state.settings.cookie_name}_kiosk"
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={cookie_name: client.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.accept"
    assert "hardware" not in await ws.receive_json()
    await _next(ws, "HEARTBEAT")
    await _next(ws, "HEARTBEAT")  # 0.2 s with a 0.05 s hardware tick: none was sent

    async with app.state.db.session_factory() as session:  # the admin switches it on (the kiosk browser has no admin session)
        row = await session.get(GatewaySettings, 1)
        row.kiosk_show_hardware = True
        await session.commit()
    frame = await _next(ws, "HARDWARE")  # picked up at the next heartbeat, without a reconnect
    assert frame["cpu_percent"] == 12.5 and frame["memory_total_bytes"] == 16 * GIB
    await ws.send_text("snapshot")
    assert (await _next(ws, "SNAPSHOT"))["hardware"] == SAMPLE
    await ws.close()
    assert (await client.get("/api/kiosk/topology")).json()["show_hardware"] is True


async def test_kiosk_hardware_switch_is_saved(admin_client):
    resp = await admin_client.put("/api/admin/gateway", json={"kiosk_show_hardware": True})
    assert resp.status_code == 200 and resp.json()["kiosk_show_hardware"] is True
    assert (await admin_client.get("/api/admin/gateway")).json()["kiosk_show_hardware"] is True
