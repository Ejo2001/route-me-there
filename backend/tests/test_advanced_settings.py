"""Per-target Advanced Settings: validation, encryption and masking, per-attempt isolation in every routing mode,
default vs override, the thinking mapping per provider, extra body, custom headers, visibility and upgrades."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy import select

from app.api.kiosk import KioskPrivacy
from app.api.schemas import TargetSettingsIn
from app.db.models import GatewaySettings, ModelRoute, ModelRouteRaceTarget, RequestLog
from app.db.schema_sync import sync_schema
from app.services import target_settings, translators
from app.services.proxy_stream import merge_patch
from app.services.router_engine import ProxyRequest
from app.services.target_settings import MASK
from tests.fakes import FakeBackend, default_chunks

MODEL = "tuned"
CHAT = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]}
SECRET = "tenant-7f3a-very-secret"


def P(name, value, mode="override"):
    return {"name": name, "value": value, "mode": mode}


def S(*params, thinking=None, extra_body=None, headers=None):
    out: dict = {"v": 1, "params": list(params)}
    if thinking:
        out["thinking"] = thinking if isinstance(thinking, dict) else {"level": thinking, "mode": "override"}
    if extra_body is not None:
        out["extra_body"] = extra_body
    if headers:
        out["headers"] = [{"name": n, "value": v} for n, v in headers.items()]
    return out


async def _server(make_backend, fake_transport, name, provider="llamacpp", kind="openai", **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind=kind, **fake))
    backend = await make_backend(name, base_url=f"http://{name}.local:8080", provider_type=provider)
    assert backend["status"] == "ONLINE", backend
    return backend, fb


async def _chat(client, key, auth_header, model=MODEL, **extra):
    return await client.post("/v1/chat/completions", json={**CHAT, "model": model, **extra}, headers=auth_header(key["raw_key"]))


def _body(fake, index=0):
    return fake.requests[index]["body"]


def _headers(fake, index=0):
    return {k.lower(): v for k, v in fake.requests[index]["headers"].items()}


async def _stored(app, route_id):
    async with app.state.db.session_factory() as session:
        route = await session.get(ModelRoute, route_id)
        return route.primary_params, route.fallback_params, {t.backend_id: t.params for t in route.race_targets}


# ------------------------------------------------------------------ validation
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("temperature", 2.1), ("temperature", -0.1), ("temperature", True), ("temperature", "0.5"),
        ("top_p", 1.5), ("min_p", -0.1), ("top_k", -1), ("top_k", 1.5), ("max_tokens", 0), ("max_tokens", 2**31),
        ("presence_penalty", 2.5), ("frequency_penalty", -3), ("repetition_penalty", 0), ("seed", 2**63),
        ("stop", []), ("stop", ["a", "b", "c", "d", "e"]), ("stop", [1]), ("stop", 5), ("nope", 1),
    ],
)
def test_parameters_are_typed_and_range_checked(name, value):
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate(S(P(name, value)))


def test_valid_parameters_and_modes():
    settings = TargetSettingsIn.model_validate(S(
        P("temperature", 0), P("top_p", 1), P("top_k", 0), P("min_p", 0.05), P("max_tokens", 1.0), P("presence_penalty", -2),
        P("frequency_penalty", 2), P("repetition_penalty", 1.1), P("seed", -42), P("stop", ["</s>", "###"], "default"),
    ))
    assert [p.name for p in settings.params][:3] == ["temperature", "top_p", "top_k"]
    assert settings.params[4].value == 1 and isinstance(settings.params[4].value, int)
    assert settings.params[-1].mode == "default" and settings.params[0].mode == "override"
    assert TargetSettingsIn.model_validate({"params": [{"name": "temperature", "value": 1}]}).params[0].mode == "override"
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate(S(P("temperature", 0.1), P("temperature", 0.2)))  # listed twice
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate({**S(), "v": 2})
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate(S(thinking={"level": "max", "mode": "override"}))


@pytest.mark.parametrize(
    "name",
    [
        "Authorization", "proxy-authorization", "X-Api-Key", "x-goog-api-key", "Anthropic-Version", "Cookie", "Host",
        "Content-Length", "content-type", "Transfer-Encoding", "Connection", "Keep-Alive", "TE", "Upgrade",
        "Content-Encoding", "x-rmt-routing-mode", "X-RMT-Anything", "bad header", "x:y", "",
    ],
)
def test_denied_and_invalid_header_names_are_rejected(name):
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate(S(headers={name: "v"}))


def test_header_values_lists_and_extra_body_limits():
    TargetSettingsIn.model_validate(S(headers={"X-Tenant": "a b\tc", "Accept": "application/json"}))
    for bad in ("a\r\nX-Evil: 1", "line\nbreak", "café", "x" * 4097):
        with pytest.raises(ValidationError):
            TargetSettingsIn.model_validate(S(headers={"X-Tenant": bad}))
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate(S(headers={f"X-H{i}": "v" for i in range(21)}))
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate({"headers": [{"name": "X-A", "value": "1"}, {"name": "x-a", "value": "2"}]})
    for key in ("model", "messages", "prompt", "stream", "stream_options"):
        with pytest.raises(ValidationError):
            TargetSettingsIn.model_validate(S(extra_body={key: 1}))
    with pytest.raises(ValidationError):
        TargetSettingsIn.model_validate(S(extra_body={"blob": "x" * (16 * 1024)}))
    TargetSettingsIn.model_validate(S(extra_body={"chat_template_kwargs": {"foo": [1, {"bar": None}]}}))


async def test_rejected_header_values_are_never_echoed(admin_client, make_backend, fake_transport):
    backend, _ = await _server(make_backend, fake_transport, "box")
    base = {"public_model_name": MODEL, "primary_backend_id": backend["id"]}
    bad = await admin_client.post("/api/admin/routes", json={**base, "primary_params": S(headers={"X-Tenant": SECRET + "\r\nX-Evil: 1"})})
    assert bad.status_code == 422 and SECRET not in bad.text and "X-Evil" not in bad.text, bad.text
    assert "line breaks" in bad.text
    # A rule-level error echoes the whole body: the valid header value inside it is masked as well.
    balancer = await admin_client.post(
        "/api/admin/routes", json={"public_model_name": MODEL, "routing_mode": "BALANCER", "fallback_backend_id": backend["id"], "fallback_params": S(headers={"X-Tenant": SECRET})},
    )
    assert balancer.status_code == 422 and SECRET not in balancer.text, balancer.text
    too_many = await admin_client.post("/api/admin/routes", json={**base, "primary_params": S(headers={f"X-H{i}": SECRET for i in range(21)})})
    assert too_many.status_code == 422 and SECRET not in too_many.text
    # Other validation errors keep FastAPI's usual shape, input included.
    plain = await admin_client.post("/api/admin/routes", json={**base, "timeout_seconds": -5})
    assert plain.status_code == 422 and plain.json()["detail"][0]["input"] == -5


# ------------------------------------------------------------------ storage: encryption, masking, keep / clear
async def test_header_values_are_encrypted_masked_and_kept(app, admin_client, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    backend, fake = await _server(make_backend, fake_transport, "box")
    route = await make_route(
        public_model_name=MODEL, primary_backend_id=backend["id"],
        primary_params=S(P("temperature", 0.2), headers={"X-Tenant": SECRET}),
    )
    header = route["primary_params"]["headers"][0]
    assert header == {"name": "X-Tenant", "value": MASK, "ref": f"{route['id']}:primary"}
    assert SECRET not in json.dumps(route)
    primary, _, _ = await _stored(app, route["id"])
    token = primary["headers"][0]["value_encrypted"]
    assert SECRET not in json.dumps(primary) and app.state.secret_box.decrypt(token) == SECRET

    listed = await admin_client.get("/api/admin/routes")
    assert SECRET not in listed.text and listed.json()[0]["primary_params"]["params"] == [P("temperature", 0.2)]

    key = await make_api_key()
    assert (await _chat(client, key, auth_header)).status_code == 200
    assert _headers(fake)["x-tenant"] == SECRET and _body(fake)["temperature"] == 0.2

    # Saved back unchanged (the mask): the stored value stays, byte for byte.
    body = {k: route[k] for k in ("public_model_name", "primary_backend_id", "primary_upstream_model", "primary_params")}
    assert (await admin_client.put(f"/api/admin/routes/{route['id']}", json=body)).status_code == 200
    assert (await _stored(app, route["id"]))[0]["headers"][0]["value_encrypted"] == token
    # Without the ref the same slot of the same rule is used.
    del body["primary_params"]["headers"][0]["ref"]
    assert (await admin_client.put(f"/api/admin/routes/{route['id']}", json=body)).status_code == 200
    assert (await _stored(app, route["id"]))[0]["headers"][0]["value_encrypted"] == token

    # An older client that does not know the field leaves the settings alone.
    old_client = {"public_model_name": MODEL, "primary_backend_id": backend["id"], "is_enabled": True}
    assert (await admin_client.put(f"/api/admin/routes/{route['id']}", json=old_client)).status_code == 200
    assert (await _stored(app, route["id"]))[0]["headers"][0]["value_encrypted"] == token
    assert (await _chat(client, key, auth_header)).status_code == 200
    assert _headers(fake, 1)["x-tenant"] == SECRET

    # A renamed header has no stored value: it has to be entered again (the value is never in the error).
    renamed = {**body, "primary_params": S(headers={"X-Other": MASK})}
    resp = await admin_client.put(f"/api/admin/routes/{route['id']}", json=renamed)
    assert resp.status_code == 422 and "X-Other" in resp.text and SECRET not in resp.text

    # A new value replaces it; null clears everything (SQL NULL, not JSON null).
    body["primary_params"] = S(headers={"X-Tenant": "fresh"})
    assert (await admin_client.put(f"/api/admin/routes/{route['id']}", json=body)).status_code == 200
    assert (await _chat(client, key, auth_header)).status_code == 200
    assert _headers(fake, 2)["x-tenant"] == "fresh" and "temperature" not in _body(fake, 2)
    body["primary_params"] = None
    out = (await admin_client.put(f"/api/admin/routes/{route['id']}", json=body)).json()
    assert out["primary_params"] is None
    async with app.state.db.engine.connect() as conn:
        raw = (await conn.execute(sa.text("SELECT primary_params IS NULL, fallback_params IS NULL FROM model_routes"))).one()
    assert raw == (1, 1)


async def test_masked_values_resolve_across_rules(app, admin_client, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _server(make_backend, fake_transport, "alpha")
    b, fb = await _server(make_backend, fake_transport, "beta")
    first = await make_route(public_model_name="first", primary_backend_id=a["id"], primary_params=S(headers={"X-Tenant": SECRET}))
    copied = first["primary_params"]["headers"][0]  # mask + ref, as "Copy to all members" / shared blocks carry it
    second = await make_route(
        public_model_name="second", routing_mode="BALANCER",
        race_targets=[{"backend_id": b["id"], "upstream_model_name": "m", "params": {"headers": [copied]}}],
    )
    assert second["race_targets"][0]["params"]["headers"][0]["ref"] == f"{second['id']}:b{b['id']}"
    key = await make_api_key()
    assert (await _chat(client, key, auth_header, model="second")).status_code == 200
    assert _headers(fb)["x-tenant"] == SECRET
    gone = {"headers": [{"name": "X-Tenant", "value": MASK, "ref": "999:primary"}]}
    resp = await admin_client.post("/api/admin/routes", json={"public_model_name": "third", "primary_backend_id": a["id"], "primary_params": gone})
    assert resp.status_code == 422 and "stored value is gone" in resp.text


async def test_resaving_a_race_rule_keeps_every_members_settings(app, admin_client, make_backend, make_route, fake_transport):
    a, _ = await _server(make_backend, fake_transport, "alpha")
    b, _ = await _server(make_backend, fake_transport, "beta")
    c, _ = await _server(make_backend, fake_transport, "gamma")
    targets = [
        {"backend_id": a["id"], "upstream_model_name": "m", "params": S(P("temperature", 0.1), headers={"X-A": SECRET})},
        {"backend_id": b["id"], "upstream_model_name": "m", "params": S(thinking="off")},
    ]
    route = await make_route(public_model_name=MODEL, routing_mode="RACE_FASTEST", race_targets=targets)
    before = (await _stored(app, route["id"]))[2]
    # As saved by the canvas: every member echoes its (masked) settings, plus a new member without any.
    resend = [{k: t[k] for k in ("backend_id", "upstream_model_name", "params")} for t in route["race_targets"]]
    resend.append({"backend_id": c["id"], "upstream_model_name": "m", "params": None})
    resp = await admin_client.put(f"/api/admin/routes/{route['id']}", json={"public_model_name": MODEL, "routing_mode": "RACE_FASTEST", "race_targets": resend})
    assert resp.status_code == 200, resp.text
    after = (await _stored(app, route["id"]))[2]
    assert after[a["id"]] == before[a["id"]] and after[b["id"]] == before[b["id"]] and after[c["id"]] is None
    # An older client that sends members without `params` keeps them too.
    old = [{"backend_id": t["backend_id"], "upstream_model_name": "m"} for t in resend]
    assert (await admin_client.put(f"/api/admin/routes/{route['id']}", json={"public_model_name": MODEL, "routing_mode": "RACE_FASTEST", "race_targets": old})).status_code == 200
    assert (await _stored(app, route["id"]))[2] == after
    # Switching to a direct rule drops the members, and with them their settings; no primary = no primary settings.
    direct = await admin_client.put(f"/api/admin/routes/{route['id']}", json={"public_model_name": MODEL, "routing_mode": "RACE_FASTEST", "race_targets": old[:1], "primary_params": S(P("seed", 1))})
    assert direct.json()["primary_params"] is None


async def test_a_group_save_keeps_each_cards_settings_and_each_card_sends_only_its_own(app, admin_client, client, make_backend, make_api_key, fake_transport, auth_header):
    """The builder saves every card of a name in one PUT /api/admin/routes/group: each card's settings are stored
    (header values encrypted), come back masked, survive a re-save that moves a request type, and reach only the
    requests of that card's server."""
    llm, f_llm = await _server(make_backend, fake_transport, "llm")
    f_voice = fake_transport.add(FakeBackend("voice.local", kind="media"))
    voice = await make_backend("voice", base_url="http://voice.local:8000", provider_type="openai_compat", capabilities=["stt", "tts"])
    chat_card = {"public_model_name": MODEL, "primary_backend_id": llm["id"], "primary_upstream_model": "qwen3", "primary_params": S(P("temperature", 0.2), thinking="off", headers={"X-Tenant": SECRET})}
    voice_card = {
        "public_model_name": MODEL, "primary_backend_id": voice["id"], "primary_upstream_model": "kokoro", "applies_to": ["tts"],
        "primary_params": S(extra_body={"sample_rate": 24000}, headers={"X-Voice": "voice-secret"}),
    }
    resp = await admin_client.put("/api/admin/routes/group", json={"public_model_name": MODEL, "rules": [chat_card, voice_card]})
    assert resp.status_code == 200, resp.text
    first, second = resp.json()["rules"]
    assert SECRET not in resp.text and "voice-secret" not in resp.text
    assert first["primary_params"]["headers"] == [{"name": "X-Tenant", "value": MASK, "ref": f"{first['id']}:primary"}]
    assert first["primary_params"]["thinking"] == {"level": "off", "mode": "override"} and first["primary_params"]["params"] == [P("temperature", 0.2)]
    assert second["primary_params"]["extra_body"] == {"sample_rate": 24000} and second["primary_params"]["headers"][0]["value"] == MASK
    tokens = [(await _stored(app, r["id"]))[0]["headers"][0]["value_encrypted"] for r in (first, second)]
    assert app.state.secret_box.decrypt(tokens[0]) == SECRET and app.state.secret_box.decrypt(tokens[1]) == "voice-secret"

    # Saved back the way the builder does (every card echoes its masks and refs), speech to text moving to the voice card.
    keys = ("public_model_name", "primary_backend_id", "primary_upstream_model", "primary_params")
    resave = {"public_model_name": MODEL, "rules": [
        {**{k: first[k] for k in keys}, "id": first["id"]},
        {**{k: second[k] for k in keys}, "applies_to": ["stt", "tts"], "id": second["id"]},
    ]}
    resp = await admin_client.put("/api/admin/routes/group", json=resave)
    assert resp.status_code == 200, resp.text
    assert [(await _stored(app, r["id"]))[0]["headers"][0]["value_encrypted"] for r in (first, second)] == tokens

    key = await make_api_key()
    assert (await _chat(client, key, auth_header)).status_code == 200
    body, headers = _body(f_llm), _headers(f_llm)
    assert body["temperature"] == 0.2 and body["chat_template_kwargs"] == {"enable_thinking": False} and body["reasoning_effort"] == "none"
    assert headers["x-tenant"] == SECRET and "x-voice" not in headers
    resp = await client.post("/v1/audio/speech", json={"model": MODEL, "input": "Hi", "voice": "alloy"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "voice"
    assert _body(f_voice, -1)["sample_rate"] == 24000 and "temperature" not in _body(f_voice, -1)
    assert _headers(f_voice, -1)["x-voice"] == "voice-secret" and "x-tenant" not in _headers(f_voice, -1)
    resp = await client.post("/v1/audio/transcriptions", data={"model": MODEL}, files={"file": ("clip.wav", b"RIFF" + bytes(64), "audio/wav")}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "voice"
    assert _body(f_voice, -1)["fields"] == {"model": "kokoro"} and _headers(f_voice, -1)["x-voice"] == "voice-secret"  # an upload: headers only


async def test_permissions_and_masked_reads(app, admin_client, make_backend, make_route, fake_transport):
    from tests.test_users_and_acl import _login

    backend, _ = await _server(make_backend, fake_transport, "box")
    route = await make_route(public_model_name=MODEL, primary_backend_id=backend["id"], primary_params=S(headers={"X-Tenant": SECRET}))
    for username, manage in (("viewer", False), ("editor", True)):
        resp = await admin_client.post("/api/admin/users", json={"username": username, "password": "pass-word-123", "role": "user", "can_manage_routes": manage})
        assert resp.status_code == 201, resp.text
    viewer = await _login(app, "viewer", "pass-word-123")
    editor = await _login(app, "editor", "pass-word-123")
    try:
        seen = await viewer.get("/api/admin/routes")
        assert seen.status_code == 200 and SECRET not in seen.text and seen.json()[0]["primary_params"]["headers"][0]["value"] == MASK
        update = {"public_model_name": MODEL, "primary_backend_id": backend["id"], "primary_params": S(P("temperature", 1))}
        assert (await viewer.put(f"/api/admin/routes/{route['id']}", json=update)).status_code == 403
        assert (await editor.put(f"/api/admin/routes/{route['id']}", json=update)).status_code == 200
    finally:
        await viewer.aclose()
        await editor.aclose()


# ------------------------------------------------------------------ isolation between attempts, every routing mode
async def test_primary_and_fallback_each_get_only_their_own_settings(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    primary, fp = await _server(make_backend, fake_transport, "primary", status=500)
    fallback, ff = await _server(make_backend, fake_transport, "fallback")
    await make_route(
        public_model_name=MODEL, primary_backend_id=primary["id"], fallback_backend_id=fallback["id"], offline_policy="FALLBACK_MODEL",
        primary_params=S(P("temperature", 0.1), thinking="off", extra_body={"x_primary": 1}, headers={"X-Primary": "p"}),
        fallback_params=S(P("top_p", 0.5), headers={"X-Fallback": "f"}),
    )
    key = await make_api_key()
    resp = await _chat(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routing-mode"] == "fallback", resp.text
    p_body, f_body = _body(fp), _body(ff)
    assert p_body["temperature"] == 0.1 and p_body["x_primary"] == 1 and p_body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "top_p" not in p_body and "x-fallback" not in _headers(fp) and _headers(fp)["x-primary"] == "p"
    assert f_body["top_p"] == 0.5 and _headers(ff)["x-fallback"] == "f"
    for leaked in ("temperature", "x_primary", "chat_template_kwargs"):
        assert leaked not in f_body
    assert "x-primary" not in _headers(ff)


async def test_timeout_switch_fallback_does_not_inherit_primary_settings(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    primary, fp = await _server(make_backend, fake_transport, "primary", ttfb=1.0)
    fallback, ff = await _server(make_backend, fake_transport, "fallback")
    await make_route(
        public_model_name=MODEL, primary_backend_id=primary["id"], fallback_backend_id=fallback["id"], offline_policy="FALLBACK_MODEL",
        timeout_seconds=0.2, primary_params=S(P("seed", 7), headers={"X-Primary": "p"}),
    )
    key = await make_api_key()
    resp = await _chat(client, key, auth_header, stream=True)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "fallback"
    assert _body(fp)["seed"] == 7 and "seed" not in _body(ff) and "x-primary" not in _headers(ff)


@pytest.mark.parametrize("strategy", ["complete", "token", "ping"])
async def test_race_members_each_get_their_own_settings(strategy, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _server(make_backend, fake_transport, "alpha", chunks=default_chunks("a"))
    b, fb = await _server(make_backend, fake_transport, "beta", ttfb=0.05, chunks=default_chunks("b"))
    c, fc = await _server(make_backend, fake_transport, "gamma", ttfb=0.05, chunks=default_chunks("c"))
    await make_route(
        public_model_name=MODEL, routing_mode="RACE_FASTEST", race_strategy=strategy,
        race_targets=[
            {"backend_id": a["id"], "upstream_model_name": "m", "params": S(P("temperature", 0.3), headers={"X-A": "a"})},
            {"backend_id": b["id"], "upstream_model_name": "m", "params": S(P("temperature", 0.7), thinking="high")},
            {"backend_id": c["id"], "upstream_model_name": "m"},
        ],
    )
    key = await make_api_key()
    resp = await _chat(client, key, auth_header, stream=True)
    assert resp.status_code == 200, resp.text
    assert _body(fa)["temperature"] == 0.3 and _headers(fa)["x-a"] == "a" and "chat_template_kwargs" not in _body(fa)
    assert _body(fb)["temperature"] == 0.7 and _body(fb)["chat_template_kwargs"] == {"enable_thinking": True} and "x-a" not in _headers(fb)
    assert "temperature" not in _body(fc) and "chat_template_kwargs" not in _body(fc) and "x-a" not in _headers(fc)


@pytest.mark.parametrize("mode", ["LOAD_BALANCE", "BALANCER"])
async def test_group_and_balancer_failover_members_get_their_own_settings(mode, client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    a, fa = await _server(make_backend, fake_transport, "alpha", status=500)
    b, fb = await _server(make_backend, fake_transport, "beta", status=500)
    backup, fbk = await _server(make_backend, fake_transport, "backup")
    await make_route(
        public_model_name=MODEL, routing_mode=mode, fallback_backend_id=backup["id"], offline_policy="FALLBACK_MODEL",
        race_targets=[
            {"backend_id": a["id"], "upstream_model_name": "m", "params": S(P("temperature", 0.1), headers={"X-A": "a"})},
            {"backend_id": b["id"], "upstream_model_name": "m", "params": S(P("temperature", 0.9), P("stop", "END"))},
        ],
        fallback_params=S(P("max_tokens", 64)),
    )
    key = await make_api_key()
    resp = await _chat(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "backup", resp.text
    assert _body(fa)["temperature"] == 0.1 and "stop" not in _body(fa) and _headers(fa)["x-a"] == "a"
    assert _body(fb)["temperature"] == 0.9 and _body(fb)["stop"] == "END" and "x-a" not in _headers(fb)
    assert _body(fbk) == {**CHAT, "model": MODEL, "stream": False, "max_tokens": 64} and "x-a" not in _headers(fbk)
    decisions = {e["backend"]: e for e in events() if e["type"] == "ROUTE_DECISION"}
    assert decisions["alpha"]["applied_params"] == ["temperature"] and decisions["alpha"]["applied_headers"] == 1
    assert decisions["beta"]["applied_params"] == ["temperature", "stop"] and "applied_headers" not in decisions["beta"]
    assert decisions["backup"]["applied_params"] == ["max_tokens"]


async def test_the_clients_payload_is_never_changed(app, make_backend, make_route, fake_transport):
    primary, fp = await _server(make_backend, fake_transport, "primary", status=500)
    fallback, ff = await _server(make_backend, fake_transport, "fallback")
    await make_route(
        public_model_name=MODEL, primary_backend_id=primary["id"], fallback_backend_id=fallback["id"], offline_policy="FALLBACK_MODEL",
        primary_params=S(P("temperature", 0.1), thinking="off"),
    )
    payload = {**CHAT, "chat_template_kwargs": {"enable_thinking": True, "keep": 1}, "reasoning_effort": "high"}
    snapshot = json.loads(json.dumps(payload))
    routed = await app.state.router_engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=False, request_id="iso"))
    assert routed.status_code == 200 and payload == snapshot
    # llama.cpp: the client's "high" is replaced by the server's own off switch.
    assert _body(fp)["chat_template_kwargs"] == {"keep": 1, "enable_thinking": False} and _body(fp)["reasoning_effort"] == "none"
    assert _body(ff)["chat_template_kwargs"] == {"enable_thinking": True, "keep": 1} and _body(ff)["reasoning_effort"] == "high"


async def test_auto_routing_and_rules_without_settings_are_untouched(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    plain, fake = await _server(make_backend, fake_transport, "box")
    await make_route(public_model_name=MODEL, primary_backend_id=plain["id"])
    key = await make_api_key()
    assert (await _chat(client, key, auth_header, temperature=0.4)).status_code == 200
    assert (await _chat(client, key, auth_header, model="model-a")).status_code == 200  # auto-routing
    assert _body(fake, 0) == {**CHAT, "model": MODEL, "temperature": 0.4, "stream": False}
    assert _body(fake, 1) == {**CHAT, "model": "model-a", "stream": False}
    assert "x-tenant" not in _headers(fake)
    assert all("applied_params" not in e and "applied_headers" not in e for e in events())


# ------------------------------------------------------------------ default vs override, max_tokens spelling
async def test_default_fills_in_and_override_replaces(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    backend, fake = await _server(make_backend, fake_transport, "box")
    await make_route(
        public_model_name=MODEL, primary_backend_id=backend["id"],
        primary_params=S(P("temperature", 0.2, "default"), P("top_p", 0.3, "default"), P("max_tokens", 10), P("seed", 5)),
    )
    key = await make_api_key()
    await _chat(client, key, auth_header, temperature=0.9, max_completion_tokens=500, seed=1)
    body = _body(fake)
    assert body["temperature"] == 0.9 and body["top_p"] == 0.3 and body["max_tokens"] == 10 and body["seed"] == 5
    assert "max_completion_tokens" not in body
    decision = next(e for e in events() if e["type"] == "ROUTE_DECISION")
    assert decision["applied_params"] == ["top_p", "max_tokens", "seed"]  # temperature: the client's value stayed


async def test_openai_gets_max_completion_tokens_and_skips_what_it_would_reject(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    backend, fake = await _server(make_backend, fake_transport, "cloud", provider="openai")
    await make_route(
        public_model_name=MODEL, primary_backend_id=backend["id"],
        primary_params=S(P("max_tokens", 99), P("top_k", 20), P("min_p", 0.1), P("repetition_penalty", 1.2), P("temperature", 1)),
    )
    key = await make_api_key()
    await _chat(client, key, auth_header, max_tokens=5)
    body = _body(fake)
    assert body["max_completion_tokens"] == 99 and "max_tokens" not in body and body["temperature"] == 1
    assert not {"top_k", "min_p", "repetition_penalty"} & set(body)
    assert next(e for e in events() if e["type"] == "ROUTE_DECISION")["applied_params"] == ["temperature", "max_tokens"]


async def test_completions_get_parameters_but_no_thinking(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    backend, fake = await _server(make_backend, fake_transport, "box")
    await make_route(public_model_name=MODEL, primary_backend_id=backend["id"], primary_params=S(P("temperature", 0.5), thinking="off", headers={"X-T": "t"}))
    key = await make_api_key()
    resp = await client.post("/v1/completions", json={"model": MODEL, "prompt": "Once"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    assert _body(fake)["temperature"] == 0.5 and "chat_template_kwargs" not in _body(fake) and _headers(fake)["x-t"] == "t"


async def test_embeddings_pass_through_untouched(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    tuned, ft = await _server(make_backend, fake_transport, "tuned")
    plain, fp = await _server(make_backend, fake_transport, "plain")
    everything = S(P("temperature", 0.1), P("max_tokens", 3), thinking="off", extra_body={"dimensions": 8}, headers={"X-Tenant": SECRET})
    await make_route(public_model_name="emb", primary_backend_id=tuned["id"], primary_params=everything)
    await make_route(public_model_name="emb-plain", primary_backend_id=plain["id"], primary_upstream_model="emb")
    key = await make_api_key()
    for model in ("emb", "emb-plain"):
        resp = await client.post("/v1/embeddings", json={"model": model, "input": "hello"}, headers=auth_header(key["raw_key"]))
        assert resp.status_code == 200, resp.text
    assert _body(ft) == _body(fp) == {"model": "emb", "input": "hello"}
    strip = lambda h: {k: v for k, v in h.items() if k != "host"}  # noqa: E731
    assert strip(_headers(ft)) == strip(_headers(fp)) and "x-tenant" not in _headers(ft)
    assert all("applied_params" not in e for e in events())


# ------------------------------------------------------------------ thinking per provider
@pytest.mark.parametrize(
    ("provider", "level", "expected", "absent"),
    [
        ("vllm", "off", {"chat_template_kwargs": {"enable_thinking": False}}, ["reasoning_effort"]),
        ("vllm", "high", {"chat_template_kwargs": {"enable_thinking": True}, "reasoning_effort": "high"}, []),
        ("llamacpp", "off", {"chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none"}, []),
        ("llamacpp", "medium", {"chat_template_kwargs": {"enable_thinking": True}}, ["reasoning_effort"]),
        ("strata", "off", {"chat_template_kwargs": {"enable_thinking": False}}, ["reasoning_effort"]),
        ("openai_compat", "low", {"chat_template_kwargs": {"enable_thinking": True}}, ["reasoning_effort"]),
        ("ollama", "off", {"reasoning_effort": "none"}, ["chat_template_kwargs", "think"]),
        ("ollama", "low", {"reasoning_effort": "low"}, ["chat_template_kwargs", "think"]),
        ("openai", "off", {"reasoning_effort": "none"}, ["chat_template_kwargs"]),
        ("openai", "high", {"reasoning_effort": "high"}, ["chat_template_kwargs"]),
    ],
)
async def test_thinking_mapping_for_openai_compatible_servers(provider, level, expected, absent, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    backend, fake = await _server(make_backend, fake_transport, "box", provider=provider)
    await make_route(public_model_name=MODEL, primary_backend_id=backend["id"], primary_params=S(thinking=level))
    key = await make_api_key()
    assert (await _chat(client, key, auth_header, stream=True)).status_code == 200
    body = _body(fake)
    assert {k: body.get(k) for k in expected} == expected
    assert not set(absent) & set(body)
    assert body["messages"] == CHAT["messages"]  # nothing is ever written into the messages


async def test_thinking_default_mode_respects_the_client_and_override_replaces_it(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _server(make_backend, fake_transport, "alpha", provider="vllm")
    b, fb = await _server(make_backend, fake_transport, "beta", provider="vllm")
    await make_route(public_model_name="soft", primary_backend_id=a["id"], primary_upstream_model="m", primary_params=S(thinking={"level": "off", "mode": "default"}))
    await make_route(public_model_name="hard", primary_backend_id=b["id"], primary_upstream_model="m", primary_params=S(thinking={"level": "off", "mode": "override"}))
    key = await make_api_key()
    sent = {"reasoning_effort": "high", "chat_template_kwargs": {"enable_thinking": True, "custom": "x"}}
    await _chat(client, key, auth_header, model="soft", **sent)
    await _chat(client, key, auth_header, model="hard", **sent)
    await _chat(client, key, auth_header, model="soft")  # the client decided nothing: the default applies
    assert _body(fa, 0)["reasoning_effort"] == "high" and _body(fa, 0)["chat_template_kwargs"] == sent["chat_template_kwargs"]
    assert "reasoning_effort" not in _body(fb) and _body(fb)["chat_template_kwargs"] == {"custom": "x", "enable_thinking": False}
    assert _body(fa, 1)["chat_template_kwargs"] == {"enable_thinking": False}


async def test_ollama_native_fallback_maps_think(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    backend, fake = await _server(make_backend, fake_transport, "legacy", provider="ollama", kind="ollama_legacy")
    await make_route(public_model_name="off", primary_backend_id=backend["id"], primary_upstream_model="llama3:8b", primary_params=S(P("top_k", 7), thinking="off", headers={"X-T": "t"}))
    await make_route(public_model_name="low", primary_backend_id=backend["id"], primary_upstream_model="llama3:8b", primary_params=S(thinking="low"))
    key = await make_api_key()
    assert (await _chat(client, key, auth_header, model="off")).status_code == 200
    assert (await _chat(client, key, auth_header, model="low", stream=True)).status_code == 200
    native = [r for r in fake.requests if r["path"] == "/api/chat"]
    assert native[0]["body"]["think"] is False and native[0]["body"]["options"] == {"top_k": 7}
    assert native[0]["headers"]["x-t"] == "t"
    assert native[1]["body"]["think"] == "low"
    # The /v1 attempt before the fallback carried the OpenAI-compatible switch.
    assert fake.requests[0]["path"] == "/v1/chat/completions" and fake.requests[0]["body"]["reasoning_effort"] == "none"


def test_anthropic_thinking_mapping():
    base = {"messages": [{"role": "user", "content": "hi"}], "temperature": 0.5, "top_p": 0.5, "top_k": 4}
    _, body = translators.anthropic_request("chat", base, "claude-opus-4-6", False, thinking="low")
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": "low"}
    assert not {"temperature", "top_k", "top_p"} & set(body)  # refused next to thinking
    _, body = translators.anthropic_request("chat", {**base, "top_p": 0.97}, "claude-sonnet-5", False, thinking="high")
    assert body["top_p"] == 0.97 and body["output_config"] == {"effort": "high"}
    _, body = translators.anthropic_request("chat", base, "claude-opus-5", False, thinking="off")
    assert body["thinking"] == {"type": "disabled"} and body["temperature"] == 0.5 and "output_config" not in body
    # Budget-only models: the budget stays below max_tokens; without a client cap there is room for the answer too.
    _, body = translators.anthropic_request("chat", base, "claude-sonnet-4-5-20250929", False, thinking="medium")
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 8192} and body["max_tokens"] == 8192 + translators.DEFAULT_MAX_TOKENS
    _, body = translators.anthropic_request("chat", {**base, "max_tokens": 3000}, "claude-opus-4-1-20250805", False, thinking="high")
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 2999} and body["max_tokens"] == 3000
    _, body = translators.anthropic_request("chat", {**base, "max_tokens": 900}, "claude-3-7-sonnet-20250219", False, thinking="low")
    assert "thinking" not in body and body["temperature"] == 0.5  # no room for the smallest budget
    for model in ("claude-opus-4-20250514", "claude-haiku-4-5", "claude-opus-4-0"):
        assert translators.anthropic_request("chat", base, model, False, thinking="low")[1]["thinking"]["type"] == "enabled", model
    _, body = translators.anthropic_request("chat", base, "claude-3-5-haiku-20241022", False, thinking="off")
    assert "thinking" not in body  # no extended thinking at all
    _, body = translators.anthropic_request("chat", base, "claude-opus-4-6", False)
    assert "thinking" not in body and body["temperature"] == 0.5  # unset: exactly as before


def test_gemini_thinking_mapping():
    base = {"messages": [{"role": "user", "content": "hi"}], "temperature": 0.3}
    _, body = translators.gemini_request("chat", base, "gemini-2.5-flash", False, thinking="off")
    assert body["generationConfig"] == {"temperature": 0.3, "thinkingConfig": {"thinkingBudget": 0}}
    _, body = translators.gemini_request("chat", base, "models/gemini-2.5-pro", False, thinking="high")
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 24576}
    _, body = translators.gemini_request("chat", base, "gemini-3-pro-preview", False, thinking="low")
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    _, body = translators.gemini_request("chat", {"messages": base["messages"]}, "gemini-3.5-flash", False, thinking="off")
    assert body["generationConfig"] == {"thinkingConfig": {"thinkingLevel": "MINIMAL"}}
    for model in ("gemini-2.0-flash", "gemini-1.5-pro", "gemma-3-27b-it"):
        assert "thinkingConfig" not in translators.gemini_request("chat", base, model, False, thinking="high")[1].get("generationConfig", {})
    assert translators.gemini_request("chat", base, "gemini-2.5-flash", False)[1]["generationConfig"] == {"temperature": 0.3}


def test_a_clients_thinking_off_goes_only_to_models_that_can_switch_thinking_off():
    """An emulation client's own "off" (Home Assistant's think=false): sent where the model takes it, left out where
    it would be an HTTP 400 or the model is unknown. A target's Advanced Settings keep 1.3.0's mapping."""
    base = {"messages": [{"role": "user", "content": "hi"}], "temperature": 0.5}
    anthropic = {
        "claude-opus-5-5": None, "claude-fable-5-1": None, "claude-fable-5": None, "claude-mythos-5-1": None, "claude-opus-7": None,
        "claude-sonnet-5-5": {"type": "between_tools"}, "claude-opus-5": {"type": "disabled"}, "claude-sonnet-5": {"type": "disabled"},
        "claude-haiku-5-5": {"type": "disabled"}, "claude-opus-4-8": {"type": "disabled"}, "claude-sonnet-4-6": {"type": "disabled"},
        "claude-haiku-4-5": {"type": "disabled"}, "claude-sonnet-4-5-20250929": {"type": "disabled"}, "claude-opus-4-20250514": {"type": "disabled"},
        "claude-3-7-sonnet-20250219": {"type": "disabled"}, "anthropic.claude-opus-4-8": {"type": "disabled"}, "claude-3-5-haiku-20241022": None,
    }
    for model, expected in anthropic.items():
        body = translators.anthropic_request("chat", base, model, False, thinking="off", client_thinking=True)[1]
        assert body.get("thinking") == expected, model
    openai = {"gpt-4o": None, "gpt-4.1": None, "o3": None, "gpt-5": None, "gpt-6-astra": None, "gpt-5.1": "none", "gpt-5.5": "none", "gpt-5.2-2025-12-11": "none"}
    for model, expected in openai.items():
        body: dict = {}
        translators.openai_thinking(body, "openai", "off", model=model, client=True)
        assert body.get("reasoning_effort") == expected, model
    for provider in ("vllm", "llamacpp", "strata", "openai_compat", "ollama"):  # template switches and Ollama ignore what a model lacks
        body = {}
        translators.openai_thinking(body, provider, "off", model="anything", client=True)
        assert body, provider
    gemini = {
        "gemini-2.5-pro": None, "gemini-2.5-flash": {"thinkingBudget": 0}, "models/gemini-2.5-flash-lite": {"thinkingBudget": 0},
        "gemini-3-flash-preview": {"thinkingLevel": "MINIMAL"}, "gemini-3.5-flash": {"thinkingLevel": "MINIMAL"}, "gemini-3-pro-preview": None,
        "gemini-3.1-pro": None, "gemini-3.7-flash": None, "gemini-4-flash": None, "gemini-2.0-flash": None,
    }
    for model, expected in gemini.items():
        body = translators.gemini_request("chat", base, model, False, thinking="off", client_thinking=True)[1]
        assert body.get("generationConfig", {}).get("thinkingConfig") == expected, model
    _, body = translators.ollama_request("chat", {"messages": [{"role": "user", "content": "x"}]}, "llama3", False, thinking="off", client_thinking=True)
    assert body["think"] is False  # Ollama ignores think=false on a model without thinking (server/routes.go ChatHandler)
    # A client's level is mapped as before; and a target's own "off" keeps the 1.3.0 mapping, whatever the model.
    assert translators.anthropic_request("chat", base, "claude-opus-5-5", False, thinking="high", client_thinking=True)[1]["output_config"] == {"effort": "high"}
    assert translators.anthropic_request("chat", base, "claude-opus-5-5", False, thinking="off")[1]["thinking"] == {"type": "disabled"}
    target: dict = {}
    translators.openai_thinking(target, "openai", "off")
    assert target == {"reasoning_effort": "none"}
    assert translators.gemini_request("chat", base, "gemini-2.5-pro", False, thinking="off")[1]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}


def test_ollama_native_and_openai_mapping_units():
    _, body = translators.ollama_request("chat", {"messages": [{"role": "user", "content": "x"}]}, "qwen3", True, thinking="medium")
    assert body["think"] == "medium"
    assert "think" not in translators.ollama_request("chat", {"messages": [{"role": "user", "content": "x"}]}, "qwen3", True)[1]
    body = {"chat_template_kwargs": {"keep": True}}
    translators.openai_thinking(body, "llamacpp", "off")
    assert body == {"chat_template_kwargs": {"keep": True, "enable_thinking": False}, "reasoning_effort": "none"}


async def test_translated_providers_end_to_end_with_extra_body(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    claude, fc = await _server(make_backend, fake_transport, "claude", provider="anthropic", kind="anthropic")
    gemini, fg = await _server(make_backend, fake_transport, "gemini", provider="gemini", kind="gemini")
    await make_route(
        public_model_name="c", primary_backend_id=claude["id"], primary_upstream_model="claude-opus-4-6",
        primary_params=S(P("temperature", 0.4), P("seed", 3), thinking="off", extra_body={"thinking": {"type": "adaptive"}, "metadata": {"user_id": "rmt"}}, headers={"X-T": "t"}),
    )
    await make_route(
        public_model_name="g", primary_backend_id=gemini["id"], primary_upstream_model="gemini-2.5-flash",
        primary_params=S(P("top_k", 5), thinking="low", extra_body={"generationConfig": {"temperature": None, "candidateCount": 1}}),
    )
    key = await make_api_key()
    assert (await _chat(client, key, auth_header, model="c", stream=True)).status_code == 200
    assert (await _chat(client, key, auth_header, model="g", temperature=0.9)).status_code == 200
    c_body = _body(fc)
    assert c_body["thinking"] == {"type": "adaptive"}  # extra body is merged after translation and wins
    assert c_body["temperature"] == 0.4 and c_body["metadata"] == {"user_id": "rmt"} and "seed" not in c_body
    assert c_body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    assert fc.requests[0]["headers"]["x-t"] == "t" and fc.requests[0]["headers"]["anthropic-version"] == translators.ANTHROPIC_VERSION
    assert _body(fg)["generationConfig"] == {"topK": 5, "thinkingConfig": {"thinkingBudget": 1024}, "candidateCount": 1}


def test_merge_patch_follows_rfc_7386():
    target = {"a": 1, "b": {"c": 2, "d": 3}, "e": [1, 2]}
    patch = {"a": None, "b": {"c": None, "x": {"y": 1}}, "e": [3], "f": "new"}
    out = merge_patch(target, patch)
    assert out == {"b": {"d": 3, "x": {"y": 1}}, "e": [3], "f": "new"}
    assert target == {"a": 1, "b": {"c": 2, "d": 3}, "e": [1, 2]}  # nothing changed in place
    out["b"]["x"]["y"] = 2
    assert patch["b"]["x"] == {"y": 1}


async def test_openai_extra_body_merges_after_the_thinking_switch(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    backend, fake = await _server(make_backend, fake_transport, "box", provider="vllm")
    await make_route(
        public_model_name=MODEL, primary_backend_id=backend["id"],
        primary_params=S(thinking="off", extra_body={"chat_template_kwargs": {"thinking": False}, "logit_bias": {"42": -100}, "temperature": None}),
    )
    key = await make_api_key()
    await _chat(client, key, auth_header, temperature=0.8, stream=True)
    body = _body(fake)
    assert body["chat_template_kwargs"] == {"enable_thinking": False, "thinking": False}
    assert body["logit_bias"] == {"42": -100} and "temperature" not in body
    assert body["stream_options"] == {"include_usage": True}


# ------------------------------------------------------------------ headers: order, auth, privacy
async def test_custom_headers_follow_auth_and_never_leak(app, client, admin_client, make_backend, make_route, make_api_key, fake_transport, auth_header, events, caplog):
    caplog.set_level(logging.DEBUG)
    fake = fake_transport.add(FakeBackend("box.local"))
    backend = await make_backend("box", base_url="http://box.local:8080", provider_type="vllm", api_key="sk-upstream")
    failing = fake_transport.add(FakeBackend("down.local", status=500))
    down = await make_backend("down", base_url="http://down.local:8080")
    await make_route(
        public_model_name=MODEL, primary_backend_id=down["id"], fallback_backend_id=backend["id"], offline_policy="FALLBACK_MODEL",
        primary_params=S(headers={"X-Secret": SECRET}),
        fallback_params=S(headers={"X-Tenant": SECRET, "accept": "application/json", "User-Agent": "rmt-test"}),
    )
    key = await make_api_key()
    resp = await _chat(client, key, auth_header)
    assert resp.status_code == 200
    sent = _headers(fake)
    assert sent["authorization"] == "Bearer sk-upstream" and sent["x-tenant"] == SECRET
    assert sent["accept"] == "application/json" and sent["user-agent"] == "rmt-test"  # replaced, never doubled
    assert _headers(failing)["x-secret"] == SECRET
    trail = json.dumps(events()) + caplog.text + resp.text
    test_run = await admin_client.post("/api/admin/routes/test", json={"model": MODEL, "prompt": "hi"})
    trail += test_run.text + (await admin_client.get("/api/admin/logs")).text + (await admin_client.get("/api/admin/routes")).text
    async with app.state.db.session_factory() as session:
        trail += json.dumps([[r.request_content, r.response_content, r.routed_backend_name] for r in (await session.execute(select(RequestLog))).scalars()])
    assert test_run.status_code == 200 and '"applied_headers": 3' in test_run.text
    assert SECRET not in trail


async def test_route_decision_reports_names_only_and_the_kiosk_hides_them(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    backend, _ = await _server(make_backend, fake_transport, "box")
    await make_route(
        public_model_name=MODEL, primary_backend_id=backend["id"],
        primary_params=S(P("stop", ["x"]), P("temperature", 0.1), P("max_tokens", 9), thinking="off", extra_body={"k": 1}, headers={"X-A": SECRET, "X-B": "b"}),
    )
    key = await make_api_key()
    await _chat(client, key, auth_header)
    decision = next(e for e in events() if e["type"] == "ROUTE_DECISION")
    assert decision["applied_params"] == ["temperature", "max_tokens", "stop", "thinking", "extra_body"]
    assert decision["applied_headers"] == 2 and SECRET not in json.dumps(decision) and "X-A" not in json.dumps(decision)
    hidden = KioskPrivacy(GatewaySettings(kiosk_show_users=True, kiosk_shown_users=[], kiosk_show_keys=False, kiosk_hidden_keys=[], kiosk_show_models=False)).event(decision)
    assert "applied_params" not in hidden and "applied_headers" not in hidden and decision["applied_headers"] == 2
    shown = KioskPrivacy(GatewaySettings(kiosk_show_users=True, kiosk_shown_users=[], kiosk_show_keys=False, kiosk_hidden_keys=[], kiosk_show_models=True)).event(decision)
    assert shown["applied_params"] == decision["applied_params"] and shown["applied_headers"] == 2


# ------------------------------------------------------------------ live test request
async def test_live_test_applies_saved_and_draft_settings(admin_client, make_backend, make_route, fake_transport):
    backend, fake = await _server(make_backend, fake_transport, "box")
    saved = await make_route(public_model_name=MODEL, primary_backend_id=backend["id"], primary_params=S(P("temperature", 0.6), headers={"X-Tenant": SECRET}))
    resp = await admin_client.post("/api/admin/routes/test", json={"model": MODEL, "prompt": "hi"})
    assert resp.status_code == 200 and '"applied_params": ["temperature"]' in resp.text
    assert _body(fake, 0)["temperature"] == 0.6 and _headers(fake, 0)["x-tenant"] == SECRET
    # An unsaved draft of that rule: its own parameters, the stored header value kept through the mask + ref.
    draft = {
        "public_model_name": MODEL, "primary_backend_id": backend["id"],
        "primary_params": {"params": [P("temperature", 0.05)], "thinking": {"level": "off"}, "headers": saved["primary_params"]["headers"]},
    }
    resp = await admin_client.post("/api/admin/routes/test", json={"model": MODEL, "prompt": "hi", "route": draft})
    assert resp.status_code == 200, resp.text
    assert _body(fake, 1)["temperature"] == 0.05 and _body(fake, 1)["chat_template_kwargs"] == {"enable_thinking": False}
    assert _headers(fake, 1)["x-tenant"] == SECRET and SECRET not in resp.text


# ------------------------------------------------------------------ upgrades
def test_schema_sync_adds_the_settings_columns(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE model_routes (id INTEGER PRIMARY KEY, public_model_name VARCHAR)"))
        conn.execute(sa.text("CREATE TABLE model_route_race_targets (id INTEGER PRIMARY KEY, route_id INTEGER, backend_id INTEGER)"))
        conn.execute(sa.text("INSERT INTO model_routes VALUES (1, 'old')"))
        conn.execute(sa.text("INSERT INTO model_route_race_targets VALUES (1, 1, 1)"))
        sync_schema(conn)
        sync_schema(conn)  # idempotent
        inspector = sa.inspect(conn)
        assert {"primary_params", "fallback_params"} <= {c["name"] for c in inspector.get_columns("model_routes")}
        assert "params" in {c["name"] for c in inspector.get_columns("model_route_race_targets")}
        assert conn.execute(sa.text("SELECT primary_params, fallback_params FROM model_routes")).one() == (None, None)
        assert conn.execute(sa.text("SELECT params FROM model_route_race_targets")).scalar_one() is None


async def test_a_pre_0016_database_routes_exactly_as_before(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _server(make_backend, fake_transport, "alpha", provider="vllm", status=500)
    b, fb = await _server(make_backend, fake_transport, "beta", provider="anthropic", kind="anthropic")
    c, fc = await _server(make_backend, fake_transport, "gamma", provider="ollama")
    await make_route(public_model_name=MODEL, primary_backend_id=a["id"], fallback_backend_id=b["id"], fallback_upstream_model="claude-opus-4-6", offline_policy="FALLBACK_MODEL")
    await make_route(public_model_name="race", routing_mode="RACE_FASTEST", race_targets=[{"backend_id": c["id"], "upstream_model_name": "m"}, {"backend_id": a["id"], "upstream_model_name": "m"}])
    key = await make_api_key()
    request = {"temperature": 0.7, "max_tokens": 20, "reasoning_effort": "low", "stream": True}

    async def run() -> list:
        for fake in (fa, fb, fc):
            fake.requests.clear()
        assert (await _chat(client, key, auth_header, **request)).status_code == 200
        assert (await _chat(client, key, auth_header, model="race", **request)).status_code == 200
        return [[(r["path"], r["body"], {k: v for k, v in r["headers"].items()}) for r in f.requests] for f in (fa, fb, fc)]

    before = await run()
    # Back to the 0015 schema (no settings columns), then the start-up upgrade path adds them again.
    async with app.state.db.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE model_routes DROP COLUMN primary_params"))
        await conn.execute(sa.text("ALTER TABLE model_routes DROP COLUMN fallback_params"))
        await conn.execute(sa.text("ALTER TABLE model_route_race_targets DROP COLUMN params"))
        assert "params" not in {c["name"] for c in await conn.run_sync(lambda sync: sa.inspect(sync).get_columns("model_route_race_targets"))}
        await conn.run_sync(sync_schema)
        await conn.run_sync(sync_schema)
        nulls = (await conn.execute(sa.text("SELECT COUNT(*) FROM model_routes WHERE primary_params IS NULL AND fallback_params IS NULL"))).scalar_one()
        assert nulls == 2
    after = await run()
    assert before == after and all(before)
    async with app.state.db.session_factory() as session:
        assert all(t.params is None for t in (await session.execute(select(ModelRouteRaceTarget))).scalars())


# ------------------------------------------------------------------ resolve() edge cases
def test_resolve_ignores_unknown_versions_bad_rows_and_other_endpoints(app):
    box = app.state.secret_box
    payload = {**CHAT, "temperature": 1}
    assert target_settings.resolve("embeddings", payload, S(P("temperature", 0.1)), "vllm", box) is None
    assert target_settings.resolve("chat", payload, {"v": 2, "params": [P("temperature", 0.1)]}, "vllm", box) is None
    assert target_settings.resolve("chat", payload, None, "vllm", box) is None
    stored = {"v": 1, "params": [P("temperature", 9), P("bogus", 1)], "headers": [{"name": "X-Bad", "value_encrypted": "not-a-token"}, {"name": "Authorization", "value_encrypted": box.encrypt("x")}]}
    tuned = target_settings.resolve("chat", payload, stored, "vllm", box)
    assert tuned is not None and tuned.payload == payload and tuned.overrides.headers == {} and tuned.event_fields == {}
    assert payload == {**CHAT, "temperature": 1}


async def test_concurrent_attempts_do_not_share_payload_copies(app, make_backend, make_route, fake_transport):
    a, fa = await _server(make_backend, fake_transport, "alpha", ttfb=0.02)
    b, fb = await _server(make_backend, fake_transport, "beta", ttfb=0.02)
    await make_route(
        public_model_name=MODEL, routing_mode="RACE_FASTEST", race_strategy="complete",
        race_targets=[
            {"backend_id": a["id"], "upstream_model_name": "m", "params": S(extra_body={"nested": {"who": "a"}})},
            {"backend_id": b["id"], "upstream_model_name": "m", "params": S(extra_body={"nested": {"who": "b"}})},
        ],
    )
    payload = {**CHAT, "nested": {"who": "client", "keep": True}}
    results = await asyncio.gather(*[
        app.state.router_engine.handle(ProxyRequest(endpoint="chat", payload=payload, stream=False, request_id=f"c{i}")) for i in range(3)
    ])
    assert all(r.status_code == 200 for r in results)
    assert {r["body"]["nested"]["who"] for r in fa.requests} == {"a"} and {r["body"]["nested"]["who"] for r in fb.requests} == {"b"}
    assert all(r["body"]["nested"]["keep"] is True for r in fa.requests + fb.requests)
    assert payload["nested"] == {"who": "client", "keep": True}
