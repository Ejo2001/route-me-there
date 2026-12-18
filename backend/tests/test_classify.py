"""POST /v1/classify (vLLM's request and answer shape): vLLM's /classify, TEI's /predict mapped to it, Infinity and
custom servers' /v1/classify; capability filtering in every routing mode, fallback, the model ACL, input checks,
tokens and the "Log chat prompts & responses" gate, and existing servers never being sent a classification."""
from __future__ import annotations

import asyncio

import httpx
import pytest
from sqlalchemy import select

from app.db.models import GatewaySettings, ProviderType, RequestLog, provider_capabilities
from app.services.bootstrap import load_gateway_state
from app.services.media_adapters import TeiAdapter
from app.services.ports import InferenceApp
from tests.fakes import FakeBackend

TEXTS = ["Loved the new café, coffee was great.", "This update is bad, everything broke."]


async def _classifier(make_backend, fake_transport, name, provider="vllm", capabilities=("classify",), base_url=None, **fake):
    kind = "tei" if provider == "tei" else "openai"
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind=kind, **fake))
    fields = {"capabilities": list(capabilities)} if capabilities is not None else {}
    health = "/health" if provider in ("tei", "infinity", "vllm") else "/v1/models"
    backend = await make_backend(name, provider_type=provider, base_url=base_url or f"http://{name}.local:8000", health_check_path=health, **fields)
    assert backend["status"] == "ONLINE", backend
    return backend, fb


def _classify(client, key, auth_header, model="sentiment", **fields):
    return client.post("/v1/classify", json={"model": model, "input": TEXTS, **fields}, headers=auth_header(key["raw_key"]))


