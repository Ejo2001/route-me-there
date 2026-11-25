"""Phase 2: RACE_FASTEST — the fastest backend wins and slower streams are cancelled and closed."""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import select

from app.db.models import BackendServer, RequestLog
from tests.fakes import FakeBackend, default_chunks

CHAT = {"model": "racer", "messages": [{"role": "user", "content": "go"}]}


async def _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, fakes, *, online=None,
                      fallback=False, policy="FAIL_IMMEDIATELY", backend_overrides=None):
    backend_overrides = backend_overrides or {}
    ids = {}
    for fake in fakes:
        name = fake.host.split(".")[0]
        if online is not None and name not in online:
            fake.health_statuses.insert(0, 503)  # stay OFFLINE through the creation probe
        fake_transport.add(fake)
        created = await make_backend(name, base_url=f"http://{fake.host}:8080", **backend_overrides.get(name, {}))
        ids[name] = created["id"]
        if online is None or name in online:
            if not fake.fail_connect:
                assert created["status"] == "ONLINE", created
        else:
            assert created["status"] == "OFFLINE", created
    payload = {
        "public_model_name": "racer",
        "routing_mode": "RACE_FASTEST",
        "offline_policy": policy,
        "race_targets": [{"backend_id": ids[f.host.split(".")[0]], "upstream_model_name": f"{f.host.split('.')[0]}-model"} for f in fakes],
    }
    if fallback:
        fb_fake = fake_transport.add(FakeBackend("backup.local"))
        backup = await make_backend("backup", base_url="http://backup.local:8080")
        await set_online(backup["id"])
        payload.update(fallback_backend_id=backup["id"], fallback_upstream_model="backup-model")
        ids["backup"] = backup["id"]
    route = await make_route(**payload)
    key = await make_api_key()
    return ids, route, key


