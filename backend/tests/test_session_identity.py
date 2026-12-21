"""A session belongs to the account it was issued to, not to its id.

SQLite gives the highest deleted id to the next row of a table, so the user id in a session cookie can name a newer
account after the one that signed in was deleted. The cookie carries `ref` (`identity_ref`: id and the moment the
account was created); a cookie from before `ref` existed (at most JWT_EXPIRE_MINUTES old) is accepted only when it was
issued after the account was created. Open live views check their cookie again at every heartbeat."""
from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import pytest
import sqlalchemy as sa
from alembic import command

from app.core.security import JWT_ALGORITHM
from app.db.models import Base, User
from tests.fakes import WSClient
from tests.test_upgrade_no_regression import _alembic, _run_sync

APP_DIR = Path(__file__).resolve().parents[1] / "app"


async def _login(app, username: str, password: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    resp = await c.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return c


async def _user(admin_client, username: str, role: str = "user") -> dict:
    resp = await admin_client.post("/api/admin/users", json={"username": username, "password": f"{username}-password-1", "role": role})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _cookie_client(app, token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", cookies={app.state.settings.cookie_name: token},
    )


def _token_without_ref(app, user: dict, issued: datetime) -> str:
    """A session cookie as RMT issued them before `ref` existed (sub, username, iat, exp, type, sep)."""
    payload = {
        "sub": str(user["id"]), "username": user["username"], "iat": int(issued.timestamp()),
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()), "type": "session", "sep": 0,
    }
    return jwt.encode(payload, app.state.secret, algorithm=JWT_ALGORITHM)


async def _created_at(app, user_id: int) -> datetime:
    async with app.state.db.session_factory() as session:
        created = (await session.get(User, user_id)).created_at
    return created if created.tzinfo is not None else created.replace(tzinfo=timezone.utc)


async def test_a_deleted_accounts_session_never_signs_in_as_the_account_that_gets_its_id(app, admin_client):
    bob = await _user(admin_client, "bob")
    bob_client = await _login(app, "bob", "bob-password-1")
    assert (await bob_client.get("/api/auth/me")).json()["username"] == "bob"

    assert (await admin_client.delete(f"/api/admin/users/{bob['id']}")).status_code == 204
    carol = await _user(admin_client, "carol", role="admin")
    assert carol["id"] == bob["id"], "the test needs SQLite to reuse the deleted id"
    me = await bob_client.get("/api/auth/me")
    assert me.status_code == 401, f"bob's cookie signed in as {me.json()}"  # before the fix: carol, an admin
    assert (await bob_client.get("/api/admin/users")).status_code == 401
    carol_client = await _login(app, "carol", "carol-password-1")
    assert (await carol_client.get("/api/auth/me")).json()["username"] == "carol"


