"""Emulated providers, the framework: settings (every emulation off by default), live start / rebind / stop of the
listeners in RMT's own process, a taken port as a status (never a crash), the allow-list applied before anything is
read, several replicas, and the acting identity checked like /v1 checks a key."""
from __future__ import annotations

import asyncio
import errno
import socket

import httpx
import pytest

from app.db.models import ApiKey, User
from app.services.emulation.access import EmulationRefused, identity_for, identity_ref
from app.services.emulation.config import config_from_row
from app.services.emulation.listeners import bind_error
from app.services.emulation.manager import ADMIN_ONLY_EVENTS, EmulationManager
from tests.test_users_and_acl import _login


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _put(admin_client, kind: str, **body) -> httpx.Response:
    return await admin_client.put(f"/api/admin/emulations/{kind}", json=body)


async def _card(admin_client, kind: str) -> dict:
    return next(e for e in (await admin_client.get("/api/admin/emulations")).json()["emulations"] if e["kind"] == kind)


async def _get(port: int, path: str = "/", host: str = "127.0.0.1") -> httpx.Response:
    async with httpx.AsyncClient(timeout=5) as client:
        return await client.get(f"http://{host}:{port}{path}")


async def _refused(port: int) -> bool:
    try:
        await _get(port)
    except httpx.ConnectError:
        return True
    return False


async def _user(admin_client, name: str = "homeassistant", **fields) -> dict:
    resp = await admin_client.post("/api/admin/users", json={"username": name, "password": "home-assistant-1", "role": "user", **fields})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_a_fresh_install_has_every_emulation_off_and_listens_nowhere(app, admin_client):
    listing = (await admin_client.get("/api/admin/emulations")).json()
    cards = {e["kind"]: e for e in listing["emulations"]}
    assert set(cards) == {"ollama", "wyoming"}
    assert cards["ollama"]["port"] == 11434 and cards["ollama"]["auth_mode"] == "api_key" and cards["ollama"]["auth_modes"] == ["api_key", "none"]
    assert cards["wyoming"]["port"] == 10300 and cards["wyoming"]["auth_mode"] == "none" and cards["wyoming"]["auth_modes"] == ["none"]
    for card in cards.values():
        assert card["enabled"] is False and card["allow_cidrs"] == [] and card["acting_kind"] is None
        assert [s["state"] for s in card["status"]] == ["off"] and card["status"][0]["replica"] == listing["replica"]
    assert cards["wyoming"]["options"]["synthesize_streaming"] is True and cards["wyoming"]["options"]["session_idle_timeout_s"] == 120
    assert app.state.emulations.running == {}


