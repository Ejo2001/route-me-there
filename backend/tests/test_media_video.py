"""EXPERIMENTAL /v1/videos jobs: RMT's own job ids, every read on the server that started the job, only for the key
that started it (or an admin), expiry and purging, the job's custom headers, migrations."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from sqlalchemy import select

from app.db.models import ApiKey, GatewaySettings, MediaJob
from app.services import media_jobs
from app.services.bootstrap import load_gateway_state
from tests.fakes import VIDEO_CHUNKS
from tests.test_media_audio import _llm, _logs, _media, _settle
from tests.test_upgrade_no_regression import _alembic, database_at_0016, sync_url  # noqa: F401 - fixture

VIDEO = b"".join(VIDEO_CHUNKS)
SECRET = "video-tenant-secret"


async def _video_server(make_backend, fake_transport, name, **fake):
    return await _media(make_backend, fake_transport, name, capabilities=["video"], media_models=["sora-2"], **fake)


def _create(client, headers, model="sora-2", **fields):
    return client.post("/v1/videos", json={"model": model, "prompt": "a calm lake at dawn", **fields}, headers=headers)


async def _user_key(admin_client, name: str) -> dict:
    user = (await admin_client.post("/api/admin/users", json={"username": name, "password": f"{name}-password-1", "role": "user"})).json()
    resp = await admin_client.post("/api/admin/keys", json={"name": f"{name}-key", "user_id": user["id"]})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _bearer(key: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {key['raw_key']}"}


async def _job(app, public_id: str) -> MediaJob:
    async with app.state.db.session_factory() as session:
        return (await session.execute(select(MediaJob).where(MediaJob.public_id == public_id))).scalar_one()


async def test_a_job_gets_rmts_own_id_and_every_read_goes_to_its_server(app, client, admin_client, make_backend, make_route, fake_transport, events):
    a, fa = await _video_server(make_backend, fake_transport, "alpha")
    b, fb = await _video_server(make_backend, fake_transport, "beta")
    await make_route(public_model_name="video", routing_mode="LOAD_BALANCE", race_targets=[{"backend_id": a["id"], "upstream_model_name": "sora-2"}, {"backend_id": b["id"], "upstream_model_name": "sora-2-pro"}])
    key = await _user_key(admin_client, "carol")
    resp = await _create(client, _bearer(key), model="video", seconds="8")
    assert resp.status_code == 200, resp.text
    job = resp.json()
    assert re.fullmatch(r"video_[0-9a-f]{32}", job["id"]) and job["status"] == "queued" and job["seconds"] == "8"
    owner, other = (fa, fb) if fa.requests else (fb, fa)
    assert owner.requests[-1]["path"] == "/v1/videos" and owner.requests[-1]["body"]["prompt"] == "a calm lake at dawn"
    stored = await _job(app, job["id"])
    assert stored.upstream_id == owner.jobs[-1] and stored.backend_id == (a["id"] if owner is fa else b["id"])
    assert stored.api_key_id == key["id"] and stored.user_id == key["user_id"] and stored.requested_model == "video" and not stored.anonymous
    assert stored.expires_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc) > timedelta(hours=23)
    await _settle(app)
    [log] = await _logs(app)
    assert (log.endpoint, log.total_tokens) == ("videos", 0)

    for _ in range(3):  # whatever the balancer would pick now, the job is read where it lives
        polled = await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))
        assert polled.status_code == 200 and polled.json() == {"id": job["id"], "object": "video", "status": "completed", "progress": 100}
    assert polled.headers["x-rmt-routed-backend"] == ("alpha" if owner is fa else "beta")
    content = await client.get(f"/v1/videos/{job['id']}/content", headers=_bearer(key))
    assert content.status_code == 200 and content.content == VIDEO and content.headers["content-type"] == "video/mp4"
    assert content.headers["x-content-type-options"] == "nosniff"  # the server's Content-Type, never sniffed
    thumb = await client.get(f"/v1/videos/{job['id']}/content?variant=thumbnail&secret=no", headers=_bearer(key))
    assert thumb.headers["content-type"] == "image/webp"
    reads = [r for r in owner.requests if r.get("method") == "GET"]
    assert [r["path"] for r in reads] == [f"/v1/videos/{owner.jobs[-1]}"] * 3 + [f"/v1/videos/{owner.jobs[-1]}/content"] * 2
    assert reads[-1]["query"] == {"variant": "thumbnail"}  # only what a job read takes is passed on
    assert not [r for r in other.requests if r.get("method") == "GET"]


async def test_only_the_key_that_started_a_job_or_an_admin_may_read_it(client, admin_client, make_backend, make_api_key, fake_transport):
    await _video_server(make_backend, fake_transport, "alpha")
    carol, dave = await _user_key(admin_client, "carol"), await _user_key(admin_client, "dave")
    admin_key = await make_api_key("admin-key")
    job = (await _create(client, _bearer(carol))).json()
    for path in (f"/v1/videos/{job['id']}", f"/v1/videos/{job['id']}/content"):
        stranger = await client.get(path, headers=_bearer(dave))
        missing = await client.get(path.replace(job["id"], "video_" + "0" * 32), headers=_bearer(dave))
        # someone else's job looks exactly like no job at all
        assert stranger.status_code == missing.status_code == 404 and stranger.json()["error"]["code"] == "video_not_found"
        assert (await client.get(path, headers=_bearer(carol))).status_code == 200
        assert (await client.get(path, headers=_bearer(admin_key))).status_code == 200
    assert (await client.get(f"/v1/videos/{job['id']}")).status_code == 401
    # A deleted key's jobs are left to admins.
    assert (await admin_client.delete(f"/api/admin/keys/{carol['id']}")).status_code == 204
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(dave))).status_code == 404
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(admin_key))).status_code == 200


async def test_polling_a_job_never_counts_as_a_use_of_the_key(app, client, admin_client, make_backend, make_api_key, fake_transport):
    """Reading a job is not inference: polls and downloads authenticate the key and check who owns the job, but never
    use up max_uses or the requests-per-minute limit (a client polls every few seconds for minutes)."""
    await _video_server(make_backend, fake_transport, "alpha")
    key = await make_api_key("poller", max_uses=2, rate_limit_rpm=2)
    job = (await _create(client, _bearer(key))).json()
    for _ in range(4):
        assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))).status_code == 200
        assert (await client.get(f"/v1/videos/{job['id']}/content", headers=_bearer(key))).status_code == 200
    async with app.state.db.session_factory() as session:
        assert (await session.get(ApiKey, key["id"])).uses_count == 1  # only the job's creation
    assert (await _create(client, _bearer(key))).status_code == 200  # the second (and last) use is still there
    # The key is still checked: a paused key reads nothing, and the ownership rules stand.
    dave = await _user_key(admin_client, "dave")
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(dave))).status_code == 404
    assert (await admin_client.patch(f"/api/admin/keys/{key['id']}", json={"is_active": False})).status_code == 200
    resp = await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "invalid_api_key"


async def test_anonymous_jobs_belong_to_anonymous_callers(app, client, admin_client, make_backend, fake_transport):
    await _video_server(make_backend, fake_transport, "alpha")
    dave = await _user_key(admin_client, "dave")
    async with app.state.db.session_factory() as session:
        (await session.get(GatewaySettings, 1)).require_api_keys = False
        await session.commit()
    await load_gateway_state(app)
    job = (await _create(client, {})).json()
    assert (await _job(app, job["id"])).anonymous
    assert (await client.get(f"/v1/videos/{job['id']}")).status_code == 200
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(dave))).status_code == 404


def test_the_docs_warn_that_anonymous_job_ids_appear_in_access_logs():
    """An anonymous job is guarded by its id alone, and the id is part of the URL, so access logs (Uvicorn's at
    LOG_LEVEL=info, a reverse proxy's) hold everything needed to read it. Operators must be told."""
    root = Path(__file__).resolve().parents[2]
    for doc in ("docs/ARCHITECTURE.md", "README.md", "deploy/README.md"):
        text = " ".join((root / doc).read_text().split())
        assert re.search(r"anonymous job[^.]*access logs", text, re.I), f"{doc} does not say that anonymous job ids appear in access logs"


async def test_multipart_creation_and_the_jobs_custom_headers(app, client, make_backend, make_route, make_api_key, fake_transport):
    srv, fake = await _video_server(make_backend, fake_transport, "alpha")
    rule = await make_route(public_model_name="video", primary_backend_id=srv["id"], primary_upstream_model="sora-2",
                            primary_params={"headers": [{"name": "X-Video-Tenant", "value": SECRET}], "extra_body": {"size": "1280x720"}})
    key = await make_api_key()
    resp = await client.post(
        "/v1/videos", data={"model": "video", "prompt": "make it move", "seconds": "4"},
        files={"input_reference": ("first.png", b"\x89PNG-frame", "image/png")}, headers=_bearer(key),
    )
    assert resp.status_code == 200, resp.text
    sent = fake.requests[-1]
    assert sent["body"]["fields"] == {"model": "sora-2", "prompt": "make it move", "seconds": "4"}  # an upload's fields stay the client's
    assert sent["body"]["files"]["input_reference"]["data"] == b"\x89PNG-frame" and sent["headers"]["x-video-tenant"] == SECRET
    stored = await _job(app, resp.json()["id"])
    assert (stored.route_id, stored.target_slot) == (rule["id"], "primary")  # a reference to the target, no copy
    await client.get(f"/v1/videos/{resp.json()['id']}", headers=_bearer(key))
    assert fake.requests[-1]["headers"]["x-video-tenant"] == SECRET  # polls carry the job's target headers too
    resp = await _create(client, _bearer(key), model="video")
    assert fake.requests[-1]["body"]["size"] == "1280x720"  # a JSON job gets the extra body


def _rule(name: str, primary_id: int, headers: list[dict] | None) -> dict:
    return {"public_model_name": name, "primary_backend_id": primary_id, "primary_upstream_model": "sora-2",
            "primary_params": {"headers": headers} if headers else None}


async def test_reads_carry_the_targets_current_headers_never_a_copy(app, client, admin_client, make_backend, make_route, make_api_key, fake_transport):
    """A job keeps a reference to the rule target that started it (rule id + slot), never its custom headers: every
    read sends what that target has now. A rotated value is sent at once, a removed one no more, and once the target
    is gone (the rule deleted, or the slot now sending to another server) no custom header goes with the read."""
    alpha, fake = await _video_server(make_backend, fake_transport, "alpha")
    beta, _ = await _video_server(make_backend, fake_transport, "beta")
    rule = await make_route(**_rule("video", alpha["id"], [{"name": "X-Video-Tenant", "value": "first-value"}]))
    key = await make_api_key()
    job = (await _create(client, _bearer(key), model="video")).json()
    async with app.state.db.session_factory() as session:
        row = (await session.execute(sa.text("SELECT * FROM media_jobs"))).mappings().one()
    assert "X-Video-Tenant" not in str(dict(row)) and "upstream_headers" not in row
    assert (row["route_id"], row["target_slot"]) == (rule["id"], "primary")

    async def tenant_header_of_a_read():
        assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))).status_code == 200
        return fake.requests[-1]["headers"].get("x-video-tenant")

    assert await tenant_header_of_a_read() == "first-value"
    async def save(**rule_fields):
        resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json=rule_fields)
        assert resp.status_code == 200, resp.text

    await save(**_rule("video", alpha["id"], [{"name": "X-Video-Tenant", "value": "rotated-value"}]))
    assert await tenant_header_of_a_read() == "rotated-value"
    await save(**_rule("video", alpha["id"], None))
    assert await tenant_header_of_a_read() is None
    await save(**_rule("video", beta["id"], [{"name": "X-Video-Tenant", "value": "betas-value"}]))
    assert await tenant_header_of_a_read() is None  # the primary slot now belongs to another server
    await save(**_rule("video", alpha["id"], [{"name": "X-Video-Tenant", "value": "back-again"}]))
    assert await tenant_header_of_a_read() == "back-again"
    assert (await admin_client.delete(f"/api/admin/routes/{rule['id']}")).status_code == 204
    assert await tenant_header_of_a_read() is None
    assert (await _job(app, job["id"])).route_id is None


