"""Exact token counts for streamed responses: RMT asks the upstream for usage, reads whatever form it reports it
in, and falls back to a clean positive estimate."""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from app.db.models import RequestLog
from app.services import translators as t
from app.services.router_engine import _inspect_sse_line
from tests.fakes import FakeBackend, default_chunks, sse

CHAT = {"model": "model-a", "messages": [{"role": "user", "content": "Hello there"}], "stream": True}


def _delta(text: str, **extra) -> bytes:
    return sse({"id": "c1", "object": "chat.completion.chunk", "model": "model-a", "choices": [{"index": 0, "delta": {"content": text}}], **extra})


async def _stream(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header, body=CHAT, **fake):
    fb = fake_transport.add(FakeBackend("a.local", **fake))
    await set_online((await make_backend("a", base_url="http://a.local:8080"))["id"])
    key = await make_api_key()
    resp = await client.post("/v1/chat/completions", json=body, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200, resp.text
    for _ in range(5):
        await asyncio.sleep(0.01)
    async with app.state.db.session_factory() as session:
        log = (await session.execute(select(RequestLog))).scalar_one()
    return fb, resp, log


async def test_stream_usage_is_requested_recorded_exactly_and_not_leaked(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header):
    fb, resp, log = await _stream(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header, chunks=default_chunks(model="model-a", n=3, with_usage=True))
    assert fb.requests[0]["body"]["stream_options"] == {"include_usage": True}
    assert (log.prompt_tokens, log.completion_tokens, log.total_tokens, log.tokens_estimated) == (11, 3, 14, False)
    assert '"usage"' not in resp.text and '"choices": []' not in resp.text
    assert resp.text.count("data: ") == 4 and resp.text.endswith("data: [DONE]\n\n") and "\n\n\n" not in resp.text


async def test_client_that_asks_for_usage_still_receives_the_usage_chunk(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header):
    body = {**CHAT, "stream_options": {"include_usage": True}}
    fb, resp, log = await _stream(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header, body=body, chunks=default_chunks(model="model-a", n=3, with_usage=True))
    assert fb.requests[0]["body"]["stream_options"] == {"include_usage": True}
    assert resp.text.count("data: ") == 5 and '"usage"' in resp.text
    assert (log.prompt_tokens, log.completion_tokens, log.tokens_estimated) == (11, 3, False)


async def test_strict_server_rejecting_stream_options_is_retried_without_it(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header):
    fb, resp, log = await _stream(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header, strict_fields=True, chunks=default_chunks(model="model-a", n=4))
    assert [("stream_options" in r["body"]) for r in fb.requests] == [True, False]
    assert resp.text.count("data: ") == 5
    # nothing reported: ~4 characters per token over "tok0 tok1 tok2 tok3 ", flagged as an estimate, never negative
    assert log.completion_tokens == 5 and log.prompt_tokens > 0 and log.tokens_estimated is True
    assert log.total_tokens == log.prompt_tokens + log.completion_tokens


async def test_ollama_and_llamacpp_final_chunk_counts_are_used(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header):
    chunks = [_delta("Hello "), _delta("world", prompt_eval_count=21, eval_count=9), b"data: [DONE]\n\n"]
    _, resp, log = await _stream(client, app, make_backend, make_api_key, set_online, fake_transport, auth_header, chunks=chunks)
    assert (log.prompt_tokens, log.completion_tokens, log.total_tokens, log.tokens_estimated) == (21, 9, 30, False)
    assert "world" in resp.text  # a chunk that also carries text is never withheld


def test_stream_usage_forms_and_estimates():
    assert t.stream_usage({"usage": {"prompt_tokens": 7, "completion_tokens": 2}}) == {"prompt_tokens": 7, "completion_tokens": 2}
    assert t.stream_usage({"usage": None, "choices": [{}]}) is None
    assert t.stream_usage({"prompt_eval_count": 5, "eval_count": 2}) == {"prompt_tokens": 5, "completion_tokens": 2}
    assert t.stream_usage({"timings": {"prompt_n": 12, "predicted_n": 40}}) == {"prompt_tokens": 12, "completion_tokens": 40}
    assert t.stream_usage({"usage": {"prompt_tokens": -3, "completion_tokens": 4}}) == {"prompt_tokens": 0, "completion_tokens": 4}
    assert t.estimate_tokens("") == 0 and t.estimate_tokens("hi") == 1 and t.estimate_tokens("a" * 43) == 10
    reasoning = {"choices": [{"delta": {"reasoning_content": "abcd", "tool_calls": [{"function": {"name": "f", "arguments": "{}"}}]}}]}
    assert t.delta_chars(reasoning) == 7 and t.delta_chars({"choices": [{"text": "abc"}]}) == 3
    line = b"data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}).encode()
    assert _inspect_sse_line(line).usage_only is True and _inspect_sse_line(b"data: [DONE]").usage is None
