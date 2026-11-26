"""User and backend avatars: raw-body uploads stored in {data_dir}/avatars, served from /api/avatars on the admin
listener only, type checked by magic bytes, never a path a client can steer."""
from __future__ import annotations

import re

import httpx
import sqlalchemy as sa

from app.db.schema_sync import sync_schema
from app.services import avatars
from app.services.ports import inference_path_allowed

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
GIF = b"GIF89a" + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
USER_URL = re.compile(r"/api/avatars/user-[0-9a-f]{32}\.png")


def _image(content_type: str) -> dict[str, str]:
    return {"Content-Type": content_type}


async def _login(app, username: str, password: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    resp = await c.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return c


def _stored(settings) -> set[str]:
    return {p.name for p in avatars.avatars_dir(settings).iterdir()}


async def test_own_avatar_upload_replace_and_remove(admin_client, settings):
    assert (await admin_client.get("/api/auth/me")).json()["avatar_url"] is None
    resp = await admin_client.put("/api/auth/me/avatar", content=PNG, headers=_image("image/png"))
    assert resp.status_code == 200, resp.text
    first = resp.json()["avatar_url"]
    assert USER_URL.fullmatch(first) and "avatar_path" not in resp.json()
    assert (await admin_client.get("/api/auth/me")).json()["avatar_url"] == first

    served = await admin_client.get(first)
    assert served.status_code == 200 and served.content == PNG
    assert served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["content-security-policy"] == "default-src 'none'"

    # a new upload gets a new name and the old file is gone
    second = (await admin_client.put("/api/auth/me/avatar", content=JPEG, headers=_image("image/jpeg"))).json()["avatar_url"]
    assert second != first and second.endswith(".jpg")
    assert (await admin_client.get(first)).status_code == 404
    assert _stored(settings) == {second.rsplit("/", 1)[1]}

    cleared = await admin_client.delete("/api/auth/me/avatar")
    assert cleared.status_code == 200 and cleared.json()["avatar_url"] is None
    assert (await admin_client.get(second)).status_code == 404 and _stored(settings) == set()


async def test_every_raster_type_is_accepted(admin_client):
    for content_type, body, ext in (("image/png", PNG, ".png"), ("image/jpeg", JPEG, ".jpg"), ("image/webp", WEBP, ".webp"), ("image/gif", GIF, ".gif")):
        resp = await admin_client.put("/api/auth/me/avatar", content=body, headers=_image(content_type))
        assert resp.status_code == 200 and resp.json()["avatar_url"].endswith(ext), content_type


async def test_avatars_are_served_with_their_own_type_whatever_the_host_mime_table_knows(admin_client, monkeypatch):
    # python:3.12-slim has no /etc/mime.types: the standard library alone does not know .webp
    monkeypatch.setattr("starlette.responses.guess_type", lambda *_args, **_kwargs: (None, None))
    for content_type, body in (("image/png", PNG), ("image/jpeg", JPEG), ("image/webp", WEBP), ("image/gif", GIF)):
        url = (await admin_client.put("/api/auth/me/avatar", content=body, headers=_image(content_type))).json()["avatar_url"]
        served = await admin_client.get(url)
        assert served.status_code == 200 and served.content == body
        assert served.headers["content-type"] == content_type and served.headers["x-content-type-options"] == "nosniff"
        revalidated = await admin_client.get(url, headers={"If-None-Match": served.headers["etag"]})
        assert revalidated.status_code == 304 and "content-type" not in revalidated.headers


async def test_uploads_that_are_not_a_matching_raster_image_are_refused(admin_client, settings, monkeypatch):
    cases = [
        ("text/plain", b"hello", 415),
        ("image/svg+xml", SVG, 415),  # SVG can carry script: never accepted
        ("image/png", b"<html><script>alert(1)</script></html>", 415),  # declared PNG, really HTML
        ("image/png", JPEG, 415),  # declared and real type must agree
        ("image/png", b"", 422),
    ]
    for content_type, body, expected in cases:
        resp = await admin_client.put("/api/auth/me/avatar", content=body, headers=_image(content_type))
        assert resp.status_code == expected, (content_type, resp.text)
    monkeypatch.setattr(avatars, "MAX_AVATAR_BYTES", 32)
    assert (await admin_client.put("/api/auth/me/avatar", content=PNG, headers=_image("image/png"))).status_code == 413
    assert (await admin_client.get("/api/auth/me")).json()["avatar_url"] is None
    assert _stored(settings) == set()


async def test_avatar_endpoints_need_a_session(client):
    assert (await client.put("/api/auth/me/avatar", content=PNG, headers=_image("image/png"))).status_code == 401
    assert (await client.put("/api/admin/users/1/avatar", content=PNG, headers=_image("image/png"))).status_code == 401
    assert (await client.put("/api/admin/backends/1/avatar", content=PNG, headers=_image("image/png"))).status_code == 401


async def test_admin_sets_a_users_avatar_and_deleting_the_user_removes_it(app, admin_client, settings):
    bob = (await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1", "role": "user"})).json()
    assert bob["avatar_url"] is None
    resp = await admin_client.put(f"/api/admin/users/{bob['id']}/avatar", content=PNG, headers=_image("image/png"))
    assert resp.status_code == 200 and USER_URL.fullmatch(resp.json()["avatar_url"]) and "usage" in resp.json()
    listed = {u["username"]: u for u in (await admin_client.get("/api/admin/users")).json()}
    assert listed["bob"]["avatar_url"] == resp.json()["avatar_url"]

    # bob sees his own avatar, and may change it, but not anyone else's
    bob_client = await _login(app, "bob", "bobs-password-1")
    try:
        assert (await bob_client.get("/api/auth/me")).json()["avatar_url"] == resp.json()["avatar_url"]
        assert (await bob_client.put("/api/admin/users/1/avatar", content=PNG, headers=_image("image/png"))).status_code == 403
        assert (await bob_client.put("/api/auth/me/avatar", content=GIF, headers=_image("image/gif"))).status_code == 200
    finally:
        await bob_client.aclose()
    assert len(_stored(settings)) == 1

    assert (await admin_client.delete(f"/api/admin/users/{bob['id']}")).status_code == 204
    assert _stored(settings) == set()
    assert (await admin_client.put("/api/admin/users/999/avatar", content=PNG, headers=_image("image/png"))).status_code == 404


async def test_backend_avatar_respects_manage_permission_and_backend_acl(app, admin_client, make_backend, settings):
    srv = await make_backend("srv")
    other = await make_backend("other")
    resp = await admin_client.put(f"/api/admin/backends/{srv['id']}/avatar", content=WEBP, headers=_image("image/webp"))
    assert resp.status_code == 200, resp.text
    url = resp.json()["avatar_url"]
    assert re.fullmatch(r"/api/avatars/backend-[0-9a-f]{32}\.webp", url)
    assert (await admin_client.get(f"/api/admin/backends/{srv['id']}")).json()["avatar_url"] == url

    await admin_client.post("/api/admin/users", json={"username": "viewer", "password": "viewer-password", "role": "user", "allowed_backends": [str(srv["id"])]})
    await admin_client.post("/api/admin/users", json={"username": "ops", "password": "ops-password-1", "role": "user", "can_manage_backends": True, "allowed_backends": [str(srv["id"])]})
    viewer = await _login(app, "viewer", "viewer-password")
    ops = await _login(app, "ops", "ops-password-1")
    try:
        assert (await viewer.get("/api/admin/backends")).json()[0]["avatar_url"] == url
        assert (await viewer.put(f"/api/admin/backends/{srv['id']}/avatar", content=PNG, headers=_image("image/png"))).status_code == 403
        assert (await ops.put(f"/api/admin/backends/{other['id']}/avatar", content=PNG, headers=_image("image/png"))).status_code == 404
        assert (await ops.delete(f"/api/admin/backends/{srv['id']}/avatar")).json()["avatar_url"] is None
    finally:
        await viewer.aclose()
        await ops.aclose()
    assert _stored(settings) == set()

    again = (await admin_client.put(f"/api/admin/backends/{srv['id']}/avatar", content=PNG, headers=_image("image/png"))).json()["avatar_url"]
    assert (await admin_client.get(again)).status_code == 200
    assert (await admin_client.delete(f"/api/admin/backends/{srv['id']}")).status_code == 204
    assert _stored(settings) == set()


async def test_kiosk_snapshot_carries_backend_avatars_but_never_user_avatars(client, admin_client, make_backend):
    srv = await make_backend("srv")
    url = (await admin_client.put(f"/api/admin/backends/{srv['id']}/avatar", content=PNG, headers=_image("image/png"))).json()["avatar_url"]
    me = (await admin_client.put("/api/auth/me/avatar", content=PNG, headers=_image("image/png"))).json()
    assert me["avatar_url"]
    # the admin is ticked as shown on the kiosk: name yes, picture no (the wall display stays as private as before)
    gateway = {"kiosk_enabled": True, "kiosk_show_users": True, "kiosk_shown_users": [me["id"]]}
    assert (await admin_client.put("/api/admin/gateway", json=gateway)).status_code == 200
    passcode = (await client.post("/api/admin/gateway/kiosk-passcode")).json()["passcode"]
    assert (await client.post("/api/auth/kiosk-login", json={"passcode": passcode})).status_code == 200
    topology = (await client.get("/api/kiosk/topology")).json()
    assert [b["avatar_url"] for b in topology["backends"]] == [url]
    assert topology["users"] == [{"id": me["id"], "username": me["username"]}]
    # the kiosk (no admin session) can load the picture itself
    assert (await client.get(url)).status_code == 200


async def test_avatar_paths_never_leave_the_avatar_folder(admin_client, settings):
    (settings.data_dir / "secret.txt").write_text("top secret")
    (avatars.avatars_dir(settings) / "notes.txt").write_text("not an avatar")
    # encoded, so the client sends them as they are (a plain "../" is resolved by httpx before it leaves)
    for path in ("/api/avatars/..%2fsecret.txt", "/api/avatars/%2e%2e/secret.txt", "/api/avatars/%2e%2e%2frmt.db", "/api/avatars/notes.txt", "/api/avatars/"):
        resp = await admin_client.get(path)
        assert resp.status_code == 404, path
        assert "top secret" not in resp.text and "not an avatar" not in resp.text, path
    assert avatars.avatar_file(settings, "../rmt.db") is None
    assert avatars.avatar_file(settings, "user-" + "0" * 32 + ".png/../../rmt.db") is None
    assert avatars.avatar_file(settings, "user-" + "a" * 32 + ".svg") is None
    assert avatars.avatar_file(settings, "user-" + "a" * 32 + ".png") is not None
    assert (await admin_client.post("/api/avatars/x.png")).status_code in (404, 405)


async def test_avatars_are_not_served_on_the_inference_port(admin_client):
    assert not inference_path_allowed("/api/avatars/user-" + "0" * 32 + ".png", None)
    resp = await admin_client.put("/api/admin/gateway", json={"endpoint_slug": "avatars"})
    assert resp.status_code == 422 and "reserved" in resp.text


def test_schema_sync_adds_avatar_columns(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR)"))
        conn.execute(sa.text("INSERT INTO users VALUES (1, 'admin')"))
        conn.execute(sa.text("CREATE TABLE backend_servers (id INTEGER PRIMARY KEY, name VARCHAR)"))
        sync_schema(conn)
        sync_schema(conn)  # idempotent
        for table in ("users", "backend_servers"):
            assert "avatar_path" in {c["name"] for c in sa.inspect(conn).get_columns(table)}, table
        assert conn.execute(sa.text("SELECT avatar_path FROM users")).scalar_one() is None
