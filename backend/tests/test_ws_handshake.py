"""The topology WebSocket handshake through real Uvicorn listeners, as a browser makes it.

TestClient / LifespanManager drive the ASGI app directly and skip Uvicorn's WebSocket protocol layer, so a missing
WebSocket library, a protocol regression or a TLS listener problem would only show up here."""
from __future__ import annotations

import asyncio
import json
import socket
import ssl
from collections.abc import AsyncIterator

import httpx
import pytest
import websockets
from websockets.exceptions import InvalidStatus

from app.__main__ import build_servers
from app.core.config import Settings
from app.main import create_app
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _insecure_context() -> ssl.SSLContext:
    """The admin listener's certificate is self-signed, like the one a browser is asked to accept."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


@pytest.fixture(params=[False, True], ids=["http", "https"])
async def listeners(request, settings, monkeypatch) -> AsyncIterator[Settings]:
    monkeypatch.setenv("TLS_ENABLED", "true" if request.param else "false")
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", str(_free_port()))
    monkeypatch.setenv("API_PORT", str(_free_port()))
    monkeypatch.setenv("LOG_LEVEL", "warning")
    live = Settings()
    servers = build_servers(live, create_app(live, disable_health_loop=True))
    serving = asyncio.gather(*(server._serve() for server in servers))
    try:
        async with asyncio.timeout(20):
            while not all(server.started for server in servers):
                assert not serving.done(), "a listener failed to start"
                await asyncio.sleep(0.05)
        yield live
    finally:
        for server in servers:
            server.should_exit = True
        await serving


def _admin_origin(settings: Settings) -> str:
    return f"{'https' if settings.tls_enabled else 'http'}://127.0.0.1:{settings.effective_port}"


async def _session_cookie(settings: Settings) -> str:
    async with httpx.AsyncClient(base_url=_admin_origin(settings), verify=False) as client:
        response = await client.post("/api/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
        assert response.status_code == 200
        return f"{settings.cookie_name}={client.cookies[settings.cookie_name]}"


def _connect(settings: Settings, url: str, cookie: str | None = None):
    headers = {"Cookie": cookie} if cookie else {}
    tls = {"ssl": _insecure_context()} if url.startswith("wss:") else {}
    return websockets.connect(url, origin=_admin_origin(settings), additional_headers=headers, open_timeout=5, **tls)


def _events_url(settings: Settings) -> str:
    return f"{'wss' if settings.tls_enabled else 'ws'}://127.0.0.1:{settings.effective_port}/api/ws/events"


async def test_signed_in_browser_completes_the_handshake_and_gets_a_snapshot(listeners):
    cookie = await _session_cookie(listeners)
    async with _connect(listeners, _events_url(listeners), cookie) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert first["type"] == "SNAPSHOT"
    assert first["username"] == ADMIN_USER


async def test_handshake_without_a_session_is_refused_with_403(listeners):
    with pytest.raises(InvalidStatus) as refused:
        async with _connect(listeners, _events_url(listeners)):
            pass
    assert refused.value.response.status_code == 403


async def test_inference_port_refuses_the_topology_socket(listeners):
    cookie = await _session_cookie(listeners)
    with pytest.raises(InvalidStatus) as refused:
        async with _connect(listeners, f"ws://127.0.0.1:{listeners.effective_api_port}/api/ws/events", cookie):
            pass
    assert refused.value.response.status_code == 403
