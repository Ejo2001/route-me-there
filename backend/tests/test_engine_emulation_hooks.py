"""What the emulations (services/emulation) ask of the routing engine, and that /v1 never gets any of it: a request's
source on its events and log row, a thinking choice made outside the body (Ollama's `think`), body fields dropped
for providers that reject them, trying an earlier call's target first (a streamed-speech session keeps one voice),
logging several calls as one row, and models listed by what they serve."""
from __future__ import annotations

import sqlalchemy as sa

from app.db.models import RequestLog
from app.services.router_engine import Affinity, ProxyRequest, RequestSession
from tests.fakes import FakeBackend
from tests.test_advanced_settings import S, _body, _server

CHAT = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


async def _run(app, **fields):
    request = ProxyRequest(**{"endpoint": "chat", "payload": dict(CHAT), "stream": False, "request_id": "req-1", **fields})
    routed = await app.state.router_engine.handle(request)
    if routed.body_iter is not None:
        async for _ in routed.body_iter:
            pass
        await routed.body_iter.close()
    return routed


async def _logs(app) -> list[RequestLog]:
    async with app.state.db.session_factory() as session:
        return list((await session.execute(sa.select(RequestLog).order_by(RequestLog.id))).scalars().all())


async def _settled(app) -> None:
    """Non-streamed answers write their log row in a task of their own."""
    import asyncio

    for _ in range(20):
        await asyncio.sleep(0.01)


async def test_a_v1_request_carries_no_source_and_an_emulated_one_does(app, make_backend, make_route, fake_transport, events):
    llm, _ = await _server(make_backend, fake_transport, "box")
    await make_route(public_model_name="m", primary_backend_id=llm["id"], primary_upstream_model="m")
    events()
    await _run(app)
    await _settled(app)
    assert all("source" not in e for e in events())
    await _run(app, source="ollama", request_id="req-2")
    await _settled(app)
    emulated = events()
    assert emulated and all(e["source"] == "ollama" for e in emulated if e.get("request_id") == "req-2")
    assert [row.source for row in await _logs(app)] == [None, "ollama"]


async def test_the_clients_thinking_choice_is_mapped_per_provider_and_a_targets_setting_wins(app, make_backend, make_route, fake_transport):
    vllm, f_vllm = await _server(make_backend, fake_transport, "vl", provider="vllm")
    await make_route(public_model_name="m", primary_backend_id=vllm["id"], primary_upstream_model="m")
    await _run(app, thinking="off")
    body = _body(f_vllm, -1)
    assert body["chat_template_kwargs"] == {"enable_thinking": False} and "think" not in body and "thinking" not in body

    # a target's own thinking setting wins over the client's choice, in "default" mode as in "override" mode
    tuned, f_tuned = await _server(make_backend, fake_transport, "tn", provider="vllm")
    await make_route(public_model_name="d", primary_backend_id=tuned["id"], primary_upstream_model="m", primary_params=S(thinking={"level": "off", "mode": "default"}))
    await make_route(public_model_name="o", primary_backend_id=tuned["id"], primary_upstream_model="m", primary_params=S(thinking={"level": "off", "mode": "override"}))
    await _run(app, payload={**CHAT, "model": "d"}, thinking="high")
    assert _body(f_tuned, -1)["chat_template_kwargs"] == {"enable_thinking": False} and "reasoning_effort" not in _body(f_tuned, -1)
    await _run(app, payload={**CHAT, "model": "o"}, thinking="high")
    assert _body(f_tuned, -1)["chat_template_kwargs"] == {"enable_thinking": False}

    # /v1: no thinking choice, the body goes as sent
    await _run(app)
    assert "chat_template_kwargs" not in _body(f_vllm, -1)


