"""/v1/audio/transcriptions, /v1/audio/translations and /v1/audio/speech: the multipart transport, binary streaming,
capabilities in every routing mode, race rules balancing, Advanced Settings, the timeout switch, the gateway queue,
Wake-on-LAN, client disconnects, quotas and privacy."""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from sqlalchemy import select
from starlette.requests import Request

from app.api import v1_media
from app.api.v1_media import route_media
from app.api.v1_proxy import ClientIdentity
from app.db.models import GatewaySettings, RequestLog
from app.services.bootstrap import load_gateway_state
from app.services import multipart
from app.services.multipart import spool_upload
from app.services.ports import InferenceApp
from app.services.router_engine import ProxyRequest
from tests.fakes import AUDIO_CHUNKS, FakeBackend, starlette_form

CLIP = b"RIFF" + bytes(range(256)) * 64 + b"\r\n--looks-like-a-boundary\r\n" + b"WAVE" * 100
AUDIO = b"".join(AUDIO_CHUNKS)
SECRET = "voice-tenant-secret"


async def _media(make_backend, fake_transport, name, capabilities=("stt", "tts"), provider="openai_compat", fields=None, **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind="media", **fake))
    fields = {**({"capabilities": list(capabilities)} if capabilities is not None else {}), **(fields or {})}
    backend = await make_backend(name, base_url=f"http://{name}.local:8000", provider_type=provider, **fields)
    assert backend["status"] == "ONLINE", backend
    return backend, fb


async def _llm(make_backend, fake_transport, name, **fields):
    fb = fake_transport.add(FakeBackend(f"{name}.local"))
    backend = await make_backend(name, base_url=f"http://{name}.local:8080", **fields)
    return backend, fb


def _transcribe(client, key, auth_header, model="whisper-1", path="/v1/audio/transcriptions", **fields):
    return client.post(path, data={"model": model, **fields}, files={"file": ("clip.wav", CLIP, "audio/wav")}, headers=auth_header(key["raw_key"]))


def _speak(client, key, auth_header, model="tts-1", **fields):
    return client.post("/v1/audio/speech", json={"model": model, "input": "Hello there", "voice": "alloy", **fields}, headers=auth_header(key["raw_key"]))


def _upstream(fake, index=-1):
    return fake.requests[index]


async def _logs(app) -> list[RequestLog]:
    async with app.state.db.session_factory() as session:
        return list((await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars())


async def _settle(app):
    for _ in range(200):
        if not len(app.state.router_engine.in_flight):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.02)


# ------------------------------------------------------------------ transport
async def test_a_transcription_upload_reaches_the_server_with_only_the_model_rewritten(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    srv, fake = await _media(make_backend, fake_transport, "speaches")
    await make_route(public_model_name="stt", primary_backend_id=srv["id"], primary_upstream_model="Systran/faster-whisper-large-v3")
    key = await make_api_key()
    events()
    resp = await _transcribe(client, key, auth_header, model="stt", language="sv", temperature="0.2")
    assert resp.status_code == 200, resp.text
    sent = _upstream(fake)
    assert sent["path"] == "/v1/audio/transcriptions"
    assert sent["body"]["fields"] == {"model": "Systran/faster-whisper-large-v3", "language": "sv", "temperature": "0.2"}
    assert sent["body"]["files"]["file"] == {"filename": "clip.wav", "content_type": "audio/wav", "data": CLIP}
    assert sent["headers"]["content-length"] == str(sent["size"]) and "transfer-encoding" not in sent["headers"]
    # JSON answers pass through: no model emulation for media, whatever the gateway setting.
    assert resp.json() == {"text": "heard by speaches.local", "model": "Systran/faster-whisper-large-v3"}
    assert resp.headers["content-type"] == "application/json"
    assert resp.headers["x-rmt-upstream-model"] == "Systran/faster-whisper-large-v3" and resp.headers["x-rmt-requested-model"] == "stt"
    assert resp.headers["x-rmt-routed-backend"] == "speaches" and resp.headers["x-rmt-request-id"]
    await _settle(app)
    seen = [e for e in events() if e.get("request_id") == resp.headers["x-rmt-request-id"]]
    assert [e["type"] for e in seen] == ["REQUEST_STARTED", "ROUTE_DECISION", "STREAM_STARTED", "STREAM_FINISHED", "REQUEST_COMPLETED"]
    assert {e["endpoint"] for e in seen} == {"audio.transcriptions"}
    [log] = await _logs(app)
    assert (log.endpoint, log.status_code, log.prompt_tokens, log.completion_tokens, log.total_tokens, log.tokens_estimated) == ("audio.transcriptions", 200, 0, 0, 0, False)


async def test_translations_and_plain_text_answers(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "speaches")
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, path="/v1/audio/translations", response_format="text")
    assert resp.status_code == 200 and resp.text == "heard by speaches.local"
    assert resp.headers["content-type"] == "text/plain; charset=utf-8" and _upstream(fake)["path"] == "/v1/audio/translations"


