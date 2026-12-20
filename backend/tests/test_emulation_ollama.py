"""The Ollama API emulation over a real listener: every endpoint in Ollama v0.40.24's shapes, the mapping of options,
think, tools, images and format onto RMT's routed requests, errors in Ollama's form, and who a request runs as."""
from __future__ import annotations

import asyncio
import base64
import json

import httpx
import sqlalchemy as sa

from app.db.models import RequestLog
from tests.fakes import FakeBackend, default_chunks, sse
from tests.test_advanced_settings import S
from tests.test_emulation_framework import _put, _user, free_port

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(32)).decode()


async def _box(make_backend, fake_transport, name="box", provider="llamacpp", **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", **fake))
    backend = await make_backend(name, base_url=f"http://{name}.local:8080", provider_type=provider)
    return backend, fb


async def _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, **emulation):
    backend, fb = await _box(make_backend, fake_transport)
    await make_route(public_model_name="llama3", primary_backend_id=backend["id"], primary_upstream_model="model-a")
    await make_route(public_model_name="qwen3:4b", primary_backend_id=backend["id"], primary_upstream_model="model-b")
    key = await make_api_key("ha")
    port = free_port()
    resp = await _put(admin_client, "ollama", enabled=True, bind_host="127.0.0.1", port=port, **emulation)
    assert resp.status_code == 200 and resp.json()["status"][0]["state"] == "listening", resp.text
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {key['raw_key']}"}, timeout=10)
    return client, fb, key, backend


def _lines(resp: httpx.Response) -> list[dict]:
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


async def _logs(app) -> list[RequestLog]:
    for _ in range(20):
        await asyncio.sleep(0.01)
    async with app.state.db.session_factory() as session:
        return list((await session.execute(sa.select(RequestLog).order_by(RequestLog.id))).scalars().all())


