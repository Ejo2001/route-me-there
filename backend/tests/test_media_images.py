"""/v1/images/generations (JSON) and /v1/images/edits (multipart): passthrough, uploads of several images, the
`response_format=b64_json` extra body (no URL pointing at an internal address reaches the client), capabilities."""
from __future__ import annotations

import base64
import json

from app.services.router_engine import ProxyRequest
from tests.fakes import IMAGE_B64
from tests.test_media_audio import _llm, _logs, _media, _settle

PNG = base64.b64decode(IMAGE_B64)
SECRET = "image-tenant-secret"


def _generate(client, key, auth_header, model="gpt-image-1", **fields):
    return client.post("/v1/images/generations", json={"model": model, "prompt": "a red bicycle", **fields}, headers=auth_header(key["raw_key"]))


def _edit(client, key, auth_header, model="gpt-image-1", files=None, **fields):
    files = files or [("image", ("photo.png", PNG, "image/png")), ("mask", ("mask.png", PNG[::-1], "image/png"))]
    return client.post("/v1/images/edits", data={"model": model, "prompt": "add a hat", **fields}, files=files, headers=auth_header(key["raw_key"]))


async def test_generations_pass_through_untouched(app, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "sdnext", capabilities=["image"])
    await make_route(public_model_name="draw", primary_backend_id=srv["id"], primary_upstream_model="flux-schnell")
    key = await make_api_key()
    resp = await _generate(client, key, auth_header, model="draw", size="512x512", n=2)
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/json"
    assert resp.json() == {"created": 1765700000, "data": [{"url": "http://sdnext.local:8000/files/image.png"}] * 2, "model": "flux-schnell"}
    assert fake.requests[-1]["body"] == {"model": "flux-schnell", "prompt": "a red bicycle", "size": "512x512", "n": 2}
    assert resp.headers["x-rmt-upstream-model"] == "flux-schnell" and resp.headers["x-rmt-requested-model"] == "draw"
    await _settle(app)
    [log] = await _logs(app)
    assert (log.endpoint, log.status_code, log.total_tokens, log.request_content) == ("images.generations", 200, 0, None)


async def test_a_large_image_answer_is_streamed_not_parsed(app, make_backend, fake_transport):
    srv, fake = await _media(make_backend, fake_transport, "sdnext", capabilities=["image"])
    big = {"created": 1, "data": [{"b64_json": "A" * (3 * 1024 * 1024)}]}
    fake.json_body = big
    routed = await app.state.router_engine.handle(ProxyRequest(endpoint="images.generations", payload={"model": "tts-1", "prompt": "x"}, stream=False, request_id="big"))
    assert routed.body_iter is not None and routed.json_body is None and routed.media_type == "application/json"
    body = b"".join([chunk async for chunk in routed.body_iter])
    await routed.body_iter.close()
    assert json.loads(body) == big


async def test_edits_upload_every_image_exactly(client, make_backend, make_api_key, fake_transport, auth_header):
    srv, fake = await _media(make_backend, fake_transport, "openai-images", capabilities=["image"], media_models=["gpt-image-1"])
    key = await make_api_key()
    resp = await _edit(client, key, auth_header, size="1024x1024")
    assert resp.status_code == 200 and resp.json()["data"] == [{"url": "http://openai-images.local:8000/files/image.png"}]
    sent = fake.requests[-1]
    assert sent["path"] == "/v1/images/edits" and sent["body"]["fields"] == {"model": "gpt-image-1", "prompt": "add a hat", "size": "1024x1024"}
    assert sent["body"]["files"]["image"]["data"] == PNG and sent["body"]["files"]["mask"]["data"] == PNG[::-1]
    several = [("image[]", ("a.png", PNG, "image/png")), ("image[]", ("b.png", PNG + b"x", "image/png"))]
    resp = await _edit(client, key, auth_header, files=several)
    assert resp.status_code == 200 and fake.requests[-1]["body"]["names"].count("image[]") == 2


