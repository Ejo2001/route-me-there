"""Shared pytest fixtures: isolated data dir + SQLite DB per test, ASGI test client."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from types import SimpleNamespace

import httpx
import pytest
from asgi_lifespan import LifespanManager

from app.core.config import Settings, reset_settings_cache
from tests.fakes import FakeTransport

ADMIN_USER = "admin"
ADMIN_PASSWORD = "correct-horse-battery"
GIB = 1024**3


class FakePsutil:
    """Fixed host readings (12.5% CPU on 8 cores, 6 of 16 GiB in use); tests change the attributes as needed."""

    def __init__(self) -> None:
        self.cpu = 12.5
        self.cores = 8
        self.total = 16 * GIB
        self.available = 10 * GIB

    def cpu_percent(self, interval=None) -> float:
        return self.cpu

    def cpu_count(self) -> int:
        return self.cores

    def virtual_memory(self) -> SimpleNamespace:
        return SimpleNamespace(total=self.total, available=self.available, percent=round((self.total - self.available) / self.total * 100, 1))


def wizard_headers(application) -> dict[str, str]:
    """What an operator sends the first-run wizard: the setup code RMT printed in its log (needs a started app)."""
    from app.api.auth import SETUP_CODE_HEADER
    from app.core.security import setup_code

    return {SETUP_CODE_HEADER: setup_code(application.state.secret)}


@pytest.fixture(autouse=True)
def fake_hardware(monkeypatch) -> FakePsutil:
    """psutil is never asked about the machine running the tests: every hardware reading is deterministic."""
    from app.services import hardware

    fake = FakePsutil()
    monkeypatch.setattr(hardware, "psutil", fake)
    return fake


@pytest.fixture
def settings(request, tmp_path, monkeypatch) -> Settings:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("RMT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("TLS_ENABLED", "false")
    monkeypatch.setenv("RMT_ADMIN_USER", ADMIN_USER)
    monkeypatch.setenv("RMT_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("HEALTH_CHECK_INTERVAL_SECONDS", "3600")
    monkeypatch.setenv("WOL_POLL_INTERVAL_SECONDS", "0.05")
    monkeypatch.setenv("FRONTEND_DIST", str(tmp_path / "no-dist"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # Tests marked `external_db` run against RMT_TEST_DATABASE_URL when it is set (CI: PostgreSQL and MySQL service
    # containers); every other test, and these without it, use a SQLite file of their own.
    if os.environ.get("RMT_TEST_DATABASE_URL") and request.node.get_closest_marker("external_db") is not None:
        monkeypatch.setenv("DATABASE_URL", os.environ["RMT_TEST_DATABASE_URL"])
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("RMT_SECRET_KEY", raising=False)
    reset_settings_cache()
    yield Settings()
    reset_settings_cache()


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def wol_calls(monkeypatch):
    """Replace the real UDP magic packet sender with a recorder."""
    calls: list[tuple[str, str, int]] = []

    async def _fake_send(mac, broadcast_ip="255.255.255.255", port=9):
        calls.append((mac, broadcast_ip, port))

    from app.services import wol_service

    monkeypatch.setattr(wol_service, "send_magic_packet", _fake_send)
    return calls


@pytest.fixture
async def app(request, settings, fake_transport, wol_calls):
    """The suite talks to /v1 through the admin app with API keys, so it runs with "Allow /v1 on the admin port"
    and "Require API keys" switched ON. Tests marked `gateway_defaults` get the untouched out-of-the-box settings."""
    from app.api.admin_gateway import get_or_create_gateway_settings
    from app.main import create_app
    from app.services.bootstrap import load_gateway_state

    application = create_app(settings, http_transport=fake_transport, disable_health_loop=True)
    async with LifespanManager(application, startup_timeout=30, shutdown_timeout=30):
        if request.node.get_closest_marker("gateway_defaults") is None:
            async with application.state.db.session_factory() as session:
                row = await get_or_create_gateway_settings(session)
                row.allow_v1_on_admin_port = True
                row.require_api_keys = True
                await session.commit()
            await load_gateway_state(application)
        yield application


@pytest.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


@pytest.fixture
async def admin_client(client: httpx.AsyncClient) -> httpx.AsyncClient:
    resp = await client.post("/api/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    assert resp.status_code == 200, resp.text
    return client


@pytest.fixture
def make_backend(admin_client):
    async def _make(name: str = "local-llama", **overrides):
        payload = {
            "name": name,
            "provider_type": "llamacpp",
            "base_url": f"http://{name}.local:8080",
            "health_check_path": "/v1/models",
        }
        payload.update(overrides)
        resp = await admin_client.post("/api/admin/backends", json=payload)
        assert resp.status_code == 201, resp.text
        return resp.json()

    return _make


@pytest.fixture
def make_route(admin_client):
    async def _make(**payload):
        resp = await admin_client.post("/api/admin/routes", json=payload)
        assert resp.status_code == 201, resp.text
        return resp.json()

    return _make


@pytest.fixture
def make_api_key(admin_client):
    async def _make(name: str = "test-key", rate_limit_rpm: int | None = None, **extra):
        resp = await admin_client.post("/api/admin/keys", json={"name": name, "rate_limit_rpm": rate_limit_rpm, **extra})
        assert resp.status_code == 201, resp.text
        return resp.json()

    return _make


@pytest.fixture
def set_online(admin_client):
    """Probe a backend through the admin test endpoint so its status reflects the fake upstream."""

    async def _set(backend_id: int) -> dict:
        resp = await admin_client.post(f"/api/admin/backends/{backend_id}/test")
        assert resp.status_code == 200, resp.text
        return resp.json()

    return _set


@pytest.fixture
def auth_header():
    def _hdr(raw_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {raw_key}"}

    return _hdr


@pytest.fixture
def events(app):
    """Subscribe to the event bus and return a drain() helper."""
    sub = app.state.event_bus.subscribe()

    def drain() -> list[dict]:
        out = []
        while not sub.queue.empty():
            out.append(sub.queue.get_nowait())
        return out

    yield drain
    sub.close()
