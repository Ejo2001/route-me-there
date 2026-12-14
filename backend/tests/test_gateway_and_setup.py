"""Gateway settings (name + alias path), the /api/<slug>/v1 alias, and the database step of the setup wizard."""
from __future__ import annotations

import json
import os
import stat

import httpx
import pytest
from asgi_lifespan import LifespanManager

from app.db.urls import DatabaseUrlError, build_database_url, engine_of, normalize_database_url, redact_database_url
from tests.conftest import wizard_headers
from tests.fakes import FakeBackend


# ------------------------------------------------------------------ url helpers
def test_build_and_normalize_database_urls():
    assert build_database_url("postgresql", host="db", database="rmt", username="rmt", password="p@ss:w/rd") == "postgresql+asyncpg://rmt:p%40ss%3Aw%2Frd@db:5432/rmt"
    assert build_database_url("mysql", host="::1", port=3307, database="rmt", username="u") == "mysql+aiomysql://u@[::1]:3307/rmt"
    assert build_database_url("postgresql", uri="postgres://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    assert build_database_url("mysql", uri="mariadb+pymysql://u:p@h:3306/db") == "mysql+aiomysql://u:p@h:3306/db"
    assert build_database_url("sqlite", uri="sqlite:///tmp/x.db") == "sqlite+aiosqlite:///tmp/x.db"
    assert normalize_database_url("postgresql+psycopg2://u@h/db") == "postgresql+asyncpg://u@h/db"
    assert engine_of("mysql+aiomysql://u@h/db") == "mysql" and engine_of("sqlite+aiosqlite:///x") == "sqlite"
    assert redact_database_url("postgresql+asyncpg://rmt:secret@db:5432/rmt") == "postgresql+asyncpg://rmt:***@db:5432/rmt"
    with pytest.raises(DatabaseUrlError):
        build_database_url("postgresql", uri="mysql://u@h/db")  # engine mismatch
    with pytest.raises(DatabaseUrlError):
        build_database_url("postgresql", host="", database="d", username="u")
    with pytest.raises(DatabaseUrlError):
        build_database_url("sqlite")
    with pytest.raises(DatabaseUrlError):
        normalize_database_url("oracle://u@h/db")


# ------------------------------------------------------------------ gateway settings + alias
async def test_gateway_settings_and_endpoint_alias(client, admin_client, app, make_backend, make_api_key, fake_transport, auth_header):
    assert (await client.get("/api/admin/gateway", headers={"Cookie": ""})).status_code == 401
    current = (await admin_client.get("/api/admin/gateway")).json()
    assert current["name"] == "RMT Gateway" and current["endpoint_slug"] is None and current["api_paths"] == ["/v1"]

    assert (await admin_client.put("/api/admin/gateway", json={"endpoint_slug": "admin"})).status_code == 422
    assert (await admin_client.put("/api/admin/gateway", json={"endpoint_slug": "Bad Slug!"})).status_code == 422
    assert (await admin_client.put("/api/admin/gateway", json={"name": "  "})).status_code == 422

    updated = await admin_client.put("/api/admin/gateway", json={"name": "Homelab AI Gateway", "endpoint_slug": "/api/Homelab-AI/v1"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Homelab AI Gateway" and updated.json()["endpoint_slug"] == "homelab-ai"
    assert updated.json()["api_paths"] == ["/v1", "/api/homelab-ai/v1"]
    assert app.state.gateway_slug == "homelab-ai"

    fake_transport.add(FakeBackend("srv.local"))
    await make_backend("srv", base_url="http://srv.local:8080")
    key = await make_api_key()
    direct = await client.get("/v1/models", headers=auth_header(key["raw_key"]))
    aliased = await client.get("/api/homelab-ai/v1/models", headers=auth_header(key["raw_key"]))
    assert aliased.status_code == 200 and aliased.json() == direct.json()
    chat = await client.post("/api/homelab-ai/v1/chat/completions", json={"model": "model-a", "messages": []}, headers=auth_header(key["raw_key"]))
    assert chat.status_code == 200 and chat.headers["x-rmt-routed-backend"] == "srv"
    assert (await client.get("/api/homelab-ai/v1/models")).status_code == 401  # still needs an API key
    assert (await client.get("/api/other/v1/models", headers=auth_header(key["raw_key"]))).status_code == 404

    cleared = await admin_client.put("/api/admin/gateway", json={"endpoint_slug": ""})
    assert cleared.json()["endpoint_slug"] is None and cleared.json()["api_paths"] == ["/v1"]
    assert (await client.get("/api/homelab-ai/v1/models", headers=auth_header(key["raw_key"]))).status_code == 404
    assert (await admin_client.get("/api/admin/gateway")).json()["name"] == "Homelab AI Gateway"


# ------------------------------------------------------------------ setup wizard: database step
def _fresh_app(monkeypatch):
    monkeypatch.delenv("RMT_ADMIN_USER", raising=False)
    monkeypatch.delenv("RMT_ADMIN_PASSWORD", raising=False)
    from app.core.config import Settings, reset_settings_cache
    from app.main import create_app

    reset_settings_cache()
    settings = Settings()
    return create_app(settings, disable_health_loop=True), settings


async def test_setup_test_db_endpoint(settings, monkeypatch):
    application, _ = _fresh_app(monkeypatch)
    async with LifespanManager(application):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t", headers=wizard_headers(application)) as c:
            ok = await c.post("/api/auth/setup/test-db", json={"engine": "sqlite"})
            assert ok.status_code == 200 and ok.json()["ok"] is True and ok.json()["engine"] == "sqlite"
            sqlite_uri = f"sqlite+aiosqlite:///{(settings.data_dir / 'probe.db').as_posix()}"
            ok = await c.post("/api/auth/setup/test-db", json={"engine": "sqlite", "uri": sqlite_uri})
            assert ok.status_code == 200 and ok.json()["ok"] is True and ok.json()["server_version"]
            pg = await c.post("/api/auth/setup/test-db", json={"engine": "postgresql", "host": "127.0.0.1", "port": 1, "database": "rmt", "username": "rmt", "password": "x"})
            assert pg.status_code == 200 and pg.json()["ok"] is False and pg.json()["detail"].startswith("Connection failed")
            my = await c.post("/api/auth/setup/test-db", json={"engine": "mysql", "host": "127.0.0.1", "port": 1, "database": "rmt", "username": "rmt"})
            assert my.status_code == 200 and my.json()["ok"] is False and my.json()["engine"] == "mysql"
            bad = await c.post("/api/auth/setup/test-db", json={"engine": "postgresql", "host": "", "database": "rmt", "username": "rmt"})
            assert bad.status_code == 422 and "Host is required" in bad.text
            mismatch = await c.post("/api/auth/setup/test-db", json={"engine": "postgresql", "uri": "mysql://u@h/db"})
            assert mismatch.status_code == 422


async def test_setup_switches_database_persists_config_and_survives_restart(settings, monkeypatch):
    application, app_settings = _fresh_app(monkeypatch)
    other = settings.data_dir / "production.db"
    other_url = f"sqlite+aiosqlite:///{other.as_posix()}"
    async with LifespanManager(application):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t", headers=wizard_headers(application)) as c:
            assert application.state.db.url == app_settings.default_sqlite_url
            # A server that cannot be reached is refused before anything is switched.
            refused = await c.post("/api/auth/setup", json={
                "username": "owner", "password": "longpassword1",
                "database": {"engine": "postgresql", "host": "127.0.0.1", "port": 1, "database": "rmt", "username": "rmt", "password": "x"},
            })
            assert refused.status_code == 400 and "Database connection failed" in refused.text
            assert application.state.db.url == app_settings.default_sqlite_url and not app_settings.db_config_file.exists()

            # The wizard-chosen database (a second SQLite file stands in for PostgreSQL/MySQL here) is hot-swapped in.
            resp = await c.post("/api/auth/setup", json={
                "username": "owner", "password": "longpassword1", "gateway_name": "Prod Gateway",
                "database": {"engine": "sqlite", "uri": other_url},
            })
            assert resp.status_code == 201, resp.text
            assert application.state.db.url == other_url and other.exists()
            assert application.state.router_engine._sessions is application.state.db.session_factory
            assert application.state.health_worker._sessions is application.state.db.session_factory
            assert (await c.get("/api/auth/me")).json()["username"] == "owner"
            assert (await c.get("/api/admin/gateway")).json()["name"] == "Prod Gateway"
            assert (await c.get("/api/admin/backends")).json() == []
            assert (await c.post("/api/auth/setup/test-db", json={"engine": "sqlite"})).status_code == 409

    cfg = app_settings.db_config_file
    assert cfg.is_file() and stat.S_IMODE(os.stat(cfg).st_mode) == 0o600
    raw = json.loads(cfg.read_text())
    assert raw["engine"] == "sqlite" and raw["database_url_encrypted"] != other_url and raw["redacted_url"] == other_url
    assert application.state.secret_box.decrypt(raw["database_url_encrypted"]) == other_url
    assert redact_database_url("postgresql+asyncpg://rmt:secret@db/rmt") == "postgresql+asyncpg://rmt:***@db/rmt"

    # Restart: config.py picks the persisted database up again and the admin account is there.
    restarted, restarted_settings = _fresh_app(monkeypatch)
    async with LifespanManager(restarted):
        assert restarted.state.db.url == other_url
        assert restarted_settings.effective_database_url == other_url
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url="http://t") as c:
            status = (await c.get("/api/auth/setup-status")).json()
            assert status["needs_setup"] is False and status["database_engine"] == "sqlite"
            login = await c.post("/api/auth/login", json={"username": "owner", "password": "longpassword1"})
            assert login.status_code == 200


async def test_forced_database_url_blocks_wizard_database_step(settings, monkeypatch):
    forced = f"sqlite+aiosqlite:///{(settings.data_dir / 'forced.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", forced)
    application, app_settings = _fresh_app(monkeypatch)
    # a stale db_config.json must be ignored when the environment forces the URL
    from app.core.config import save_persisted_db_config

    save_persisted_db_config(app_settings, "sqlite+aiosqlite:///ignored.db", lambda s: s, {"engine": "sqlite"})
    app_settings.apply_persisted_database(None, None)
    async with LifespanManager(application):
        assert application.state.db.url == forced
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t", headers=wizard_headers(application)) as c:
            status = (await c.get("/api/auth/setup-status")).json()
            assert status == {"needs_setup": True, "database_url_forced": True, "database_engine": "sqlite"}
            assert (await c.post("/api/auth/setup/test-db", json={"engine": "postgresql", "host": "h", "database": "d", "username": "u"})).status_code == 409
            denied = await c.post("/api/auth/setup", json={"username": "owner", "password": "longpassword1", "database": {"engine": "postgresql", "host": "h", "database": "d", "username": "u"}})
            assert denied.status_code == 409
            ok = await c.post("/api/auth/setup", json={"username": "owner", "password": "longpassword1"})
            assert ok.status_code == 201 and application.state.db.url == forced


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
async def test_unset_or_empty_database_url_leaves_the_database_to_the_wizard(settings, monkeypatch, value):
    """Compose passes an empty DATABASE_URL when deploy/.env leaves it blank: that must behave exactly like no
    DATABASE_URL at all. SQLite in the data directory, the wizard's database step offered, and the engine the wizard
    stores used on the next start (a forced DATABASE_URL ignores it, see above)."""
    if value is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", value)
    application, app_settings = _fresh_app(monkeypatch)
    async with LifespanManager(application):
        assert application.state.db.url == f"sqlite+aiosqlite:///{(settings.data_dir / 'rmt.db').as_posix()}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t", headers=wizard_headers(application)) as c:
            status = (await c.get("/api/auth/setup-status")).json()
            assert status == {"needs_setup": True, "database_url_forced": False, "database_engine": "sqlite"}
    from app.core.config import save_persisted_db_config

    chosen = f"sqlite+aiosqlite:///{(settings.data_dir / 'chosen.db').as_posix()}"
    save_persisted_db_config(app_settings, chosen, application.state.secret_box.encrypt, {"engine": "sqlite"})
    restarted, restarted_settings = _fresh_app(monkeypatch)
    async with LifespanManager(restarted):
        assert restarted.state.db.url == chosen and not restarted_settings.database_url_is_forced