async def test_a_save_is_validated_field_by_field(app, admin_client, make_api_key):
    def field(resp: httpx.Response) -> str:
        assert resp.status_code == 422, resp.text
        return ".".join(resp.json()["detail"][0]["loc"][1:])

    port = free_port()
    assert field(await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=port)) == "allow_cidrs"
    assert field(await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=port, allow_cidrs=["10.0.0.5"])) == "acting_kind"
    assert field(await _put(admin_client, "wyoming", allow_cidrs=["0.0.0.0/0"])) == "allow_cidrs"
    assert field(await _put(admin_client, "wyoming", allow_cidrs=["::/0"])) == "allow_cidrs"
    assert field(await _put(admin_client, "wyoming", allow_cidrs=["not-an-ip"])) == "allow_cidrs"
    assert field(await _put(admin_client, "wyoming", bind_host="localhost")) == "bind_host"
    assert field(await _put(admin_client, "wyoming", auth_mode="api_key")) == "auth_mode"
    assert field(await _put(admin_client, "ollama", port=app.state.settings.effective_port)) == "port"
    assert field(await _put(admin_client, "ollama", port=70000)) == "port"
    assert field(await _put(admin_client, "wyoming", options={"no_such_option": 1})) == "options.no_such_option"
    assert field(await _put(admin_client, "wyoming", options={"max_connections": 0})) == "options.max_connections"
    assert field(await _put(admin_client, "wyoming", options={"stt_languages": ["english please"]})) == "options.stt_languages"
    assert field(await _put(admin_client, "wyoming", acting_kind="user", acting_user_id=999)) == "acting_user_id"
    assert field(await _put(admin_client, "wyoming", acting_kind="key", acting_api_key_id=999)) == "acting_api_key_id"
    # nothing of the refused saves was stored
    assert (await _card(admin_client, "wyoming"))["allow_cidrs"] == []

    key = await make_api_key("ha")
    ok = await _put(admin_client, "wyoming", allow_cidrs=["192.168.1.0/24", "10.0.0.5", "::ffff:10.0.0.6", "10.0.0.5/32"], acting_kind="key", acting_api_key_id=key["id"],
                    options={"stt_languages": ["en", "sv-SE"], "voice_speakers": {"tts-1": ["alloy", "nova", "alloy"]}})
    assert ok.status_code == 200, ok.text
    card = ok.json()
    assert card["allow_cidrs"] == ["192.168.1.0/24", "10.0.0.5/32", "10.0.0.6/32"] and card["acting_name"] == "ha"
    assert card["options"]["stt_languages"] == ["en", "sv-SE"] and card["options"]["voice_speakers"] == {"tts-1": ["alloy", "nova"]}
    assert card["options"]["max_connections"] == 8  # merged: the rest kept its defaults
    # two emulations on one port
    shared = free_port()
    assert (await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=shared)).status_code == 200
    assert field(await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=shared)) == "port"
    await _put(admin_client, "ollama", enabled=False)


async def test_the_settings_api_is_for_admins_on_the_admin_listener_only(app, admin_client):
    await _user(admin_client, "bob")
    bob = await _login(app, "bob", "home-assistant-1")
    assert (await bob.get("/api/admin/emulations")).status_code == 403
    assert (await bob.put("/api/admin/emulations/ollama", json={"enabled": True})).status_code == 403
    from app.services.ports import InferenceApp

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://testserver") as inference:
        assert (await inference.get("/api/admin/emulations")).status_code == 404
    assert (await admin_client.put("/api/admin/emulations/nope", json={})).status_code == 404


async def test_a_listener_starts_rebinds_and_stops_without_a_restart(app, admin_client, events):
    first, second = free_port(), free_port()
    events()
    resp = await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=first)
    assert resp.status_code == 200 and resp.json()["status"][0]["state"] == "listening"
    answer = await _get(first)
    assert answer.status_code == 200 and answer.text == "Ollama is running" and "server" not in answer.headers
    statuses = [e for e in events() if e["type"] == "EMULATION_STATUS"]
    assert statuses[-1]["kind"] == "ollama" and statuses[-1]["state"] == "listening" and statuses[-1]["port"] == first
    assert statuses[-1]["changed"] is True  # a change, not a heartbeat (the activity feed shows changes only)

    server = app.state.emulations.running["ollama"].server
    await _put(admin_client, "ollama", options={"max_connections": 4})  # same address: the listener just reads it
    assert app.state.emulations.running["ollama"].server is server

    await _put(admin_client, "ollama", port=second)  # a new port: rebound live
    assert await _refused(first)
    assert (await _get(second)).text == "Ollama is running"

    off = await _put(admin_client, "ollama", enabled=False)
    assert off.json()["status"][0]["state"] == "off" and await _refused(second)
    assert app.state.emulations.running == {}


