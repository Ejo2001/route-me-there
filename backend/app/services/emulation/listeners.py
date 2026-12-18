"""The sockets an emulation listens on, in RMT's own process and event loop.

RMT binds every socket itself (`bind_socket`) and turns a failure into a status the admin can act on: uvicorn left to
bind would `sys.exit(1)` on a taken port. The allow-list is applied when a connection is accepted, before a byte of
it is read: `HttpServer` by a uvicorn protocol that answers a refused peer with a fixed 403 and closes
(`gated_protocol`), `TcpServer` by closing the connection after one line of its own. Only the TCP peer counts:
emulation ports never honour X-Forwarded-For (the k8s ConfigMap trusts `*`, and a forged header would bypass the list).
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

if TYPE_CHECKING:
    from app.services.emulation.config import EmulationConfig
    from app.services.emulation.manager import EmulationManager

log = logging.getLogger("rmt.emulation")

# Connections still open this long after a listener was asked to stop are cut.
STOP_GRACE_SECONDS = 10.0
# Largest HTTP request head (h11's incomplete event size) and Wyoming header line.
MAX_HEAD_BYTES = 16 * 1024


def bind_socket(host: str, port: int) -> socket.socket:
    """A listening socket on (host, port); OSError (taken port, privileged port, foreign address) is the caller's."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    dualstack = family == socket.AF_INET6 and host == "::" and socket.has_dualstack_ipv6()
    sock = socket.create_server((host, port), family=family, backlog=128, dualstack_ipv6=dualstack)
    sock.setblocking(False)
    return sock


def bind_error(exc: OSError, host: str, port: int) -> str:
    """What the admin is told when a port cannot be opened."""
    if exc.errno == errno.EADDRINUSE:
        return f"Port {port} is already in use on {host} (another program, e.g. a real Ollama, or another RMT replica on this host)."
    if exc.errno == errno.EACCES:
        return f"Port {port} needs extra privileges (ports below 1024): RMT runs as an unprivileged user, so pick 1024 or higher."
    if exc.errno == errno.EADDRNOTAVAIL:
        return f"{host} is not an address of this host or container."
    return f"Cannot listen on {host}:{port}: {exc.strerror or exc.__class__.__name__}."


def peer_host(transport: Any) -> str | None:
    peer = transport.get_extra_info("peername") if transport is not None else None
    return peer[0] if isinstance(peer, tuple) and peer else None


FORBIDDEN_BODY = b'{"error":"forbidden: this address may not use this emulation"}'
FORBIDDEN_RESPONSE = (
    b"HTTP/1.1 403 Forbidden\r\ncontent-type: application/json; charset=utf-8\r\nconnection: close\r\n"
    + b"content-length: " + str(len(FORBIDDEN_BODY)).encode() + b"\r\n\r\n" + FORBIDDEN_BODY
)


def gated_protocol(server: "HttpServer") -> type[H11Protocol]:
    """uvicorn's h11 protocol, but a peer the allow-list refuses gets a fixed 403 and is closed in `connection_made`:
    nothing it sent is parsed."""

    class GatedH11Protocol(H11Protocol):
        refused = False

        def connection_made(self, transport):  # type: ignore[override]
            host = peer_host(transport)
            if not server.config.allows(host):
                self.refused = True
                transport.write(FORBIDDEN_RESPONSE)
                transport.close()
                server.manager.rejected(server.config.kind, host, "not in the allow-list")
                return
            super().connection_made(transport)

        def data_received(self, data: bytes) -> None:
            if not self.refused:
                super().data_received(data)

        def eof_received(self) -> None:
            if not self.refused:
                super().eof_received()

        def connection_lost(self, exc: Exception | None) -> None:
            if not self.refused:
                super().connection_lost(exc)

    return GatedH11Protocol