async def test_b64_json_extra_body_keeps_internal_urls_away_from_clients(client, make_backend, make_route, make_api_key, fake_transport, auth_header, events):
    srv, fake = await _media(make_backend, fake_transport, "sdnext", capabilities=["image"])
    settings = {"extra_body": {"response_format": "b64_json"}, "headers": [{"name": "X-Image-Tenant", "value": SECRET}],
                "params": [{"name": "temperature", "value": 0.2, "mode": "override"}]}
    await make_route(public_model_name="draw", primary_backend_id=srv["id"], primary_params=settings)
    key = await make_api_key()
    events()
    resp = await _generate(client, key, auth_header, model="draw", response_format="url")
    assert resp.status_code == 200 and resp.json()["data"] == [{"b64_json": IMAGE_B64}] and "sdnext.local" not in resp.text
    sent = fake.requests[-1]
    assert sent["body"] == {"model": "draw", "prompt": "a red bicycle", "response_format": "b64_json"}  # no temperature
    assert sent["headers"]["x-image-tenant"] == SECRET
    [decision] = [e for e in events() if e["type"] == "ROUTE_DECISION"]
    assert decision["applied_params"] == ["extra_body"] and decision["applied_headers"] == 1
    # An edit is an upload: its fields are the client's, only the header applies.
    resp = await _edit(client, key, auth_header, model="draw")
    assert resp.status_code == 200 and "response_format" not in fake.requests[-1]["body"]["fields"]
    assert fake.requests[-1]["headers"]["x-image-tenant"] == SECRET


async def test_images_need_the_image_capability_and_a_prompt(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    llm, fl = await _llm(make_backend, fake_transport, "llm")
    voice, fv = await _media(make_backend, fake_transport, "voice", capabilities=["tts"])
    await make_route(public_model_name="draw", primary_backend_id=llm["id"], fallback_backend_id=voice["id"], offline_policy="FALLBACK_MODEL")
    key = await make_api_key()
    resp = await _generate(client, key, auth_header, model="draw")
    assert resp.status_code == 400 and "'image' capability (llm, voice lack it)" in resp.json()["error"]["message"]
    resp = await _edit(client, key, auth_header, model="draw")
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "capability_not_supported"
    painter, fp = await _media(make_backend, fake_transport, "painter", capabilities=["image"], media_models=["sdxl"])
    resp = await client.post("/v1/images/generations", json={"model": "sdxl"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400 and "'prompt'" in resp.json()["error"]["message"]
    resp = await client.post("/v1/images/edits", data={"model": "sdxl"}, files={"image": ("a.png", PNG, "image/png")}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400 and "'prompt'" in resp.json()["error"]["message"]
    assert fl.requests == [] and fv.requests == [] and fp.requests == []
    assert (await _generate(client, key, auth_header, model="sdxl")).status_code == 200


async def test_providers_that_cannot_draw_refuse_the_capability(admin_client):
    # Gemini draws (GeminiMediaAdapter); 1.2.0 refused image for these, and so does RMT now
    for provider in ("anthropic", "piper", "whispercpp", "voicebox"):
        resp = await admin_client.post("/api/admin/backends", json={"name": provider, "provider_type": provider, "base_url": "http://x.local", "capabilities": ["image"]})
        assert resp.status_code == 422 and f"{provider} servers cannot serve image" in resp.text
    # llama.cpp, vLLM and Ollama have no image endpoint either, but 1.2.0 accepted it: saved, with a warning (1.x)
    for provider in ("llamacpp", "vllm", "ollama"):
        resp = await admin_client.post("/api/admin/backends", json={"name": provider, "provider_type": provider, "base_url": "http://x.local", "capabilities": ["image"]})
        assert resp.status_code == 201 and f"{provider} servers do not serve image per the capability matrix" in resp.json()["capability_warnings"][0]