async def test_a_taken_port_is_a_status_and_the_next_poll_recovers(app, admin_client, events):
    port = free_port()
    holder = socket.socket()
    holder.bind(("127.0.0.1", port))
    holder.listen()
    try:
        events()
        resp = await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=port)
        assert resp.status_code == 200  # saved: the port being taken is not the admin's input error
        status = resp.json()["status"][0]
        assert status["state"] == "error" and f"Port {port} is already in use" in status["error"] and "Retrying" in status["error"]
        assert any(e["type"] == "EMULATION_STATUS" and e["state"] == "error" for e in events())
        assert (await admin_client.get("/api/admin/gateway")).status_code == 200  # RMT goes on
    finally:
        holder.close()
    await app.state.emulations.reconcile()  # the poll
    assert (await _card(admin_client, "ollama"))["status"][0]["state"] == "listening"
    assert (await _get(port)).text == "Ollama is running"
    await _put(admin_client, "ollama", enabled=False)


async def test_a_port_of_rmts_own_is_refused_whenever_settings_are_applied(app, admin_client, monkeypatch):
    """Saved on a free port, which later becomes RMT's own (TLS switched on moves the admin port to 8443, API_PORT
    changed): the emulation stays off with a reason, and RMT's listener gets the port."""
    taken, other = free_port(), free_port()
    assert (await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=taken, allow_cidrs=["127.0.0.1"])).status_code == 422  # no identity
    user = await _user(admin_client)
    assert (await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=taken, allow_cidrs=["127.0.0.1"], acting_kind="user", acting_user_id=user["id"])).status_code == 200
    assert (await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=other)).status_code == 200
    monkeypatch.setattr(app.state.settings, "port", taken)
    await app.state.emulations.reconcile(force=True)  # what start-up (or the next save, or the poll) does
    status = (await _card(admin_client, "wyoming"))["status"][0]
    assert status["state"] == "error" and status["error"].startswith(f"Port {taken} is RMT's own admin port")
    with socket.socket() as sock:  # free for RMT's own listener
        sock.bind(("127.0.0.1", taken))
    assert (await _card(admin_client, "ollama"))["status"][0]["state"] == "listening"  # the other one is untouched
    monkeypatch.setattr(app.state.settings, "api_port", other)
    await app.state.emulations.reconcile(force=True)
    assert (await _card(admin_client, "ollama"))["status"][0]["error"].startswith(f"Port {other} is RMT's own inference port")
    assert "ollama" not in app.state.emulations.running
    await _put(admin_client, "ollama", enabled=False)
    await _put(admin_client, "wyoming", enabled=False)


async def test_an_emulation_that_cannot_start_never_stops_rmt_starting(settings, fake_transport, monkeypatch):
    from asgi_lifespan import LifespanManager

    from app.main import create_app
    from app.services.emulation import manager

    async def broken(self, background=True):
        raise RuntimeError("a bug")

    monkeypatch.setattr(manager.EmulationManager, "start", broken)
    application = create_app(settings, http_transport=fake_transport, disable_health_loop=True)
    async with LifespanManager(application, startup_timeout=30, shutdown_timeout=30):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://testserver") as client:
            assert (await client.get("/healthz")).status_code == 200


@pytest.mark.parametrize(("peer", "shown"), [
    ("172.17.0.1", "172.17.0.1"),
    ("::ffff:172.17.0.1", "172.17.0.1"),  # a dual-stack socket's IPv4 peer: what the allow-list compares
    ("fe80::1%eth0", "fe80::1"),  # a scoped peer: the allow-list has no zones
    (None, "unknown"),
])
def test_a_refused_address_is_recorded_as_the_allow_list_would_take_it(peer, shown):
    manager = EmulationManager(state=object(), settings=object(), replica="rmt-a")
    manager.rejected("wyoming", peer, "not in the allow-list", code="not_allowed")
    rejected = manager.live_status("wyoming")["last_rejected"]
    assert rejected["ip"] == shown and rejected["reason"] == "not in the allow-list" and rejected["code"] == "not_allowed"
    manager.rejected("wyoming", peer, "too many connections", code="busy")
    assert manager.live_status("wyoming")["last_rejected"]["code"] == "busy"


