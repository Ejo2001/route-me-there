"""Phase 2: PRIMARY_FALLBACK state machine, WoL policies, API-key auth/rate limiting and /v1 endpoints."""
from __future__ import annotations

import asyncio
import time

import pytest
from sqlalchemy import select

from app.db.models import BackendServer, RequestLog
from tests.fakes import FakeBackend, default_chunks

CHAT = {"model": "llama-3-70b", "messages": [{"role": "user", "content": "hi"}]}


async def _setup(make_backend, make_route, make_api_key, fake_transport, set_online, *, policy=None,
                 primary_online=True, fallback=True, primary_overrides=None, fake_primary=None, fake_fallback=None,
                 wake_primary=False):
    fake_primary = fake_primary or FakeBackend("primary.local")
    fake_fallback = fake_fallback or FakeBackend("fallback.local")
    if not primary_online:
        fake_primary.health_statuses.insert(0, 503)  # the probe that runs when the backend is created
    fake_transport.add(fake_primary)
    fake_transport.add(fake_fallback)
    primary = await make_backend("primary", base_url="http://primary.local:8080", **(primary_overrides or {}))
    fb = await make_backend("fallback", base_url="http://fallback.local:8080")
    assert primary["status"] == ("ONLINE" if primary_online else "OFFLINE"), primary
    assert fb["status"] == "ONLINE"
    if policy is None:
        policy = "FALLBACK_MODEL" if fallback else "FAIL_IMMEDIATELY"
    route_payload = {
        "public_model_name": "llama-3-70b",
        "primary_backend_id": primary["id"],
        "primary_upstream_model": "llama3:70b-primary",
        "offline_policy": policy,
        "fallback_wake_primary": wake_primary,
    }
    if fallback:
        route_payload.update(fallback_backend_id=fb["id"], fallback_upstream_model="llama3:70b-fallback")
    route = await make_route(**route_payload)
    key = await make_api_key()
    return primary, fb, route, key, fake_primary, fake_fallback