async def _logs(app):
    async with app.state.db.session_factory() as session:
        return (await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars().all()


async def test_fastest_stream_wins_and_slow_task_is_cancelled(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    fast = FakeBackend("fast.local", ttfb=0.03, chunks=default_chunks("fast-model", n=4))
    slow = FakeBackend("slow.local", ttfb=2.0)
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [fast, slow])
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    elapsed = time.perf_counter() - started
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routing-mode"] == "race"
    assert resp.headers["x-rmt-routed-backend"] == "fast"
    assert float(resp.headers["x-rmt-race-ttft-ms"]) >= 25.0
    assert elapsed < 1.0, f"race should not wait for the slow server (took {elapsed:.2f}s)"
    assert "tok3 " in resp.text and resp.text.rstrip().endswith("data: [DONE]")
    assert slow.cancelled is True and slow.started is False
    assert fast.requests[0]["body"]["model"] == "fast-model" and slow.requests[0]["body"]["model"] == "slow-model"

    metrics_text = app.state.metrics.render()[0].decode()
    assert 'rmt_race_wins_total{backend="fast",model="racer"} 1.0' in metrics_text
    assert 'rmt_race_cancelled_total{backend="slow",model="racer"} 1.0' in metrics_text
    types = [e["type"] for e in events()]
    assert types.index("RACE_STARTED") < types.index("RACE_WINNER") < types.index("RACE_CANCELLED")
    logs = await _logs(app)
    assert logs[0].routing_mode == "race" and logs[0].race_candidates_count == 2 and logs[0].routed_backend_name == "fast"


async def test_first_chunk_decides_winner_and_loser_stream_is_closed(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    # Both respond with headers immediately; "lazy" takes long to produce its first SSE chunk.
    quick = FakeBackend("quick.local", first_chunk_delay=0.05)
    lazy = FakeBackend("lazy.local", first_chunk_delay=3.0)
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [quick, lazy])
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "quick"
    assert time.perf_counter() - started < 1.0
    assert lazy.started is True  # it returned HTTP 200 but never produced a chunk...
    assert lazy.cancelled is True and lazy.closed is True  # ...and RMT cancelled and aclosed its response stream
    assert lazy.chunks_sent == 0
    assert quick.closed is True


async def test_non_stream_race_first_complete_json_wins(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    a = FakeBackend("alpha.local", ttfb=0.3)
    b = FakeBackend("beta.local", ttfb=0.02)
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [a, b])
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "beta"
    assert resp.json()["choices"][0]["message"]["content"] == "hello from beta.local"
    assert resp.json()["model"] == "racer"
    assert a.cancelled is True


async def test_failed_candidate_does_not_win(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    broken = FakeBackend("broken.local", status=500)
    ok = FakeBackend("ok.local", ttfb=0.2)
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, [broken, ok])
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "ok"


async def test_all_candidates_fail_uses_fallback(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    ids, route, key = await _race_setup(
        make_backend, make_route, make_api_key, fake_transport, set_online,
        [FakeBackend("x.local", status=502), FakeBackend("y.local", status=500)], fallback=True,
    )
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    assert resp.headers["x-rmt-routing-mode"] == "fallback" and resp.headers["x-rmt-routed-backend"] == "backup"
    assert resp.headers["x-rmt-fallback-used"] == "true"
    await asyncio.sleep(0.05)
    logs = await _logs(app)
    assert logs[0].fallback_used and logs[0].race_candidates_count == 2


async def test_all_candidates_fail_without_fallback_returns_502(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    ids, route, key = await _race_setup(
        make_backend, make_route, make_api_key, fake_transport, set_online,
        [FakeBackend("x.local", status=502), FakeBackend("y.local", fail_connect=True)],
    )
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "backend_unavailable"


async def test_offline_wol_target_is_woken_in_background_without_blocking(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls, events):
    awake = FakeBackend("awake.local", ttfb=0.02)
    asleep = FakeBackend("asleep.local", health_status=503)
    ids, route, key = await _race_setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, [awake, asleep],
        online=["awake"], backend_overrides={"asleep": {"wol_enabled": True, "mac_address": "AA:BB:CC:00:00:01"}},
    )
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "awake"
    assert resp.headers["x-rmt-routing-mode"] == "race"
    assert time.perf_counter() - started < 1.0
    await asyncio.sleep(0.05)
    assert wol_calls == [("AA:BB:CC:00:00:01", "255.255.255.255", 9)]
    async with app.state.db.session_factory() as session:
        assert (await session.get(BackendServer, ids["asleep"])).status.value == "WAKING"
    assert asleep.requests == []  # never raced
    logs = await _logs(app)
    assert logs[0].wol_triggered is True and logs[0].race_candidates_count == 1


async def test_zero_online_candidates_uses_fallback(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    ids, route, key = await _race_setup(
        make_backend, make_route, make_api_key, fake_transport, set_online,
        [FakeBackend("x.local"), FakeBackend("y.local")], online=[], fallback=True,
    )
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "fallback"


async def test_zero_online_candidates_wake_and_hold(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls):
    sleeper = FakeBackend("sleeper.local", health_statuses=[503, 503, 200])
    other = FakeBackend("other.local", health_status=503)
    ids, route, key = await _race_setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, [sleeper, other], online=[], policy="WAKE_ON_DEMAND",
        backend_overrides={"sleeper": {"wol_enabled": True, "mac_address": "AA:BB:CC:00:00:02"}},
    )
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routed-backend"] == "sleeper"
    assert len(wol_calls) == 1


async def test_three_way_race_cancels_both_losers(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fakes = [FakeBackend("a.local", ttfb=0.5), FakeBackend("b.local", ttfb=0.02), FakeBackend("c.local", ttfb=0.8)]
    ids, route, key = await _race_setup(make_backend, make_route, make_api_key, fake_transport, set_online, fakes)
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.headers["x-rmt-routed-backend"] == "b"
    assert fakes[0].cancelled and fakes[2].cancelled
    metrics_text = app.state.metrics.render()[0].decode()
    assert 'rmt_race_cancelled_total{backend="a",model="racer"} 1.0' in metrics_text
    assert 'rmt_race_cancelled_total{backend="c",model="racer"} 1.0' in metrics_text