async def test_a_group_members_job_reads_with_that_members_current_headers(app, client, admin_client, make_backend, make_route, make_api_key, fake_transport):
    alpha, fake = await _video_server(make_backend, fake_transport, "alpha")

    def member(value):
        return [{"backend_id": alpha["id"], "upstream_model_name": "sora-2", "params": {"headers": [{"name": "X-Member", "value": value}]}}]

    rule = await make_route(public_model_name="video", routing_mode="LOAD_BALANCE", race_targets=member("one"))
    key = await make_api_key()
    job = (await _create(client, _bearer(key), model="video")).json()
    assert ((await _job(app, job["id"])).target_slot) == f"b{alpha['id']}"
    resp = await admin_client.put(f"/api/admin/routes/{rule['id']}", json={"public_model_name": "video", "routing_mode": "LOAD_BALANCE", "race_targets": member("two")})
    assert resp.status_code == 200, resp.text
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))).status_code == 200
    assert fake.requests[-1]["headers"]["x-member"] == "two"


async def test_auto_routed_jobs_have_no_target_and_send_no_custom_headers(app, client, make_backend, make_api_key, fake_transport):
    alpha, fake = await _video_server(make_backend, fake_transport, "alpha")
    key = await make_api_key()
    job = (await _create(client, _bearer(key))).json()  # sora-2: no rule, smart auto-routing
    stored = await _job(app, job["id"])
    assert (stored.route_id, stored.target_slot) == (None, None)
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))).status_code == 200