async def _logs(app):
    async with app.state.db.session_factory() as session:
        return (await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars().all()


async def _backend(app, backend_id):
    async with app.state.db.session_factory() as session:
        return await session.get(BackendServer, backend_id)


async def test_primary_online_streams_passthrough(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    fp = FakeBackend("primary.local", chunks=default_chunks(with_usage=True))
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp)
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["x-rmt-routing-mode"] == "primary"
    assert resp.headers["x-rmt-routed-backend"] == "primary"
    assert resp.headers["x-rmt-fallback-used"] == "false"
    assert resp.headers["x-accel-buffering"] == "no"
    # RMT asks for usage itself, records it and keeps the usage-only chunk the client never asked for to itself
    assert resp.text.count("data: ") == 4 and '"usage"' not in resp.text and resp.text.rstrip().endswith("data: [DONE]")
    assert fp.requests[0]["body"]["model"] == "llama3:70b-primary" and fp.requests[0]["body"]["stream"] is True
    assert fp.requests[0]["body"]["stream_options"] == {"include_usage": True}
    assert fp.closed is True  # stream released after completion

    logs = await _logs(app)
    assert len(logs) == 1
    log = logs[0]
    assert log.routing_mode == "primary" and log.streamed and log.status_code == 200
    assert log.prompt_tokens == 11 and log.completion_tokens == 3 and log.ttft_ms is not None
    types = [e["type"] for e in events()]
    assert "REQUEST_STARTED" in types and "STREAM_STARTED" in types and "REQUEST_COMPLETED" in types
    metrics_text = app.state.metrics.render()[0].decode()
    assert 'rmt_requests_total{backend="primary",fallback_used="false",model="llama-3-70b",routing_mode="primary",status_code="200"} 1.0' in metrics_text
    assert 'rmt_tokens_processed_total{backend="primary",direction="prompt",model="llama-3-70b"} 11.0' in metrics_text


async def test_primary_online_non_stream_rewrites_model(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, fp, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    body = resp.json()
    assert body["model"] == "llama-3-70b"
    assert body["choices"][0]["message"]["content"] == "hello from primary.local"
    assert fp.requests[0]["body"]["stream"] is False
    await asyncio.sleep(0.05)
    logs = await _logs(app)
    assert logs[0].prompt_tokens == 12 and logs[0].completion_tokens == 5 and logs[0].streamed is False


async def test_primary_5xx_fails_over_to_fallback(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    fp = FakeBackend("primary.local", status=503)
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp)
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    assert resp.headers["x-rmt-routing-mode"] == "fallback"
    assert resp.headers["x-rmt-routed-backend"] == "fallback"
    assert resp.headers["x-rmt-fallback-used"] == "true"
    assert fake_transport.backends["fallback.local"].requests[0]["body"]["model"] == "llama3:70b-fallback"
    logs = await _logs(app)
    assert logs[0].fallback_used is True and logs[0].routing_mode == "fallback"
    assert any(e["type"] == "FALLBACK" for e in events())


async def test_primary_connection_error_fails_over(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, fp, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    fp.fail_connect = True
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "fallback"


async def test_primary_4xx_is_passed_through_without_fallback(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fp = FakeBackend("primary.local", status=400, error_body={"error": {"message": "bad request upstream"}})
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp)
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400
    assert resp.json()["error"]["type"] == "invalid_request_error"
    assert fake_transport.backends["fallback.local"].requests == []


async def test_fallback_model_without_wake_skips_wol(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls):
    primary, fb, route, key, fp, _ = await _setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, policy="FALLBACK_MODEL", primary_online=False,
        primary_overrides={"wol_enabled": True, "mac_address": "AA:BB:CC:DD:EE:01"},
    )
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "fallback"
    assert wol_calls == [] and fp.requests == []
    logs = await _logs(app)
    assert logs[0].wol_triggered is False


async def test_fallback_model_with_background_wake(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls, events):
    primary, fb, route, key, fp, _ = await _setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, policy="FALLBACK_MODEL", primary_online=False,
        wake_primary=True,
        primary_overrides={"wol_enabled": True, "mac_address": "AA:BB:CC:DD:EE:02", "broadcast_ip": "192.168.1.255", "wol_port": 7},
    )
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    elapsed = time.perf_counter() - started
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "fallback"
    assert elapsed < 1.0
    await asyncio.sleep(0.05)  # let the background WoL task run
    assert wol_calls == [("AA:BB:CC:DD:EE:02", "192.168.1.255", 7)]
    assert (await _backend(app, primary["id"])).status.value == "WAKING"
    logs = await _logs(app)
    assert logs[0].wol_triggered is True and logs[0].fallback_used is True
    types = [e["type"] for e in events()]
    assert "WAKING" in types and "FALLBACK" in types


async def test_wake_on_demand_waits_for_primary(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls, events):
    fp = FakeBackend("primary.local", health_statuses=[503, 503, 503, 200])
    primary, fb, route, key, *_ = await _setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, policy="WAKE_ON_DEMAND", primary_online=False,
        fallback=False, primary_overrides={"wol_enabled": True, "mac_address": "AA:BB:CC:DD:EE:03"}, fake_primary=fp,
    )
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routing-mode"] == "primary" and resp.headers["x-rmt-routed-backend"] == "primary"
    assert wol_calls == [("AA:BB:CC:DD:EE:03", "255.255.255.255", 9)]
    assert fp.health_probes >= 4  # polled until it came online
    assert (await _backend(app, primary["id"])).status.value == "ONLINE"
    logs = await _logs(app)
    assert logs[0].wol_triggered is True and logs[0].fallback_used is False
    statuses = [e for e in events() if e["type"] == "BACKEND_STATUS"]
    assert statuses[-1]["status"] == "ONLINE" and any(s["status"] == "WAKING" for s in statuses)
    assert all(s["changed"] and s["status"] != s["previous_status"] for s in statuses)  # no ONLINE->ONLINE spam


async def test_wake_on_demand_timeout_fails(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls):
    fp = FakeBackend("primary.local", health_status=503)
    primary, fb, route, key, *_ = await _setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, policy="WAKE_ON_DEMAND", primary_online=False,
        primary_overrides={"wol_enabled": True, "mac_address": "AA:BB:CC:DD:EE:04", "wol_timeout_seconds": 1}, fake_primary=fp,
    )
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    elapsed = time.perf_counter() - started
    assert resp.status_code == 504 and resp.json()["error"]["code"] == "backend_unavailable"
    assert fake_transport.backends["fallback.local"].requests == []  # wake-on-demand never falls back
    assert 0.9 < elapsed < 3.0
    assert len(wol_calls) == 1
    metrics_text = app.state.metrics.render()[0].decode()
    assert 'rmt_wol_triggers_total{backend="primary",result="timeout"} 1.0' in metrics_text
    assert 'rmt_wol_triggers_total{backend="primary",result="success"} 1.0' in metrics_text


