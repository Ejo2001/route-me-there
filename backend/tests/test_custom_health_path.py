"""A health check path set by hand (`BackendServer.health_check_path_custom`, migration 0020): the unlocked field of
the backend form. It is stored, served back and probed for every provider, Ollama and Gemini included. Without the
flag (every server saved before it existed) each server keeps probing exactly what it probed before: Ollama /api/tags,
Gemini /v1beta/models, every other provider its stored path."""
from __future__ import annotations

import httpx
import sqlalchemy as sa

from app.db.models import BackendServer, ProviderType
from app.db.schema_sync import apply_0020
from app.services.health_worker import health_url
from tests.fakes import FakeBackend


def _probed(fake_transport) -> list[str]:
    """Paths of every GET the gateway sends upstream from now on."""
    seen: list[str] = []
    handle = fake_transport.handle_async_request

    async def spy(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            seen.append(f"{request.url.host}{request.url.path}")
        return await handle(request)

    fake_transport.handle_async_request = spy
    return seen


def test_health_url_honours_a_custom_path_only_with_the_flag():
    def server(provider: ProviderType, path: str, custom: bool | None = None, base: str = "http://box.local:1234") -> BackendServer:
        return BackendServer(name="s", provider_type=provider, base_url=base, health_check_path=path, health_check_path_custom=custom)

    # without the flag: exactly as before 0020 (Ollama and Gemini ignore the stored path, the others use it)
    assert health_url(server(ProviderType.OLLAMA, "/v1/models")) == "http://box.local:1234/api/tags"
    assert health_url(server(ProviderType.OLLAMA, "/healthz")) == "http://box.local:1234/api/tags"
    assert health_url(server(ProviderType.GEMINI, "/v1/models", base="https://generativelanguage.googleapis.com")) == "https://generativelanguage.googleapis.com/v1beta/models"
    assert health_url(server(ProviderType.LLAMACPP, "/v1/models")) == "http://box.local:1234/v1/models"
    # with it: the stored path, for every provider
    assert health_url(server(ProviderType.OLLAMA, "/healthz", True)) == "http://box.local:1234/healthz"
    assert health_url(server(ProviderType.GEMINI, "/v1beta/models/gemini-2.0-flash", True, base="https://generativelanguage.googleapis.com")) == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash"
    assert health_url(server(ProviderType.LLAMACPP, "/health", True)) == "http://box.local:1234/health"


async def test_the_api_stores_the_path_and_the_flag_and_leaves_the_flag_out_while_unset(admin_client, make_backend):
    created = await make_backend("ollama-box", provider_type="ollama", base_url="http://ollama-box.local:11434", health_check_path="/api/tags")
    assert "health_check_path_custom" not in created  # as before the flag existed (the upgrade baseline relies on it)
    url = f"/api/admin/backends/{created['id']}"
    custom = (await admin_client.put(url, json={"health_check_path": "/api/version", "health_check_path_custom": True})).json()
    assert custom["health_check_path"] == "/api/version" and custom["health_check_path_custom"] is True
    assert (await admin_client.get(url)).json()["health_check_path_custom"] is True
    # an update that leaves the flag out keeps it
    renamed = (await admin_client.put(url, json={"name": "renamed"})).json()
    assert renamed["health_check_path_custom"] is True
    # "Reset to provider default": the default path and the flag cleared (false is stored as NULL, absent again)
    reset = (await admin_client.put(url, json={"health_check_path": "/api/tags", "health_check_path_custom": False})).json()
    assert reset["health_check_path"] == "/api/tags" and "health_check_path_custom" not in reset
    # created with the flag
    made = await make_backend("llama-box", health_check_path="/ready", health_check_path_custom=True)
    assert made["health_check_path"] == "/ready" and made["health_check_path_custom"] is True
    listed = {b["name"]: b for b in (await admin_client.get("/api/admin/backends")).json()}
    assert "health_check_path_custom" not in listed["renamed"] and listed["llama-box"]["health_check_path_custom"] is True


async def test_the_health_check_probes_the_custom_path(admin_client, fake_transport, make_backend):
    fake_transport.add(FakeBackend("ollama-box.local"))
    seen = _probed(fake_transport)
    box = await make_backend("ollama-box", provider_type="ollama", base_url="http://ollama-box.local:11434", health_check_path="/v1/models")
    url = f"/api/admin/backends/{box['id']}"
    # a path stored before the flag existed: Ollama is still checked at /api/tags, as it always was
    seen.clear()
    await admin_client.post(f"{url}/test")
    assert seen and all(p == "ollama-box.local/api/tags" for p in seen)
    # saved through the unlocked field: that path is probed
    await admin_client.put(url, json={"health_check_path": "/v1/models", "health_check_path_custom": True})
    seen.clear()
    await admin_client.post(f"{url}/test")
    assert seen[0] == "ollama-box.local/v1/models"


async def test_test_connection_probes_the_path_being_set(admin_client, fake_transport):
    fake_transport.add(FakeBackend("new-ollama.local"))
    seen = _probed(fake_transport)
    body = {"provider": "ollama", "base_url": "http://new-ollama.local:11434", "health_check_path": "/v1/models"}
    await admin_client.post("/api/admin/backends/test-config", json=body)
    assert seen[0] == "new-ollama.local/api/tags"  # locked to the provider's check
    seen.clear()
    await admin_client.post("/api/admin/backends/test-config", json={**body, "health_check_path_custom": True})
    assert seen[0] == "new-ollama.local/v1/models"


def test_schema_sync_adds_the_flag_once_and_leaves_existing_servers_unset(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE backend_servers (id INTEGER PRIMARY KEY, name VARCHAR(128), health_check_path VARCHAR(255))"))
        conn.execute(sa.text("INSERT INTO backend_servers (name, health_check_path) VALUES ('old', '/healthz')"))
        apply_0020(conn)
        apply_0020(conn)
        assert "health_check_path_custom" in {c["name"] for c in sa.inspect(conn).get_columns("backend_servers")}
        assert conn.execute(sa.text("SELECT health_check_path_custom FROM backend_servers")).scalar_one() is None
    engine.dispose()
