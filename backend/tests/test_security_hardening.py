"""Security regressions: forwarded-header trust (rate limits cannot be dodged with X-Forwarded-For), SQLite files
of the setup wizard stay in the data directory, no path traversal out of the web UI, no internals in error bodies,
stored upstream keys never leave for another server, no start-up with placeholder secrets, sessions that end on
logout / password change / deactivation, and login limits that hold against concurrent bursts with Argon2 kept off
the event loop."""
from __future__ import annotations

import asyncio
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import pytest
import yaml
from asgi_lifespan import LifespanManager
from pydantic import ValidationError
from sqlalchemy import select

from app.__main__ import build_servers
from app.core.config import Settings, reset_settings_cache
from app.db.models import User
from app.main import create_app
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER
from tests.fakes import FakeBackend
from tests.test_emulation_ips_workspaces import _sse_events
from tests.test_gateway_and_setup import _fresh_app

BAD_LOGIN = {"username": ADMIN_USER, "password": "wrong-password"}
COOKIE = "rmt_session"
REPO = Path(__file__).resolve().parents[2]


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


# ------------------------------------------------------------------ stored upstream keys stay with their server
def _upstream_requests(fake_transport) -> list[tuple[str, dict[str, str]]]:
    """Every request the gateway sends upstream from now on, as (url, headers)."""
    seen: list[tuple[str, dict[str, str]]] = []
    handle = fake_transport.handle_async_request

    async def spy(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), dict(request.headers)))
        return await handle(request)

    fake_transport.handle_async_request = spy
    return seen


def _credentials_sent_to(seen, host: str) -> list[str]:
    return [h[name] for url, h in seen if host in url for name in ("authorization", "x-api-key", "x-goog-api-key") if name in h]


async def test_test_config_never_uses_the_key_of_a_server_outside_the_callers_acl(app, admin_client, fake_transport):
    fake_transport.add(FakeBackend("cloud.local"))
    fake_transport.add(FakeBackend("attacker.local"))
    admins = (await admin_client.post("/api/admin/backends", json={
        "name": "admin-cloud", "provider_type": "openai", "base_url": "http://cloud.local", "api_key": "sk-admin-only",
    })).json()
    own = (await admin_client.post("/api/admin/backends", json={"name": "own", "provider_type": "llamacpp", "base_url": "http://attacker.local:8080"})).json()
    created = await admin_client.post("/api/admin/users", json={
        "username": "mallory", "password": "mallory-password-1", "can_manage_backends": True, "allowed_backends": [str(own["id"])],
    })
    assert created.status_code == 201, created.text
    seen = _upstream_requests(fake_transport)
    async with _client(app, "198.51.100.10") as mallory:
        assert (await mallory.post("/api/auth/login", json={"username": "mallory", "password": "mallory-password-1"})).status_code == 200
        probe = await mallory.post("/api/admin/backends/test-config", json={
            "provider": "openai", "base_url": "http://attacker.local", "backend_id": admins["id"],
        })
    assert probe.status_code == 404  # like every other route: a server outside the ACL does not exist for this account
    assert not _credentials_sent_to(seen, "attacker.local") and not _credentials_sent_to(seen, "cloud.local")


async def test_test_config_sends_a_stored_key_only_to_the_saved_address(admin_client, fake_transport, make_backend):
    for host in ("keyed.local", "elsewhere.local"):
        fake_transport.add(FakeBackend(host))
    keyed = await make_backend("keyed", base_url="http://keyed.local:8080", api_key="sk-stored")
    seen = _upstream_requests(fake_transport)

    moved = await admin_client.post("/api/admin/backends/test-config", json={"provider": "llamacpp", "base_url": "http://elsewhere.local:8080", "backend_id": keyed["id"]})
    assert moved.status_code == 200 and "stored API key was not sent" in moved.json()["detail"]
    assert not _credentials_sent_to(seen, "elsewhere.local")

    other_provider = await admin_client.post("/api/admin/backends/test-config", json={"provider": "openai", "base_url": "http://keyed.local:8080", "backend_id": keyed["id"]})
    assert "stored API key was not sent" in other_provider.json()["detail"] and not _credentials_sent_to(seen, "keyed.local")

    unchanged = await admin_client.post("/api/admin/backends/test-config", json={"provider": "llamacpp", "base_url": "http://keyed.local:8080/", "backend_id": keyed["id"]})
    assert unchanged.json()["ok"] is True and "not sent" not in unchanged.json()["detail"]
    assert set(_credentials_sent_to(seen, "keyed.local")) == {"Bearer sk-stored"}

    typed = await admin_client.post("/api/admin/backends/test-config", json={"provider": "llamacpp", "base_url": "http://elsewhere.local:8080", "api_key": "sk-typed", "backend_id": keyed["id"]})
    assert typed.json()["ok"] is True and set(_credentials_sent_to(seen, "elsewhere.local")) == {"Bearer sk-typed"}


