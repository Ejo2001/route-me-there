"""The capability matrix (`app/db/provider_matrix.py`): what each provider type may be given, what a new server starts
with, what NULL means (unchanged since 1.2.0), the read-only API the UI uses, validation of new saves only, and a
server whose stored capabilities the matrix no longer offers routing exactly as before."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.db.models import BackendServer, BackendStatus, ProviderType, default_capabilities, new_backend_capabilities, provider_capabilities
from app.db.provider_matrix import CAPABILITIES, PROVIDER_MATRIX, matrix_payload
from tests.fakes import FakeBackend

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "test" / "fixtures" / "provider-matrix.json"
TEXT = ("chat", "completions", "embeddings")
# What NULL capabilities meant in 1.2.0, per provider type. It must never change for these types.
IMPLICIT_1_2_0 = {
    "llamacpp": TEXT, "vllm": TEXT, "ollama": TEXT, "strata": TEXT, "openai_compat": TEXT, "openai": TEXT,
    "anthropic": TEXT, "gemini": TEXT, "piper": ("tts",), "voicebox": ("stt", "tts"), "whispercpp": ("stt",),
}


def test_null_capabilities_mean_exactly_what_they_meant_in_1_2_0():
    for provider, implicit in IMPLICIT_1_2_0.items():
        assert default_capabilities(ProviderType(provider)) == implicit, provider
        assert PROVIDER_MATRIX[provider].implicit == implicit, provider


def test_every_provider_has_a_consistent_row():
    assert set(PROVIDER_MATRIX) == {p.value for p in ProviderType}
    for name, support in PROVIDER_MATRIX.items():
        assert support.allowed and set(support.allowed) <= set(CAPABILITIES), name
        assert support.default and set(support.default) <= set(support.allowed), name
        assert support.source and support.checked.startswith("2026-"), name
        payload = matrix_payload()["providers"][name]
        # every capability that is not offered says why
        assert set(payload["reasons"]) == set(CAPABILITIES) - set(support.allowed), name
        assert all(reason.strip() for reason in payload["reasons"].values()), name
    assert provider_capabilities(ProviderType.OPENAI_COMPAT) == CAPABILITIES  # the admin knows their own server


@pytest.mark.parametrize(
    ("provider", "allowed", "missing"),
    [
        ("llamacpp", {"chat", "completions", "embeddings", "stt", "tts"}, {"image", "video", "classify"}),
        ("vllm", {"chat", "completions", "embeddings", "stt"}, {"tts", "image", "video"}),
        ("ollama", {"chat", "completions", "embeddings", "stt", "tts"}, {"image", "video"}),
        ("strata", {"chat", "image"}, {"completions", "embeddings", "stt", "tts", "video"}),
        ("openai", {"chat", "embeddings", "stt", "tts", "image"}, {"completions", "video"}),
        ("anthropic", {"chat", "completions"}, {"embeddings", "stt", "tts", "image", "video"}),
        ("piper", {"tts"}, {"chat", "stt"}),
        ("whispercpp", {"stt"}, {"chat", "tts"}),
        ("voicebox", {"stt", "tts"}, {"chat", "image"}),
    ],
)
def test_the_matrix_offers_what_each_provider_really_serves(provider, allowed, missing):
    offered = set(provider_capabilities(ProviderType(provider)))
    assert allowed <= offered and not missing & offered


def test_new_servers_start_with_their_providers_default():
    assert new_backend_capabilities(ProviderType.LLAMACPP) == TEXT
    assert new_backend_capabilities(ProviderType.OPENAI) == ("chat", "embeddings", "stt", "tts", "image")
    assert new_backend_capabilities(ProviderType.ANTHROPIC) == ("chat", "completions")
    assert new_backend_capabilities(ProviderType.STRATA) == ("chat",)
    assert new_backend_capabilities(ProviderType.PIPER) == ("tts",)


def test_the_frontend_test_fixture_is_the_matrix():
    """The UI reads the matrix from the API; its tests use this copy, which must never drift from the real one.
    Regenerate it with `RMT_UPDATE_FIXTURES=1 uv run pytest tests/test_provider_matrix.py`."""
    if os.environ.get("RMT_UPDATE_FIXTURES") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(matrix_payload(), indent=2) + "\n", encoding="utf-8")
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == matrix_payload()


# ------------------------------------------------------------------ the API
async def test_the_matrix_is_served_read_only_to_every_logged_in_account(client, admin_client):
    resp = await admin_client.get("/api/admin/backends/providers")
    assert resp.status_code == 200 and resp.json() == matrix_payload()
    assert resp.json()["providers"]["anthropic"]["reasons"]["image"] == "Anthropic's API has no image endpoint"
    created = await admin_client.post("/api/admin/users", json={"username": "viewer", "password": "viewer-password-1", "role": "user"})
    assert created.status_code == 201, created.text
    await admin_client.post("/api/auth/logout")
    assert (await client.get("/api/admin/backends/providers")).status_code == 401
    login = await client.post("/api/auth/login", json={"username": "viewer", "password": "viewer-password-1"})
    assert login.status_code == 200
    assert (await client.get("/api/admin/backends/providers")).json() == matrix_payload()
    assert (await client.post("/api/admin/backends/providers")).status_code == 405


@pytest.mark.parametrize(
    ("provider", "capabilities", "message"),
    [
        ("llamacpp", ["chat", "image"], "llamacpp servers do not serve image per the capability matrix (llama.cpp's server has no image endpoint)"),
        ("vllm", ["tts"], "vllm servers do not serve tts"),
        ("openai", ["chat", "completions"], "openai servers do not serve completions per the capability matrix (OpenAI shut down the last /v1/completions models on 2026-09-28)"),
        ("openai", ["video"], "OpenAI shut down its Videos API (Sora) on 2026-09-24"),
        ("strata", ["chat", "embeddings"], "strata servers do not serve embeddings"),
    ],
)
async def test_a_new_server_outside_the_matrix_is_saved_with_a_warning_when_1_2_0_accepted_it(admin_client, provider, capabilities, message):
    """Within 1.x the matrix never refuses what 1.2.0 accepted (tests/test_capability_compat.py): it warns."""
    resp = await admin_client.post("/api/admin/backends", json={"name": "new", "provider_type": provider, "base_url": "http://new.local:8000", "capabilities": capabilities})
    assert resp.status_code == 201, resp.text
    assert any(message in warning for warning in resp.json()["capability_warnings"]), resp.text


async def test_a_new_server_is_refused_what_1_2_0_refused_too(admin_client):
    resp = await admin_client.post("/api/admin/backends", json={"name": "new", "provider_type": "anthropic", "base_url": "http://new.local:8000", "capabilities": ["chat", "image"]})
    assert resp.status_code == 422 and "Anthropic's API has no image endpoint" in resp.text, resp.text


async def test_a_new_server_without_capabilities_gets_what_null_always_meant(admin_client, fake_transport):
    fake_transport.add(FakeBackend("claude.local", kind="anthropic"))
    resp = await admin_client.post("/api/admin/backends", json={"name": "claude", "provider_type": "anthropic", "base_url": "http://claude.local", "api_key": "sk-ant"})
    assert resp.status_code == 201 and resp.json()["capabilities"] == list(TEXT)  # existing API clients keep working


async def _legacy(app, name: str, provider: str, capabilities: list[str] | None, models: list[str]) -> int:
    """A server as an older RMT stored it: capabilities the matrix no longer offers, written straight to the database."""
    async with app.state.db.session_factory() as session:
        backend = BackendServer(
            name=name, provider_type=ProviderType(provider), base_url=f"http://{name}.local:8000", health_check_path="/health",
            capabilities=capabilities, discovered_models=models, status=BackendStatus.ONLINE, last_latency_ms=5.0,
        )
        session.add(backend)
        await session.commit()
        return backend.id


async def test_stored_capabilities_the_matrix_no_longer_offers_are_kept(app, admin_client):
    backend_id = await _legacy(app, "old-llama", "llamacpp", ["chat", "image"], ["sd-xl"])
    listed = {b["name"]: b for b in (await admin_client.get("/api/admin/backends")).json()}
    assert listed["old-llama"]["capabilities"] == ["chat", "image"]  # read as stored, never dropped
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"name": "old-llama-2", "max_concurrent_requests": 3})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat", "image"]
    # the form sends its capabilities on every save: what was stored may stay, only what is added is checked
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"capabilities": ["chat", "image", "embeddings"]})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat", "embeddings", "image"]
    assert "capability_warnings" not in resp.json()  # what it was already sent is not warned about
    # what it adds and the matrix does not offer is saved (1.2.0 accepted it) with a warning naming only that
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"capabilities": ["chat", "image", "video"]})
    assert resp.status_code == 200 and [w.split(" per ")[0] for w in resp.json()["capability_warnings"]] == ["llamacpp servers do not serve video"]
    # a server whose capabilities were dropped to the minimum can still be given back what it had (with a warning)
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"capabilities": ["chat"]})
    assert resp.status_code == 200
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"capabilities": ["chat", "image"]})
    assert resp.status_code == 200 and "llamacpp servers do not serve image" in resp.json()["capability_warnings"][0]
    # what 1.2.0 refused too is refused
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"capabilities": ["chat", "classify"]})
    assert resp.status_code == 422 and "cannot serve classify" in resp.text
    # moving it to another provider is a new configuration: checked against that provider in full
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"provider_type": "openai_compat", "capabilities": ["chat", "image"]})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat", "image"]


async def test_null_capabilities_outside_the_matrix_are_kept_when_the_form_saves_them(app, admin_client):
    backend_id = await _legacy(app, "old-claude", "anthropic", None, ["claude-x"])
    # NULL meant chat / completions / embeddings for Anthropic; ticking them explicitly keeps embeddings
    resp = await admin_client.put(f"/api/admin/backends/{backend_id}", json={"capabilities": ["chat", "embeddings"]})
    assert resp.status_code == 200 and resp.json()["capabilities"] == ["chat", "embeddings"]


async def test_a_server_with_capabilities_the_matrix_no_longer_offers_routes_exactly_as_before(app, client, make_api_key, fake_transport, auth_header, set_online):
    fake = fake_transport.add(FakeBackend("old-llama.local", kind="media", media_models=["whisper-1"]))
    backend_id = await _legacy(app, "old-llama", "llamacpp", ["chat", "stt"], ["whisper-1"])
    assert (await set_online(backend_id))["status"] == "ONLINE"
    key = await make_api_key()
    resp = await client.post(
        "/v1/audio/transcriptions", data={"model": "whisper-1"}, files={"file": ("a.wav", b"RIFF....WAVE", "audio/wav")}, headers=auth_header(key["raw_key"]),
    )
    assert resp.status_code == 200 and resp.json()["text"] == "heard by old-llama.local", resp.text
    assert fake.requests[-1]["path"] == "/v1/audio/transcriptions" and resp.headers["x-rmt-routed-backend"] == "old-llama"


async def test_an_openai_server_without_stored_capabilities_still_gets_completions(app, client, make_api_key, fake_transport, auth_header, set_online):
    fake = fake_transport.add(FakeBackend("oai.local"))
    backend_id = await _legacy(app, "oai", "openai", None, ["gpt-legacy-instruct"])
    await set_online(backend_id)
    key = await make_api_key()
    resp = await client.post("/v1/completions", json={"model": "model-a", "prompt": "Once"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 200 and fake.requests[-1]["path"] == "/v1/completions", resp.text


# ------------------------------------------------------------------ the README's table
README = Path(__file__).resolve().parents[2] / "README.md"
README_START, README_END = "<!-- capability-matrix:start -->", "<!-- capability-matrix:end -->"
README_LABELS = {
    "llamacpp": "llama.cpp", "vllm": "vLLM", "ollama": "Ollama", "strata": "Strata", "openai": "OpenAI", "anthropic": "Anthropic Claude",
    "gemini": "Google Gemini", "piper": "Piper", "whispercpp": "whisper.cpp", "voicebox": "Voicebox", "tei": "Text Embeddings Inference",
    "infinity": "Infinity", "openai_compat": "Custom (OpenAI-compatible)",
}
README_COLUMNS = ("Chat", "Completions", "Embeddings", "Classify", "STT", "TTS", "Image", "Video")


def readme_matrix_table() -> str:
    """The README's capability table, written from the matrix: ✅ ticked for a new server, ➕ may be ticked, — not offered."""
    lines = ["| Provider | " + " | ".join(README_COLUMNS) + " |", "|---|" + ":-:|" * len(README_COLUMNS)]
    for name, label in README_LABELS.items():
        support = PROVIDER_MATRIX[name]
        cells = ["✅" if c in support.default else "➕" if c in support.allowed else "—" for c in CAPABILITIES]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def test_the_readme_table_is_the_matrix():
    """README.md's capability table never drifts from the matrix (`RMT_UPDATE_FIXTURES=1` rewrites it)."""
    assert set(README_LABELS) == set(PROVIDER_MATRIX)
    text = README.read_text(encoding="utf-8")
    start, end = text.index(README_START) + len(README_START), text.index(README_END)
    if os.environ.get("RMT_UPDATE_FIXTURES") == "1":
        text = text[:start] + "\n" + readme_matrix_table() + "\n" + text[end:]
        README.write_text(text, encoding="utf-8")
        start, end = text.index(README_START) + len(README_START), text.index(README_END)
    assert text[start:end].strip() == readme_matrix_table()