async def test_speech_streams_the_audio_with_the_upstream_content_type(app, client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    key = await make_api_key()
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200 and resp.content == AUDIO and resp.headers["content-type"] == "audio/mpeg"
    assert _upstream(fake)["body"] == {"model": "tts-1", "input": "Hello there", "voice": "alloy"}
    resp = await _speak(client, key, auth_header, response_format="wav")
    assert resp.headers["content-type"] == "audio/wav" and resp.content == AUDIO
    await _settle(app)
    assert [(log.endpoint, log.status_code, log.total_tokens) for log in await _logs(app)] == [("audio.speech", 200, 0)] * 2


async def test_binary_answers_are_streamed_chunk_by_chunk(app, make_backend, fake_transport):
    srv, fake = await _media(make_backend, fake_transport, "kokoro", chunk_delay=0.05)
    routed = await app.state.router_engine.handle(
        ProxyRequest(endpoint="audio.speech", payload={"model": "tts-1", "input": "hi", "voice": "x"}, stream=False, request_id="bin")
    )
    assert routed.media_type == "audio/mpeg" and routed.status_code == 200
    seen = []
    async for chunk in routed.body_iter:
        seen.append((chunk, fake.chunks_sent))
    await routed.body_iter.close()
    assert [c for c, _ in seen] == AUDIO_CHUNKS  # never merged or buffered
    assert [sent for _, sent in seen] == [1, 2, 3, 4]  # each chunk reached RMT's client before the next was produced


async def test_nothing_of_a_media_request_is_ever_logged(app, client, make_backend, make_api_key, fake_transport, auth_header):
    async with app.state.db.session_factory() as session:
        (await session.get(GatewaySettings, 1)).log_chat_content = True
        await session.commit()
    await load_gateway_state(app)
    await _media(make_backend, fake_transport, "speaches")
    key = await make_api_key()
    assert (await _transcribe(client, key, auth_header)).status_code == 200
    assert (await _speak(client, key, auth_header)).status_code == 200
    await _settle(app)
    logs = await _logs(app)
    assert [(log.request_content, log.response_content) for log in logs] == [(None, None), (None, None)]


# ------------------------------------------------------------------ validation and limits
@pytest.mark.parametrize("speed", [0, 0.24, 4.01, -1, "fast", True, [1], {"x": 1}])
async def test_speed_outside_the_openai_range_is_refused_before_routing(speed, client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, speed=speed)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_speed", resp.text
    assert "from 0.25 to 4" in resp.json()["error"]["message"] and fake.requests == []


async def test_speed_nan_and_the_range_edges(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    key = await make_api_key()
    body = b'{"model": "tts-1", "input": "hi", "voice": "a", "speed": NaN}'
    resp = await client.post("/v1/audio/speech", content=body, headers={**auth_header(key["raw_key"]), "content-type": "application/json"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_speed"
    for speed in (0.25, 1, 4.0):
        assert (await _speak(client, key, auth_header, speed=speed)).status_code == 200
    assert [r["body"]["speed"] for r in fake.requests] == [0.25, 1, 4.0]


async def test_speech_needs_text(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    key = await make_api_key()
    for body in ({"model": "tts-1"}, {"model": "tts-1", "input": "   "}, {"model": "tts-1", "input": 5}):
        resp = await client.post("/v1/audio/speech", json=body, headers=auth_header(key["raw_key"]))
        assert resp.status_code == 400 and "'input'" in resp.json()["error"]["message"]
    resp = await client.post("/v1/audio/speech", content=b"[1]", headers={**auth_header(key["raw_key"]), "content-type": "application/json"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_json"
    assert fake.requests == []


async def test_the_upload_cap(app, client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "speaches")
    key = await make_api_key()
    app.state.settings.max_upload_mb = 1
    big = b"\x00" * (1024 * 1024 + 1)
    resp = await client.post("/v1/audio/transcriptions", data={"model": "whisper-1"}, files={"file": ("big.wav", big, "audio/wav")}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 413 and resp.json()["error"]["code"] == "upload_too_large" and "1 MB" in resp.json()["error"]["message"]
    request = httpx.Request("POST", "http://x", data={"model": "whisper-1"}, files={"file": ("big.wav", big, "audio/wav")})
    body, content_type = request.read(), request.headers["content-type"]

    async def undeclared():
        for i in range(0, len(body), 65536):
            yield body[i : i + 65536]

    resp = await client.post("/v1/audio/transcriptions", content=undeclared(), headers={**auth_header(key["raw_key"]), "content-type": content_type})
    assert resp.status_code == 413
    resp = await _speak(client, key, auth_header, input="x" * (1024 * 1024))
    assert resp.status_code == 413
    assert fake.requests == [] and await _logs(app) == []


async def test_an_upload_endpoint_needs_multipart(client, make_backend, make_api_key, fake_transport, auth_header):
    await _media(make_backend, fake_transport, "speaches")
    key = await make_api_key()
    resp = await client.post("/v1/audio/transcriptions", json={"model": "whisper-1"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_content_type"


async def test_keys_acls_and_rate_limits_apply(client, make_backend, make_api_key, fake_transport, auth_header):
    await _media(make_backend, fake_transport, "speaches")
    assert (await client.post("/v1/audio/speech", json={"model": "tts-1", "input": "hi"})).status_code == 401
    narrow = await make_api_key("narrow", allowed_models=["tts-1"])
    resp = await _transcribe(client, narrow, auth_header)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "model_not_permitted"
    limited = await make_api_key("limited", rate_limit_rpm=1)
    assert (await _speak(client, limited, auth_header)).status_code == 200
    resp = await _speak(client, limited, auth_header)
    assert resp.status_code == 429 and resp.json()["error"]["code"] == "rate_limit_exceeded"


async def test_the_inference_port_and_the_alias_serve_media(app, admin_client, make_backend, make_api_key, fake_transport, auth_header):
    await _media(make_backend, fake_transport, "speaches")
    key = await make_api_key()
    assert (await admin_client.put("/api/admin/gateway", json={"endpoint_slug": "homelab"})).status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        resp = await _speak(api, key, auth_header)
        assert resp.status_code == 200 and resp.content == AUDIO
        resp = await _transcribe(api, key, auth_header, path="/api/homelab/v1/audio/transcriptions")
        assert resp.status_code == 200 and resp.json()["text"] == "heard by speaches.local"


# ------------------------------------------------------------------ capabilities in every routing mode
async def test_a_primary_without_stt_is_skipped_for_the_fallback(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    llm, fl = await _llm(make_backend, fake_transport, "llm")
    srv, fs = await _media(make_backend, fake_transport, "speaches")
    await make_route(public_model_name="m", primary_backend_id=llm["id"], fallback_backend_id=srv["id"], fallback_upstream_model="whisper-1")
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, model="m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "speaches" and resp.headers["x-rmt-routing-mode"] == "fallback"
    assert fl.requests == [] and _upstream(fs)["body"]["fields"]["model"] == "whisper-1"
    resp = await client.post("/v1/chat/completions", json={"model": "m", "messages": []}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm"


async def test_a_rule_without_any_stt_server_names_the_capability(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    llm, fl = await _llm(make_backend, fake_transport, "llm")
    tts, ft = await _media(make_backend, fake_transport, "piperish", capabilities=["tts"])
    await make_route(public_model_name="m", primary_backend_id=llm["id"], fallback_backend_id=tts["id"], offline_policy="FALLBACK_MODEL")
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, model="m")
    error = resp.json()["error"]
    assert resp.status_code == 400 and error["code"] == "capability_not_supported"
    assert error["message"] == "No server of rule 'm' can serve /v1/audio/transcriptions: it needs the 'stt' capability (llm, piperish lack it)."
    assert fl.requests == [] and ft.requests == []


async def test_the_auto_pool_never_sends_media_to_an_llm_server(client, make_backend, make_api_key, fake_transport, auth_header):
    # An OpenAI-style LLM server lists whisper-1 in its models (OpenAI does): without the stt capability it is no candidate.
    llm, fl = await _llm(make_backend, fake_transport, "cloud", manual_models=["whisper-1"])
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header)
    assert resp.status_code == 400 and resp.json()["error"]["message"] == "The servers hosting 'whisper-1' cannot serve /v1/audio/transcriptions: none has the 'stt' capability."
    srv, fs = await _media(make_backend, fake_transport, "speaches")
    resp = await _transcribe(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "speaches" and resp.headers["x-rmt-routing-mode"] == "auto"
    assert fl.requests == []


async def test_a_chat_catch_all_gives_way_to_media_servers(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    llm, fl = await _llm(make_backend, fake_transport, "llm")
    await make_route(public_model_name="*", primary_backend_id=llm["id"])
    srv, fs = await _media(make_backend, fake_transport, "speaches")
    key = await make_api_key()
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "speaches" and resp.headers["x-rmt-routing-mode"] == "auto"
    resp = await client.post("/v1/chat/completions", json={"model": "anything", "messages": []}, headers=auth_header(key["raw_key"]))
    assert resp.headers["x-rmt-routed-backend"] == "llm" and fl.requests


@pytest.mark.parametrize("mode", ["LOAD_BALANCE", "BALANCER"])
async def test_groups_and_balancers_leave_members_without_the_capability_out(mode, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    llm, fl = await _llm(make_backend, fake_transport, "llm")
    srv, fs = await _media(make_backend, fake_transport, "speaches")
    await make_route(public_model_name="m", routing_mode=mode, race_targets=[{"backend_id": llm["id"], "upstream_model_name": "tts-1"}, {"backend_id": srv["id"], "upstream_model_name": "tts-1"}])
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "speaches" and fl.requests == []


async def test_a_race_rule_balances_media_instead_of_racing(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    a, fa = await _media(make_backend, fake_transport, "alpha")
    b, fb = await _media(make_backend, fake_transport, "beta")
    await make_route(public_model_name="m", routing_mode="RACE_FASTEST", race_strategy="token", race_targets=[{"backend_id": a["id"], "upstream_model_name": "tts-1"}, {"backend_id": b["id"], "upstream_model_name": "tts-1"}])
    key = await make_api_key()
    events()
    resp = await _speak(client, key, auth_header, model="m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "balancer" and resp.content == AUDIO
    assert len(fa.requests) + len(fb.requests) == 1  # one upload, one rendering: nothing raced, nothing buffered
    seen = events()
    assert not any(e["type"].startswith("RACE_") for e in seen)
    [selected] = [e for e in seen if e["type"] == "GROUP_SELECTED"]
    assert selected["race_as_balance"] is True and selected["balancer"] is True and len(selected["candidates"]) == 2
    first, other = (fa, fb) if fa.requests else (fb, fa)
    first.status = 500  # the ranked first member fails: the next one answers
    resp = await _transcribe(client, key, auth_header, model="m")
    assert resp.status_code == 200 and len(first.requests) == 2 and len(other.requests) == 1
    assert first.requests[-1]["body"]["files"]["file"]["data"] == other.requests[-1]["body"]["files"]["file"]["data"] == CLIP  # re-sent from the spool


async def test_an_llm_without_the_media_route_404s_into_the_fallback(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    # Declared stt-capable, but the server has no such route (wrong capability ticked): the fallback answers.
    first, ff = await _media(make_backend, fake_transport, "first")
    ff.missing_paths = {"/v1/audio/transcriptions"}
    second, fs = await _media(make_backend, fake_transport, "second")
    await make_route(public_model_name="m", primary_backend_id=first["id"], fallback_backend_id=second["id"], offline_policy="FALLBACK_MODEL")
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, model="m")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "second"


# ------------------------------------------------------------------ Advanced Settings
def _settings(extra_body=None):
    return {
        "params": [{"name": "temperature", "value": 0.1, "mode": "override"}],
        "thinking": {"level": "high", "mode": "override"},
        "extra_body": extra_body or {"response_format": "wav", "input": "hijacked", "sample_rate": 24000},
        "headers": [{"name": "X-Voice-Tenant", "value": SECRET}],
    }


async def test_headers_and_extra_body_apply_to_json_media_but_parameters_and_thinking_never(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    await make_route(public_model_name="voice", primary_backend_id=srv["id"], primary_upstream_model="kokoro", primary_params=_settings())
    key = await make_api_key()
    events()
    resp = await _speak(client, key, auth_header, model="voice", speed=1.5)
    assert resp.status_code == 200 and resp.headers["content-type"] == "audio/wav"
    sent = _upstream(fake)
    assert sent["body"] == {"model": "kokoro", "input": "Hello there", "voice": "alloy", "speed": 1.5, "response_format": "wav", "sample_rate": 24000}
    assert sent["headers"]["x-voice-tenant"] == SECRET
    [decision] = [e for e in events() if e["type"] == "ROUTE_DECISION"]
    assert decision["applied_params"] == ["extra_body"] and decision["applied_headers"] == 1 and SECRET not in json.dumps(decision)
    assert SECRET not in resp.text and SECRET not in json.dumps(dict(resp.headers))


async def test_an_upload_gets_the_custom_headers_but_never_the_extra_body(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    srv, fake = await _media(make_backend, fake_transport, "speaches")
    await make_route(public_model_name="ears", primary_backend_id=srv["id"], primary_upstream_model="whisper-1", primary_params=_settings())
    key = await make_api_key()
    events()
    resp = await _transcribe(client, key, auth_header, model="ears")
    assert resp.status_code == 200
    sent = _upstream(fake)
    assert sent["body"]["fields"] == {"model": "whisper-1"} and sent["headers"]["x-voice-tenant"] == SECRET
    [decision] = [e for e in events() if e["type"] == "ROUTE_DECISION"]
    assert "applied_params" not in decision and decision["applied_headers"] == 1


async def test_the_fallback_never_inherits_the_primarys_media_settings(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _media(make_backend, fake_transport, "alpha", status=500)
    b, fb = await _media(make_backend, fake_transport, "beta")
    await make_route(public_model_name="voice", primary_backend_id=a["id"], fallback_backend_id=b["id"], offline_policy="FALLBACK_MODEL", primary_params=_settings())
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="voice")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "beta"
    assert "x-voice-tenant" not in _upstream(fb)["headers"] and "sample_rate" not in _upstream(fb)["body"]


# ------------------------------------------------------------------ timeout switch, queue, Wake-on-LAN, disconnects
async def test_the_timeout_switch_measures_time_to_first_byte(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    slow, fs = await _media(make_backend, fake_transport, "slow", ttfb=0.6)
    quick, fq = await _media(make_backend, fake_transport, "quick")
    await make_route(public_model_name="voice", primary_backend_id=slow["id"], fallback_backend_id=quick["id"], timeout_seconds=0.2)
    key = await make_api_key()
    events()
    resp = await _speak(client, key, auth_header, model="voice")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "quick"
    assert any(e["type"] == "TIMEOUT" and e["endpoint"] == "audio.speech" for e in events())
    # The first byte in time is what counts: a long render streamed slowly afterwards is not a timeout.
    fs.ttfb, fs.chunk_delay = 0.0, 0.1
    resp = await _speak(client, key, auth_header, model="voice")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "slow" and resp.content == AUDIO


async def test_a_media_request_waits_in_the_gateway_queue(app, make_backend, fake_transport, events):
    srv, fake = await _media(make_backend, fake_transport, "kokoro", fields={"max_concurrent_requests": 1})
    engine = app.state.router_engine
    engine.load.acquire(srv["id"])
    events()
    task = asyncio.create_task(engine.handle(ProxyRequest(endpoint="audio.speech", payload={"model": "tts-1", "input": "hi"}, stream=False, request_id="held")))
    for _ in range(200):
        if engine.load.queued(srv["id"]):
            break
        await asyncio.sleep(0.01)
    queued = [e for e in events() if e["type"] == "REQUEST_QUEUED"]
    assert queued and queued[0]["endpoint"] == "audio.speech" and fake.requests == []
    engine.load.release(srv["id"])
    routed = await asyncio.wait_for(task, 5)
    assert b"".join([c async for c in routed.body_iter]) == AUDIO
    await routed.body_iter.close()
    assert engine.load.active(srv["id"]) == 0


async def test_a_sleeping_media_server_is_woken_and_the_request_held(client, make_backend, make_route, make_api_key, fake_transport, auth_header, set_online, wol_calls):
    srv, fake = await _media(make_backend, fake_transport, "sleepy", fields={"wol_enabled": True, "mac_address": "AA:BB:CC:DD:EE:42"})
    await make_route(public_model_name="voice", primary_backend_id=srv["id"], offline_policy="WAKE_ON_DEMAND")
    fake.health_status = 503
    assert (await set_online(srv["id"]))["status"] == "OFFLINE"
    fake.health_statuses, fake.health_status = [503], 200
    key = await make_api_key()
    resp = await _speak(client, key, auth_header, model="voice")
    assert resp.status_code == 200 and resp.content == AUDIO and wol_calls == [("AA:BB:CC:DD:EE:42", "255.255.255.255", 9)]


async def test_an_unread_media_answer_is_closed_as_499(app, make_backend, fake_transport, events):
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    engine = app.state.router_engine
    routed = await engine.handle(ProxyRequest(endpoint="audio.speech", payload={"model": "tts-1", "input": "hi"}, stream=False, request_id="gone"))
    await routed.body_iter.close()  # the client left before the body was read
    assert fake.closed and engine.in_flight.ids() == []
    assert [log.status_code for log in await _logs(app)] == [499]
    assert any(e["type"] == "REQUEST_COMPLETED" and e["status_code"] == 499 for e in events())


async def test_a_client_gone_while_its_upload_is_routed_frees_everything(app, make_backend, fake_transport):
    srv, fake = await _media(make_backend, fake_transport, "speaches", ttfb=2.0)
    request = httpx.Request("POST", "http://x", data={"model": "whisper-1"}, files={"file": ("clip.wav", CLIP, "audio/wav")})
    body, content_type = request.read(), request.headers["content-type"]
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if messages:
            return messages.pop(0)
        await asyncio.sleep(0.2)  # the client hangs up while the server is still working
        return {"type": "http.disconnect"}

    scope = {"type": "http", "app": app, "method": "POST", "path": "/v1/audio/transcriptions", "headers": [(b"content-type", content_type.encode())], "query_string": b""}
    asgi_request = Request(scope, receive)
    upload = await spool_upload(asgi_request, 10 * 1024 * 1024)
    result = await route_media(asgi_request, ClientIdentity(), "audio.transcriptions", dict(upload.fields), upload)
    assert result.status_code == 499
    assert upload._spool.closed  # the spooled upload is gone with the request
    await _settle(app)
    assert fake.cancelled and [log.status_code for log in await _logs(app)] == [499]
    assert app.state.router_engine.load.active(srv["id"]) == 0


def test_the_kiosk_hides_media_endpoints_together_with_the_models():
    from app.api.kiosk import KioskPrivacy

    row = GatewaySettings(kiosk_show_models=False, kiosk_show_users=True, kiosk_shown_users=[], kiosk_show_keys=False, kiosk_hidden_keys=[])
    hidden = KioskPrivacy(row)
    assert "endpoint" not in hidden.event({"type": "ROUTE_DECISION", "endpoint": "audio.speech", "model": "tts-1"})
    assert hidden.event({"type": "REQUEST_STARTED", "endpoint": "chat", "model": "m"})["endpoint"] == "chat"  # as before
    row.kiosk_show_models = True
    assert KioskPrivacy(row).event({"type": "ROUTE_DECISION", "endpoint": "audio.speech"})["endpoint"] == "audio.speech"


# ------------------------------------------------------------------ multipart parameter confusion
# The payload of the media-foundation review: RMT read part two as "x", a FastAPI / Starlette server (python-multipart:
# the last `name` wins) as a second "model", so a key allowed only whisper-small got whisper-large-FORBIDDEN run.
REVIEW_PAYLOAD = (
    b'--XyZ\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-small\r\n'
    b'--XyZ\r\nContent-Disposition: form-data; name="x"; name="model"\r\n\r\nwhisper-large-FORBIDDEN\r\n'
    b'--XyZ\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\nRIFF....\r\n'
    b"--XyZ--\r\n"
)


async def test_a_smuggled_second_model_never_reaches_the_server(client, make_backend, make_route, make_api_key, fake_transport, auth_header, monkeypatch):
    srv, fake = await _media(make_backend, fake_transport, "speaches", media_models=["whisper-small", "whisper-large-FORBIDDEN"])
    await make_route(public_model_name="whisper-small", primary_backend_id=srv["id"], primary_upstream_model="Systran/faster-whisper-small")
    key = await make_api_key("narrow", allowed_models=["whisper-small"])
    headers = {**auth_header(key["raw_key"]), "Content-Type": "multipart/form-data; boundary=XyZ"}
    resp = await client.post("/v1/audio/transcriptions", content=REVIEW_PAYLOAD, headers=headers)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_upload" and "repeats the 'name' parameter" in resp.json()["error"]["message"]
    assert fake.requests == []
    # Defence in depth: with the header checks switched off, the rebuilt part headers still leave the server exactly
    # one model field, the routed one, whichever parser it uses.
    monkeypatch.setattr(multipart, "_refuse_ambiguous", lambda *args: None, raising=False)
    resp = await client.post("/v1/audio/transcriptions", content=REVIEW_PAYLOAD, headers=headers)
    assert resp.status_code == 200, resp.text
    sent = _upstream(fake)
    form = starlette_form(sent["headers"]["content-type"], sent["raw"])
    assert [value for name, value in form if name == "model"] == ["Systran/faster-whisper-small"]
    assert [name for name, _ in form] == ["model", "x", "file"] and b"whisper-large-FORBIDDEN" in sent["raw"]


# A part whose content starts with the client's dash-boundary right after its blank line, the review's second payload.
CARRIED = 'Content-Disposition: form-data; name="model"\r\n\r\nwhisper-large-FORBIDDEN'
DASH_BOUNDARY_PAYLOAD = (
    b'--XyZ\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-small\r\n'
    b'--XyZ\r\nContent-Disposition: form-data; name="carrier"\r\n\r\n--XyZ\r\n' + CARRIED.encode() + b"\r\n"
    b'--XyZ\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\nRIFF\r\n'
    b"--XyZ--\r\n"
)


async def test_a_dash_boundary_inside_a_part_reaches_the_server_as_plain_content(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    """RMT reads that part as content (a delimiter needs the CRLF in front of it), so it checked one model. The server
    gets the part under a boundary of RMT's own: the "--XyZ" line is text to it too, whatever delimiters its parser
    accepts, and it reads exactly one model, the routed one."""
    srv, fake = await _media(make_backend, fake_transport, "speaches", media_models=["whisper-small", "whisper-large-FORBIDDEN"])
    await make_route(public_model_name="whisper-small", primary_backend_id=srv["id"], primary_upstream_model="Systran/faster-whisper-small")
    key = await make_api_key("narrow", allowed_models=["whisper-small"])
    headers = {**auth_header(key["raw_key"]), "Content-Type": "multipart/form-data; boundary=XyZ"}
    resp = await client.post("/v1/audio/transcriptions", content=DASH_BOUNDARY_PAYLOAD, headers=headers)
    assert resp.status_code == 200, resp.text
    sent = _upstream(fake)
    boundary = sent["headers"]["content-type"].partition("boundary=")[2]
    assert boundary.startswith("rmt-") and sent["raw"].count(boundary.encode()) == 4  # three parts and the end
    assert sent["raw"].count(b"--XyZ") == 1 and "--XyZ\r\n" + CARRIED in sent["body"]["fields"]["carrier"]
    form = starlette_form(sent["headers"]["content-type"], sent["raw"])
    assert form == [("model", "Systran/faster-whisper-small"), ("carrier", "--XyZ\r\n" + CARRIED), ("file", "RIFF")]


# ------------------------------------------------------------------ JSON media bodies
JSON_ENDPOINTS = ["/v1/audio/speech", "/v1/images/generations", "/v1/videos"]


@pytest.mark.parametrize("path", JSON_ENDPOINTS)
async def test_json_media_bodies_have_their_own_small_cap(app, client, make_backend, make_api_key, fake_transport, auth_header, path):
    """A JSON body is parsed in memory, so it gets MAX_JSON_BODY_KB (1024 by default), never the upload cap."""
    srv, fake = await _media(make_backend, fake_transport, "kokoro", capabilities=["stt", "tts", "image", "video"])
    key = await make_api_key()
    assert app.state.settings.max_json_body_bytes == 1024 * 1024 < app.state.settings.max_upload_bytes
    body = json.dumps({"model": "tts-1", "input": "x" * (1024 * 1024), "prompt": "a lake"}).encode()
    async def chunked():
        for i in range(0, len(body), 65536):
            yield body[i : i + 65536]

    for content in (body, chunked()):  # a declared length, then an undeclared stream
        resp = await client.post(path, content=content, headers={**auth_header(key["raw_key"]), "Content-Type": "application/json"})
        assert resp.status_code == 413, resp.text
        error = resp.json()["error"]
        assert error["code"] == "body_too_large" and "1024 KB" in error["message"] and "MAX_JSON_BODY_KB" in error["message"]
    assert fake.requests == []
    # Uploads keep MAX_UPLOAD_MB: a 2 MiB file goes through.
    resp = await client.post("/v1/audio/transcriptions", data={"model": "whisper-1"}, files={"file": ("big.wav", b"R" * (2 * 1024 * 1024), "audio/wav")}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text


def test_max_json_body_kb_is_a_setting(settings, monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("MAX_JSON_BODY_KB", "4")
    assert Settings().max_json_body_bytes == 4096 and Settings().max_upload_bytes == 25 * 1024 * 1024


@pytest.mark.parametrize("path", JSON_ENDPOINTS)
@pytest.mark.parametrize(
    "body",
    [b"[" * 100_000, b'{"model": "tts-1", "input": ' + b"[" * 60_000 + b"]" * 60_000 + b"}", b"\xff\xfe{", b"1" * 5000, b'{"model": "tts-1",'],
    ids=["deeply-nested", "nested-field", "bad-encoding", "huge-integer", "truncated"],
)
async def test_unparsable_json_bodies_are_a_400_never_a_500(client, make_backend, make_api_key, fake_transport, auth_header, path, body):
    srv, fake = await _media(make_backend, fake_transport, "kokoro", capabilities=["stt", "tts", "image", "video"])
    key = await make_api_key()
    resp = await client.post(path, content=body, headers={**auth_header(key["raw_key"]), "Content-Type": "application/json"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_json", resp.text
    assert fake.requests == []


# ------------------------------------------------------------------ an upload that cannot be re-sent
async def test_a_name_ending_in_a_backslash_never_reaches_the_server(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    """Re-sent, a name ending in a backslash needs an escape, and python-multipart's rules then read `name=model` inside
    the filename (see test_multipart.test_why_a_quote_or_backslash_is_refused). A quote or backslash in a name or
    filename is a 400."""
    srv, fake = await _media(make_backend, fake_transport, "speaches", media_models=["whisper-small", "whisper-large-FORBIDDEN"])
    await make_route(public_model_name="whisper-small", primary_backend_id=srv["id"], primary_upstream_model="Systran/faster-whisper-small")
    key = await make_api_key("narrow", allowed_models=["whisper-small"])
    body = (
        b'--XyZ\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-small\r\n'
        b'--XyZ\r\nContent-Disposition: form-data; name="x\\\\"; filename="a; name=model; z="\r\n\r\nwhisper-large-FORBIDDEN\r\n'
        b'--XyZ\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\nRIFF\r\n'
        b"--XyZ--\r\n"
    )
    headers = {**auth_header(key["raw_key"]), "Content-Type": "multipart/form-data; boundary=XyZ"}
    resp = await client.post("/v1/audio/transcriptions", content=body, headers=headers)
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert error["code"] == "invalid_upload" and "name contains a quote or a backslash" in error["message"]
    assert fake.requests == []


def _upload_with_model(model: bytes) -> bytes:
    return (
        b'--XyZ\r\nContent-Disposition: form-data; name="model"\r\n\r\n' + model + b"\r\n"
        b'--XyZ\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\nRIFF\r\n'
        b"--XyZ--\r\n"
    )


async def test_an_upload_that_cannot_be_re_sent_is_a_400_with_its_event_and_log_row(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header, events, monkeypatch):
    """A `*` rule passes the client's model upstream as is. Should every boundary RMT draws occur in the upload (here
    the model name), it cannot be re-sent: that (any UploadError while routing) is the client's 400, finished like
    every routing error: REQUEST_FAILED, a request log row (the rpd quota counts it), nothing held."""
    srv, fake = await _media(make_backend, fake_transport, "speaches")
    await make_route(public_model_name="*", primary_backend_id=srv["id"])
    key = await make_api_key()
    events()
    headers = {**auth_header(key["raw_key"]), "Content-Type": "multipart/form-data; boundary=XyZ"}
    with monkeypatch.context() as patched:
        patched.setattr(multipart, "new_boundary", lambda: "rmt-taken")
        resp = await client.post("/v1/audio/transcriptions", content=_upload_with_model(b"whisper-rmt-taken"), headers=headers)
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert error["code"] == "invalid_upload" and error["type"] == "invalid_request_error" and "boundary" in error["message"]
    assert fake.requests == []
    await _settle(app)
    failed = [e for e in events() if e["type"] == "REQUEST_FAILED"]
    assert len(failed) == 1 and failed[0]["status_code"] == 400 and failed[0]["endpoint"] == "audio.transcriptions"
    [log] = await _logs(app)
    assert (log.endpoint, log.status_code, log.public_model_name) == ("audio.transcriptions", 400, "whisper-rmt-taken")
    assert app.state.router_engine.load.active(srv["id"]) == 0 and not len(app.state.router_engine.in_flight)
    # The client's own boundary in the model name is just text: RMT never sends that boundary.
    resp = await client.post("/v1/audio/transcriptions", content=_upload_with_model(b"whisper--XyZ"), headers=headers)
    assert resp.status_code == 200, resp.text
    assert _upstream(fake)["body"]["fields"]["model"] == "whisper--XyZ"


async def test_a_refused_model_closes_the_spooled_upload(client, make_backend, make_api_key, fake_transport, auth_header, monkeypatch):
    """Every way out of route_media closes the spool: a 403 for the model as much as a routed or abandoned request."""
    srv, fake = await _media(make_backend, fake_transport, "speaches")
    narrow = await make_api_key("narrow", allowed_models=["tts-1"])
    spooled = []
    original = v1_media.spool_upload

    async def spy(request, max_bytes):
        spooled.append(await original(request, max_bytes))
        return spooled[-1]

    monkeypatch.setattr(v1_media, "spool_upload", spy)
    resp = await _transcribe(client, narrow, auth_header, model="whisper-1")
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "model_not_permitted"
    assert len(spooled) == 1 and spooled[0]._spool.closed and fake.requests == []


async def test_media_time_to_first_byte_stays_out_of_the_ttft_histogram(app, client, make_backend, make_api_key, fake_transport, auth_header):
    """rmt_time_to_first_token_seconds is about tokens: the first byte of a sound or an image is not one."""
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    llm, _ = await _llm(make_backend, fake_transport, "llm")
    key = await make_api_key()
    assert (await _speak(client, key, auth_header)).status_code == 200
    assert (await _transcribe(client, key, auth_header)).status_code == 200
    registry = app.state.metrics.registry

    def observed(backend):
        samples = [s for m in registry.collect() if m.name == "rmt_time_to_first_token_seconds" for s in m.samples]
        return sum(s.value for s in samples if s.name.endswith("_count") and s.labels.get("backend") == backend)

    assert observed("kokoro") == 0
    chat = await client.post("/v1/chat/completions", json={"model": "model-a", "messages": [{"role": "user", "content": "hi"}]}, headers=auth_header(key["raw_key"]))
    assert chat.status_code == 200 and observed("llm") == 1  # chat still observes it


async def test_passed_through_media_bodies_are_never_sniffed(client, make_backend, make_api_key, fake_transport, auth_header):
    """A media answer carries the server's own Content-Type: browsers must take it as declared, never guess."""
    srv, fake = await _media(make_backend, fake_transport, "kokoro")
    key = await make_api_key()
    for resp in (await _speak(client, key, auth_header), await _transcribe(client, key, auth_header, response_format="text")):
        assert resp.status_code == 200 and resp.headers["x-content-type-options"] == "nosniff"


async def test_a_file_cut_off_upstream_is_one_warning_and_a_visibly_truncated_response(app, make_backend, make_api_key, fake_transport, caplog):
    """The response must end without its last chunk (a truncated file must not look complete), but that is no crash:
    one warning from RMT, and no "Exception in ASGI application" traceback from the server (logged here exactly the
    way Uvicorn logs an exception that escapes the app)."""
    srv, fake = await _media(make_backend, fake_transport, "kokoro", break_after_chunks=2)
    key = await make_api_key()
    body = json.dumps({"model": "tts-1", "input": "Hello", "voice": "alloy"}).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/v1/audio/speech", "raw_path": b"/v1/audio/speech", "query_string": b"", "root_path": "",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"), (b"authorization", f"Bearer {key['raw_key']}".encode())],
        "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
    }
    incoming = [{"type": "http.request", "body": body, "more_body": False}]
    sent: list[dict] = []

    async def receive():
        if incoming:
            return incoming.pop(0)
        await asyncio.Event().wait()  # the client stays

    async def send(message):
        sent.append(message)

    caplog.clear()
    caplog.set_level(logging.INFO)
    try:
        await app(scope, receive, send)
    except Exception as exc:  # uvicorn.protocols.http: run_asgi
        logging.getLogger("uvicorn.error").error("Exception in ASGI application\n", exc_info=exc)
    bodies = [m for m in sent if m["type"] == "http.response.body"]
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 200
    assert b"".join(m.get("body", b"") for m in bodies) == b"".join(AUDIO_CHUNKS[:2])
    assert all(m.get("more_body") for m in bodies)  # never completed: the client sees the file is cut off
    problems = [(r.name, r.levelname, r.getMessage()) for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(problems) == 1 and problems[0][:2] == ("rmt.router", "WARNING") and "kokoro" in problems[0][2], problems
    assert not any(r.exc_info for r in caplog.records)
    await _settle(app)
    assert [log.status_code for log in await _logs(app)] == [502]


def test_the_quiet_filter_survives_uvicorns_logging_setup_and_lets_real_errors_through(app, caplog):
    import uvicorn

    from app.services.bootstrap import quiet_aborted_media_streams
    from app.services.router_engine import MediaStreamAborted

    quiet_aborted_media_streams()  # idempotent: create_app already installed it
    uvicorn.Config(app, log_level="info")  # Uvicorn's dictConfig, as __main__.build_servers runs it
    logger = logging.getLogger("uvicorn.error")
    assert sum(type(f).__name__ == "_QuietAbortedMediaStreams" for f in logger.filters) == 1
    logger.addHandler(caplog.handler)  # Uvicorn's config stops propagation at "uvicorn", before caplog's root handler
    try:
        caplog.clear()
        for exc in (MediaStreamAborted("kokoro: reset"), ExceptionGroup("one", [MediaStreamAborted("kokoro: reset")]), RuntimeError("a real bug")):
            logger.error("Exception in ASGI application\n", exc_info=exc)
    finally:
        logger.removeHandler(caplog.handler)
    assert [type(r.exc_info[1]).__name__ for r in caplog.records] == ["RuntimeError"]


async def test_llama_cpp_can_be_given_speech_to_text_and_transcribes_through_its_openai_route(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    """llama-server registers POST /v1/audio/transcriptions (tools/server/server.cpp): a llama.cpp server may be given
    speech to text (the capability matrix allows it, never by default), and the upload goes to that route."""
    srv, fake = await _media(make_backend, fake_transport, "llama-audio", capabilities=("chat", "stt"), provider="llamacpp")
    assert srv["capabilities"] == ["chat", "stt"]
    await make_route(public_model_name="ears", primary_backend_id=srv["id"], primary_upstream_model="voxtral-mini")
    key = await make_api_key()
    resp = await _transcribe(client, key, auth_header, model="ears")
    assert resp.status_code == 200, resp.text
    sent = _upstream(fake)
    assert sent["path"] == "/v1/audio/transcriptions" and sent["body"]["fields"]["model"] == "voxtral-mini"
