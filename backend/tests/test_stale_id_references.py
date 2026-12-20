"""Ids of deleted users, API keys and backend servers never stay behind in a list for a new row to inherit.

SQLite gives the highest deleted id to the next row of the table (a plain INTEGER PRIMARY KEY, no AUTOINCREMENT), so
every test here deletes the newest row, creates a new one, checks that it got the same id, and then checks that the
new row inherited nothing: a user's or key's server access, an admin's limit on a key, kiosk visibility. The lists
are registered in `app/db/references.py`; the guards at the end fail on a JSON column or an id column that is not."""
from __future__ import annotations

import asyncio
import ast
import inspect
import textwrap

import httpx
import pytest

from app.db.models import GatewaySettings
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER
from tests.fakes import FakeBackend, WSClient

CHAT = {"model": "model-a", "messages": [{"role": "user", "content": "Hello there"}]}


async def _login(app, username: str, password: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    resp = await c.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return c


async def _server(make_backend, set_online, fake_transport, name: str) -> dict:
    fake_transport.add(FakeBackend(f"{name}.local"))
    backend = await make_backend(name, base_url=f"http://{name}.local:8080")
    await set_online(backend["id"])
    return backend


async def _replace_newest_server(admin_client, make_backend, set_online, fake_transport, gone: dict) -> dict:
    """Delete `gone` (the newest server) and add another one: SQLite hands it the deleted id."""
    assert (await admin_client.delete(f"/api/admin/backends/{gone['id']}")).status_code == 204
    new = await _server(make_backend, set_online, fake_transport, "newcomer")
    assert new["id"] == gone["id"], "the test needs SQLite to reuse the deleted id"
    return new


async def _user(admin_client, username: str, **fields) -> dict:
    resp = await admin_client.post("/api/admin/users", json={"username": username, "password": f"{username}-password-1", "role": "user", **fields})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _key(admin_client, name: str, **fields) -> dict:
    resp = await admin_client.post("/api/admin/keys", json={"name": name, **fields})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _kiosk(app) -> httpx.AsyncClient:
    """A browser of its own, unlocked as a kiosk (the admin's client stays signed in)."""
    c = await _login(app, ADMIN_USER, ADMIN_PASSWORD)
    passcode = (await c.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]
    assert (await c.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200
    return c


# ------------------------------------------------------------------ server access lists (users, keys, admin limits)
async def test_a_new_server_never_inherits_a_users_access_to_a_deleted_one(app, client, admin_client, make_backend, set_online, fake_transport, auth_header):
    await _server(make_backend, set_online, fake_transport, "alpha")
    beta = await _server(make_backend, set_online, fake_transport, "beta")
    bob = await _user(admin_client, "bob", allowed_backends=[str(beta["id"])])
    key = await _key(admin_client, "bobs-key", user_id=bob["id"])
    hdr = auth_header(key["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).headers["x-rmt-routed-backend"] == "beta"

    await _replace_newest_server(admin_client, make_backend, set_online, fake_transport, beta)
    refused = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert refused.headers.get("x-rmt-routed-backend") is None  # before the fix: "newcomer" answered
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "backend_not_permitted"
    assert (await admin_client.get(f"/api/admin/users/{bob['id']}")).json()["allowed_backends"] == []


async def test_a_new_server_never_inherits_a_keys_access_to_a_deleted_one(client, admin_client, make_backend, set_online, fake_transport, auth_header):
    await _server(make_backend, set_online, fake_transport, "alpha")
    beta = await _server(make_backend, set_online, fake_transport, "beta")
    key = await _key(admin_client, "beta-only", allowed_backends=[str(beta["id"])])
    hdr = auth_header(key["raw_key"])
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=hdr)).headers["x-rmt-routed-backend"] == "beta"

    await _replace_newest_server(admin_client, make_backend, set_online, fake_transport, beta)
    refused = await client.post("/v1/chat/completions", json=CHAT, headers=hdr)
    assert refused.headers.get("x-rmt-routed-backend") is None  # before the fix: "newcomer" answered
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "backend_not_permitted"
    stored = next(k for k in (await admin_client.get("/api/admin/keys")).json() if k["id"] == key["id"])
    assert stored["allowed_backends"] == []


async def test_an_admins_limit_on_a_key_never_admits_the_new_server(app, admin_client, make_backend, set_online, fake_transport):
    alpha = await _server(make_backend, set_online, fake_transport, "alpha")
    beta = await _server(make_backend, set_online, fake_transport, "beta")
    bob = await _user(admin_client, "bob")
    key = await _key(admin_client, "limited-by-admin", user_id=bob["id"], allowed_backends=[str(alpha["id"]), str(beta["id"])])
    assert key["admin_limits"]["allowed_backends"] == [str(alpha["id"]), str(beta["id"])]

    newcomer = await _replace_newest_server(admin_client, make_backend, set_online, fake_transport, beta)
    bob_client = await _login(app, "bob", "bob-password-1")
    widened = await bob_client.patch(f"/api/admin/keys/{key['id']}", json={"allowed_backends": [str(alpha["id"]), str(newcomer["id"])]})
    assert widened.status_code == 403, "before the fix the owner could add the new server: it was within the admin's limit"
    assert "you can remove some, not add any" in widened.json()["detail"]
    stored = next(k for k in (await admin_client.get("/api/admin/keys")).json() if k["id"] == key["id"])
    assert stored["allowed_backends"] == [str(alpha["id"])] and stored["admin_limits"]["allowed_backends"] == [str(alpha["id"])]


# ------------------------------------------------------------------ kiosk lists (users shown, keys hidden)
async def test_a_new_user_never_appears_on_the_kiosk_in_a_deleted_users_place(app, admin_client):
    alice = await _user(admin_client, "alice")
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_shown_users": [1, alice["id"]]})
    assert (await admin_client.delete(f"/api/admin/users/{alice['id']}")).status_code == 204
    carol = await _user(admin_client, "carol")
    assert carol["id"] == alice["id"], "the test needs SQLite to reuse the deleted id"

    kiosk = await _kiosk(app)
    assert [u["username"] for u in (await kiosk.get("/api/kiosk/topology")).json()["users"]] == ["admin"]  # before: carol too
    assert (await admin_client.get("/api/admin/gateway")).json()["kiosk_shown_users"] == [1]


async def test_a_new_key_is_never_hidden_on_the_kiosk_in_a_deleted_keys_place(app, admin_client):
    first = await _key(admin_client, "first")
    hidden = await _key(admin_client, "hidden")
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_show_keys": True, "kiosk_hidden_keys": [hidden["id"]]})
    assert (await admin_client.delete(f"/api/admin/keys/{hidden['id']}")).status_code == 204
    fresh = await _key(admin_client, "fresh")
    assert fresh["id"] == hidden["id"], "the test needs SQLite to reuse the deleted id"

    kiosk = await _kiosk(app)
    assert [k["name"] for k in (await kiosk.get("/api/kiosk/topology")).json()["keys"]] == [first["name"], "fresh"]  # before: hidden
    assert (await admin_client.get("/api/admin/gateway")).json()["kiosk_hidden_keys"] == []


async def test_deleting_a_user_frees_the_ids_of_the_keys_that_go_with_it(app, admin_client):
    """Keys are deleted with their owner (ON DELETE CASCADE): their kiosk entries and rate-limit windows go too."""
    dave = await _user(admin_client, "dave")
    own = await _key(admin_client, "daves-key", user_id=dave["id"])
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_show_keys": True, "kiosk_shown_users": [1, dave["id"]], "kiosk_hidden_keys": [own["id"]]})
    limiter = app.state.api_key_limiter
    limiter.allow(f"user:{dave['id']}", 10)
    limiter.allow(f"key:{own['id']}", 10)

    assert (await admin_client.delete(f"/api/admin/users/{dave['id']}")).status_code == 204
    fresh = await _key(admin_client, "fresh")
    assert fresh["id"] == own["id"], "the test needs SQLite to reuse the deleted id"
    kiosk = await _kiosk(app)
    assert "fresh" in [k["name"] for k in (await kiosk.get("/api/kiosk/topology")).json()["keys"]]  # before: hidden
    settings = (await admin_client.get("/api/admin/gateway")).json()
    assert settings["kiosk_shown_users"] == [1] and settings["kiosk_hidden_keys"] == []
    assert f"user:{dave['id']}" not in limiter._hits and f"key:{own['id']}" not in limiter._hits


# ------------------------------------------------------------------ saves never write a deleted id back
async def test_a_stale_form_never_writes_a_deleted_id_back(app, admin_client, make_backend, set_online, fake_transport):
    """A settings page or user form left open in another tab still lists the deleted row: saving it drops the id."""
    alpha = await _server(make_backend, set_online, fake_transport, "alpha")
    beta = await _server(make_backend, set_online, fake_transport, "beta")
    alice = await _user(admin_client, "alice")
    bob = await _user(admin_client, "bob", allowed_backends=[str(alpha["id"])])
    key = await _key(admin_client, "bobs-key", user_id=bob["id"], allowed_backends=[str(alpha["id"])])
    gone_key = await _key(admin_client, "gone")
    assert (await admin_client.delete(f"/api/admin/users/{alice['id']}")).status_code == 204
    assert (await admin_client.delete(f"/api/admin/keys/{gone_key['id']}")).status_code == 204
    assert (await admin_client.delete(f"/api/admin/backends/{beta['id']}")).status_code == 204

    saved = await admin_client.put("/api/admin/gateway", json={"kiosk_shown_users": [1, alice["id"]], "kiosk_hidden_keys": [gone_key["id"]]})
    assert saved.json()["kiosk_shown_users"] == [1] and saved.json()["kiosk_hidden_keys"] == []
    patched = await admin_client.patch(f"/api/admin/users/{bob['id']}", json={"allowed_backends": [str(alpha["id"]), str(beta["id"])]})
    assert patched.status_code == 200 and patched.json()["allowed_backends"] == [str(alpha["id"])]
    created = await _user(admin_client, "erin", allowed_backends=[str(alpha["id"]), str(beta["id"])])
    assert created["allowed_backends"] == [str(alpha["id"])]
    # The owner of a key an admin limited to alpha re-sends the old list: the deleted server is dropped, not refused.
    bob_client = await _login(app, "bob", "bob-password-1")
    resent = await bob_client.patch(f"/api/admin/keys/{key['id']}", json={"allowed_backends": [str(alpha["id"]), str(beta["id"])]})
    assert resent.status_code == 200 and resent.json()["allowed_backends"] == [str(alpha["id"])]
    new_key = await _key(admin_client, "new", allowed_backends=[str(beta["id"])])
    assert new_key["allowed_backends"] == [] and new_key["admin_limits"] == {}


# ------------------------------------------------------------------ state kept outside the database
async def test_an_open_kiosk_follows_a_change_of_its_users_at_the_next_heartbeat(app, admin_client, monkeypatch):
    from app.api import kiosk as kiosk_api

    monkeypatch.setattr(kiosk_api, "HEARTBEAT_SECONDS", 0.05)
    alice = await _user(admin_client, "alice")
    await admin_client.put("/api/admin/gateway", json={"kiosk_enabled": True, "kiosk_shown_users": [1, alice["id"]]})
    kiosk = await _kiosk(app)
    cookie_name = f"{app.state.settings.cookie_name}_kiosk"
    ws = WSClient(app, "/api/kiosk/topology/stream", cookies={cookie_name: kiosk.cookies[cookie_name]})
    assert (await ws.connect())["type"] == "websocket.accept"
    assert (await ws.receive_json())["type"] == "SNAPSHOT"

    assert (await admin_client.delete(f"/api/admin/users/{alice['id']}")).status_code == 204
    carol = await _user(admin_client, "carol")
    assert carol["id"] == alice["id"], "the test needs SQLite to reuse the deleted id"
    await asyncio.sleep(0.2)  # several heartbeats: the next event is filtered by what the last one read
    while not ws.from_app.empty():
        ws.from_app.get_nowait()
    await app.state.event_bus.publish({"type": "REQUEST_STARTED", "model": "m", "user_id": carol["id"], "username": "carol", "api_key_id": None, "api_key": None})
    event = await ws.receive_json()
    while event["type"] == "HEARTBEAT":
        event = await ws.receive_json()
    assert event["type"] == "REQUEST_STARTED" and event["username"] is None and event["user_id"] is None
    await ws.close()


async def test_a_deleted_servers_first_token_times_are_forgotten(app, admin_client, make_backend, set_online, fake_transport):
    load = app.state.router_engine.load
    alpha = await _server(make_backend, set_online, fake_transport, "alpha")
    load.record_ttft(alpha["id"], 42.0)
    assert (await admin_client.delete(f"/api/admin/backends/{alpha['id']}")).status_code == 204
    assert load.ttft_ms(alpha["id"]) is None


# ------------------------------------------------------------------ guards: every list and id column is accounted for
def test_every_json_column_is_registered_as_an_id_list_or_as_something_else():
    from app.db.models import Base
    from app.db.references import ID_LISTS, NOT_ID_JSON

    import sqlalchemy as sa

    columns = {(t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns if isinstance(c.type, sa.JSON)}
    registered = {(entry.table, entry.column) for entry in ID_LISTS}
    assert not registered & set(NOT_ID_JSON), "a column is either an id list or not"
    assert columns == registered | set(NOT_ID_JSON), "classify every JSON column in app/db/references.py"
    assert all(reason.strip() for reason in NOT_ID_JSON.values())


def test_every_id_column_has_a_foreign_key():
    from app.db.models import Base

    import sqlalchemy as sa

    loose = [
        f"{t.name}.{c.name}" for t in Base.metadata.tables.values() for c in t.columns
        if c.name.endswith("_id") and isinstance(c.type, sa.Integer) and not c.foreign_keys
    ]
    assert loose == [], "an id column without a foreign key keeps pointing at a row SQLite may hand to someone else"


@pytest.mark.parametrize("module, handler", [("admin_users", "delete_user"), ("admin_keys", "delete_key"), ("admin_backends", "delete_backend")])
def test_every_delete_releases_its_ids_under_the_lock_before_the_row_goes(module, handler):
    from importlib import import_module

    tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(import_module(f"app.api.{module}"), handler))))
    turns = [node for node in ast.walk(tree) if isinstance(node, ast.AsyncWith) and ast.unparse(node.items[0].context_expr) == "references.turn(session)"]
    assert len(turns) == 1, f"{handler} deletes in a references.turn(session) block"
    awaited = [ast.unparse(node.value.func) for node in ast.walk(turns[0]) if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)]
    assert "references.release" in awaited and "session.delete" in awaited, awaited
    assert awaited.index("references.release") < awaited.index("session.delete") < awaited.index("session.commit"), awaited


