"""Security regressions: forwarded-header trust (rate limits cannot be dodged with X-Forwarded-For), SQLite files
of the setup wizard stay in the data directory, no path traversal out of the web UI, no internals in error bodies."""
from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager

from app.__main__ import build_servers
from app.core.config import Settings, reset_settings_cache
from app.main import create_app
from tests.conftest import ADMIN_USER
from tests.test_emulation_ips_workspaces import _sse_events
from tests.test_gateway_and_setup import _fresh_app

BAD_LOGIN = {"username": ADMIN_USER, "password": "wrong-password"}


def _client(application, peer: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application, client=(peer, 40000)), base_url="http://t")


def _app_with(monkeypatch, **env: str):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    settings = Settings()
    return create_app(settings, disable_health_loop=True), settings


# ------------------------------------------------------------------ X-Forwarded-For trust
async def test_login_limit_cannot_be_dodged_with_forwarded_for(app):
    async with _client(app, "203.0.113.7") as c:
        for n in range(5):
            spoofed = {"X-Forwarded-For": f"198.51.100.{n}"}
            assert (await c.post("/api/auth/login", json=BAD_LOGIN, headers=spoofed)).status_code == 401
        blocked = await c.post("/api/auth/login", json=BAD_LOGIN, headers={"X-Forwarded-For": "198.51.100.99"})
        assert blocked.status_code == 429
    # the limit belongs to that peer only
    async with _client(app, "203.0.113.8") as other:
        assert (await other.post("/api/auth/login", json=BAD_LOGIN)).status_code == 401


async def test_forwarded_for_counts_through_a_trusted_proxy_only(settings, monkeypatch):
    application, _ = _app_with(monkeypatch, FORWARDED_ALLOW_IPS="10.0.0.0/8")
    async with LifespanManager(application), _client(application, "10.1.2.3") as proxy:
        for _ in range(5):
            assert (await proxy.post("/api/auth/login", json=BAD_LOGIN, headers={"X-Forwarded-For": "198.51.100.1"})).status_code == 401
        assert (await proxy.post("/api/auth/login", json=BAD_LOGIN, headers={"X-Forwarded-For": "198.51.100.1"})).status_code == 429
        # another client behind the same proxy is its own bucket
        assert (await proxy.post("/api/auth/login", json=BAD_LOGIN, headers={"X-Forwarded-For": "198.51.100.2"})).status_code == 401
        # a forged left-most hop does not help: the right-most untrusted hop is the client
        forged = {"X-Forwarded-For": "198.51.100.77, 198.51.100.1"}
        assert (await proxy.post("/api/auth/login", json=BAD_LOGIN, headers=forged)).status_code == 429


def test_uvicorn_leaves_forwarded_headers_to_the_app(settings):
    assert settings.forwarded_allow_ips == "127.0.0.1,::1"
    assert all(server.config.proxy_headers is False for server in build_servers(settings, create_app(settings)))


# ------------------------------------------------------------------ setup wizard: SQLite path
@pytest.mark.parametrize("where", ["outside", "traversal", "uri"])
async def test_setup_wizard_keeps_sqlite_in_the_data_directory(settings, monkeypatch, tmp_path, where):
    application, app_settings = _fresh_app(monkeypatch)
    outside = tmp_path / "elsewhere" / "evil.db"
    outside.parent.mkdir()
    uri = {
        "outside": f"sqlite+aiosqlite:///{outside.as_posix()}",
        "traversal": f"sqlite+aiosqlite:///{(app_settings.data_dir / '..' / 'elsewhere' / 'evil.db').as_posix()}",
        "uri": f"sqlite+aiosqlite:///file:{outside.as_posix()}?uri=true",
    }[where]
    async with LifespanManager(application):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t") as c:
            probe = await c.post("/api/auth/setup/test-db", json={"engine": "sqlite", "uri": uri})
            assert probe.status_code == 422 and "data directory" in probe.text
            setup = await c.post("/api/auth/setup", json={"username": "owner", "password": "longpassword1", "database": {"engine": "sqlite", "uri": uri}})
            assert setup.status_code == 422
            assert (await c.get("/api/auth/setup-status")).json()["needs_setup"] is True
        assert application.state.db.url == app_settings.default_sqlite_url
    assert not outside.exists() and not app_settings.db_config_file.exists()


# ------------------------------------------------------------------ web UI: path traversal
async def test_web_ui_never_serves_files_outside_dist(settings, monkeypatch, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>RMT</title>")
    (dist / "assets" / "app.js").write_text("console.log('ui')")
    (dist / "robots.txt").write_text("User-agent: *")
    (tmp_path / "secret.txt").write_text("TOP-SECRET")
    (dist / "leak.txt").symlink_to(tmp_path / "secret.txt")
    application, _ = _app_with(monkeypatch, FRONTEND_DIST=str(dist))
    async with LifespanManager(application), _client(application, "127.0.0.1") as c:
        assert (await c.get("/robots.txt")).text == "User-agent: *"
        assert (await c.get("/assets/app.js")).text == "console.log('ui')"
        for path in ("/%2e%2e/secret.txt", "/..%2fsecret.txt", "/%2e%2e%2f%2e%2e%2fetc/passwd", "/leak.txt"):
            resp = await c.get(path)
            assert "TOP-SECRET" not in resp.text and "root:" not in resp.text, path
            assert resp.status_code == 200 and "<title>RMT</title>" in resp.text, path  # SPA fallback
        for path in ("/assets/%2e%2e/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt"):
            resp = await c.get(path)
            assert resp.status_code == 404 and "TOP-SECRET" not in resp.text, path


# ------------------------------------------------------------------ error bodies
async def test_unhandled_errors_answer_without_internals(app):
    async def boom():
        raise RuntimeError("(sqlite3.OperationalError) [SQL: SELECT password_hash FROM users] /data/.secret_key")

    app.add_api_route("/api/test-boom", boom)
    assert app.debug is False
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.get("/api/test-boom")
    assert resp.status_code == 500 and resp.text == "Internal Server Error"


async def test_test_request_hides_internal_errors(app, admin_client, monkeypatch):
    async def broken(_proxy):
        raise RuntimeError("(sqlite3.OperationalError) [SQL: SELECT password_hash FROM users]")

    monkeypatch.setattr(app.state.router_engine, "handle", broken)
    resp = await admin_client.post("/api/admin/routes/test", json={"model": "anything"})
    result = dict(_sse_events(resp.text))["result"]
    assert result["status_code"] == 500 and result["error"].startswith("Internal error while running the test request")
    assert "password_hash" not in resp.text and "OperationalError" not in resp.text
