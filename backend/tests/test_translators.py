"""Native provider translators (no LiteLLM): request mapping, response mapping, streaming state machines and the
end-to-end path through the fake Anthropic / Gemini / legacy-Ollama upstreams."""
from __future__ import annotations

import json

import pytest

from app.services import translators as t
from tests.fakes import FakeBackend, anthropic_chunks, gemini_chunks, ollama_ndjson


def _chunks(raw: bytes) -> list[dict | str]:
    out: list[dict | str] = []
    for block in raw.split(b"\n\n"):
        block = block.strip()
        if not block:
            continue
        assert block.startswith(b"data: "), block
        data = block[6:]
        out.append("[DONE]" if data == b"[DONE]" else json.loads(data))
    return out


def _text(chunks) -> str:
    return "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if isinstance(c, dict) and c.get("choices"))


# ------------------------------------------------------------------ dependency hygiene
def test_litellm_is_gone():
    import importlib.util
    from pathlib import Path

    assert importlib.util.find_spec("litellm") is None
    root = Path(__file__).resolve().parents[1]
    assert "litellm" not in (root / "pyproject.toml").read_text()
    assert 'name = "litellm"' not in (root / "uv.lock").read_text()
    for py in (root / "app").rglob("*.py"):
        assert "litellm" not in py.read_text().lower(), py


# ------------------------------------------------------------------ anthropic
def test_anthropic_request_mapping_messages_tools_and_images():
    payload = {
        "messages": [
            {"role": "system", "content": "be terse"},
            {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "weather", "arguments": "{\"city\": \"Oslo\"}"}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "12C"},
        ],
        "temperature": 0.2,
        "stop": ["END"],
        "max_tokens": 50,
        "tools": [{"type": "function", "function": {"name": "weather", "description": "w", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}],
        "tool_choice": {"type": "function", "function": {"name": "weather"}},
        "user": "u1",
    }
    path, body = t.anthropic_request("chat", payload, "claude-sonnet-4-5", True)
    assert path == "/v1/messages" and body["model"] == "claude-sonnet-4-5" and body["stream"] is True
    assert body["system"] == "be terse" and body["max_tokens"] == 50 and body["temperature"] == 0.2 and body["stop_sequences"] == ["END"]
    assert body["messages"][0] == {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}]}
    assert body["messages"][1] == {"role": "assistant", "content": [{"type": "tool_use", "id": "call_1", "name": "weather", "input": {"city": "Oslo"}}]}
    assert body["messages"][2] == {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "12C"}]}
    assert body["tools"][0]["input_schema"]["properties"]["city"]["type"] == "string"
    assert body["tool_choice"] == {"type": "tool", "name": "weather"} and body["metadata"] == {"user_id": "u1"}
    _, completion = t.anthropic_request("completions", {"prompt": "Say hi"}, "claude", False)
    assert completion["messages"] == [{"role": "user", "content": "Say hi"}] and completion["max_tokens"] == t.DEFAULT_MAX_TOKENS
    with pytest.raises(t.TranslationError):
        t.anthropic_request("embeddings", {"input": "x"}, "claude", False)