def test_a_port_that_cannot_be_opened_is_explained():
    assert "already in use" in bind_error(OSError(errno.EADDRINUSE, "in use"), "0.0.0.0", 11434)
    assert "1024 or higher" in bind_error(OSError(errno.EACCES, "denied"), "0.0.0.0", 80)
    assert "not an address of this host" in bind_error(OSError(errno.EADDRNOTAVAIL, "na"), "10.9.9.9", 11434)


async def test_the_allow_list_refuses_a_peer_before_reading_anything_and_changes_live(app, admin_client):
    user = await _user(admin_client)
    port = free_port()
    resp = await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=port, auth_mode="none", allow_cidrs=["10.9.9.9"], acting_kind="user", acting_user_id=user["id"])
    assert resp.status_code == 200, resp.text
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        # nothing sent: the refusal comes at accept
        answer = await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()
    assert answer.startswith(b"HTTP/1.1 403 Forbidden") and b'"error":"forbidden' in answer
    status = (await _card(admin_client, "ollama"))["status"][0]
    assert status["last_rejected"]["ip"] == "127.0.0.1" and status["last_rejected"]["reason"] == "not in the allow-list"
    assert status["last_rejected"]["code"] == "not_allowed"  # the card offers "Allow this address" for this code only

    server = app.state.emulations.running["ollama"].server
    await _put(admin_client, "ollama", allow_cidrs=["127.0.0.0/8"])  # admitted now, no rebind
    assert app.state.emulations.running["ollama"].server is server
    async with httpx.AsyncClient(timeout=5) as client:  # one keep-alive connection
        assert (await client.get(f"http://127.0.0.1:{port}/")).status_code == 200
        await _put(admin_client, "ollama", allow_cidrs=["10.9.9.9"])
        later = None
        try:
            later = await client.get(f"http://127.0.0.1:{port}/")
        except httpx.HTTPError:
            pass  # closed by the change
        assert later is None or later.status_code == 403
    await _put(admin_client, "ollama", enabled=False)


async def test_several_replicas_share_the_settings_and_report_each_other(app, admin_client):
    """Two replicas on one host (one database, one event bus): a save on one reaches the other at once, the port can
    only be held by one of them, and Settings shows both."""
    app.state.emulations = first = EmulationManager(app.state, app.state.settings, replica="rmt-a")
    second = EmulationManager(app.state, app.state.settings, replica="rmt-b")
    await first.start(background=True)
    await second.start(background=True)
    try:
        port = free_port()
        assert (await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=port)).status_code == 200
        async with asyncio.timeout(5):
            while second.status["ollama"]["state"] == "off" or len((await _card(admin_client, "ollama"))["status"]) < 2:
                await asyncio.sleep(0.02)
        replicas = {s["replica"]: s for s in (await _card(admin_client, "ollama"))["status"]}
        assert replicas["rmt-a"]["state"] == "listening"
        assert replicas["rmt-b"]["state"] == "error" and "already in use" in replicas["rmt-b"]["error"]
        assert (await _get(port)).text == "Ollama is running"
        await _put(admin_client, "ollama", enabled=False)
        async with asyncio.timeout(5):
            while second.status["ollama"]["state"] != "off":
                await asyncio.sleep(0.02)
    finally:
        await second.stop()
        await first.stop()


async def test_emulation_listener_news_reaches_admins_only():
    from app.api.ws import event_visible
    from app.db.models import User, UserRole

    admin, user = User(username="a", role=UserRole.ADMIN), User(username="u", role=UserRole.USER)
    for kind in ADMIN_ONLY_EVENTS:
        assert event_visible({"type": kind, "kind": "ollama"}, admin) and not event_visible({"type": kind, "kind": "ollama"}, user)


def test_the_kiosk_stream_never_forwards_emulation_listener_news():
    import inspect

    from app.api import kiosk

    source = inspect.getsource(kiosk.kiosk_topology_stream) if hasattr(kiosk, "kiosk_topology_stream") else inspect.getsource(kiosk)
    assert 'event.get("type") not in ADMIN_ONLY_EVENTS' in source