async def test_expired_jobs_vanish_and_are_purged(app, client, make_backend, make_api_key, fake_transport):
    await _video_server(make_backend, fake_transport, "alpha")
    key = await make_api_key()
    old, fresh = (await _create(client, _bearer(key))).json(), (await _create(client, _bearer(key))).json()
    async with app.state.db.session_factory() as session:
        row = (await session.execute(select(MediaJob).where(MediaJob.public_id == old["id"]))).scalar_one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await session.commit()
    assert (await client.get(f"/v1/videos/{old['id']}", headers=_bearer(key))).status_code == 404
    assert await media_jobs.purge_expired(app.state.db.session_factory) == 1
    async with app.state.db.session_factory() as session:
        assert [j.public_id for j in (await session.execute(select(MediaJob))).scalars()] == [fresh["id"]]
    janitor = media_jobs.MediaJobJanitor(app.state.db.session_factory, interval=0.01)
    await janitor.start()
    await janitor.stop()


async def test_jobs_need_a_video_server_and_survive_their_servers_changes(app, client, admin_client, make_backend, make_route, make_api_key, fake_transport):
    llm, fl = await _llm(make_backend, fake_transport, "llm")
    await make_route(public_model_name="video", primary_backend_id=llm["id"])
    key = await make_api_key()
    resp = await _create(client, _bearer(key), model="video")
    assert resp.status_code == 400 and "'video' capability" in resp.json()["error"]["message"] and fl.requests == []
    srv, fake = await _video_server(make_backend, fake_transport, "alpha")
    job = (await _create(client, _bearer(key))).json()
    fake.jobs.clear()  # the server forgot it
    resp = await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))
    assert resp.status_code == 404 and "alpha no longer has video" in resp.json()["error"]["message"]
    assert (await admin_client.put(f"/api/admin/backends/{srv['id']}", json={"is_enabled": False})).status_code == 200
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))).status_code == 503
    assert (await admin_client.delete(f"/api/admin/backends/{srv['id']}")).status_code == 204
    assert (await client.get(f"/v1/videos/{job['id']}", headers=_bearer(key))).status_code == 404
    async with app.state.db.session_factory() as session:
        assert (await session.execute(select(MediaJob))).scalars().all() == []  # gone with its server


