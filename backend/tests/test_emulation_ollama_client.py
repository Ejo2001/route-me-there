"""The Ollama emulation through the official ollama-python client, pinned at the version Home Assistant 2026.12.2
pins (ollama==0.6.2, a dev dependency only), and a replay of exactly what Home Assistant's Ollama integration does:
its model check (`config_flow.py` L278-333) and its chat call (`entity.py` `_async_handle_chat_log`), read the way
its `_transform_stream` reads it."""
from __future__ import annotations

import ollama
import pytest

from tests.fakes import sse
from tests.test_emulation_ollama import _setup


async def _client(admin_client, make_backend, make_route, make_api_key, fake_transport):
    http, fb, key, backend = await _setup(admin_client, make_backend, make_route, make_api_key, fake_transport)
    await http.aclose()
    return ollama.AsyncClient(host=str(http.base_url).rstrip("/"), headers={"Authorization": f"Bearer {key['raw_key']}"}), fb


async def test_the_official_client_speaks_to_the_emulation(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb = await _client(admin_client, make_backend, make_route, make_api_key, fake_transport)
    listed = await client.list()
    assert [m.model for m in listed.models] == ["llama3:latest", "model-a:latest", "model-b:latest", "qwen3:4b"]
    shown = await client.show("llama3:latest")
    assert shown.capabilities == ["completion", "tools", "embedding"] and shown.modelinfo == {}
    assert (await client.ps()).models == []

    answer = await client.chat(model="llama3:latest", messages=[{"role": "user", "content": "hi"}])
    assert answer.message.role == "assistant" and answer.message.content == "hello from box.local" and answer.done
    parts = [part async for part in await client.chat(model="llama3", messages=[{"role": "user", "content": "hi"}], stream=True)]
    assert "".join(p.message.content or "" for p in parts) == "tok0 tok1 tok2 " and parts[-1].done and parts[-1].done_reason == "stop"
    generated = await client.generate(model="llama3", prompt="Why?")
    assert generated.response == "hello from box.local" and generated.done
    assert (await client.embed(model="llama3", input="a")).embeddings == [[0.1, 0.2]]
    assert (await client.embeddings(model="llama3", prompt="a")).embedding == [0.1, 0.2]

    assert (await client.pull("llama3:latest")).status == "success"  # already "there": nothing is done
    streamed = [p.status async for p in await client.pull("qwen3:4b", stream=True)]
    assert streamed[0] == "pulling manifest" and streamed[-1] == "success"
    with pytest.raises(ollama.ResponseError) as missing:
        await client.pull("mistral:latest")
    assert missing.value.status_code == 501 and "not available" in missing.value.error
    with pytest.raises(ollama.ResponseError) as unknown:
        await client.chat(model="mistral", messages=[{"role": "user", "content": "hi"}])
    assert unknown.value.status_code == 404 and unknown.value.error == "model 'mistral' not found"
    with pytest.raises(ollama.ResponseError) as deleted:
        await client.delete("llama3")
    assert deleted.value.status_code == 501


async def test_home_assistants_model_check_finds_every_listed_model(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    """config_flow.py: `downloaded = {m["model"] for m in list()["models"]}`; its built-in choices are offered as
    f"{m}:latest"; `if model not in downloaded: pull(model)` (any exception aborts with download_failed)."""
    client, _ = await _client(admin_client, make_backend, make_route, make_api_key, fake_transport)
    response = await client.list()
    downloaded = {model_info["model"] for model_info in response.get("models", [])}
    assert {"llama3:latest", "qwen3:4b"} <= downloaded
    # the built-in list offers "llama3:latest" for the bare name: an exact match, so no pull
    assert f"{'llama3'}:latest" in downloaded
    # a hand-typed bare name misses the set: Home Assistant pulls it, and the pull of a name RMT serves succeeds
    assert "llama3" not in downloaded
    assert (await client.pull("llama3")).status == "success"


async def test_home_assistants_chat_call_and_stream_reading(app, admin_client, make_backend, make_route, make_api_key, fake_transport):
    client, fb = await _client(admin_client, make_backend, make_route, make_api_key, fake_transport)
    fb.chunks = [
        sse({"choices": [{"index": 0, "delta": {"reasoning_content": "The user wants light."}}]}),
        sse({"choices": [{"index": 0, "delta": {"content": "Turning it on."}}]}),
        sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "HassTurnOn", "arguments": "{\"name\": \"lamp\"}"}}]}}]}),
        sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        b"data: [DONE]\n\n",
    ]
    tools = [{"type": "function", "function": {"name": "HassTurnOn", "description": "Turns on a device", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}}]
    # entity.py: the call Home Assistant makes (model as picked from the list)
    stream = await client.chat(
        model="llama3:latest",
        messages=[ollama.Message(role="system", content="You are a voice assistant."), ollama.Message(role="user", content="Turn on the lamp")],
        tools=tools, stream=True, keep_alive=-1, options={"num_ctx": 8192.0}, think=False, format=None,
    )
    contents, thinking, tool_inputs = [], [], []
    async for response in stream:  # _transform_stream
        response_message = response["message"]
        if (tool_calls := response_message.get("tool_calls")) is not None:
            tool_inputs += [(call["function"]["name"], {k: v for k, v in call["function"]["arguments"].items()}) for call in tool_calls]
        if (content := response_message.get("content")) is not None:
            contents.append(content)
        if (thought := response_message.get("thinking")) is not None:
            thinking.append(thought)
    assert "".join(contents) == "Turning it on." and "".join(thinking) == "The user wants light."
    assert tool_inputs == [("HassTurnOn", {"name": "lamp"})]
    sent = fb.requests[-1]["body"]
    assert sent["model"] == "model-a" and sent["tools"][0]["function"]["name"] == "HassTurnOn"
    assert "num_ctx" not in sent and "keep_alive" not in sent and "options" not in sent

    # the tool result goes back the way Home Assistant sends it: role tool, no id, no tool_name
    await client.chat(
        model="llama3:latest",
        messages=[
            {"role": "user", "content": "Turn on the lamp"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "HassTurnOn", "arguments": {"name": "lamp"}}}]},
            {"role": "tool", "content": "{\"data\": {\"success\": true}}"},
        ],
        tools=tools, stream=False, keep_alive=-1, options={"num_ctx": 8192.0},
    )
    sent = fb.requests[-1]["body"]["messages"]
    assert sent[1]["tool_calls"][0]["id"] == sent[2]["tool_call_id"] == "call_0"