async def test_soft_parameters_are_left_out_only_for_providers_that_reject_them(app, make_backend, make_route, fake_transport):
    openai, f_openai = await _server(make_backend, fake_transport, "oai", provider="openai")
    vllm, f_vllm = await _server(make_backend, fake_transport, "vl", provider="vllm")
    await make_route(public_model_name="cloud", primary_backend_id=openai["id"], primary_upstream_model="m")
    await make_route(public_model_name="local", primary_backend_id=vllm["id"], primary_upstream_model="m")
    soft = frozenset({"top_k", "min_p", "repetition_penalty"})
    payload = {"messages": CHAT["messages"], "temperature": 0.3, "top_k": 20, "min_p": 0.05, "repetition_penalty": 1.1}
    await _run(app, payload={**payload, "model": "cloud"}, soft_params=soft)
    sent = _body(f_openai, -1)
    assert sent["temperature"] == 0.3 and not {"top_k", "min_p", "repetition_penalty"} & set(sent)
    await _run(app, payload={**payload, "model": "local"}, soft_params=soft)
    assert {"top_k": 20, "min_p": 0.05, "repetition_penalty": 1.1}.items() <= _body(f_vllm, -1).items()
    # without soft_params (/v1) every field goes as the client sent it
    await _run(app, payload={**payload, "model": "cloud"})
    assert _body(f_openai, -1)["top_k"] == 20


async def _speech(app, model: str, **fields):
    request = ProxyRequest(endpoint="audio.speech", payload={"model": model, "input": "Hello.", "voice": "alloy", "response_format": "wav"}, stream=False, request_id=fields.pop("request_id", "s-1"), **fields)
    routed = await app.state.router_engine.handle(request)
    async for _ in routed.body_iter:
        pass
    await routed.body_iter.close()
    return routed


async def _voice(make_backend, fake_transport, name, **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind="media", **fake))
    backend = await make_backend(name, base_url=f"http://{name}.local:8000", provider_type="openai_compat", capabilities=["tts"])
    return backend, fb


async def test_a_balancer_asks_the_preferred_member_first_and_falls_back_to_its_ranking(app, make_backend, make_route, fake_transport, events):
    a, fa = await _voice(make_backend, fake_transport, "va")
    b, fb = await _voice(make_backend, fake_transport, "vb")
    route = await make_route(public_model_name="voice", routing_mode="BALANCER", race_targets=[{"backend_id": a["id"], "upstream_model_name": "*"}, {"backend_id": b["id"], "upstream_model_name": "*"}])
    first = await _speech(app, "voice")
    ranked_first = first.backend_id
    assert first.target_slot == f"b{ranked_first}" and first.route_id == route["id"] and first.affinity is None
    # the session prefers the member the ranking puts last
    other, other_fake = (b, fb) if ranked_first == a["id"] else (a, fa)
    prefer_other = Affinity(route["id"], f"b{other['id']}", other["id"])
    events()
    again = await _speech(app, "voice", affinity=prefer_other, request_id="s-2")
    assert again.backend_id == other["id"] and again.affinity == "hit"
    decision = next(e for e in events() if e["type"] == "ROUTE_DECISION")
    assert decision["backend_id"] == other["id"] and decision["affinity"] is True
    # the preferred member fails: the ranking answers, and nothing asks it twice
    other_fake.status = 500
    asked = len(other_fake.requests)
    third = await _speech(app, "voice", affinity=prefer_other, request_id="s-3")
    assert third.backend_id == ranked_first and third.affinity == "miss" and len(other_fake.requests) == asked + 1
    # an affinity for another rule (the rule changed) is ignored
    other_fake.status = 200
    ignored = await _speech(app, "voice", affinity=Affinity(route["id"] + 99, f"b{other['id']}", other["id"]), request_id="s-4")
    assert ignored.affinity == "miss"