async def test_the_acting_identity_is_checked_like_v1_and_fails_closed(app, admin_client, make_api_key):
    state = app.state
    user = await _user(admin_client, rate_limit_rpm=1)
    key = await make_api_key("acting", max_uses=1)

    def config(**fields):
        class Row:
            kind = "ollama"
            enabled = True
            bind_host = "127.0.0.1"
            port = 1
            allow_cidrs = ["127.0.0.1"]
            auth_mode = "none"
            acting_kind = None
            acting_user_id = None
            acting_api_key_id = None
            acting_ref = None
            options = None
            updated_at = None
            revision = 1

        row = Row()
        for name, value in fields.items():
            setattr(row, name, value)
        return config_from_row("ollama", row)

    async with state.db.session_factory() as session:
        refs = {"user": identity_ref("user", await session.get(User, user["id"])), "key": identity_ref("key", await session.get(ApiKey, key["id"]))}
    as_user = config(acting_kind="user", acting_user_id=user["id"], acting_ref=refs["user"])
    identity = await identity_for(state, as_user, None, "10.0.0.2")
    assert identity.user_id == user["id"] and identity.api_key is None
    with pytest.raises(EmulationRefused) as rpm:  # the account's own rate limit
        await identity_for(state, as_user, None, "10.0.0.2")
    assert rpm.value.status == 429
    assert (await identity_for(state, as_user, None, "10.0.0.2", count_use=False)).user_id == user["id"]  # a listing counts nothing

    as_key = config(acting_kind="key", acting_api_key_id=key["id"], acting_ref=refs["key"])
    assert (await identity_for(state, as_key, None, "10.0.0.3")).api_key_id == key["id"]
    with pytest.raises(EmulationRefused) as used_up:
        await identity_for(state, as_key, None, "10.0.0.3")
    assert used_up.value.status == 429 and used_up.value.code == "usage_limit_exceeded"

    with pytest.raises(EmulationRefused) as gone:  # deleted (SET NULL): refused, never anonymous
        await identity_for(state, config(acting_kind="key", acting_api_key_id=None), None, "10.0.0.3")
    assert gone.value.status == 403 and gone.value.code == "no_acting_identity"
    with pytest.raises(EmulationRefused) as missing:
        await identity_for(state, config(auth_mode="api_key"), None, "10.0.0.3")
    assert missing.value.status == 401
    with pytest.raises(EmulationRefused) as bad:
        await identity_for(state, config(auth_mode="api_key"), "rmt-sk-nope", "10.0.0.3")
    assert bad.value.status == 401 and bad.value.code == "invalid_api_key"


@pytest.mark.parametrize("kind", ["key", "user"])
async def test_a_deleted_acting_identity_is_never_inherited_by_a_reused_id(app, admin_client, make_api_key, kind):
    """SQLite gives a deleted row's id to the next one: the emulation must not start acting as that newcomer."""
    first = await make_api_key("ha-key") if kind == "key" else await _user(admin_client, "ha-user")
    acting = {"acting_kind": kind, f"acting_{'api_key' if kind == 'key' else 'user'}_id": first["id"]}
    resp = await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=free_port(), allow_cidrs=["127.0.0.1"], **acting)
    assert resp.status_code == 200, resp.text
    path = f"/api/admin/keys/{first['id']}" if kind == "key" else f"/api/admin/users/{first['id']}"
    assert (await admin_client.delete(path)).status_code in (200, 204)
    await app.state.emulations.reconcile()  # what the 30 s poll does
    second = await make_api_key("someone-else") if kind == "key" else await _user(admin_client, "someone-else")
    assert second["id"] == first["id"]  # the id was reused: the case this guards
    with pytest.raises(EmulationRefused) as refused:
        await identity_for(app.state, app.state.emulations.running["wyoming"].server.config, None, "127.0.0.1", count_use=False)
    assert refused.value.code == "no_acting_identity"
    card = await _card(admin_client, "wyoming")
    assert card["identity_missing"] is True and card["acting_name"] is None
    await _put(admin_client, "wyoming", enabled=False)