def test_anthropic_response_and_stream():
    data = {"id": "msg_1", "content": [{"type": "text", "text": "Hi "}, {"type": "tool_use", "id": "toolu_1", "name": "weather", "input": {"city": "Oslo"}}], "stop_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 9}}
    out = t.anthropic_response("chat", data, "public-claude")
    assert out["object"] == "chat.completion" and out["model"] == "public-claude" and out["id"] == "msg_1"
    assert out["choices"][0]["finish_reason"] == "tool_calls" and out["choices"][0]["message"]["content"] == "Hi "
    assert out["choices"][0]["message"]["tool_calls"][0]["function"] == {"name": "weather", "arguments": '{"city":"Oslo"}'}
    assert out["usage"] == {"prompt_tokens": 3, "completion_tokens": 9, "total_tokens": 12}
    assert t.anthropic_response("completions", data, "p")["choices"][0]["text"] == "Hi "

    machine = t.AnthropicStream("public-claude", "chat")
    raw = b"".join(anthropic_chunks(("Hel", "lo"), tool_call={"name": "weather", "input": {"city": "Oslo"}}))
    out_bytes = b""
    for i in range(0, len(raw), 7):  # feed in awkward pieces to exercise the incremental SSE parser
        out_bytes += b"".join(machine.feed(raw[i : i + 7]))
    out_bytes += b"".join(machine.finish())
    chunks = _chunks(out_bytes)
    assert chunks[-1] == "[DONE]" and chunks[0]["choices"][0]["delta"]["role"] == "assistant"
    assert _text(chunks) == "Hello"
    tool_chunks = [c for c in chunks if isinstance(c, dict) and c.get("choices") and "tool_calls" in c["choices"][0]["delta"]]
    assert tool_chunks[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "weather"
    assert "".join(tc["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for tc in tool_chunks) == '{"city": "Oslo"}'
    finish = [c for c in chunks if isinstance(c, dict) and c.get("choices") and c["choices"][0]["finish_reason"]]
    assert finish[-1]["choices"][0]["finish_reason"] == "tool_calls"
    usage = [c for c in chunks if isinstance(c, dict) and c.get("usage")]
    assert usage[-1]["usage"] == {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
    assert all(c["model"] == "public-claude" for c in chunks if isinstance(c, dict))


# ------------------------------------------------------------------ gemini
def test_gemini_request_and_response_mapping():
    payload = {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "tool_calls": [{"id": "call_9", "function": {"name": "lookup", "arguments": "{\"q\": 1}"}}]},
            {"role": "tool", "tool_call_id": "call_9", "content": "{\"answer\": 42}"},
        ],
        "max_tokens": 20, "top_p": 0.9, "stop": "X", "n": 1,
        "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
        "tool_choice": "required",
        "response_format": {"type": "json_object"},
    }
    path, body = t.gemini_request("chat", payload, "models/gemini-2.0-flash", True)
    assert path == "/v1beta/models/gemini-2.0-flash:streamGenerateContent?alt=sse"
    assert body["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert body["contents"][0] == {"role": "user", "parts": [{"text": "hi"}]}
    assert body["contents"][1] == {"role": "model", "parts": [{"functionCall": {"name": "lookup", "args": {"q": 1}}}]}
    assert body["contents"][2] == {"role": "user", "parts": [{"functionResponse": {"name": "lookup", "response": {"answer": 42}}}]}
    assert body["generationConfig"] == {"topP": 0.9, "maxOutputTokens": 20, "candidateCount": 1, "stopSequences": ["X"], "responseMimeType": "application/json"}
    assert body["tools"] == [{"functionDeclarations": [{"name": "lookup", "description": "", "parameters": {"type": "object"}}]}]
    assert body["toolConfig"] == {"functionCallingConfig": {"mode": "ANY"}}
    path, body = t.gemini_request("embeddings", {"input": ["a", "b"]}, "text-embedding-004", False)
    assert path == "/v1beta/models/text-embedding-004:batchEmbedContents" and len(body["requests"]) == 2

    data = {"candidates": [{"content": {"parts": [{"text": "yo"}, {"functionCall": {"name": "lookup", "args": {"q": 1}}}]}, "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3}}
    out = t.gemini_response("chat", data, "g")
    assert out["choices"][0]["message"]["content"] == "yo" and out["choices"][0]["finish_reason"] == "tool_calls"
    assert out["choices"][0]["message"]["tool_calls"][0]["function"] == {"name": "lookup", "arguments": '{"q":1}'}
    assert out["usage"]["total_tokens"] == 5
    blocked = t.gemini_response("chat", {"promptFeedback": {"blockReason": "SAFETY"}}, "g")
    assert blocked["choices"][0]["finish_reason"] == "content_filter"
    emb = t.gemini_response("embeddings", {"embeddings": [{"values": [1.0, 2.0]}]}, "e")
    assert emb["data"][0]["embedding"] == [1.0, 2.0]

    machine = t.GeminiStream("g", "chat")
    chunks = _chunks(b"".join(machine.feed(b"".join(gemini_chunks(("Hel", "lo"))))) + b"".join(machine.finish()))
    assert _text(chunks) == "Hello" and chunks[-1] == "[DONE]"
    assert [c for c in chunks if isinstance(c, dict) and c.get("usage")][-1]["usage"]["prompt_tokens"] == 7
    assert any(isinstance(c, dict) and c.get("choices") and c["choices"][0]["finish_reason"] == "stop" for c in chunks)


# ------------------------------------------------------------------ ollama native
def test_ollama_native_request_response_and_stream():
    payload = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 8, "temperature": 0.1, "stop": "Z", "keep_alive": "5m", "tools": [{"type": "function", "function": {"name": "f"}}]}
    path, body = t.ollama_request("chat", payload, "llama3:8b", True)
    assert path == "/api/chat" and body["options"] == {"temperature": 0.1, "num_predict": 8, "stop": ["Z"]} and body["keep_alive"] == "5m" and body["tools"]
    assert t.ollama_request("completions", {"prompt": "p"}, "m", False) == ("/api/generate", {"model": "m", "stream": False, "prompt": "p"})
    assert t.ollama_request("embeddings", {"input": "x"}, "m", False) == ("/api/embed", {"model": "m", "input": ["x"]})
    out = t.ollama_response("chat", {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]}, "done": True, "prompt_eval_count": 1, "eval_count": 2}, "m")
    assert out["choices"][0]["finish_reason"] == "tool_calls" and out["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == '{"a":1}'
    assert t.ollama_response("embeddings", {"embeddings": [[0.1]], "prompt_eval_count": 2}, "m")["usage"]["prompt_tokens"] == 2
    machine = t.OllamaStream("m", "chat")
    chunks = _chunks(b"".join(machine.feed(b"".join(ollama_ndjson(("Hel", "lo"))))) + b"".join(machine.finish()))
    assert _text(chunks) == "Hello" and chunks[-1] == "[DONE]"
    assert [c for c in chunks if isinstance(c, dict) and c.get("usage")][-1]["usage"] == {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}


def test_token_estimates_and_content_helpers():
    assert t.estimate_tokens("") == 0 and t.estimate_tokens("abcd") == 1 and t.estimate_tokens("a" * 40) == 10
    assert t.estimate_prompt_tokens("chat", {"messages": [{"role": "user", "content": "a" * 40}]}) == 13
    assert t.extract_delta_text({"choices": [{"delta": {"content": "x"}}]}) == "x" and t.extract_delta_text({"choices": [{"text": "y"}]}) == "y"
    assert t.extract_response_text("chat", {"choices": [{"message": {"content": "done"}}]}) == "done"
    assert json.loads(t.request_content_summary("chat", {"messages": [{"role": "user", "content": "q"}]})) == [{"role": "user", "content": "q"}]


# ------------------------------------------------------------------ end to end through the fake upstreams
async def _ready(make_backend, set_online, name: str, provider: str, host: str):
    backend = await make_backend(name, provider_type=provider, base_url=f"https://{host}", api_key="sk-upstream")
    await set_online(backend["id"])
    return backend


async def test_anthropic_end_to_end_stream_and_json(client, make_backend, make_api_key, fake_transport, set_online, auth_header):
    fb = fake_transport.add(FakeBackend("api.anthropic.test", kind="anthropic"))
    backend = await _ready(make_backend, set_online, "claude", "anthropic", "api.anthropic.test")
    assert backend["discovered_models"] == ["claude-sonnet-4-5"]
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}], "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    chunks = _chunks(resp.content)
    assert _text(chunks) == "Hello" and chunks[-1] == "[DONE]"
    sent = fb.requests[-1]
    assert sent["path"] == "/v1/messages" and sent["body"]["stream"] is True and sent["headers"]["x-api-key"] == "sk-upstream"
    assert sent["headers"]["anthropic-version"] == "2023-06-01" and "authorization" not in sent["headers"]
    plain = await client.post("/v1/chat/completions", json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]}, headers=auth_header(key["raw_key"]))
    assert plain.status_code == 200
    body = plain.json()
    assert body["choices"][0]["message"]["content"].startswith("claude says hi") and body["model"] == "claude-sonnet-4-5"
    assert body["usage"] == {"prompt_tokens": 9, "completion_tokens": 6, "total_tokens": 15}
    emb = await client.post("/v1/embeddings", json={"model": "claude-sonnet-4-5", "input": "x"}, headers=auth_header(key["raw_key"]))
    assert emb.status_code == 400 and "embeddings" in emb.text


async def test_gemini_end_to_end(client, make_backend, make_api_key, fake_transport, set_online, auth_header):
    fb = fake_transport.add(FakeBackend("gemini.test", kind="gemini"))
    backend = await _ready(make_backend, set_online, "gemini", "gemini", "gemini.test")
    assert backend["discovered_models"] == ["gemini-2.0-flash", "text-embedding-004"]
    key = await make_api_key()
    plain = await client.post("/v1/chat/completions", json={"model": "gemini-2.0-flash", "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]}, headers=auth_header(key["raw_key"]))
    assert plain.status_code == 200 and plain.json()["choices"][0]["message"]["content"].startswith("gemini says hi")
    sent = fb.requests[-1]
    assert sent["path"] == "/v1beta/models/gemini-2.0-flash:generateContent" and sent["headers"]["x-goog-api-key"] == "sk-upstream"
    assert sent["body"]["systemInstruction"] == {"parts": [{"text": "s"}]}
    stream = await client.post("/v1/chat/completions", json={"model": "gemini-2.0-flash", "messages": [{"role": "user", "content": "hi"}], "stream": True}, headers=auth_header(key["raw_key"]))
    assert stream.status_code == 200 and _text(_chunks(stream.content)) == "Hello"
    assert fb.requests[-1]["path"].endswith(":streamGenerateContent")  # (?alt=sse travels in the query string)
    emb = await client.post("/v1/embeddings", json={"model": "text-embedding-004", "input": ["a", "b"]}, headers=auth_header(key["raw_key"]))
    assert emb.status_code == 200 and len(emb.json()["data"]) == 2 and emb.json()["data"][1]["embedding"] == [0.1, 0.2, 0.3]


async def test_legacy_ollama_falls_back_to_native_api(client, make_backend, make_api_key, fake_transport, set_online, auth_header):
    fb = fake_transport.add(FakeBackend("old-ollama.local", kind="ollama_legacy"))
    backend = await make_backend("old-ollama", provider_type="ollama", base_url="http://old-ollama.local:11434")
    await set_online(backend["id"])
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json={"model": "llama3:8b", "messages": [{"role": "user", "content": "hi"}], "stream": True}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and _text(_chunks(resp.content)) == "Hello"
    assert [r["path"] for r in fb.requests[-2:]] == ["/v1/chat/completions", "/api/chat"]
    plain = await client.post("/v1/completions", json={"model": "llama3:8b", "prompt": "p"}, headers=auth_header(key["raw_key"]))
    assert plain.status_code == 200 and plain.json()["choices"][0]["text"].startswith("ollama generate") and plain.json()["usage"]["total_tokens"] == 7
    emb = await client.post("/v1/embeddings", json={"model": "llama3:8b", "input": ["a"]}, headers=auth_header(key["raw_key"]))
    assert emb.status_code == 200 and emb.json()["data"][0]["embedding"] == [0.5, 0.5]