async def test_a_primary_fallback_rule_keeps_the_fallback_a_session_started_on(app, make_backend, make_route, fake_transport):
    primary, fp = await _voice(make_backend, fake_transport, "pri")
    backup, fbk = await _voice(make_backend, fake_transport, "bak")
    route = await make_route(public_model_name="voice", primary_backend_id=primary["id"], primary_upstream_model="tts-1",
                             fallback_backend_id=backup["id"], fallback_upstream_model="tts-1", offline_policy="FALLBACK_MODEL")
    prefer_backup = Affinity(route["id"], "fallback", backup["id"])
    answered = await _speech(app, "voice", affinity=prefer_backup)
    assert answered.backend_id == backup["id"] and answered.affinity == "hit" and not fp.requests
    # the backup fails: the primary answers as usual, and the backup is not asked again
    fbk.status = 500
    answered = await _speech(app, "voice", affinity=prefer_backup, request_id="s-2")
    assert answered.backend_id == primary["id"] and answered.affinity == "miss" and len(fbk.requests) == 2
    # without an affinity: the primary, as always
    fbk.status = 200
    assert (await _speech(app, "voice", request_id="s-3")).backend_id == primary["id"]


async def test_the_auto_pool_asks_the_preferred_server_first(app, make_backend, fake_transport):
    fast, _ = await _voice(make_backend, fake_transport, "fast", media_models=["tts-1"])
    slow, f_slow = await _voice(make_backend, fake_transport, "slow", media_models=["tts-1"])
    async with app.state.db.session_factory() as session:
        await session.execute(sa.text("UPDATE backend_servers SET last_latency_ms = 900 WHERE id = :id"), {"id": slow["id"]})
        await session.execute(sa.text("UPDATE backend_servers SET last_latency_ms = 5 WHERE id = :id"), {"id": fast["id"]})
        await session.commit()
    assert (await _speech(app, "tts-1")).backend_id == fast["id"]
    preferred = await _speech(app, "tts-1", affinity=Affinity(None, None, slow["id"]), request_id="s-2")
    assert preferred.backend_id == slow["id"] and preferred.affinity == "hit"


async def test_calls_of_a_session_are_logged_as_one_row_by_its_owner(app, make_backend, make_route, fake_transport, events):
    voice, _ = await _voice(make_backend, fake_transport, "va")
    await make_route(public_model_name="voice", primary_backend_id=voice["id"], primary_upstream_model="tts-1")
    session = RequestSession()
    events()
    for n in range(3):
        await _speech(app, "voice", session=session, source="wyoming", request_id=f"sess.{n + 1}")
    assert await _logs(app) == []  # nothing written per call
    completed = [e for e in events() if e["type"] == "REQUEST_COMPLETED"]
    assert [e["request_id"] for e in completed] == ["sess.1", "sess.2", "sess.3"]  # every call is still a request
    assert [c["request_id"] for c in session.calls] == ["sess.1", "sess.2", "sess.3"]
    assert all(c["status_code"] == 200 and c["source"] == "wyoming" and c["affinity"] is None for c in session.calls)
    row = {k: v for k, v in session.calls[-1].items() if k != "affinity"}
    await app.state.router_engine.write_log({**row, "request_id": "sess", "detail": {"kind": "tts_session", "count": 3}})
    (row,) = await _logs(app)
    assert row.request_id == "sess" and row.detail == {"kind": "tts_session", "count": 3} and row.source == "wyoming"


async def test_models_are_listed_by_what_they_serve(app, make_backend, make_route, fake_transport):
    llm, _ = await _server(make_backend, fake_transport, "box")  # serves model-a / model-b (chat, completions, embeddings)
    voice, _ = await _voice(make_backend, fake_transport, "va", media_models=["tts-1", "kokoro"])
    await make_route(public_model_name="speaker", primary_backend_id=voice["id"], primary_upstream_model="kokoro")
    await make_route(public_model_name="chatty", primary_backend_id=llm["id"], primary_upstream_model="model-a")
    engine = app.state.router_engine
    tts = await engine.list_public_models(None, {"tts"})
    assert [(m["id"], m["capabilities"]) for m in tts] == [("kokoro", ["tts"]), ("speaker", ["tts"]), ("tts-1", ["tts"])]
    text = await engine.list_public_models(None, {"chat", "embeddings"})
    assert [(m["id"], m["capabilities"]) for m in text] == [("chatty", ["chat", "embeddings"]), ("model-a", ["chat", "embeddings"]), ("model-b", ["chat", "embeddings"])]
    # a caller restricted to the voice server sees no text model
    assert await engine.list_public_models({voice["id"]}, {"chat"}) == []
    # without capabilities: the /v1/models list, unchanged
    assert {m["id"] for m in await engine.list_public_models()} == {"chatty", "kokoro", "model-a", "model-b", "speaker", "tts-1"}