class HttpServer:
    """An emulation spoken over HTTP (Ollama): `app` served by a uvicorn server of its own on a socket RMT bound."""

    def __init__(self, manager: "EmulationManager", config: "EmulationConfig", app_factory: Callable[["HttpServer"], Any]):
        self.manager = manager
        self.config = config
        self.app = app_factory(self)
        self._server: uvicorn.Server | None = None

    @property
    def active_connections(self) -> int:
        return len(self._server.server_state.connections) if self._server is not None else 0

    def configure(self, config: "EmulationConfig") -> None:
        """New settings on the same address: the next request reads them; open keep-alive connections of peers the
        allow-list no longer admits are closed."""
        self.config = config
        if self._server is None:
            return
        self._server.config.limit_concurrency = getattr(config.options, "max_connections", None)
        for connection in list(self._server.server_state.connections):
            client = getattr(connection, "client", None)
            if not config.allows(client[0] if client else None):
                connection.shutdown()

    async def serve(self, sock: socket.socket) -> None:
        options = self.config.options
        config = uvicorn.Config(
            self.app, lifespan="off", proxy_headers=False, log_config=None, http=gated_protocol(self),
            limit_concurrency=getattr(options, "max_connections", None), h11_max_incomplete_event_size=MAX_HEAD_BYTES,
            timeout_keep_alive=5, timeout_graceful_shutdown=int(STOP_GRACE_SECONDS), server_header=False,
        )
        self._server = uvicorn.Server(config)
        # `_serve` (as __main__ uses it): no signal handlers of its own; RMT's shutdown stops it through `stop`.
        await self._server._serve(sockets=[sock])

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True


class TcpServer:
    """An emulation spoken over plain TCP (Wyoming): `handler(reader, writer, server)` per admitted connection, at
    most `options.max_connections` at once."""

    def __init__(self, manager: "EmulationManager", config: "EmulationConfig", handler: Callable[..., Awaitable[None]], refuse: Callable[[asyncio.StreamWriter, str], Awaitable[None]]):
        self.manager = manager
        self.config = config
        self._handler = handler
        self._refuse = refuse
        self._server: asyncio.Server | None = None
        self._connections: dict[asyncio.Task, asyncio.StreamWriter] = {}
        self._stop = asyncio.Event()

    @property
    def active_connections(self) -> int:
        return len(self._connections)

    def configure(self, config: "EmulationConfig") -> None:
        self.config = config
        for task, writer in list(self._connections.items()):
            if not config.allows(peer_host(writer.transport)):
                task.cancel()

    async def serve(self, sock: socket.socket) -> None:
        self._server = await asyncio.start_server(self._accept, sock=sock, limit=MAX_HEAD_BYTES)
        try:
            await self._stop.wait()
        finally:
            self._server.close()
            await self._close_connections()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), STOP_GRACE_SECONDS)

    async def stop(self) -> None:
        self._stop.set()

    async def _close_connections(self) -> None:
        pending = list(self._connections)
        if pending:
            _, still = await asyncio.wait(pending, timeout=STOP_GRACE_SECONDS)
            for task in still:
                task.cancel()
            await asyncio.gather(*still, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host = peer_host(writer.transport)
        config = self.config
        refusal = None
        if not config.allows(host):
            refusal = ("forbidden", "not in the allow-list")
        elif len(self._connections) >= getattr(config.options, "max_connections", 8):
            refusal = ("busy", "too many connections")
        if refusal is not None:
            self.manager.rejected(config.kind, host, refusal[1])
            try:
                await self._refuse(writer, refusal[0])
            finally:
                writer.close()
            return
        task = asyncio.current_task()
        assert task is not None
        self._connections[task] = writer
        try:
            await self._handler(reader, writer, self)
        except asyncio.CancelledError:
            pass
        except Exception:  # pragma: no cover - a bug in a handler ends one connection, never the listener
            log.exception("%s connection from %s failed", config.kind, host)
        finally:
            self._connections.pop(task, None)
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 1.0)
