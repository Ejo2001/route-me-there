"""Primary health / model checks before a fallback, and completions that always reach the client."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import update

from app.db.models import BackendServer
from app.services import wol_service
from app.services.proxy_stream import json_completion_as_sse
from tests.fakes import FakeBackend, default_chunks
from tests.test_routing_and_fallback import CHAT, _logs, _setup


def _sse_text(body: str) -> str:
    text = ""
    for line in body.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            for choice in json.loads(line[6:]).get("choices", []):
                text += (choice.get("delta") or {}).get("content") or choice.get("text") or ""
    return text


async def _age_status(app, backend_id: int, seconds: int = 60) -> None:
    async with app.state.db.session_factory() as session:
        stale = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        await session.execute(update(BackendServer).where(BackendServer.id == backend_id).values(last_checked_at=stale))
        await session.commit()


async def test_stale_offline_primary_is_rechecked_instead_of_falling_back(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, fp, ffb = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, primary_online=False)
    await _age_status(app, primary["id"])  # the primary came back since the last health round
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routing-mode"] == "primary" and resp.headers["x-rmt-fallback-used"] == "false"
    assert resp.json()["choices"][0]["message"]["content"] == "hello from primary.local"
    assert fp.requests[0]["body"]["model"] == "llama3:70b-primary" and ffb.requests == []


async def test_stale_offline_primary_that_is_really_down_still_falls_back(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fp = FakeBackend("primary.local", health_status=503)
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, primary_online=False, fake_primary=fp)
    await _age_status(app, primary["id"])
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "fallback"
    assert fp.requests == []


async def test_model_missing_on_primary_falls_back(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fp = FakeBackend("primary.local", status=404, error_body={"error": {"message": "model 'llama3:70b-primary' not found"}})
    primary, fb, route, key, *_ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp)
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-rmt-routing-mode"] == "fallback"
    assert _sse_text(resp.text) == "tok0 tok1 tok2 "


async def test_model_missing_without_fallback_is_reported(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    fp = FakeBackend("primary.local", status=404)
    *_, key, _, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp, fallback=False)
    resp = await client.post("/v1/chat/completions", json=CHAT, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 404


async def test_empty_upstream_model_means_same_as_requested(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header):
    primary, fb, route, key, fp, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online)
    engine = app.state.router_engine
    loaded = await engine._load_route("llama-3-70b")
    loaded.primary_upstream_model = ""
    from app.services.router_engine import ProxyRequest

    routed = await engine.handle(ProxyRequest(endpoint="chat", payload=dict(CHAT), stream=False, route_override=loaded))
    assert routed.json_body["choices"][0]["message"]["content"] == "hello from primary.local"
    assert fp.requests[-1]["body"]["model"] == "llama-3-70b"


async def test_streamed_request_answered_with_json_still_streams_the_completion(client, app, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, events):
    fp = FakeBackend("primary.local", ignore_stream=True)
    *_, key, _, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp)
    resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    assert _sse_text(resp.text) == "hello from primary.local"
    assert resp.text.rstrip().endswith("data: [DONE]")
    assert all(json.loads(line[6:])["model"] == "llama-3-70b" for line in resp.text.splitlines() if line.startswith("data: {"))
    logs = await _logs(app)
    assert logs[0].status_code == 200 and logs[0].prompt_tokens == 12 and logs[0].completion_tokens == 5
    assert [e["type"] for e in events()].count("STREAM_FINISHED") == 1


async def test_unterminated_last_event_is_closed_for_the_client(client, make_backend, make_route, make_api_key, fake_transport, set_online, auth_header, app):
    chunks = default_chunks()
    chunks[-1] = chunks[-1].rstrip(b"\n")  # "data: [DONE]" without its blank line
    fp = FakeBackend("primary.local", chunks=chunks)
    *_, key, _, _ = await _setup(make_backend, make_route, make_api_key, fake_transport, set_online, fake_primary=fp)
    for emulate in (True, False):
        app.state.gateway.emulate_requested_model = emulate
        resp = await client.post("/v1/chat/completions", json={**CHAT, "stream": True, "stream_options": {"include_usage": False}}, headers=auth_header(key["raw_key"]))
        assert resp.text.endswith("data: [DONE]\n\n"), (emulate, resp.text)
        assert _sse_text(resp.text) == "tok0 tok1 tok2 "


def test_json_completion_as_sse_for_text_completions():
    events = json_completion_as_sse("completions", {"id": "c", "model": "m", "choices": [{"index": 0, "text": "hi", "finish_reason": "length"}]})
    first = json.loads(events[0][6:])
    last = json.loads(events[1][6:])
    assert first["object"] == "text_completion" and first["choices"][0]["text"] == "hi"
    assert last["choices"][0]["finish_reason"] == "length" and events[-1] == b"data: [DONE]\n\n"


# --------------------------------------------------------------- Wake-on-LAN out of the box
def test_mac_from_arp_table(tmp_path):
    table = tmp_path / "arp"
    table.write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        "192.168.1.20     0x1         0x2         aa:bb:cc:dd:ee:01     *        eth0\n"
        "192.168.1.21     0x1         0x0         00:00:00:00:00:00     *        eth0\n"
    )
    assert wol_service.mac_from_arp_table("192.168.1.20", table) == "AA:BB:CC:DD:EE:01"
    assert wol_service.mac_from_arp_table("192.168.1.21", table) is None
    assert wol_service.mac_from_arp_table("10.0.0.1", tmp_path / "missing") is None


async def test_wol_toggle_alone_detects_the_mac(admin_client, fake_transport, monkeypatch):
    async def detect(base_url: str, *args, **kwargs):
        return "AA:BB:CC:DD:EE:42" if "gpu.lan" in base_url else None

    monkeypatch.setattr(wol_service, "detect_mac", detect)
    fake_transport.add(FakeBackend("gpu.lan"))
    resp = await admin_client.post("/api/admin/backends", json={"name": "gpu", "provider_type": "llamacpp", "base_url": "http://gpu.lan:8080", "wol_enabled": True})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["mac_address"] == "AA:BB:CC:DD:EE:42" and body["wol_port"] == 9 and body["broadcast_ip"] == "255.255.255.255"

    other = await admin_client.post("/api/admin/backends", json={"name": "far", "provider_type": "llamacpp", "base_url": "http://far.example:8080"})
    turned_on = await admin_client.put(f"/api/admin/backends/{other.json()['id']}", json={"wol_enabled": True})
    assert turned_on.status_code == 422 and "Advanced" in turned_on.json()["detail"]
    assert (await admin_client.get(f"/api/admin/backends/{other.json()['id']}")).json()["wol_enabled"] is False