async def test_a_session_stops_when_its_acting_key_is_replaced_under_the_same_id(app, admin_client, make_api_key):
    from app.services.emulation.access import recheck

    first = await make_api_key("ha-key")
    assert (await _put(admin_client, "wyoming", allow_cidrs=["127.0.0.1"], acting_kind="key", acting_api_key_id=first["id"])).status_code == 200
    config = config_from_row("wyoming", await _row(app, "wyoming"))
    identity = await identity_for(app.state, config, None, "127.0.0.1")
    await recheck(app.state, identity)  # still the same key: fine
    assert (await admin_client.delete(f"/api/admin/keys/{first['id']}")).status_code in (200, 204)
    assert (await make_api_key("someone-else"))["id"] == first["id"]
    with pytest.raises(EmulationRefused):
        await recheck(app.state, identity)


async def test_a_paused_expired_or_ownerless_key_cannot_be_chosen_and_stops_the_emulation(app, admin_client, make_api_key):
    import sqlalchemy as sa
    from datetime import datetime, timedelta, timezone

    from app.db.models import ApiKey

    owner = await _user(admin_client, "owner")
    paused = await make_api_key("paused")
    expired = await make_api_key("expired")
    orphan = await make_api_key("orphan", user_id=owner["id"])
    good = await make_api_key("good")
    assert (await admin_client.patch(f"/api/admin/keys/{paused['id']}", json={"is_active": False})).status_code == 200
    async with app.state.db.session_factory() as session:
        await session.execute(sa.update(ApiKey).where(ApiKey.id == expired["id"]).values(expires_at=datetime.now(timezone.utc) - timedelta(days=1)))
        await session.commit()
    assert (await admin_client.patch(f"/api/admin/users/{owner['id']}", json={"is_active": False})).status_code == 200
    for key in (paused, expired, orphan):
        resp = await _put(admin_client, "wyoming", allow_cidrs=["127.0.0.1"], acting_kind="key", acting_api_key_id=key["id"])
        assert resp.status_code == 422 and resp.json()["detail"][0]["loc"][-1] == "acting_api_key_id", (key["name"], resp.text)

    # chosen while valid, paused afterwards: the very next request is refused
    assert (await _put(admin_client, "wyoming", allow_cidrs=["127.0.0.1"], acting_kind="key", acting_api_key_id=good["id"])).status_code == 200
    config = config_from_row("wyoming", await _row(app, "wyoming"))
    assert (await identity_for(app.state, config, None, "127.0.0.1", count_use=False)).api_key_id == good["id"]
    assert (await admin_client.patch(f"/api/admin/keys/{good['id']}", json={"is_active": False})).status_code == 200
    with pytest.raises(EmulationRefused):
        await identity_for(app.state, config, None, "127.0.0.1", count_use=False)


async def test_a_replica_that_missed_the_announcement_applies_two_saves_in_one_second(app, admin_client):
    """MySQL keeps `updated_at` to the second: two saves in one second must still look different to the 30 s poll."""
    import sqlalchemy as sa
    from datetime import datetime, timezone

    from app.db.models import EmulationSettings

    other = EmulationManager(app.state, app.state.settings, replica="rmt-b")
    same_second = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)

    async def save(cidr: str) -> None:
        assert (await _put(admin_client, "wyoming", allow_cidrs=[cidr])).status_code == 200
        async with app.state.db.session_factory() as session:
            await session.execute(sa.update(EmulationSettings).values(updated_at=same_second))
            await session.commit()

    await save("10.0.0.1")
    await other.reconcile()  # no bus event reached this replica: only its poll
    assert other.configs["wyoming"].allow_cidrs == ("10.0.0.1/32",)
    await save("10.0.0.2")
    await other.reconcile()
    assert other.configs["wyoming"].allow_cidrs == ("10.0.0.2/32",)