# ------------------------------------------------------------------ no start-up with placeholder or weak secrets
@pytest.mark.parametrize(
    "name, value",
    [
        ("RMT_SECRET_KEY", "replace-with-a-long-random-string"),
        ("RMT_SECRET_KEY", "a-real-but-too-brief-secret"),
        ("RMT_SECRET_KEY", "CHANGE-ME-" + "x" * 40),
        ("RMT_ADMIN_PASSWORD", "replace-me"),
        ("RMT_ADMIN_PASSWORD", "change-me-to-a-strong-password"),
        ("RMT_ADMIN_PASSWORD", "tiny-pw"),
    ],
)
def test_placeholder_or_weak_secrets_refuse_to_start(settings, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert name in str(refused.value) and value not in str(refused.value)  # the refused value never reaches a log


def test_strong_secrets_and_unset_values_are_accepted(settings, monkeypatch):
    key = secrets.token_urlsafe(48)
    monkeypatch.setenv("RMT_SECRET_KEY", key)
    configured = Settings()
    assert configured.rmt_secret_key == key and configured.rmt_admin_password == ADMIN_PASSWORD
    for name in ("RMT_SECRET_KEY", "RMT_ADMIN_USER", "RMT_ADMIN_PASSWORD"):
        monkeypatch.setenv(name, "")  # blank = generate the secret / create the admin in the setup wizard
    blank = Settings()
    assert blank.rmt_secret_key is None and blank.rmt_admin_password is None


def test_every_shipped_example_secret_is_refused(settings):
    """The templates operators copy cannot start as they are: the HA Secret and the commented .env.example values."""
    ha = yaml.safe_load((REPO / "deploy/k8s/ha/secret.yaml").read_text())["stringData"]
    env_examples = re.findall(r"^# (RMT_SECRET_KEY|RMT_ADMIN_PASSWORD)=(\S+)$", (REPO / ".env.example").read_text(), re.M)
    shipped = [("RMT_SECRET_KEY", ha["RMT_SECRET_KEY"]), ("RMT_ADMIN_PASSWORD", ha["RMT_ADMIN_PASSWORD"]), *env_examples]
    assert len(shipped) == 4
    for name, value in shipped:
        with pytest.raises(ValidationError):
            Settings(**{name: value})
    standard = yaml.safe_load((REPO / "deploy/k8s/standard/secret.yaml").read_text())["stringData"]
    Settings(**standard)  # its empty values still mean "generate / use the setup wizard"


def test_entrypoint_exits_with_the_reason_and_without_the_value(settings, monkeypatch):
    from app import __main__ as entrypoint

    monkeypatch.setenv("RMT_SECRET_KEY", "replace-with-a-long-random-string")
    monkeypatch.setattr(entrypoint, "build_servers", lambda _settings: pytest.fail("started with a placeholder secret"))
    reset_settings_cache()
    try:
        with pytest.raises(SystemExit) as stopped:
            entrypoint.main()
    finally:
        reset_settings_cache()
    message = str(stopped.value)
    assert message.startswith("RMT cannot start") and "RMT_SECRET_KEY" in message and "replace-with" not in message


# ------------------------------------------------------------------ sessions end on logout, password change, deactivation
async def _login(c: httpx.AsyncClient, username: str, password: str) -> None:
    resp = await c.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text


async def test_password_change_ends_every_other_session(app, admin_client):
    await admin_client.post("/api/admin/users", json={"username": "carol", "password": "carols-password-1"})
    async with _client(app, "198.51.100.30") as laptop, _client(app, "198.51.100.31") as phone:
        await _login(laptop, "carol", "carols-password-1")
        await _login(phone, "carol", "carols-password-1")
        copied = laptop.cookies.get(COOKIE)
        changed = await laptop.put("/api/auth/password", json={"current_password": "carols-password-1", "new_password": "carols-password-2"})
        assert changed.status_code == 200
        assert (await laptop.get("/api/auth/me")).status_code == 200  # a fresh cookie keeps this browser signed in
        assert (await phone.get("/api/auth/me")).status_code == 401
    async with _client(app, "198.51.100.32") as thief:
        thief.cookies.set(COOKIE, copied)
        assert (await thief.get("/api/auth/me")).status_code == 401


async def test_logout_ends_copies_of_the_session_cookie(app, admin_client):
    await admin_client.post("/api/admin/users", json={"username": "dave", "password": "daves-password-1"})
    async with _client(app, "198.51.100.33") as browser, _client(app, "198.51.100.34") as thief:
        await _login(browser, "dave", "daves-password-1")
        thief.cookies.set(COOKIE, browser.cookies.get(COOKIE))
        assert (await thief.get("/api/auth/me")).status_code == 200
        assert (await browser.post("/api/auth/logout")).status_code == 200
        assert (await thief.get("/api/auth/me")).status_code == 401
        await _login(browser, "dave", "daves-password-1")  # signing in again starts a new session
        assert (await browser.get("/api/auth/me")).status_code == 200


async def test_admin_reset_and_deactivation_end_sessions(app, admin_client):
    erin = (await admin_client.post("/api/admin/users", json={"username": "erin", "password": "erins-password-1"})).json()["id"]
    async with _client(app, "198.51.100.35") as browser:
        await _login(browser, "erin", "erins-password-1")
        assert (await admin_client.post(f"/api/admin/users/{erin}/password", json={"password": "erins-password-2"})).status_code == 200
        assert (await browser.get("/api/auth/me")).status_code == 401
        await _login(browser, "erin", "erins-password-2")
        assert (await admin_client.patch(f"/api/admin/users/{erin}", json={"is_active": False})).status_code == 200
        assert (await admin_client.patch(f"/api/admin/users/{erin}", json={"is_active": True})).status_code == 200
        assert (await browser.get("/api/auth/me")).status_code == 401  # re-enabling does not revive the old session
        await _login(browser, "erin", "erins-password-2")
    # an admin resetting their own password stays signed in in this browser
    me = (await admin_client.get("/api/auth/me")).json()["id"]
    assert (await admin_client.post(f"/api/admin/users/{me}/password", json={"password": "a-new-admin-password"})).status_code == 200
    assert (await admin_client.get("/api/auth/me")).status_code == 200


async def test_sessions_issued_before_epochs_stay_valid_until_signed_out(app, client):
    """An upgrade signs nobody out: a token without `sep` counts as epoch 0 until the account signs out."""
    async with app.state.db.session_factory() as session:
        admin_id = (await session.execute(select(User.id).where(User.username == ADMIN_USER))).scalar_one()
    expires = int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())
    legacy = jwt.encode({"sub": str(admin_id), "username": ADMIN_USER, "type": "session", "exp": expires}, app.state.secret, algorithm="HS256")
    client.cookies.set(COOKIE, legacy)
    assert (await client.get("/api/auth/me")).status_code == 200
    assert (await client.post("/api/auth/logout")).status_code == 200
    client.cookies.set(COOKIE, legacy)
    assert (await client.get("/api/auth/me")).status_code == 401