async def test_root_version_tags_show_and_ps(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, _, key, backend = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    async with client:
        root = await client.get("/")
        assert root.status_code == 200 and root.text == "Ollama is running"
        assert (await client.head("/")).status_code == 200
        assert (await client.get("/api/version")).json() == {"version": "0.40.24"}
        # no key: /api/version and / still answer (real Ollama has no auth), everything else needs one
        async with httpx.AsyncClient(base_url=client.base_url) as anonymous:
            assert (await anonymous.get("/api/version")).status_code == 200
            missing = await anonymous.get("/api/tags")
            assert missing.status_code == 401 and missing.json() == {"error": "Missing API key. Use 'Authorization: Bearer rmt-sk-...'."}

        tags = (await client.get("/api/tags")).json()["models"]
        names = [m["name"] for m in tags]
        assert names == ["llama3:latest", "model-a:latest", "model-b:latest", "qwen3:4b"]  # the box's own models too (auto-routing)
        for entry in tags:
            assert entry["model"] == entry["name"] and entry["size"] == 0 and len(entry["digest"]) == 64
            assert entry["modified_at"].endswith("Z") and set(entry["details"]) == {"parent_model", "format", "family", "families", "parameter_size", "quantization_level"}
        assert (await client.head("/api/tags")).status_code == 200

        shown = await client.post("/api/show", json={"model": "llama3:latest"})
        assert shown.status_code == 200
        card = shown.json()
        assert card["model_info"] == {} and card["capabilities"] == ["completion", "tools", "embedding"] and "Route Me There" in card["modelfile"]
        assert (await client.post("/api/show", json={"name": "qwen3:4b"})).status_code == 200  # the legacy field
        unknown = await client.post("/api/show", json={"model": "nope"})
        assert unknown.status_code == 404 and unknown.json() == {"error": "model 'nope' not found"}
        assert (await client.get("/api/ps")).json() == {"models": []}
        assert (await client.get("/api/nothing")).json() == {"error": "not found"}
        assert "inference port" in (await client.post("/v1/chat/completions", json={})).json()["error"]
    # listings never count as a use of the key
    assert (await admin_client.get("/api/admin/keys")).json()[0]["uses_count"] == 0


async def test_a_name_listed_with_and_without_its_tag_is_one_entry(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, backend = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    await make_route(public_model_name="llama3:latest", primary_backend_id=backend["id"], primary_upstream_model="model-b")
    async with client:
        names = [m["name"] for m in (await client.get("/api/tags")).json()["models"]]
        assert names.count("llama3:latest") == 1
        # the exact `llama3:latest` rule answers that name; `llama3` keeps its own rule
        await client.post("/api/chat", json={"model": "llama3:latest", "messages": [{"role": "user", "content": "hi"}], "stream": False})
        assert fb.requests[-1]["body"]["model"] == "model-b"
        await client.post("/api/chat", json={"model": "llama3", "messages": [{"role": "user", "content": "hi"}], "stream": False})
        assert fb.requests[-1]["body"]["model"] == "model-a"


async def test_chat_streams_ndjson_like_ollama_and_is_routed_like_v1(app, admin_client, make_backend, make_route, make_api_key, fake_transport, events):
    client, fb, key, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    events()
    async with client:
        resp = await client.post("/api/chat", json={"model": "llama3:latest", "messages": [{"role": "user", "content": "hi"}]})
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/x-ndjson" and resp.headers["x-rmt-request-id"]
    lines = _lines(resp)
    assert "".join(l["message"]["content"] for l in lines) == "tok0 tok1 tok2 "
    assert all(l["model"] == "llama3:latest" and l["message"]["role"] == "assistant" and l["created_at"].endswith("Z") for l in lines)
    assert [l["done"] for l in lines] == [False, False, False, True]
    final = lines[-1]
    assert final["done_reason"] == "stop" and final["message"]["content"] == "" and final["load_duration"] == 0
    assert final["eval_count"] >= 1 and final["prompt_eval_count"] >= 1 and final["total_duration"] >= final["eval_duration"] >= 0
    sent = fb.requests[-1]
    assert sent["path"] == "/v1/chat/completions" and sent["body"]["model"] == "model-a" and sent["body"]["stream"] is True
    assert sent["body"]["stream_options"] == {"include_usage": True}
    assert sent["body"]["messages"] == [{"role": "user", "content": "hi"}]
    published = events()
    assert {e["type"] for e in published} >= {"REQUEST_STARTED", "ROUTE_DECISION", "REQUEST_COMPLETED"}
    assert all(e.get("source") == "ollama" for e in published if e.get("request_id"))
    (log,) = await _logs(app)
    assert log.source == "ollama" and log.endpoint == "chat" and log.api_key_id == key["id"] and log.public_model_name == "llama3" and log.client_ip == "127.0.0.1"


async def test_chat_without_streaming_and_usage_from_the_upstream(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    async with client:
        resp = await client.post("/api/chat", json={"model": "llama3", "messages": [{"role": "user", "content": "hi"}], "stream": False})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/json")
    answer = resp.json()
    assert answer["message"] == {"role": "assistant", "content": "hello from box.local"} and answer["done"] is True and answer["done_reason"] == "stop"
    assert answer["prompt_eval_count"] == 12 and answer["eval_count"] == 5 and answer["model"] == "llama3"
    assert "stream_options" not in fb.requests[-1]["body"]


async def test_options_think_and_format_are_mapped_per_provider(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, _, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    vllm, f_vllm = await _box(make_backend, fake_transport, "vl", provider="vllm")
    cloud, f_cloud = await _box(make_backend, fake_transport, "oai", provider="openai")
    await make_route(public_model_name="local", primary_backend_id=vllm["id"], primary_upstream_model="m")
    await make_route(public_model_name="cloud", primary_backend_id=cloud["id"], primary_upstream_model="m")
    options = {"temperature": 0.2, "top_p": 0.9, "top_k": 30, "min_p": 0.05, "repeat_penalty": 1.1, "num_predict": 64, "stop": ["\n\n"],
               "seed": 7, "num_ctx": 8192.0, "presence_penalty": 0.1, "frequency_penalty": 0.2, "mirostat": 1}
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    chat = {"messages": [{"role": "user", "content": "hi"}], "stream": False, "options": options, "keep_alive": -1}
    async with client:
        assert (await client.post("/api/chat", json={**chat, "model": "local", "think": False, "format": schema})).status_code == 200
        assert (await client.post("/api/chat", json={**chat, "model": "cloud", "think": "high", "format": "json"})).status_code == 200
        assert (await client.post("/api/chat", json={**chat, "model": "local", "options": {"num_predict": -1, "temperature": "hot"}})).json() == {"error": "option \"temperature\" must be a number"}
        bad_think = await client.post("/api/chat", json={**chat, "model": "local", "think": "maximum"})
        assert bad_think.status_code == 400 and "invalid think value" in bad_think.json()["error"]
    local = f_vllm.requests[-1]["body"]
    expected = {"temperature": 0.2, "top_p": 0.9, "top_k": 30, "min_p": 0.05, "repetition_penalty": 1.1, "max_tokens": 64, "stop": ["\n\n"], "seed": 7,
                "presence_penalty": 0.1, "frequency_penalty": 0.2}
    assert expected.items() <= local.items()
    assert not {"num_ctx", "mirostat", "options", "keep_alive", "think", "format"} & set(local)
    assert local["chat_template_kwargs"] == {"enable_thinking": False}
    assert local["response_format"] == {"type": "json_schema", "json_schema": {"name": "response", "schema": schema}}
    remote = f_cloud.requests[-1]["body"]
    assert not {"top_k", "min_p", "repetition_penalty"} & set(remote) and remote["temperature"] == 0.2
    assert remote["reasoning_effort"] == "high" and remote["response_format"] == {"type": "json_object"}


async def test_think_false_switches_thinking_off_only_where_the_model_can(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    # Home Assistant sends think=false by default: an "off" a model cannot take (an HTTP 400 there) is left out.
    client, _, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    claude, f_claude = await _box(make_backend, fake_transport, "anth", provider="anthropic", kind="anthropic")
    gpt, f_gpt = await _box(make_backend, fake_transport, "oai", provider="openai")
    gemini, f_gemini = await _box(make_backend, fake_transport, "gem", provider="gemini", kind="gemini")
    vllm, f_vllm = await _box(make_backend, fake_transport, "vl", provider="vllm")
    tuned, f_tuned = await _box(make_backend, fake_transport, "tn", provider="vllm")
    targets = {
        "opus55": (claude, "claude-opus-5-5"), "sonnet55": (claude, "claude-sonnet-5-5"), "sonnet45": (claude, "claude-sonnet-4-5"),
        "gpt4o": (gpt, "gpt-4o"), "gpt51": (gpt, "gpt-5.1"), "pro25": (gemini, "gemini-2.5-pro"), "flash25": (gemini, "gemini-2.5-flash"),
        "local": (vllm, "qwen3"),
    }
    for name, (backend, upstream) in targets.items():
        await make_route(public_model_name=name, primary_backend_id=backend["id"], primary_upstream_model=upstream)
    # A target's own Advanced Settings win over the client, also in "default" mode.
    await make_route(public_model_name="tuned", primary_backend_id=tuned["id"], primary_upstream_model="qwen3", primary_params=S(thinking={"level": "low", "mode": "default"}))
    chat = {"messages": [{"role": "user", "content": "turn on the lamp"}], "stream": False, "think": False, "options": {"num_ctx": 8192}}
    async with client:
        for name in [*targets, "tuned"]:
            resp = await client.post("/api/chat", json={**chat, "model": name})
            assert resp.status_code == 200, (name, resp.text)

    def sent(fake, model):
        return next(r["body"] for r in reversed(fake.requests) if r["body"].get("model") == model or model in r["path"])

    assert "thinking" not in sent(f_claude, "claude-opus-5-5")
    assert sent(f_claude, "claude-sonnet-5-5")["thinking"] == {"type": "between_tools"}
    assert sent(f_claude, "claude-sonnet-4-5")["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in sent(f_gpt, "gpt-4o")
    assert sent(f_gpt, "gpt-5.1")["reasoning_effort"] == "none"
    assert "thinkingConfig" not in sent(f_gemini, "gemini-2.5-pro").get("generationConfig", {})
    assert sent(f_gemini, "gemini-2.5-flash")["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    assert sent(f_vllm, "qwen3")["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent(f_tuned, "qwen3")["chat_template_kwargs"] == {"enable_thinking": True} and sent(f_tuned, "qwen3")["reasoning_effort"] == "low"


async def test_tool_calls_round_trip_and_images(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    tools = [{"type": "function", "function": {"name": "HassTurnOn", "description": "Turn on", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}}]
    messages = [
        {"role": "system", "content": "You control a home."},
        {"role": "user", "content": "What is this?", "images": [PNG]},
        {"role": "assistant", "content": "", "thinking": "hmm", "tool_calls": [{"function": {"name": "HassTurnOn", "arguments": {"name": "lamp"}}}]},
        {"role": "tool", "content": json.dumps({"data": {"success": True}})},
    ]
    fb.chunks = [
        sse({"choices": [{"index": 0, "delta": {"reasoning_content": "Let me think."}}]}),
        sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_x", "type": "function", "function": {"name": "HassTurnOff", "arguments": "{\"na"}}]}}]}),
        sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "me\": \"tv\"}"}}]}}]}),
        sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        sse({"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 9}}),
        b"data: [DONE]\n\n",
    ]
    async with client:
        resp = await client.post("/api/chat", json={"model": "llama3", "messages": messages, "tools": tools, "think": True})
        bad = await client.post("/api/chat", json={"model": "llama3", "messages": [{"role": "user", "content": "x", "images": [base64.b64encode(b"%PDF-1.7").decode()]}]})
    assert bad.status_code == 400 and "PNG, JPEG, GIF or WebP" in bad.json()["error"]
    sent = fb.requests[-1]["body"]
    assert sent["tools"] == tools
    assert sent["messages"][1]["content"] == [{"type": "text", "text": "What is this?"}, {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG}"}}]
    assert sent["messages"][2] == {"role": "assistant", "content": "", "tool_calls": [{"id": "call_0", "type": "function", "function": {"name": "HassTurnOn", "arguments": "{\"name\": \"lamp\"}"}}]}
    assert sent["messages"][3] == {"role": "tool", "content": json.dumps({"data": {"success": True}}), "tool_call_id": "call_0"}
    lines = _lines(resp)
    assert lines[0]["message"]["thinking"] == "Let me think." and lines[0]["done"] is False
    calls = [l for l in lines if l["message"].get("tool_calls")]
    assert len(calls) == 1 and calls[0]["done"] is False
    assert calls[0]["message"]["tool_calls"] == [{"id": "call_x", "function": {"index": 0, "name": "HassTurnOff", "arguments": {"name": "tv"}}}]
    assert lines[-1]["done"] is True and lines[-1]["prompt_eval_count"] == 40 and lines[-1]["eval_count"] == 9


async def test_generate_maps_to_chat_or_completions(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    async with client:
        streamed = await client.post("/api/generate", json={"model": "llama3", "prompt": "Why?", "system": "Be brief."})
        lines = _lines(streamed)
        assert "".join(l["response"] for l in lines) == "tok0 tok1 tok2 " and lines[-1]["done"] is True and "message" not in lines[-1]
        assert fb.requests[-1]["path"] == "/v1/chat/completions"
        assert fb.requests[-1]["body"]["messages"] == [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Why?"}]
        await client.post("/api/generate", json={"model": "llama3", "prompt": "def f(", "suffix": "return 1", "stream": False})
        assert fb.requests[-1]["path"] == "/v1/completions" and fb.requests[-1]["body"]["suffix"] == "return 1"
        raw = await client.post("/api/generate", json={"model": "llama3", "prompt": "[INST]hi[/INST]", "raw": True, "stream": False})
        assert raw.status_code == 200 and fb.requests[-1]["body"]["prompt"] == "[INST]hi[/INST]" and raw.json()["done"] is True
        refused = await client.post("/api/generate", json={"model": "llama3", "prompt": "x", "raw": True, "system": "s"})
        assert refused.status_code == 400 and refused.json() == {"error": "raw mode does not support template, system, or context"}
        asked = len(fb.requests)
        load = (await client.post("/api/generate", json={"model": "llama3"})).json()
        assert load["done"] is True and load["done_reason"] == "load" and load["response"] == ""
        unload = (await client.post("/api/chat", json={"model": "llama3", "messages": [], "keep_alive": 0})).json()
        assert unload["done_reason"] == "unload" and unload["message"] == {"role": "assistant", "content": ""}
        assert len(fb.requests) == asked  # loading routes nothing


async def test_embed_and_legacy_embeddings(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    async with client:
        embed = await client.post("/api/embed", json={"model": "llama3", "input": ["a"], "dimensions": 2, "truncate": False})
        assert embed.status_code == 200
        body = embed.json()
        assert body["model"] == "llama3" and body["embeddings"] == [[0.1, 0.2]] and body["prompt_eval_count"] == 4 and body["load_duration"] == 0
        assert fb.requests[-1]["path"] == "/v1/embeddings" and fb.requests[-1]["body"] == {"model": "model-a", "input": ["a"], "dimensions": 2}
        assert (await client.post("/api/embeddings", json={"model": "llama3", "prompt": "a"})).json() == {"embedding": [0.1, 0.2]}
        assert (await client.post("/api/embed", json={"model": "llama3", "input": [{"image": "x"}]})).status_code == 400
        assert (await client.post("/api/embed", json={"model": "llama3", "input": []})).json() == {"model": "llama3", "embeddings": []}


async def test_errors_come_in_ollamas_shape(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    chat = {"messages": [{"role": "user", "content": "hi"}]}
    async with client:
        unknown = await client.post("/api/chat", json={**chat, "model": "nope"})
        assert unknown.status_code == 404 and unknown.json() == {"error": "model 'nope' not found"}
        assert (await client.post("/api/chat", json=chat)).json() == {"error": "model is required"}
        assert (await client.post("/api/chat", content=b"")).json() == {"error": "missing request body"}
        assert (await client.post("/api/chat", content=b"{nope")).status_code == 400
        assert (await client.post("/api/chat", content=b"[1, 2]")).json() == {"error": "the request body must be a JSON object"}
        deep = b"[" * 100_000 + b"]" * 100_000
        assert (await client.post("/api/chat", content=deep)).status_code == 400
        too_big = await client.post("/api/chat", content=b"x" * (21 * 1024 * 1024))
        assert too_big.status_code == 413 and "too large" in too_big.json()["error"]
        # the upstream breaks mid-stream: one error line, HTTP 200, as Ollama does
        fb.chunks, fb.break_after_chunks = default_chunks(n=4), 2
        broken = await client.post("/api/chat", json={**chat, "model": "llama3"})
        assert broken.status_code == 200
        lines = _lines(broken)
        assert lines[-1] == {"error": "upstream stream aborted"} and all(not l.get("done") for l in lines)
        fb.break_after_chunks = None
        fb.status = 500
        failed = await client.post("/api/chat", json={**chat, "model": "llama3", "stream": False})
        assert failed.status_code == 502 and set(failed.json()) == {"error"}


async def test_pull_of_a_listed_model_answers_like_ollama_and_management_is_refused(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    async with client:
        present = await client.post("/api/pull", json={"model": "llama3:latest", "stream": False})
        assert present.status_code == 200 and present.json() == {"status": "success"}
        streamed = await client.post("/api/pull", json={"model": "llama3"})
        assert streamed.headers["content-type"] == "application/x-ndjson"
        statuses = [l["status"] for l in _lines(streamed)]
        assert statuses[0] == "pulling manifest" and statuses[1].startswith("pulling ") and statuses[2:] == ["verifying sha256 digest", "writing manifest", "success"]
        assert _lines(streamed)[1]["digest"].startswith("sha256:")
        missing = await client.post("/api/pull", json={"model": "mistral:latest", "stream": False})
        assert missing.status_code == 501 and "'mistral:latest' is not available" in missing.json()["error"]
        for method, path in (("POST", "/api/push"), ("POST", "/api/create"), ("POST", "/api/copy"), ("DELETE", "/api/delete"), ("HEAD", "/api/blobs/sha256:abc"), ("POST", "/api/blobs/sha256:abc")):
            refused = await client.request(method, path, json={"model": "llama3"} if method != "HEAD" else None)
            assert refused.status_code == 501, path
            if method != "HEAD":
                assert "not available" in refused.json()["error"]
    assert not any(r.get("path", "").startswith("/api/") for r in fb.requests)  # nothing reached a server


async def test_without_authentication_requests_run_as_the_acting_identity(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    user = await _user(admin_client, allowed_models=["llama3"], rate_limit_rpm=2)
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, auth_mode="none", allow_cidrs=["127.0.0.1"], acting_kind="user", acting_user_id=user["id"])
    chat = {"messages": [{"role": "user", "content": "hi"}], "stream": False}
    async with httpx.AsyncClient(base_url=client.base_url, timeout=10) as anonymous:
        assert [m["name"] for m in (await anonymous.get("/api/tags")).json()["models"]] == ["llama3:latest"]  # the user's ACL
        assert (await anonymous.post("/api/chat", json={**chat, "model": "llama3"})).status_code == 200
        forbidden = await anonymous.post("/api/chat", json={**chat, "model": "qwen3:4b"})
        assert forbidden.status_code == 403 and "not permitted" in forbidden.json()["error"]
        limited = await anonymous.post("/api/chat", json={**chat, "model": "llama3"})
        assert limited.status_code == 429 and limited.headers["retry-after"] and "Rate limit" in limited.json()["error"]
        # a key the client still sends is checked like on /v1
        assert (await anonymous.get("/api/tags", headers={"Authorization": "Bearer rmt-sk-nope"})).status_code == 401
    logs = await _logs(app)
    assert [log.user_id for log in logs] == [user["id"]] and logs[0].api_key_id is None and logs[0].source == "ollama"
    await client.aclose()


async def test_a_client_that_hangs_up_leaves_the_queue_as_499(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, key, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    await client.aclose()
    fb.ttfb = 2.0
    port = int(str(client.base_url).rsplit(":", 1)[1].rstrip("/"))
    body = json.dumps({"model": "llama3", "messages": [{"role": "user", "content": "hi"}]}).encode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"POST /api/chat HTTP/1.1\r\nhost: x\r\ncontent-type: application/json\r\nauthorization: Bearer " + key["raw_key"].encode()
        + b"\r\ncontent-length: " + str(len(body)).encode() + b"\r\n\r\n" + body
    )
    await writer.drain()
    await asyncio.sleep(0.3)
    writer.close()
    async with asyncio.timeout(5):
        while not [log for log in await _logs(app) if log.status_code == 499]:
            await asyncio.sleep(0.05)


async def _raw(port: int, data: bytes = b"", source: str = "127.0.0.1"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port, local_addr=(source, 0))
    if data:
        writer.write(data)
        await writer.drain()
    return reader, writer


async def _closed(reader: asyncio.StreamReader, timeout: float = 3.0) -> bytes:
    """What the server sent before closing the connection (fails if it is still open after `timeout`)."""
    return await asyncio.wait_for(reader.read(), timeout)


async def test_sockets_that_send_nothing_are_closed_and_never_lock_out_a_client(app, admin_client, make_backend, make_route, make_api_key, fake_transport, monkeypatch):
    """An empty allow-list in API-key mode: anyone can connect. Idle connections without a request must not hold the
    listener (uvicorn counted them against max_connections and kept them open until a first request)."""
    from app.services.emulation import listeners

    monkeypatch.setattr(listeners, "HEAD_TIMEOUT_SECONDS", 0.5, raising=False)
    client, _, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, options={"max_connections": 4})
    port = client.base_url.port
    idle = [await _raw(port) for _ in range(3)]  # all one address may hold of 4
    for reader, _ in idle:
        assert await _closed(reader) == b""  # closed by RMT, nothing answered
    async with client:
        assert (await client.get("/api/tags")).status_code == 200
    # a request head sent too slowly is cut the same way; one that arrives in time is served
    reader, writer = await _raw(port, b"GET /api/tags HTTP/1.1\r\nHost: x\r\n")
    assert await _closed(reader) == b""
    writer.close()


async def test_connections_are_capped_per_address_and_in_total(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, _, key, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, options={"max_connections": 3, "max_connections_per_address": 2})
    port = client.base_url.port
    held = [await _raw(port) for _ in range(2)]
    reader, _ = await _raw(port)  # a third from the same address: a fixed 503 at accept, nothing read
    assert (await _closed(reader)).startswith(b"HTTP/1.1 503 ")
    headers = {"Authorization": f"Bearer {key['raw_key']}"}
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(local_address="127.0.0.2"), headers=headers, timeout=5) as other:
        assert (await other.get(f"http://127.0.0.1:{port}/api/tags")).status_code == 200  # another address is still served
    held.append(await _raw(port, source="127.0.0.2"))
    reader, _ = await _raw(port, source="127.0.0.3")  # the total cap
    assert (await _closed(reader)).startswith(b"HTTP/1.1 503 ")
    status = next(e for e in (await admin_client.get("/api/admin/emulations")).json()["emulations"] if e["kind"] == "ollama")["status"][0]
    assert status["last_rejected"]["reason"] == "too many connections"
    for _, writer in held:
        writer.close()
    # one address never takes every slot, whatever the per-address setting: another address always finds one
    assert (await _put(admin_client, "ollama", options={"max_connections": 3, "max_connections_per_address": 8})).status_code == 200
    async with asyncio.timeout(5):
        while app.state.emulations.running["ollama"].server.active_connections:
            await asyncio.sleep(0.02)
    held = [await _raw(port) for _ in range(2)]
    reader, _ = await _raw(port)
    assert (await _closed(reader)).startswith(b"HTTP/1.1 503 ")
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(local_address="127.0.0.2"), headers=headers, timeout=5) as other:
        assert (await other.get(f"http://127.0.0.1:{port}/api/tags")).status_code == 200
    for _, writer in held:
        writer.close()
    await client.aclose()


async def test_a_request_without_a_key_is_refused_before_its_body_is_read(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, _, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    port = client.base_url.port
    for path in ("/api/chat", "/api/generate", "/api/embed", "/api/embeddings", "/api/show", "/api/pull"):
        head = f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: 10000000\r\n\r\n".encode()
        reader, writer = await _raw(port, head + b'{"model": "llama3", ')  # the rest of the 10 MB never comes
        answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        assert answer.startswith(b"HTTP/1.1 401 "), (path, answer)
        writer.close()
    await client.aclose()


async def test_a_peer_removed_from_the_allow_list_loses_its_running_stream(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, allow_cidrs=["127.0.0.1"])
    fb.chunks, fb.chunk_delay = default_chunks(n=40), 0.1  # four seconds of tokens
    lines: list[dict] = []
    async with client:
        try:
            async with client.stream("POST", "/api/chat", json={"model": "llama3", "messages": [{"role": "user", "content": "hi"}]}) as resp:
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line.strip():
                        lines.append(json.loads(line))
                    if len(lines) == 2:
                        assert (await _put(admin_client, "ollama", allow_cidrs=["10.9.9.9"])).status_code == 200
        except (httpx.RemoteProtocolError, httpx.ReadError):
            pass  # the connection was closed mid-answer
        assert len(lines) < 10 and not any(line.get("done") for line in lines)
        assert (await client.get("/api/tags")).status_code == 403


async def test_a_refusal_never_names_the_acting_identity_to_a_client_without_a_key(app, admin_client, make_backend, make_route, make_api_key, fake_transport, caplog):
    """Quota and rate-limit texts of /v1 name the account ("for user 'x'"); /v1 shows them only to the key's holder,
    but an allow-listed peer without a key must not learn whose account the emulation runs as. The log names it by
    id only ("user #7", "key #3"), with the reason's code."""
    import logging

    caplog.set_level(logging.INFO)
    owner = await _user(admin_client, "owner-acct-q4", rate_limit_rpm=1)
    user = await _user(admin_client, "ops-acct-x7", rate_limit_rpm=1)
    key = await make_api_key("kitchen-key-z9", user_id=owner["id"])
    chat = {"model": "llama3", "messages": [{"role": "user", "content": "hi"}], "stream": False}
    client, _, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, auth_mode="none", allow_cidrs=["127.0.0.1"], acting_kind="user", acting_user_id=user["id"])
    texts = []
    async with httpx.AsyncClient(base_url=client.base_url, timeout=10) as anonymous:
        assert (await anonymous.post("/api/chat", json=chat)).status_code == 200
        texts.append(await anonymous.post("/api/chat", json=chat))  # the user's own rate limit
        assert (await _put(admin_client, "ollama", acting_kind="key", acting_api_key_id=key["id"])).status_code == 200
        assert (await anonymous.post("/api/chat", json=chat)).status_code == 200
        texts.append(await anonymous.post("/api/chat", json=chat))  # the key's owner's rate limit
    for resp in texts:
        assert resp.status_code == 429 and resp.headers["retry-after"] and "Rate limit" in resp.json()["error"]
        assert not any(name in resp.text for name in ("ops-acct-x7", "owner-acct-q4", "kitchen-key-z9")), resp.text
    logged = " ".join(r.getMessage() for r in caplog.records if r.name == "rmt.emulation")
    assert not any(name in logged for name in ("ops-acct-x7", "owner-acct-q4", "kitchen-key-z9")), logged
    assert f"refused for user #{user['id']}, the identity it acts as: rate_limit_exceeded" in logged
    assert f"refused for key #{key['id']}, the identity it acts as: rate_limit_exceeded" in logged
    await client.aclose()


async def test_refused_requests_are_shown_on_the_card_with_their_reason_and_never_a_key(app, admin_client, make_backend, make_route, make_api_key, fake_transport, caplog, monkeypatch):
    """Home Assistant says only "Unexpected error" for a 401: the card tells the admin what RMT refused, when and why
    (a missing or invalid key, a model the key may not use, a download of a model it is not offered), never a key.
    The log gets the status, the code and the key by id: the card's reason may name the key."""
    import logging

    from app.services.emulation import manager as manager_module

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(manager_module, "REJECT_LOG_SECONDS", 0.0)  # every refusal logged, not one a minute per address
    client, _, key, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    kitchen = await make_api_key("kitchen", allowed_models=["llama3"])
    wrong = "rmt-sk-wrong-0123456789abcdef"
    as_kitchen = {"Authorization": f"Bearer {kitchen['raw_key']}"}
    chat = {"messages": [{"role": "user", "content": "hi"}], "stream": False}
    cards: list[str] = []

    async def last_rejected() -> dict:
        listing = (await admin_client.get("/api/admin/emulations")).text
        cards.append(listing)
        return next(e for e in json.loads(listing)["emulations"] if e["kind"] == "ollama")["status"][0]["last_rejected"]

    async with httpx.AsyncClient(base_url=client.base_url, timeout=10) as other:
        assert (await other.get("/api/tags")).status_code == 401
        refused = await last_rejected()
        assert refused["ip"] == "127.0.0.1" and refused["status"] == 401 and refused["code"] == "missing_api_key"
        assert refused["reason"].startswith("Missing API key") and refused["at"] > 0
        assert (await other.post("/api/chat", json={**chat, "model": "llama3"}, headers={"Authorization": f"Bearer {wrong}"})).status_code == 401
        refused = await last_rejected()
        assert refused["status"] == 401 and refused["code"] == "invalid_api_key" and refused["reason"] == "Invalid or revoked API key."
        assert (await other.post("/api/chat", json={**chat, "model": "qwen3:4b"}, headers=as_kitchen)).status_code == 403
        refused = await last_rejected()
        assert refused["status"] == 403 and refused["code"] == "model_not_permitted" and "'qwen3:4b'" in refused["reason"]
        # Home Assistant downloads a model it suggested itself; RMT refuses (HA: "Model downloading failed")
        assert (await other.post("/api/pull", json={"model": "mistral:latest", "stream": False}, headers=as_kitchen)).status_code == 403
        assert (await last_rejected())["code"] == "model_not_permitted"
        assert (await client.post("/api/pull", json={"model": "mistral:latest", "stream": False})).status_code == 501
        refused = await last_rejected()
        assert refused["status"] == 501 and refused["code"] == "model_not_offered" and "'mistral:latest'" in refused["reason"]
        assert (await other.post("/api/chat", json={**chat, "model": "llama3"}, headers=as_kitchen)).status_code == 200
        assert (await last_rejected())["code"] == "model_not_offered"  # an answered request changes nothing
    assert not any(secret in text for text in cards for secret in (key["raw_key"], kitchen["raw_key"], wrong, wrong[7:]))
    assert "the API key 'kitchen'" in cards[2]  # the card names the key, for the admin
    logged = [r.getMessage() for r in caplog.records if r.name == "rmt.emulation" and " emulation refused " in r.getMessage()]
    assert logged == [f"Ollama API emulation refused 127.0.0.1: HTTP {line}" for line in (
        "401, missing_api_key", "401, invalid_api_key", f"403, model_not_permitted, key #{kitchen['id']}",
        f"403, model_not_permitted, key #{kitchen['id']}", f"501, model_not_offered, key #{key['id']}",
    )]
    # the metric keeps counting connections refused at accept only
    assert not [s for m in app.state.metrics.registry.collect() for s in m.samples if s.name == "rmt_emulation_rejected_total" and s.value]
    await client.aclose()


async def test_a_refusal_of_the_acting_identity_is_shown_to_the_admin_in_full(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    user = await _user(admin_client, "kitchen-acct", rate_limit_rpm=1)
    client, _, _, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport, auth_mode="none", allow_cidrs=["127.0.0.1"], acting_kind="user", acting_user_id=user["id"])
    chat = {"model": "llama3", "messages": [{"role": "user", "content": "hi"}], "stream": False}
    async with httpx.AsyncClient(base_url=client.base_url, timeout=10) as anonymous:
        assert (await anonymous.post("/api/chat", json=chat)).status_code == 200
        limited = await anonymous.post("/api/chat", json=chat)
    assert limited.status_code == 429 and "kitchen-acct" not in limited.text  # the client is never told whose account
    card = next(e for e in (await admin_client.get("/api/admin/emulations")).json()["emulations"] if e["kind"] == "ollama")
    refused = card["status"][0]["last_rejected"]
    assert refused["status"] == 429 and refused["code"] == "rate_limit_exceeded" and "kitchen-acct" in refused["reason"]  # the admin is
    await client.aclose()


async def test_the_card_previews_the_chat_models_a_key_or_user_gets(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    """What Home Assistant's model list will hold, before it connects: the chat models /api/tags gives that key or
    user, named as listed. Read only: no use counted, nothing remembered about the key."""
    client, _, key, _ = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    kitchen = await make_api_key("kitchen", allowed_models=["llama3"])
    nothing = await make_api_key("nothing", allowed_models=["not-served"])
    user = await _user(admin_client, allowed_models=["qwen3:4b"])

    async def visible(**params) -> httpx.Response:
        return await admin_client.get("/api/admin/emulations/ollama/visible", params=params)

    seen = (await visible(api_key_id=kitchen["id"])).json()
    assert seen == {"identity": "the API key 'kitchen'", "refused": None, "models": {"chat": ["llama3:latest"]}}
    async with client:
        listed = (await client.get("/api/tags", headers={"Authorization": f"Bearer {kitchen['raw_key']}"})).json()["models"]
        assert seen["models"]["chat"] == [m["name"] for m in listed]
        everything = [m["name"] for m in (await client.get("/api/tags")).json()["models"]]
    assert (await visible(api_key_id=key["id"])).json()["models"]["chat"] == everything
    assert (await visible(user_id=user["id"])).json() == {"identity": "the user 'homeassistant'", "refused": None, "models": {"chat": ["qwen3:4b"]}}
    assert (await visible(api_key_id=nothing["id"])).json()["models"] == {"chat": []}
    # an identity every request would refuse says so
    assert (await admin_client.patch(f"/api/admin/keys/{kitchen['id']}", json={"is_active": False})).status_code == 200
    assert (await visible(api_key_id=kitchen["id"])).json()["refused"] == "The API key 'kitchen' is paused or revoked."
    assert (await admin_client.patch(f"/api/admin/users/{user['id']}", json={"is_active": False})).status_code == 200
    assert "disabled" in (await visible(user_id=user["id"])).json()["refused"]
    # one identity, an existing one, for an emulation that has a preview
    assert (await visible()).status_code == 422
    assert (await visible(user_id=user["id"], api_key_id=key["id"])).status_code == 422
    assert (await visible(api_key_id=9999)).status_code == 404 and (await visible(user_id=9999)).status_code == 404
    assert (await admin_client.get("/api/admin/emulations/nope/visible", params={"user_id": user["id"]})).status_code == 404
    keys = {k["name"]: k for k in (await admin_client.get("/api/admin/keys")).json()}
    assert keys["nothing"]["uses_count"] == 0 and keys["nothing"]["last_used_at"] is None and keys["nothing"]["last_ip"] is None