async def _row(app, kind: str):
    import sqlalchemy as sa

    from app.db.models import EmulationSettings

    async with app.state.db.session_factory() as session:
        return (await session.execute(sa.select(EmulationSettings).where(EmulationSettings.kind == kind))).scalar_one()


async def test_deleting_the_acting_key_is_shown_on_the_card(app, admin_client, make_api_key):
    key = await make_api_key("doomed")
    assert (await _put(admin_client, "wyoming", allow_cidrs=["10.0.0.5"], acting_kind="key", acting_api_key_id=key["id"])).status_code == 200
    assert (await admin_client.delete(f"/api/admin/keys/{key['id']}")).status_code in (200, 204)
    card = await _card(admin_client, "wyoming")
    assert card["acting_kind"] == "key" and card["acting_api_key_id"] is None and card["identity_missing"] is True
    # it cannot be switched on like that
    resp = await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=free_port())
    assert resp.status_code == 422 and resp.json()["detail"][0]["loc"][-1] == "acting_kind"


async def test_the_wyoming_listener_answers_and_refuses_at_accept(app, admin_client):
    from app.services.emulation.wyoming_codec import encode_event, read_event

    user = await _user(admin_client)
    port = free_port()
    resp = await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=port, allow_cidrs=["127.0.0.1"], acting_kind="user", acting_user_id=user["id"])
    assert resp.status_code == 200 and resp.json()["status"][0]["state"] == "listening", resp.text
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(encode_event("ping", {"text": "hi"}) + encode_event("describe"))
        pong = await asyncio.wait_for(read_event(reader), 5)
        info = await asyncio.wait_for(read_event(reader), 5)
    finally:
        writer.close()
    assert pong.type == "pong" and pong.data == {"text": "hi"} and info.type == "info"

    await _put(admin_client, "wyoming", allow_cidrs=["10.9.9.9"])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        refusal = await asyncio.wait_for(read_event(reader), 5)
        assert refusal.type == "error" and refusal.data["code"] == "forbidden"
        assert await asyncio.wait_for(reader.read(), 5) == b""  # and closed
    finally:
        writer.close()
    await _put(admin_client, "wyoming", enabled=False)


async def test_a_key_owned_by_an_admin_is_flagged_like_an_admin_user(app, admin_client, make_api_key):
    user = await _user(admin_client, "homeassistant")
    for key, unrestricted in ((await make_api_key("admins"), True), (await make_api_key("users", user_id=user["id"]), False)):
        assert (await _put(admin_client, "wyoming", allow_cidrs=["10.0.0.5"], acting_kind="key", acting_api_key_id=key["id"])).status_code == 200
        assert (await _card(admin_client, "wyoming"))["acting_unrestricted"] is unrestricted, key["name"]


def _everyone_cases() -> list[dict]:
    import json
    from pathlib import Path

    return json.loads((Path(__file__).parent / "data" / "allow_list_everyone.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", _everyone_cases(), ids=lambda c: " + ".join(c["cidrs"]) or "empty")
def test_without_a_key_the_whole_allow_list_must_not_admit_everyone(case):
    from app.services.emulation.config import SettingsProblem, check_cidrs, covers_everyone, normalise_cidr

    assert (covers_everyone([normalise_cidr(c) for c in case["cidrs"]]) is not None) is case["everyone"]
    if case["everyone"]:
        with pytest.raises(SettingsProblem) as problem:
            check_cidrs(case["cidrs"], "none")
        assert problem.value.field == "allow_cidrs" and "every" in problem.value.message
    else:
        check_cidrs(case["cidrs"], "none")
    check_cidrs(case["cidrs"], "api_key")  # with a key required, an open list is the admin's choice
