"""Model discovery for a server that is not saved yet (or edited but not saved): the Models section of the backend
dialog lists what the server reports through POST /api/admin/backends/test-config, the Test Connection probe."""
from __future__ import annotations

import httpx

from tests.fakes import FakeBackend

URL = "/api/admin/backends/test-config"


async def test_lists_what_each_kind_of_server_reports_without_saving_it(admin_client, fake_transport):
    fake_transport.add(FakeBackend("piper.local", kind="piper", media_models=["en_US-lessac-medium", "de_DE-thorsten-high"]))
    fake_transport.add(FakeBackend("whisper.local", kind="whispercpp"))
    fake_transport.add(FakeBackend("tei.local", kind="tei"))
    fake_transport.add(FakeBackend("ollama.local"))
    cases = {
        # Piper's voices come from GET /voices
        ("piper", "http://piper.local:5000"): ["de_DE-thorsten-high", "en_US-lessac-medium"],
        # whisper.cpp has no model list: an empty list, never an error
        ("whispercpp", "http://whisper.local:8080"): [],
        # TEI serves one model, named by GET /info (its id and the name it is served as)
        ("tei", "http://tei.local:8080"): ["SamLowe/roberta-base-sentiment", "sentiment"],
        # Ollama lists its models at /api/tags
        ("ollama", "http://ollama.local:11434"): ["llama3:8b", "qwen2:7b"],
    }
    for (provider, base_url), expected in cases.items():
        answer = await admin_client.post(URL, json={"provider": provider, "base_url": base_url})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["ok"] is True, (provider, body)
        assert sorted(body["discovered_models"]) == sorted(expected), (provider, body)
        assert body["discovery_error"] is None
    assert (await admin_client.get("/api/admin/backends")).json() == []  # nothing was saved


async def test_says_why_discovery_failed_while_the_server_answers(admin_client, fake_transport):
    # the health check answers, the model list does not
    fake_transport.add(FakeBackend("flaky.local", health_statuses=[200, 500]))
    body = (await admin_client.post(URL, json={"provider": "llamacpp", "base_url": "http://flaky.local:8080", "health_check_path": "/health"})).json()
    assert body["ok"] is True and body["discovered_models"] == []
    assert body["discovery_error"]
    assert "model discovery failed" in body["detail"]
    # a server that cannot be reached is not a discovery error: ok is false
    offline = (await admin_client.post(URL, json={"provider": "llamacpp", "base_url": "http://nowhere.local:8080"})).json()
    assert offline["ok"] is False and offline["discovery_error"] is None and offline["discovered_models"] == []


async def test_discovery_reuses_a_stored_key_only_for_the_saved_address_and_provider(admin_client, fake_transport, make_backend):
    for host in ("keyed.local", "elsewhere.local"):
        fake_transport.add(FakeBackend(host))
    keyed = await make_backend("keyed", base_url="http://keyed.local:8080", api_key="sk-stored")
    listed: list[tuple[str, str | None]] = []
    handle = fake_transport.handle_async_request

    async def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            listed.append((request.url.host, request.headers.get("authorization")))
        return await handle(request)

    fake_transport.handle_async_request = spy

    # unchanged address and provider: the model list is asked for with the stored key
    same = (await admin_client.post(URL, json={"provider": "llamacpp", "base_url": "http://keyed.local:8080", "health_check_path": "/health", "backend_id": keyed["id"]})).json()
    assert same["discovered_models"] == ["model-a", "model-b"]
    assert listed[-1] == ("keyed.local", "Bearer sk-stored")
    # moved address: discovery runs without the stored key
    moved = (await admin_client.post(URL, json={"provider": "llamacpp", "base_url": "http://elsewhere.local:8080", "health_check_path": "/health", "backend_id": keyed["id"]})).json()
    assert moved["discovered_models"] == ["model-a", "model-b"] and "stored API key was not sent" in moved["detail"]
    assert listed[-1] == ("elsewhere.local", None)
    # other provider, same address: without the stored key too
    await admin_client.post(URL, json={"provider": "vllm", "base_url": "http://keyed.local:8080", "health_check_path": "/health", "backend_id": keyed["id"]})
    assert listed[-1] == ("keyed.local", None)
    # a newly typed key goes along wherever it is pointed
    await admin_client.post(URL, json={"provider": "llamacpp", "base_url": "http://elsewhere.local:8080", "health_check_path": "/health", "api_key": "sk-typed", "backend_id": keyed["id"]})
    assert listed[-1] == ("elsewhere.local", "Bearer sk-typed")
