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
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from app.core.net import url_host
from app.services.emulation.config import peer_address

if TYPE_CHECKING:
    from app.services.emulation.config import EmulationConfig
    from app.services.emulation.manager import EmulationManager

log = logging.getLogger("rmt.emulation")

# Connections still open this long after a listener was asked to stop are cut.
STOP_GRACE_SECONDS = 10.0
# Largest HTTP request head (h11's incomplete event size) and Wyoming header line.
MAX_HEAD_BYTES = 16 * 1024
# An HTTP connection must deliver a whole request head this soon after it opens, and after an answer once it starts the
# next request (uvicorn's keep-alive timer only runs between requests): a socket that sends nothing, or a head byte by
# byte, is closed instead of holding a connection slot.
HEAD_TIMEOUT_SECONDS = 10.0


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
    return f"Cannot listen on {url_host(host)}:{port}: {exc.strerror or exc.__class__.__name__}."


def peer_host(transport: Any) -> str | None:
    peer = transport.get_extra_info("peername") if transport is not None else None
    return peer[0] if isinstance(peer, tuple) and peer else None


def _fixed_response(status: bytes, body: bytes) -> bytes:
    return (
        b"HTTP/1.1 " + status + b"\r\ncontent-type: application/json; charset=utf-8\r\nconnection: close\r\n"
        + b"content-length: " + str(len(body)).encode() + b"\r\n\r\n" + body
    )


FORBIDDEN_BODY = b'{"error":"forbidden: this address may not use this emulation"}'
FORBIDDEN_RESPONSE = _fixed_response(b"403 Forbidden", FORBIDDEN_BODY)
BUSY_RESPONSE = _fixed_response(b"503 Service Unavailable", b'{"error":"too many connections; try again"}')


def gated_protocol(server: "HttpServer") -> type[H11Protocol]:
    """uvicorn's h11 protocol, but a peer the allow-list refuses gets a fixed 403, and one over the connection caps (per
    address, in total) a fixed 503, and is closed in `connection_made`: nothing it sent is parsed. An admitted
    connection that does not deliver a request head within HEAD_TIMEOUT_SECONDS is closed."""

    class GatedH11Protocol(H11Protocol):
        refused = False
        admitted: str | None = None
        head_timer: asyncio.TimerHandle | None = None

        def connection_made(self, transport):  # type: ignore[override]
            host = peer_host(transport)
            if not server.config.allows(host):
                self._refuse(transport, FORBIDDEN_RESPONSE, host, "not in the allow-list", "not_allowed")
                return
            slot = server.admit(host)
            if slot is None:
                self._refuse(transport, BUSY_RESPONSE, host, "too many connections", "busy")
                return
            self.admitted = slot
            super().connection_made(transport)
            self._arm_head_timer()

        def _refuse(self, transport, response: bytes, host: str | None, reason: str, code: str) -> None:
            self.refused = True
            transport.write(response)
            transport.close()
            server.manager.rejected(server.config.kind, host, reason, code=code)

        def _arm_head_timer(self) -> None:
            self.head_timer = self.loop.call_later(HEAD_TIMEOUT_SECONDS, self._head_timeout)

        def _cancel_head_timer(self) -> None:
            if self.head_timer is not None:
                self.head_timer.cancel()
                self.head_timer = None

        def _head_timeout(self) -> None:
            self.head_timer = None
            if not self.transport.is_closing():
                self.transport.close()

        def data_received(self, data: bytes) -> None:
            if self.refused:
                return
            if self.head_timer is None and (self.cycle is None or self.cycle.response_complete):
                self._arm_head_timer()  # the next request has begun: its head has the same deadline
            super().data_received(data)

        def handle_events(self) -> None:
            super().handle_events()
            if self.cycle is not None and not self.cycle.response_complete:
                self._cancel_head_timer()  # a request head was parsed: its body and answer have limits of their own

        def eof_received(self) -> None:
            if not self.refused:
                super().eof_received()

        def connection_lost(self, exc: Exception | None) -> None:
            if self.refused:
                return
            self._cancel_head_timer()
            if self.admitted is not None:
                server.release(self.admitted)
                self.admitted = None
            super().connection_lost(exc)

    return GatedH11Protocol