async def test_an_upstream_redirect_is_a_502_never_passed_on(client, make_backend, make_api_key, fake_transport):
    """RMT never follows a redirect (it would call a host nobody configured) and never hands one on: the client would
    get a URL of the server's network, and a download without its Location is broken anyway."""
    srv, fake = await _video_server(make_backend, fake_transport, "alpha")
    key = await make_api_key()
    job = (await _create(client, _bearer(key))).json()
    fake.redirect_to = "http://files.alpha.internal/signed/video.mp4"
    for path in (f"/v1/videos/{job['id']}/content", f"/v1/videos/{job['id']}"):
        resp = await client.get(path, headers=_bearer(key))
        assert resp.status_code == 502, (path, resp.status_code)
        assert "location" not in resp.headers and "redirect" in resp.json()["error"]["message"]


async def test_a_job_without_an_id_is_refused(client, make_backend, make_api_key, fake_transport):
    srv, fake = await _video_server(make_backend, fake_transport, "alpha")
    fake.json_body = {"object": "video", "status": "queued"}
    key = await make_api_key()
    resp = await _create(client, _bearer(key))
    assert resp.status_code == 502 and "has no id" in resp.json()["error"]["message"]
    resp = await client.post("/v1/videos", json={"model": "sora-2"}, headers=_bearer(key))
    assert resp.status_code == 400 and "'prompt'" in resp.json()["error"]["message"]


def test_migration_0018_creates_and_drops_media_jobs(database_at_0016):
    config = _alembic(database_at_0016)
    engine = sa.create_engine(sync_url(database_at_0016))
    command.upgrade(config, "head")
    with engine.connect() as conn:
        inspector = sa.inspect(conn)
        assert inspector.has_table("media_jobs")
        assert {i["name"] for i in inspector.get_indexes("media_jobs")} == {"ix_media_jobs_public_id", "ix_media_jobs_backend_id", "ix_media_jobs_api_key_id", "ix_media_jobs_expires_at"}
        columns = {c["name"] for c in inspector.get_columns("media_jobs")}
        assert {"route_id", "target_slot"} <= columns and "upstream_headers" not in columns
        assert {(fk["referred_table"], fk["options"].get("ondelete")) for fk in inspector.get_foreign_keys("media_jobs")} >= {("model_routes", "SET NULL")}
    command.downgrade(config, "0017")
    with engine.connect() as conn:
        assert not sa.inspect(conn).has_table("media_jobs")
    engine.dispose()


def test_a_media_jobs_table_from_the_first_draft_gains_the_target_reference(tmp_path):
    """Unreleased builds of this branch created media_jobs with a copy of the headers (`upstream_headers`) and no
    target reference: apply_0018 adds route_id and target_slot to such a table, idempotently."""
    from app.db.schema_sync import apply_0018

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'draft.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE media_jobs (id INTEGER PRIMARY KEY, public_id VARCHAR(64) NOT NULL, upstream_headers JSON)"))
        apply_0018(conn)
        apply_0018(conn)
        columns = {c["name"] for c in sa.inspect(conn).get_columns("media_jobs")}
    assert {"route_id", "target_slot", "upstream_headers"} <= columns
    engine.dispose()