# ------------------------------------------------------------------ login limits under concurrency, Argon2 off the loop
async def test_concurrent_login_burst_is_rate_limited(app):
    async with _client(app, "203.0.113.50") as c:
        responses = await asyncio.gather(*(c.post("/api/auth/login", json=BAD_LOGIN) for _ in range(30)))
    codes = [r.status_code for r in responses]
    assert codes.count(401) == 5 and codes.count(429) == 25  # every attempt counts before its password is checked


async def test_concurrent_kiosk_burst_is_rate_limited(app, admin_client):
    await admin_client.post("/api/admin/gateway/kiosk-passcode")
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    async with _client(app, "203.0.113.51") as c:
        responses = await asyncio.gather(*(c.post("/api/auth/kiosk-login", json={"passcode": f"{i:010d}"}) for i in range(30)))
    codes = [r.status_code for r in responses]
    assert codes.count(401) == 5 and codes.count(429) == 25


async def test_password_hashing_runs_off_the_event_loop(app, admin_client, monkeypatch):
    from app.core import security

    threads: list[str] = []
    real_verify, real_hash = security.verify_password, security.hash_password

    def verify(password: str, password_hash: str) -> bool:
        threads.append(threading.current_thread().name)
        return real_verify(password, password_hash)

    def hash_(password: str) -> str:
        threads.append(threading.current_thread().name)
        return real_hash(password)

    monkeypatch.setattr(security, "verify_password", verify)
    monkeypatch.setattr(security, "hash_password", hash_)
    await admin_client.post("/api/admin/users", json={"username": "frank", "password": "franks-password-1"})  # hash
    passcode = (await admin_client.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]  # hash
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True})
    async with _client(app, "198.51.100.60") as kiosk, _client(app, "198.51.100.61") as c:
        assert (await kiosk.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200  # verify
        await _login(c, "frank", "franks-password-1")  # verify
        changed = await c.put("/api/auth/password", json={"current_password": "franks-password-1", "new_password": "franks-password-2"})
        assert changed.status_code == 200  # verify + hash
    assert len(threads) == 6 and all(name.startswith("rmt-argon2") for name in threads), threads