async def test_the_startup_cleanup_removes_only_ids_whose_rows_are_gone(app):
    """Rows a 1.x install may already have: the startup cleanup drops the dangling ids and keeps every other entry."""
    from app.db.models import ApiKey, User
    from app.db.references import prune_dangling

    db = app.state.db
    async with db.session_factory() as session:
        admin = await session.get(User, 1)
        admin_acl = list(admin.allowed_backends)
        session.add(User(username="olduser", password_hash="x", allowed_backends=["*", 77, "77", "abc"]))
        session.add(ApiKey(name="old", key_prefix="p", key_hash="h" * 64, user_id=1, allowed_backends=[77, " 77"], admin_limits={"allowed_backends": ["77"], "max_uses": 3}))
        row = await session.get(GatewaySettings, 1)
        row.kiosk_shown_users = [1, 99, "99"]
        row.kiosk_hidden_keys = [55]
        await session.commit()
        stamp = admin.updated_at
    async with db.session_factory() as session:
        counts = await prune_dangling(session)
    assert counts == {"users.allowed_backends": 1, "api_keys.allowed_backends": 1, "api_keys.admin_limits": 1, "gateway_settings.kiosk_shown_users": 1, "gateway_settings.kiosk_hidden_keys": 1}
    async with db.session_factory() as session:
        from sqlalchemy import select

        old = (await session.execute(select(User).where(User.username == "olduser"))).scalar_one()
        assert old.allowed_backends == ["*", "abc"]
        key = (await session.execute(select(ApiKey).where(ApiKey.name == "old"))).scalar_one()
        assert key.allowed_backends == [" 77"] and key.admin_limits == {"allowed_backends": [], "max_uses": 3}
        row = await session.get(GatewaySettings, 1)
        assert row.kiosk_shown_users == [1] and row.kiosk_hidden_keys == []
        admin = await session.get(User, 1)
        assert admin.allowed_backends == admin_acl and admin.updated_at == stamp  # nothing to drop: not written
    async with db.session_factory() as session:
        assert set((await prune_dangling(session)).values()) == {0}