class HttpServer:
    """An emulation spoken over HTTP (Ollama): `app` served by a uvicorn server of its own on a socket RMT bound. Open
    connections are capped at accept, per address (`max_connections_per_address`) and in total (`max_connections`),
    idle ones included, so neither file descriptors nor slots can be used up by sockets that send nothing."""

    def __init__(self, manager: "EmulationManager", config: "EmulationConfig", app_factory: Callable[["HttpServer"], Any]):
        self.manager = manager
        self.config = config
        self.app = app_factory(self)
        self._server: uvicorn.Server | None = None
        self._open: Counter[str] = Counter()

    def admit(self, host: str | None) -> str | None:
        """A connection slot for `host` (the key to release it with), or None when a cap is reached."""
        options = self.config.options
        address = peer_address(host)
        key = str(address) if address is not None else str(host or "unknown")
        total = options.max_connections
        # One address never holds every slot (when there is more than one): another address always finds one.
        per_address = min(options.max_connections_per_address, max(1, total - 1))
        if sum(self._open.values()) >= total or self._open[key] >= per_address:
            return None
        self._open[key] += 1
        return key

    def release(self, key: str) -> None:
        self._open[key] -= 1
        if self._open[key] <= 0:
            del self._open[key]

    @property
    def active_connections(self) -> int:
        return len(self._server.server_state.connections) if self._server is not None else 0

    def configure(self, config: "EmulationConfig") -> None:
        """New settings on the same address: the next request reads them. Every connection of a peer the allow-list no
        longer admits is closed, a request in progress included (a stream ends there; the engine logs the hang-up)."""
        self.config = config
        if self._server is None:
            return
        for connection in list(self._server.server_state.connections):
            client = getattr(connection, "client", None)
            if not config.allows(client[0] if client else None):
                transport = getattr(connection, "transport", None)
                if transport is not None and not transport.is_closing():
                    transport.close()

    async def serve(self, sock: socket.socket) -> None:
        # No limit_concurrency: uvicorn counts idle connections against it and answers every request 503 once they
        # fill it; the caps are applied at accept instead (`admit`).
        config = uvicorn.Config(
            self.app, lifespan="off", proxy_headers=False, log_config=None, http=gated_protocol(self),
            h11_max_incomplete_event_size=MAX_HEAD_BYTES, timeout_keep_alive=5,
            timeout_graceful_shutdown=int(STOP_GRACE_SECONDS), server_header=False,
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
        # Why RMT cancelled a connection's task ("access_removed", "shutting_down"): the handler tells its client.
        self._cut: dict[asyncio.Task, str] = {}
        self._stop = asyncio.Event()

    def cut_reason(self, task: asyncio.Task | None) -> str | None:
        """Why RMT cancelled `task`, or None when the cancellation is not RMT's (it must then propagate)."""
        return self._cut.get(task) if task is not None else None

    @property
    def active_connections(self) -> int:
        return len(self._connections)

    def configure(self, config: "EmulationConfig") -> None:
        self.config = config
        for task, writer in list(self._connections.items()):
            if not config.allows(peer_host(writer.transport)):
                self._cut[task] = "access_removed"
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
                self._cut[task] = "shutting_down"
                task.cancel()
            await asyncio.gather(*still, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host = peer_host(writer.transport)
        config = self.config
        refusal = None
        if not config.allows(host):
            refusal = ("forbidden", "not in the allow-list", "not_allowed")
        elif len(self._connections) >= getattr(config.options, "max_connections", 8):
            refusal = ("busy", "too many connections", "busy")
        if refusal is not None:
            self.manager.rejected(config.kind, host, refusal[1], code=refusal[2])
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
            self._cut.pop(task, None)
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 1.0)