async def _logs(app) -> list[RequestLog]:
    for _ in range(200):
        if not len(app.state.router_engine.in_flight):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    async with app.state.db.session_factory() as session:
        return list((await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars())


async def _log_content(app, on: bool) -> None:
    async with app.state.db.session_factory() as session:
        (await session.get(GatewaySettings, 1)).log_chat_content = on
        await session.commit()
    await load_gateway_state(app)


# ------------------------------------------------------------------ vLLM
async def test_vllm_classifies_a_batch_at_its_root_classify_route(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls", base_url="http://vllm-cls.local:8000/v1")
    await make_route(public_model_name="sentiment", primary_backend_id=srv["id"], primary_upstream_model="jason9693/Qwen2.5-1.5B-apeach")
    key = await make_api_key()
    events()
    resp = await _classify(client, key, auth_header)
    assert resp.status_code == 200, resp.text
    sent = fb.requests[-1]
    assert sent["path"] == "/classify"  # on the root even though the base URL ends in /v1
    assert sent["body"] == {"model": "jason9693/Qwen2.5-1.5B-apeach", "input": TEXTS}
    body = resp.json()
    assert body["model"] == "sentiment"  # emulated like chat
    assert [(d["index"], d["label"], d["num_classes"]) for d in body["data"]] == [(0, "positive", 2), (1, "negative", 2)]
    assert body["data"][1]["probs"] == [0.9, 0.1] and body["usage"]["prompt_tokens"] == 17
    assert resp.headers["x-rmt-upstream-model"] == "jason9693/Qwen2.5-1.5B-apeach" and resp.headers["x-rmt-routed-backend"] == "vllm-cls"
    seen = [e for e in events() if e.get("request_id") == resp.headers["x-rmt-request-id"]]
    assert {e["endpoint"] for e in seen} == {"classify"} and seen[0]["type"] == "REQUEST_STARTED"
    [log] = await _logs(app)
    assert (log.endpoint, log.status_code, log.prompt_tokens, log.completion_tokens, log.tokens_estimated) == ("classify", 200, 17, 0, False)
    assert log.request_content is None and log.response_content is None  # logging is off by default


async def test_a_single_text_is_classified_too(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls", media_models=[])
    key = await make_api_key()
    resp = await client.post("/v1/classify", json={"model": "model-a", "input": "bad news"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and [d["label"] for d in resp.json()["data"]] == ["negative"]
    assert fb.requests[-1]["body"]["input"] == "bad news"


# ------------------------------------------------------------------ TEI
async def test_tei_predict_answers_are_mapped_to_the_vllm_shape(app, client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _classifier(make_backend, fake_transport, "tei", provider="tei", capabilities=None, classifier_labels=["negative", "neutral", "positive"])
    assert srv["capabilities"] == ["embeddings", "classify"] and srv["discovered_models"] == ["SamLowe/roberta-base-sentiment", "sentiment"]
    key = await make_api_key()
    resp = await _classify(client, key, auth_header, use_activation=False, truncate_prompt_tokens=128)
    assert resp.status_code == 200, resp.text
    sent = [r for r in fb.requests if r["path"] == "/predict"][-1]
    assert sent["body"] == {"inputs": [[TEXTS[0]], [TEXTS[1]]], "raw_scores": True, "truncate": True}  # never a pair
    body = resp.json()
    assert body["object"] == "list" and body["model"] == "sentiment" and body["id"].startswith("classify-")
    first, second = body["data"]
    assert first == {"index": 0, "label": "positive", "probs": [0.05, 0.05, 0.9], "num_classes": 3, "labels": ["negative", "neutral", "positive"]}
    assert second["label"] == "negative" and second["probs"] == [0.9, 0.05, 0.05]  # class-id order from /info, not TEI's score order
    assert body["usage"] == {"prompt_tokens": 17, "total_tokens": 17, "completion_tokens": 0}  # from x-compute-tokens
    info_reads = [r["path"] for r in fb.requests].count("/info")
    resp = await client.post("/v1/classify", json={"model": "sentiment", "input": "fine"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and [r["path"] for r in fb.requests].count("/info") == info_reads  # the labels are cached
    assert [r for r in fb.requests if r["path"] == "/predict"][-1]["body"] == {"inputs": [["fine"]]}
    # embeddings go to its OpenAI-compatible route
    resp = await client.post("/v1/embeddings", json={"model": "sentiment", "input": "x"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and fb.requests[-1]["path"] == "/v1/embeddings"


async def test_tei_without_info_keeps_its_own_order_and_names_the_labels(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    srv, fb = await _classifier(make_backend, fake_transport, "tei-bare", provider="tei", tei_info=False)
    await make_route(public_model_name="sentiment", primary_backend_id=srv["id"], primary_upstream_model="any")
    key = await make_api_key()
    resp = await _classify(client, key, auth_header)
    assert resp.status_code == 200, resp.text
    second = resp.json()["data"][1]
    assert second["labels"] == ["negative", "positive"] and second["probs"] == [0.9, 0.1] and second["label"] == "negative"
    assert resp.json()["data"][0]["labels"] == ["positive", "negative"]  # TEI's score order: the labels say which is which


async def test_tei_errors_and_odd_answers(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _classifier(make_backend, fake_transport, "tei", provider="tei", status=424, error_body={"error": "Inference failed", "error_type": "backend"})
    key = await make_api_key()
    resp = await _classify(client, key, auth_header)
    assert resp.status_code == 424 and resp.json()["error"]["message"] == "tei: upstream returned HTTP 424"
    adapter = TeiAdapter()
    from app.services.media_adapters import ServerLink
    from app.services.proxy_stream import UpstreamError

    async def no_info(path):
        raise UpstreamError("nope", 404)

    server = ServerLink("tei", "1:x", no_info)
    with pytest.raises(UpstreamError, match="unexpected classification answer"):
        await adapter.classification({"error": "?"}, {}, server, "m")
    with pytest.raises(UpstreamError, match="without labels"):
        await adapter.classification([[{"score": 1}]], {}, server, "m")


# ------------------------------------------------------------------ Infinity and custom servers
@pytest.mark.parametrize("provider", ["infinity", "openai_compat"])
async def test_infinity_and_custom_servers_take_v1_classify_as_it_is(client, make_backend, make_api_key, fake_transport, auth_header, provider):
    srv, fb = await _classifier(make_backend, fake_transport, "cls", provider=provider, capabilities=("embeddings", "classify"))
    key = await make_api_key()
    resp = await _classify(client, key, auth_header, model="model-a")
    assert resp.status_code == 200, resp.text
    assert fb.requests[-1]["path"] == "/v1/classify" and fb.requests[-1]["body"] == {"model": "model-a", "input": TEXTS}
    assert [d["label"] for d in resp.json()["data"]] == ["positive", "negative"]


def test_only_verified_classifiers_are_offered_classification():
    for provider in ("vllm", "tei", "infinity", "openai_compat"):
        assert "classify" in provider_capabilities(ProviderType(provider)), provider
    for provider in ("llamacpp", "ollama", "strata", "openai", "anthropic", "gemini", "piper", "voicebox", "whispercpp"):
        assert "classify" not in provider_capabilities(ProviderType(provider)), provider


# ------------------------------------------------------------------ existing servers never get it
async def test_existing_servers_are_never_sent_a_classification(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    fb = fake_transport.add(FakeBackend("llm.local"))
    llm = await make_backend("llm", base_url="http://llm.local:8080")  # NULL capabilities, hosts model-a
    assert "classify" not in llm["capabilities"]
    vllm = await make_backend("old-vllm", provider_type="vllm", base_url="http://llm.local:8080")
    assert "classify" not in vllm["capabilities"]
    key = await make_api_key()
    resp = await _classify(client, key, auth_header, model="model-a")
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "capability_not_supported"
    assert "'classify' capability" in resp.json()["error"]["message"]
    # a "*" rule whose server cannot classify gives way to smart auto-routing, where nothing hosts the name
    await make_route(public_model_name="*", primary_backend_id=llm["id"])
    resp = await _classify(client, key, auth_header, model="anything")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "model_not_found"
    assert not any(r.get("path", "").endswith("classify") for r in fb.requests)


# ------------------------------------------------------------------ routing modes
async def test_a_chat_primary_is_skipped_for_the_classifier_fallback(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    fl = fake_transport.add(FakeBackend("llm.local"))
    llm = await make_backend("llm", base_url="http://llm.local:8080")
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls")
    await make_route(public_model_name="judge", primary_backend_id=llm["id"], fallback_backend_id=srv["id"], fallback_upstream_model="clf")
    key = await make_api_key()
    resp = await _classify(client, key, auth_header, model="judge")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "vllm-cls" and resp.headers["x-rmt-routing-mode"] == "fallback"
    assert fl.requests == [] and fb.requests[-1]["body"]["model"] == "clf"


async def test_a_failing_classifier_falls_back_to_another(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    a, fa = await _classifier(make_backend, fake_transport, "cls-a", status=503)
    b, fb = await _classifier(make_backend, fake_transport, "cls-b", provider="tei")
    await make_route(public_model_name="judge", primary_backend_id=a["id"], fallback_backend_id=b["id"], offline_policy="FALLBACK_MODEL")
    key = await make_api_key()
    resp = await _classify(client, key, auth_header, model="judge")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "cls-b", resp.text
    assert fa.requests[-1]["path"] == "/classify" and [r for r in fb.requests if r["path"] == "/predict"]


@pytest.mark.parametrize("mode", ["RACE_FASTEST", "LOAD_BALANCE", "BALANCER"])
async def test_members_without_classification_are_left_out_and_races_balance(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events, mode):
    fl = fake_transport.add(FakeBackend("llm.local"))
    llm = await make_backend("llm", base_url="http://llm.local:8080")
    a, fa = await _classifier(make_backend, fake_transport, "cls-a")
    b, fb = await _classifier(make_backend, fake_transport, "cls-b")
    targets = [{"backend_id": s["id"], "upstream_model_name": "clf"} for s in (llm, a, b)]
    await make_route(public_model_name="judge", routing_mode=mode, race_targets=targets)
    key = await make_api_key()
    events()
    resp = await _classify(client, key, auth_header, model="judge")
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] in ("cls-a", "cls-b"), resp.text
    assert fl.requests == [] and len(fa.requests) + len(fb.requests) == 1  # one attempt, never a race
    selected = next(e for e in events() if e["type"] == "GROUP_SELECTED")
    assert {c["backend"] for c in selected["candidates"]} == {"cls-a", "cls-b"}
    assert selected.get("race_as_balance") is (True if mode == "RACE_FASTEST" else None)


async def test_the_auto_pool_picks_only_classifiers(client, make_backend, make_api_key, fake_transport, auth_header):
    fl = fake_transport.add(FakeBackend("llm.local"))
    await make_backend("llm", base_url="http://llm.local:8080")  # also hosts model-a
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls")
    key = await make_api_key()
    for _ in range(3):
        resp = await _classify(client, key, auth_header, model="model-a")
        assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "vllm-cls"
    assert fl.requests == []


# ------------------------------------------------------------------ access and input
async def test_the_model_acl_applies(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls")
    key = await make_api_key(allowed_models=["other"])
    resp = await _classify(client, key, auth_header, model="model-a")
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "model_not_permitted"
    assert fb.requests == []


@pytest.mark.parametrize(
    "body",
    [
        {"model": "model-a"},
        {"model": "model-a", "input": ""},
        {"model": "model-a", "input": "   "},
        {"model": "model-a", "input": []},
        {"model": "model-a", "input": ["ok", 3]},
        {"model": "model-a", "input": [[1, 2, 3]]},
        {"model": "model-a", "input": ["x"] * 2049},
        {"model": "model-a", "messages": [{"role": "user", "content": "hi"}]},
    ],
)
async def test_bad_input_is_a_400_before_routing(client, make_backend, make_api_key, fake_transport, auth_header, body):
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls")
    key = await make_api_key()
    resp = await client.post("/v1/classify", json=body, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_request", resp.text
    assert "texts to classify" in resp.json()["error"]["message"] and fb.requests == []


async def test_the_inference_port_and_the_alias_serve_classification(app, admin_client, make_backend, make_api_key, fake_transport, auth_header):
    await _classifier(make_backend, fake_transport, "vllm-cls")
    key = await make_api_key()
    assert (await admin_client.put("/api/admin/gateway", json={"endpoint_slug": "homelab"})).status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        assert (await _classify(api, key, auth_header, model="model-a")).status_code == 200
        resp = await api.post("/api/homelab/v1/classify", json={"model": "model-a", "input": "hi"}, headers=auth_header(key["raw_key"]))
        assert resp.status_code == 200


# ------------------------------------------------------------------ tokens and content logging
async def test_tokens_are_estimated_without_usage_and_content_follows_the_logging_switch(app, client, make_backend, make_api_key, fake_transport, auth_header):
    answer = {"id": "c", "object": "list", "created": 1, "model": "m", "data": [{"index": 0, "label": "spam", "probs": [0.2, 0.8], "num_classes": 2}]}
    srv, fb = await _classifier(make_backend, fake_transport, "cls", provider="infinity", json_body=answer)
    key = await make_api_key()
    resp = await client.post("/v1/classify", json={"model": "model-a", "input": "win a free prize now, click here"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    [log] = await _logs(app)
    assert (log.prompt_tokens, log.completion_tokens, log.tokens_estimated) == (8, 0, True)  # ~4 characters per token
    assert log.request_content is None and log.response_content is None
    await _log_content(app, True)
    resp = await client.post("/v1/classify", json={"model": "model-a", "input": ["free prize", "lunch at noon?"]}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200
    log = (await _logs(app))[-1]
    assert log.request_content == '["free prize", "lunch at noon?"]' and log.response_content == '["spam"]'


async def test_advanced_settings_send_headers_and_extra_body_but_never_replace_the_input(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    srv, fb = await _classifier(make_backend, fake_transport, "vllm-cls")
    tuned = {
        "params": [{"name": "temperature", "value": 0.2}],
        "extra_body": {"truncate_prompt_tokens": 64, "input": "hijacked"},
        "headers": [{"name": "X-Tenant", "value": "acme"}],
    }
    await make_route(public_model_name="judge", primary_backend_id=srv["id"], primary_upstream_model="clf", primary_params=tuned)
    key = await make_api_key()
    resp = await _classify(client, key, auth_header, model="judge")
    assert resp.status_code == 200, resp.text
    sent = fb.requests[-1]
    assert sent["body"] == {"model": "clf", "input": TEXTS, "truncate_prompt_tokens": 64}  # no temperature: not chat
    assert sent["headers"]["x-tenant"] == "acme"