async def test_a_cookie_from_before_this_release_still_signs_in_its_own_account_only(app, admin_client):
    """No one is signed out by the upgrade: a cookie without `ref` keeps working for the account it was issued to,
    and is refused for an account created after it was issued (which is what a reused id is)."""
    me = (await admin_client.get("/api/auth/me")).json()
    admin_created = await _created_at(app, me["id"])
    async with _cookie_client(app, _token_without_ref(app, me, datetime.now(timezone.utc))) as old:
        assert (await old.get("/api/auth/me")).json()["username"] == me["username"]
    async with _cookie_client(app, _token_without_ref(app, me, admin_created)) as same_second:
        assert (await same_second.get("/api/auth/me")).status_code == 200  # issued in the second it was created

    bob = await _user(admin_client, "bob")
    assert (await admin_client.delete(f"/api/admin/users/{bob['id']}")).status_code == 204
    carol = await _user(admin_client, "carol", role="admin")
    assert carol["id"] == bob["id"], "the test needs SQLite to reuse the deleted id"
    carol_created = await _created_at(app, carol["id"])
    # bob's cookie, issued (a second) before carol's account existed
    async with _cookie_client(app, _token_without_ref(app, bob, carol_created - timedelta(seconds=1))) as stale:
        assert (await stale.get("/api/auth/me")).status_code == 401  # before the fix: carol, an admin
    async with _cookie_client(app, _token_without_ref(app, carol, datetime.now(timezone.utc))) as own:
        assert (await own.get("/api/auth/me")).json()["username"] == "carol"
    # every released RMT put `iat` in its session tokens: one without it is not a real cookie
    no_iat = jwt.encode({"sub": str(carol["id"]), "username": "carol", "type": "session", "sep": 0, "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())}, app.state.secret, algorithm=JWT_ALGORITHM)
    async with _cookie_client(app, no_iat) as bare:
        assert (await bare.get("/api/auth/me")).status_code == 401


async def test_a_deactivated_account_is_refused_on_http_and_websocket_even_with_its_epoch_unchanged(app, admin_client):
    """Deactivating through the API also moves the session epoch; this checks `is_active` on its own (a row changed by
    another replica's older version, or by hand)."""
    bob = await _user(admin_client, "bob")
    bob_client = await _login(app, "bob", "bob-password-1")
    cookie_name = app.state.settings.cookie_name
    async with app.state.db.session_factory() as session:
        row = await session.get(User, bob["id"])
        epoch = row.session_epoch
        row.is_active = False
        await session.commit()
    async with app.state.db.session_factory() as session:
        assert (await session.get(User, bob["id"])).session_epoch == epoch
    assert (await bob_client.get("/api/auth/me")).status_code == 401
    assert (await bob_client.get("/api/admin/keys")).status_code == 401
    ws = WSClient(app, "/api/ws/events", cookies={cookie_name: bob_client.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.close"
    await ws.close()


async def _next_frame(ws: WSClient, timeout: float = 2.0) -> dict:
    return await asyncio.wait_for(ws.from_app.get(), timeout=timeout)


@pytest.mark.parametrize("ending", ["deleted and its id reused", "deactivated"])
async def test_an_open_live_view_ends_at_the_next_heartbeat(app, admin_client, monkeypatch, ending):
    from app.api import ws as ws_api

    monkeypatch.setattr(ws_api, "HEARTBEAT_SECONDS", 0.05)
    bob = await _user(admin_client, "bob")
    bob_client = await _login(app, "bob", "bob-password-1")
    cookie_name = app.state.settings.cookie_name
    ws = WSClient(app, "/api/ws/events", cookies={cookie_name: bob_client.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.accept"
    assert (await ws.receive_json())["type"] == "SNAPSHOT"

    if ending == "deactivated":
        assert (await admin_client.patch(f"/api/admin/users/{bob['id']}", json={"is_active": False})).status_code == 200
    else:
        assert (await admin_client.delete(f"/api/admin/users/{bob['id']}")).status_code == 204
        carol = await _user(admin_client, "carol")
        assert carol["id"] == bob["id"], "the test needs SQLite to reuse the deleted id"
    await asyncio.sleep(0.2)  # several heartbeats
    await app.state.event_bus.publish({"type": "REQUEST_STARTED", "model": "m", "user_id": bob["id"], "username": "carol", "api_key_id": None, "api_key": None})
    frames = []
    while True:
        frame = await _next_frame(ws)
        frames.append(frame)
        if frame["type"] == "websocket.close":
            break
        assert '"REQUEST_STARTED"' not in frame.get("text", ""), "the old account's live view got the new account's traffic"
    assert frames[-1]["code"] == 1008
    await ws.close()


# ------------------------------------------------------------------ users.created_at is never NULL
def test_users_created_at_is_not_null_on_every_path(tmp_path):
    """`ref` and the check of a cookie without one both read `users.created_at`. It cannot be NULL on any database
    RMT made since 1.0.0: Alembic 0001 created it NOT NULL and no revision or schema_sync step changes it, create_all
    makes it NOT NULL, and RMT inserts users only through the ORM, whose default is the current time."""
    column = Base.metadata.tables["users"].c.created_at
    assert column.nullable is False and column.default is not None

    def nullable(conn) -> bool:
        return next(c for c in sa.inspect(conn).get_columns("users") if c["name"] == "created_at")["nullable"]

    for revision in ("0001", "head"):
        url = f"sqlite+aiosqlite:///{tmp_path / f'alembic-{revision}.db'}"
        command.upgrade(_alembic(url), revision)
        assert _run_sync(url, nullable) is False, revision
    url = f"sqlite+aiosqlite:///{tmp_path / 'create-all.db'}"
    _run_sync(url, Base.metadata.create_all)
    assert _run_sync(url, nullable) is False
    # No raw SQL writes users: every row comes from the ORM (and its created_at default).
    for path in APP_DIR.rglob("*.py"):
        if "vendor" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = " ".join(node.value.lower().split())
                assert "insert into users" not in text and "update users set created_at" not in text, path
