"""A speech request's `speed` reaches an adapter only as a number from 0.25 to 4: /v1/audio/speech checks it before
routing, and the adapters that read it (Piper divides by it, Gemini has no speed setting) check again, so whatever
calls them, an invalid speed is a 400 before anything is sent: never a 500, never a division by zero."""
from __future__ import annotations

import math
import uuid

import pytest

from app.services.media_adapters import GeminiMediaAdapter, PiperAdapter
from app.services.proxy_stream import UpstreamError
from app.services.router_engine import ProxyRequest, RoutingError
from tests.test_media_adapters import _server

INVALID = ["fast", "1.0", True, False, 0, 0.0, -1, -0.5, math.nan, math.inf, -math.inf, 0.1, 4.5, 100, [1], {"x": 1}]
ADAPTERS = {"piper": (PiperAdapter(), "en_US-lessac-medium"), "gemini": (GeminiMediaAdapter(), "gemini-2.5-flash-preview-tts")}


@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize("speed", INVALID, ids=repr)
def test_an_invalid_speed_is_a_400_before_anything_is_sent(adapter, speed):
    built, model = ADAPTERS[adapter]
    with pytest.raises(UpstreamError) as refused:
        built.build("audio.speech", {"model": model, "input": "Hello", "speed": speed}, None, model)
    assert refused.value.status_code == 400 and refused.value.retriable is False
    assert f"{adapter} servers take speed as a number from 0.25 to 4, or leave it out" in str(refused.value)


def test_a_valid_speed_still_reaches_the_server():
    piper, model = ADAPTERS["piper"]
    assert piper.build("audio.speech", {"input": "Hello", "speed": 0.5}, None, model).json["length_scale"] == 2.0
    assert piper.build("audio.speech", {"input": "Hello", "speed": 4}, None, model).json["length_scale"] == 0.25
    assert "length_scale" not in piper.build("audio.speech", {"input": "Hello"}, None, model).json
    gemini, model = ADAPTERS["gemini"]
    for speed in (None, 1, 1.0):
        gemini.build("audio.speech", {"input": "Hello", **({"speed": speed} if speed is not None else {})}, None, model)
    with pytest.raises(UpstreamError, match="gemini speech has no speed setting"):
        gemini.build("audio.speech", {"input": "Hello", "speed": 2}, None, model)


async def test_the_engine_answers_a_400_for_an_invalid_speed_however_it_was_called(app, make_backend, fake_transport):
    """Routed past /v1's own check (the engine called directly), Piper's zero speed is still a client error."""
    piper, fake = await _server(make_backend, fake_transport, "piper", "piper", 5000)
    request = ProxyRequest(endpoint="audio.speech", payload={"model": "en_US-lessac-medium", "input": "Hello", "speed": 0}, stream=False, request_id=uuid.uuid4().hex)
    try:
        routed = await app.state.router_engine.handle(request)
    except RoutingError as exc:
        assert exc.status_code == 400 and "speed" in exc.message
    else:
        assert routed.status_code == 400
    assert not [r for r in fake.requests if r["path"] == "/synthesize"]  # nothing was sent