async def test_the_request_log_api_shows_and_filters_the_source(app, admin_client, make_backend, make_route, fake_transport):
    llm, _ = await _server(make_backend, fake_transport, "box")
    await make_route(public_model_name="m", primary_backend_id=llm["id"], primary_upstream_model="m")
    await _run(app)
    await _run(app, source="ollama", request_id="req-2")
    await app.state.router_engine.write_log({
        "public_model_name": "voice", "routing_mode": "primary", "status_code": 200, "endpoint": "audio.speech", "streamed": True,
        "source": "wyoming", "request_id": "sess", "detail": {"kind": "tts_session", "count": 2, "failures": 0, "segments": []},
    })
    await _settled(app)
    everything = (await admin_client.get("/api/admin/logs")).json()["items"]
    assert sorted((item["request_id"], item["source"]) for item in everything) == [("req-1", None), ("req-2", "ollama"), ("sess", "wyoming")]
    assert next(i for i in everything if i["request_id"] == "sess")["detail"]["count"] == 2
    assert next(i for i in everything if i["request_id"] == "req-1")["detail"] is None
    for source, expected in (("ollama", ["req-2"]), ("wyoming", ["sess"]), ("v1", ["req-1"])):
        items = (await admin_client.get("/api/admin/logs", params={"source": source})).json()["items"]
        assert [i["request_id"] for i in items] == expected, source


def test_the_kiosk_hides_the_source_of_a_request_together_with_the_models():
    """"via Wyoming" says a request is speech as plainly as its endpoint: with "show models" off neither reaches the
    kiosk (live events and the in-flight snapshot both go through KioskPrivacy.event)."""
    from app.api.kiosk import KioskPrivacy
    from app.db.models import GatewaySettings

    row = GatewaySettings(kiosk_show_models=False, kiosk_show_users=True, kiosk_shown_users=[], kiosk_show_keys=False, kiosk_hidden_keys=[])
    speech = {"type": "ROUTE_DECISION", "endpoint": "audio.speech", "model": "kokoro", "source": "wyoming"}
    hidden = KioskPrivacy(row).event(speech)
    assert "source" not in hidden and "endpoint" not in hidden
    assert "source" not in KioskPrivacy(row).event({"type": "REQUEST_STARTED", "endpoint": "chat", "model": "m", "source": "ollama"})
    row.kiosk_show_models = True
    assert KioskPrivacy(row).event(speech)["source"] == "wyoming"


async def test_the_logs_source_filter_v1_means_no_emulation(app, admin_client, make_backend, make_route, fake_transport):
    llm, _ = await _server(make_backend, fake_transport, "box")
    await make_route(public_model_name="m", primary_backend_id=llm["id"], primary_upstream_model="m")
    await _run(app)
    await _run(app, source="ollama", request_id="req-2")
    await _settled(app)

    async def sources(query: str) -> list:
        resp = await admin_client.get(f"/api/admin/logs{query}")
        assert resp.status_code == 200, resp.text
        return [item["source"] for item in resp.json()["items"]]

    assert sorted(await sources(""), key=str) == [None, "ollama"]
    assert await sources("?source=v1") == [None]
    assert await sources("?source=ollama") == ["ollama"]
    assert await sources("?source=wyoming") == []