async def test_fail_immediately_policy(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, wol_calls):
    primary, fb, route, key, fp, _ = await _setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, policy="FAIL_IMMEDIATELY", primary_online=False,
        primary_overrides={"wol_enabled": True, "mac_address": "AA:BB:CC:DD:EE:05"},
    )
    started = time.perf_counter()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert time.perf_counter() - started < 0.5
    assert resp.status_code == 503
    err = resp.json()["error"]
    assert err["code"] == "backend_unavailable" and "llama-3-70b" in err["message"]
    assert wol_calls == [] and fp.requests == [] and fake_transport.backends["fallback.local"].requests == []
    logs = await _logs(app)
    assert logs[0].status_code == 503 and logs[0].routed_backend_id is None


async def test_fail_immediately_does_not_fall_back_on_upstream_error(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fp = FakeBackend("primary.local", status=503)
    primary, fb, route, key, *_ = await _setup(
        make_backend, make_route, make_api_key, fake_transport, set_online, policy="FAIL_IMMEDIATELY", fake_primary=fp,
    )
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 502 and resp.json()["error"]["code"] == "upstream_failed"
    assert fake_transport.backends["fallback.local"].requests == []


async def test_fallback_model_requires_available_fallback(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fake_transport.add(FakeBackend("primary.local", health_status=503))
    fake_transport.add(FakeBackend("fallback.local", health_status=503))
    primary = await make_backend("primary", base_url="http://primary.local:8080")
    fb = await make_backend("fallback", base_url="http://fallback.local:8080")
    assert primary["status"] == "OFFLINE" and fb["status"] == "OFFLINE"
    await make_route(
        public_model_name="llama-3-70b", primary_backend_id=primary["id"], offline_policy="FALLBACK_MODEL",
        fallback_backend_id=fb["id"], fallback_upstream_model="fb-model",
    )
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 503 and "fallback" in resp.json()["error"]["message"].lower()
    assert fake_transport.backends["fallback.local"].requests == []


async def test_unassigned_model_returns_503(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    await make_route(public_model_name="orphan")
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "orphan"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 503 and "no primary server assigned" in resp.json()["error"]["message"]


async def test_unknown_or_disabled_model_404(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    resp = await client.post("/v1/chat/completions", json={**CHAT, "model": "nope"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "model_not_found"
    body = {k: v for k, v in route.items() if k in {"public_model_name", "routing_mode", "primary_backend_id", "primary_upstream_model", "fallback_backend_id", "fallback_upstream_model", "offline_policy", "fallback_wake_primary"}}
    body["is_enabled"] = False
    assert (await admin_client.put(f"/api/admin/routes/{route['id']}", json=body)).status_code == 200
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404
    resp = await client.post("/v1/chat/completions", json={"messages": []}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400


async def test_api_key_auth_and_rate_limit(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    assert (await client.post("/v1/chat/completions", json=CHAT)).status_code == 401
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header("rmt-sk-bogus"))).status_code == 401
    assert (await client.post("/v1/chat/completions", json=CHAT, headers={"Authorization": "Basic abc"})).status_code == 401

    limited = await make_api_key("limited", rate_limit_rpm=2)
    for _ in range(2):
        assert (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(limited["raw_key"]))).status_code == 200
    blocked = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(limited["raw_key"]))
    assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "rate_limit_exceeded"
    assert "retry-after" in blocked.headers

    await admin_client.delete(f"/api/admin/keys/{key['id']}")
    assert (await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))).status_code == 401

    keys = (await admin_client.get("/api/admin/keys")).json()
    assert next(k for k in keys if k["id"] == limited["id"])["last_used_at"] is not None


async def test_models_endpoint_lists_enabled_routes(client, admin_client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    await make_route(public_model_name="disabled-model", primary_backend_id=primary["id"], primary_upstream_model="x", is_enabled=False)
    await make_route(public_model_name="alpha", primary_backend_id=fb["id"], primary_upstream_model="y")
    resp = await client.get("/v1/models", headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    ids = [m["id"] for m in resp.json()["data"]]
    assert ids == ["alpha", "llama-3-70b", "model-a", "model-b"]  # passthrough models discovered on the fakes
    assert all(m["object"] == "model" and m["owned_by"] == "rmt" for m in resp.json()["data"])
    assert (await client.get("/v1/models/alpha", headers=auth_header(key["raw_key"]))).json()["id"] == "alpha"
    assert (await client.get("/v1/models/zzz", headers=auth_header(key["raw_key"]))).status_code == 404
    assert (await client.get("/v1/models")).status_code == 401


async def test_completions_and_embeddings_endpoints(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, fp, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    resp = await client.post("/v1/completions", json={"model": "llama-3-70b", "prompt": "Once upon"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and fp.requests[-1]["path"] == "/v1/completions"
    resp = await client.post("/v1/embeddings", json={"model": "llama-3-70b", "input": "vectorize me", "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and fp.requests[-1]["path"] == "/v1/embeddings"
    assert resp.headers["content-type"].startswith("application/json")  # embeddings never stream
    assert resp.json()["data"][0]["embedding"] == [0.1, 0.2] and resp.json()["model"] == "llama-3-70b"
    await asyncio.sleep(0.05)
    logs = await _logs(app)
    assert [l.endpoint for l in logs] == ["completions", "embeddings"]


async def test_upstream_v1_suffix_not_duplicated(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fp = FakeBackend("primary.local")
    fake_transport.add(fp)
    fake_transport.add(FakeBackend("fallback.local"))
    primary = await make_backend("primary", base_url="http://primary.local:8080/v1", provider_type="openai_compat")
    assert primary["status"] == "ONLINE"
    await make_route(public_model_name="m", primary_backend_id=primary["id"], primary_upstream_model="m-up")
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={"model": "m", "messages": []}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    assert fp.requests[0]["path"] == "/v1/chat/completions"


async def test_discover_models_endpoint(admin_client, make_backend, fake_transport):
    fake_transport.add(FakeBackend("ollama.local"))
    fake_transport.add(FakeBackend("vllm.local"))
    ollama = await make_backend("ollama", provider_type="ollama", base_url="http://ollama.local:11434")
    vllm = await make_backend("vllm", provider_type="vllm", base_url="http://vllm.local:8000", api_key="sk-up")
    # Creating an online backend records the models it hosts on the server itself - no routes are created.
    assert ollama["discovered_models"] == ["llama3:8b", "qwen2:7b"] and ollama["models_synced_at"] is not None
    assert vllm["discovered_models"] == ["model-a", "model-b"]
    assert (await admin_client.get("/api/admin/routes")).json() == []
    resp = await admin_client.post(f"/api/admin/backends/{ollama['id']}/discover")
    assert resp.status_code == 200 and [m["id"] for m in resp.json()["models"]] == ["llama3:8b", "qwen2:7b"]
    assert resp.json()["new_models"] == []  # already known
    resp = await admin_client.post(f"/api/admin/backends/{vllm['id']}/discover")
    assert [m["id"] for m in resp.json()["models"]] == ["model-a", "model-b"]
    assert (await admin_client.get("/api/admin/backends/models/all")).json() == ["llama3:8b", "model-a", "model-b", "qwen2:7b"]
    missing = await make_backend("ghost", base_url="http://ghost.local:1")
    assert missing["discovered_models"] == []
    assert (await admin_client.post(f"/api/admin/backends/{missing['id']}/discover")).status_code == 502
    # Deleting a backend keeps admin-defined routes (primary -> NULL) and drops its discovered models from the union.
    custom = await admin_client.post("/api/admin/routes", json={"public_model_name": "alias", "primary_backend_id": vllm["id"]})
    assert custom.status_code == 201
    assert (await admin_client.delete(f"/api/admin/backends/{vllm['id']}")).status_code == 204
    names = {r["public_model_name"]: r for r in (await admin_client.get("/api/admin/routes")).json()}
    assert set(names) == {"alias"} and names["alias"]["primary_backend_id"] is None
    assert (await admin_client.get("/api/admin/backends/models/all")).json() == ["llama3:8b", "qwen2:7b"]


async def test_discovery_on_wol_backend_never_wakes_and_leaves_rules_alone(admin_client, make_backend, make_route, fake_transport, wol_calls, events):
    fake_transport.add(FakeBackend("big.local"))
    await make_route(public_model_name="model-a", routing_mode="RACE_FASTEST")  # admin-defined virtual model
    big = await make_backend("big", base_url="http://big.local:8000", provider_type="vllm", wol_enabled=True, mac_address="AA:BB:CC:00:00:09")
    assert big["discovered_models"] == ["model-a", "model-b"]
    routes = {r["public_model_name"]: r for r in (await admin_client.get("/api/admin/routes")).json()}
    assert set(routes) == {"model-a"} and routes["model-a"]["routing_mode"] == "RACE_FASTEST"
    assert wol_calls == []  # discovery never wakes anything
    synced = [e for e in events() if e["type"] == "MODELS_SYNCED"]
    assert synced and synced[-1]["backend"] == "big" and synced[-1]["models"] == ["model-a", "model-b"]
    # Disabled servers drop out of the auto-routing pool.
    upd = await admin_client.put(f"/api/admin/backends/{big['id']}", json={"is_enabled": False})
    assert upd.status_code == 200 and upd.json()["is_enabled"] is False
    assert (await admin_client.get("/api/admin/backends/models/all")).json() == []
