"""Dual listeners: the inference port serves only /v1, /api/<slug>/v1 and /healthz; /v1 can be switched off on
the admin port; both servers share one app."""
from __future__ import annotations

import httpx
import uvicorn

from app.services.alias import ADMIN_PORT_V1_DISABLED
from app.services.ports import INFERENCE_PORT_ONLY, InferenceApp, inference_path_allowed
from tests.fakes import FakeBackend


def test_inference_path_rules():
    assert inference_path_allowed("/v1", None) and inference_path_allowed("/v1/chat/completions", None)
    assert inference_path_allowed("/healthz", None)
    assert inference_path_allowed("/api/homelab/v1/models", "homelab")
    assert not inference_path_allowed("/api/homelab/v1/models", None)
    assert not inference_path_allowed("/", None) and not inference_path_allowed("/login", None)
    assert not inference_path_allowed("/api/admin/backends", "homelab") and not inference_path_allowed("/v1x", None)
    assert not inference_path_allowed("/readyz", None) and not inference_path_allowed("/metrics", None)


async def test_inference_port_hides_admin_ui_and_api(app, admin_client, make_backend, make_api_key, fake_transport, auth_header):
    fake_transport.add(FakeBackend("srv.local"))
    await make_backend("srv", base_url="http://srv.local:8080")
    key = await make_api_key()
    assert (await admin_client.put("/api/admin/gateway", json={"endpoint_slug": "homelab"})).status_code == 200
    inference = InferenceApp(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=inference), base_url="http://api") as api:
        for path in ("/", "/login", "/setup", "/api/admin/backends", "/api/auth/login", "/api/ws/events", "/readyz", "/metrics", "/api/docs"):
            resp = await api.get(path)
            assert resp.status_code == 404 and resp.json() == INFERENCE_PORT_ONLY, path
        assert (await api.post("/api/auth/login", json={"username": "admin", "password": "x"})).status_code == 404
        assert (await api.get("/healthz")).json() == {"status": "alive"}
        models = await api.get("/v1/models", headers=auth_header(key["raw_key"]))
        assert models.status_code == 200 and [m["id"] for m in models.json()["data"]] == ["model-a", "model-b"]
        assert (await api.get("/v1/models")).status_code == 401  # auth still enforced
        aliased = await api.get("/api/homelab/v1/models", headers=auth_header(key["raw_key"]))
        assert aliased.status_code == 200 and aliased.json() == models.json()
        chat = await api.post("/v1/chat/completions", json={"model": "model-a", "messages": []}, headers=auth_header(key["raw_key"]))
        assert chat.status_code == 200 and chat.headers["x-rmt-routed-backend"] == "srv"


async def test_v1_can_be_disabled_on_admin_port(app, client, admin_client, make_backend, make_api_key, fake_transport, auth_header):
    fake_transport.add(FakeBackend("srv.local"))
    await make_backend("srv", base_url="http://srv.local:8080")
    key = await make_api_key()
    assert (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).status_code == 200
    updated = await admin_client.put("/api/admin/gateway", json={"allow_v1_on_admin_port": False})
    assert updated.status_code == 200 and updated.json()["allow_v1_on_admin_port"] is False
    blocked = await client.get("/v1/models", headers=auth_header(key["raw_key"]))
    assert blocked.status_code == 404 and blocked.json() == ADMIN_PORT_V1_DISABLED
    assert (await client.post("/v1/chat/completions", json={"model": "model-a", "messages": []}, headers=auth_header(key["raw_key"]))).status_code == 404
    # the admin UI / API keep working on the admin port, and the inference port keeps serving /v1
    assert (await admin_client.get("/api/admin/backends")).status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        assert (await api.get("/v1/models", headers=auth_header(key["raw_key"]))).status_code == 200
    assert (await admin_client.put("/api/admin/gateway", json={"allow_v1_on_admin_port": True})).status_code == 200
    assert (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).status_code == 200


async def test_gateway_settings_expose_listener_layout(admin_client, settings):
    body = (await admin_client.get("/api/admin/gateway")).json()
    assert body["admin_port"] == settings.effective_port and body["admin_tls"] is False
    assert body["api_port"] == 8000 and body["api_enabled"] is True and body["api_tls"] is False
    assert body["allow_v1_on_admin_port"] is True and body["require_api_keys"] is True and body["log_chat_content"] is False
    assert body["public_base_url"] is None
    updated = await admin_client.put("/api/admin/gateway", json={"public_base_url": "http://192.168.1.10:8000/v1/"})
    assert updated.json()["public_base_url"] == "http://192.168.1.10:8000"
    assert (await admin_client.put("/api/admin/gateway", json={"public_base_url": "ftp://x"})).status_code == 422
    assert (await admin_client.put("/api/admin/gateway", json={"public_base_url": ""})).json()["public_base_url"] is None


def test_build_servers_creates_two_listeners(app, settings, monkeypatch):
    from app.__main__ import build_servers
    from app.core.config import Settings

    servers = build_servers(settings, app)
    assert len(servers) == 2 and all(isinstance(s, uvicorn.Server) for s in servers)
    admin, api = servers
    assert admin.config.port == settings.effective_port and admin.config.app is app and admin.config.ssl_certfile is None
    assert api.config.port == 8000 and isinstance(api.config.app, InferenceApp) and api.config.app.app is app
    assert api.config.lifespan == "off"
    monkeypatch.setenv("API_PORT", "0")
    assert len(build_servers(Settings(), app)) == 1
