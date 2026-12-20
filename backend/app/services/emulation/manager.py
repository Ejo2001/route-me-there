"""Starts, stops and rebinds the emulation listeners while RMT runs, and reports how each one is doing.

The desired state is the `emulation_settings` table. `reconcile()` compares it with what runs: a disabled kind is
stopped; an enabled one is (re)bound when it is not running or its address changed (the new socket first, then the
old listener stops); anything else (allow-list, auth, acting identity, options) is handed to the running listener.
It runs at start-up (inside the admin listener's lifespan, so the router engine exists), right after a save on this
replica, when another replica announces a save (`EMULATIONS_CHANGED` on the event bus, which Redis fans out) and
every `POLL_SECONDS` as a safety net that also retries a port that could not be opened.

Each replica opens its own sockets and reports its own state (`EMULATION_STATUS`, admin-only, on every change and as a
heartbeat), and keeps the latest report of every other replica, so Settings can say "listening on 1 of 2 replicas;
rmt-b: port in use". A listener problem is a status, never an exception that reaches RMT.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import time
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import select

from app.db.models import EmulationSettings
from app.services.emulation.config import AUTH_NONE, EMULATIONS, EmulationConfig, config_from_row, covers_everyone, everyone_problem, peer_address
from app.services.emulation.listeners import bind_error, bind_socket
from app.services.event_bus import make_event

log = logging.getLogger("rmt.emulation")

POLL_SECONDS = 30.0
# Another replica's report is shown this long after it was last heard.
STATUS_TTL_SECONDS = 90.0
# A refused address is logged at most this often (per emulation and address).
REJECT_LOG_SECONDS = 60.0
# The reason of a refused request kept for the card (it may quote a model name the client sent).
MAX_REASON_CHARS = 300
STATUS_EVENT = "EMULATION_STATUS"
CHANGED_EVENT = "EMULATIONS_CHANGED"
# Events only admins' topology sockets get (never a standard account's, never the kiosk).
ADMIN_ONLY_EVENTS = frozenset({STATUS_EVENT, CHANGED_EVENT})


def default_replica() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def server_factories() -> dict[str, Callable[["EmulationManager", EmulationConfig], Any]]:
    """kind -> the listener that speaks it."""
    from app.services.emulation.ollama_api import ollama_server
    from app.services.emulation.wyoming_server import wyoming_server

    return {"ollama": ollama_server, "wyoming": wyoming_server}


@dataclass
class Running:
    server: Any
    task: asyncio.Task
    address: tuple[str, int]


class EmulationManager:
    def __init__(self, state: Any, settings: Any, replica: str | None = None, factories: dict[str, Callable] | None = None):
        self.state = state
        self.settings = settings
        self.replica = replica or default_replica()
        self.factories = factories or server_factories()
        self.configs: dict[str, EmulationConfig] = {kind: config_from_row(kind, None) for kind in EMULATIONS}
        self.running: dict[str, Running] = {}
        self.status: dict[str, dict[str, Any]] = {kind: self._status(kind, "off") for kind in EMULATIONS}
        self.remote: dict[tuple[str, str], tuple[dict[str, Any], float]] = {}
        self._lock = asyncio.Lock()
        self._tasks: list[asyncio.Task] = []
        self._rejections: dict[tuple[str, str], float] = {}
        self._signature: Any = None
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self, background: bool = True) -> None:
        await self.reconcile()
        if background:
            self._tasks = [
                asyncio.create_task(self._poll(), name="emulation-poll"),
                asyncio.create_task(self._listen(), name="emulation-bus"),
            ]

    async def stop(self) -> None:
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        async with self._lock:
            for kind in list(self.running):
                await self._stop_listener(kind)

    @property
    def reserved_ports(self) -> set[int]:
        """RMT's own listeners: no emulation may take their port."""
        return set(self._reserved())

    def _reserved(self) -> dict[int, str]:
        ports = {self.settings.effective_port: "admin port (the web UI)"}
        if self.settings.effective_api_port is not None:
            ports[self.settings.effective_api_port] = "inference port (/v1)"
        return ports

    def apply_problem(self, config: EmulationConfig) -> str | None:
        """Why an enabled emulation must not listen although it was saved: the settings it was checked against changed
        since (TLS switched on moves the admin port to 8443; PORT / API_PORT changed). Checked on every apply, start-up
        included, before any socket is bound: RMT's own listeners bind after the emulations, and uvicorn exits when
        its port is taken."""
        what = self._reserved().get(config.port)
        if what is not None:
            return f"Port {config.port} is RMT's own {what}: this emulation stays off until you choose another port."
        version = covers_everyone(config.networks) if config.auth_mode == AUTH_NONE else None
        if version is not None:  # a row saved by an older build, or edited by hand
            return f"{everyone_problem(config.allow_cidrs, version)} This emulation stays off until the list is narrowed."
        return None

    async def notify_changed(self) -> None:
        """A save on this replica: apply it here at once and tell the other replicas."""
        await self.reconcile(force=True)
        await self._publish(make_event(CHANGED_EVENT, replica=self.replica))

    async def reconcile(self, force: bool = False) -> None:
        async with self._lock:
            if self._stopping:
                return
            try:
                rows = await self._load()
            except Exception:  # pragma: no cover - the database is away: keep what runs, try again on the next poll
                log.warning("emulation settings could not be read; listeners left as they are", exc_info=True)
                return
            # The save counter, never `updated_at` (second precision on MySQL: two saves in one second look alike).
            signature = tuple(sorted((kind, row.revision) for kind, row in rows.items()))
            retry = any(s["state"] == "error" for s in self.status.values())
            if not force and signature == self._signature and not retry:
                return
            self._signature = signature
            for kind in EMULATIONS:
                await self._apply(kind, config_from_row(kind, rows.get(kind)))

    async def _load(self) -> dict[str, EmulationSettings]:
        async with self.state.db.session_factory() as session:
            rows = (await session.execute(select(EmulationSettings))).scalars().all()
        return {row.kind: row for row in rows if row.kind in EMULATIONS}

    async def _apply(self, kind: str, config: EmulationConfig) -> None:
        self.configs[kind] = config
        running = self.running.get(kind)
        if not config.enabled:
            if running is not None:
                await self._stop_listener(kind)
            await self._set_status(kind, "off")
            return
        problem = self.apply_problem(config)
        if problem is not None:
            if running is not None:
                await self._stop_listener(kind)
            if self.status[kind].get("error") != problem:
                log.warning("%s emulation: %s", EMULATIONS[kind].label, problem)
            await self._set_status(kind, "error", config, error=problem)
            return
        if running is not None and running.address == config.address and not running.task.done():
            running.server.configure(config)
            if self.status[kind]["state"] != "listening":
                await self._set_status(kind, "listening", config)
            return
        try:
            sock = bind_socket(*config.address)
        except OSError as exc:
            if running is not None and running.address[1] == config.port:
                # The same port on another address: the old socket holds it, so it has to go first.
                await self._stop_listener(kind)
                running = None
                try:
                    sock = bind_socket(*config.address)
                except OSError as again:
                    await self._bind_failed(kind, config, again)
                    return
            else:
                if running is not None:
                    await self._stop_listener(kind)  # the settings name another address: the old one stops either way
                await self._bind_failed(kind, config, exc)
                return
        if running is not None:
            await self._stop_listener(kind)
        try:
            server = self.factories[kind](self, config)
        except Exception:  # pragma: no cover - a bug building the listener: a status, never a crash
            sock.close()
            log.exception("the %s emulation could not be started", kind)
            await self._set_status(kind, "error", config, error="The listener could not be started (see the RMT log).")
            return
        task = asyncio.create_task(self._serve(kind, server, sock), name=f"emulation-{kind}")
        self.running[kind] = Running(server, task, config.address)
        log.info("%s emulation listening on %s:%s", EMULATIONS[kind].label, *config.address)
        await self._set_status(kind, "listening", config)

    async def _serve(self, kind: str, server: Any, sock: socket.socket) -> None:
        try:
            await server.serve(sock)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the %s emulation stopped unexpectedly", kind)
            running = self.running.get(kind)
            if running is not None and running.server is server:
                self.running.pop(kind, None)
                await self._set_status(kind, "error", self.configs[kind], error="The listener stopped unexpectedly (see the RMT log); retrying.")
        finally:
            with contextlib.suppress(OSError):
                sock.close()

    async def _bind_failed(self, kind: str, config: EmulationConfig, exc: OSError) -> None:
        message = bind_error(exc, *config.address)
        if self.status[kind].get("error") != message:
            log.warning("%s emulation: %s", EMULATIONS[kind].label, message)
        await self._set_status(kind, "error", config, error=f"{message} Retrying every {POLL_SECONDS:g} s.")

    async def _stop_listener(self, kind: str) -> None:
        running = self.running.pop(kind, None)
        if running is None:
            return
        await self._set_status(kind, "stopping", self.configs.get(kind))
        await running.server.stop()
        try:
            await asyncio.wait_for(asyncio.shield(running.task), timeout=15.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            running.task.cancel()
            await asyncio.gather(running.task, return_exceptions=True)
        except Exception:  # pragma: no cover - already logged by _serve
            pass
        log.info("%s emulation stopped", EMULATIONS[kind].label)

    # ------------------------------------------------------------------ status
    def _status(self, kind: str, state: str, config: EmulationConfig | None = None, error: str | None = None) -> dict[str, Any]:
        previous = getattr(self, "status", {}).get(kind, {})
        return {
            "kind": kind, "replica": self.replica, "state": state,
            "address": config.bind_host if config is not None and state != "off" else None,
            "port": config.port if config is not None and state != "off" else None,
            "error": error, "since": time.time(), "last_rejected": previous.get("last_rejected"),
        }

    async def _set_status(self, kind: str, state: str, config: EmulationConfig | None = None, error: str | None = None) -> None:
        old = self.status.get(kind, {})
        new = self._status(kind, state, config, error)
        if all(old.get(k) == new[k] for k in ("state", "address", "port", "error")):
            return
        self.status[kind] = new
        metrics = getattr(self.state, "metrics", None)
        if metrics is not None:
            metrics.emulation_listener_up.labels(kind=kind).set(1 if state == "listening" else 0)
        await self._publish(make_event(STATUS_EVENT, **self.live_status(kind), changed=True))

    def live_status(self, kind: str) -> dict[str, Any]:
        running = self.running.get(kind)
        return {**self.status[kind], "active_connections": running.server.active_connections if running is not None else 0}

    def replica_statuses(self, kind: str) -> list[dict[str, Any]]:
        """This replica's state first, then every other replica heard from in the last STATUS_TTL_SECONDS."""
        now = time.monotonic()
        others = [status for (replica, k), (status, seen) in sorted(self.remote.items()) if k == kind and now - seen <= STATUS_TTL_SECONDS]
        return [self.live_status(kind), *others]

    def rejected(self, kind: str, host: str | None, reason: str, *, code: str) -> None:
        """A connection the emulation turned away before reading it: `code` "not_allowed" (the allow-list) or "busy"
        (a connection cap). The address is kept as the allow-list compares it (an IPv4-mapped peer as IPv4, no zone),
        so the card can offer to allow exactly that."""
        ip = self._remember(kind, host, {"reason": reason, "code": code})
        metrics = getattr(self.state, "metrics", None)
        if metrics is not None:
            metrics.emulation_rejected_total.labels(kind=kind, reason=reason).inc()
        self._log_refusal(kind, ip, reason)

    def refused_request(self, kind: str, host: str | None, status: int, code: str, reason: str, ref: str | None = None) -> None:
        """A request the emulation answered with a refusal (a missing or invalid key, a model the caller may not use, a
        quota, ...): shown on the card as the last rejected, with its HTTP status. Not counted in
        rmt_emulation_rejected_total, which counts connections refused at accept. `reason` is for admins only and
        never holds a key: the client may have been told less (see access.refused). It may name the key or user, so
        the log line gets the status, the code and `ref` (access.log_ref) instead."""
        ip = self._remember(kind, host, {"reason": reason[:MAX_REASON_CHARS], "code": code, "status": status})
        self._log_refusal(kind, ip, f"HTTP {status}, {code}" + (f", {ref}" if ref else ""))

    def _remember(self, kind: str, host: str | None, what: dict[str, Any]) -> str:
        address = peer_address(host)
        ip = str(address) if address is not None else (host or "unknown")[:64]
        self.status[kind] = {**self.status[kind], "last_rejected": {"ip": ip, "at": time.time(), **what}}
        return ip

    def _log_refusal(self, kind: str, ip: str, reason: str) -> None:
        now = time.monotonic()
        if now - self._rejections.get((kind, ip), -REJECT_LOG_SECONDS) >= REJECT_LOG_SECONDS:
            self._rejections[(kind, ip)] = now
            log.info("%s emulation refused %s: %s", EMULATIONS[kind].label, ip, reason)

    # ------------------------------------------------------------------ background
    async def _publish(self, event: dict[str, Any]) -> None:
        bus = getattr(self.state, "event_bus", None)
        if bus is not None:
            with contextlib.suppress(Exception):
                await bus.publish(event)

    async def _poll(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                await self.reconcile()
                for kind in EMULATIONS:
                    if self.status[kind]["state"] != "off":
                        await self._publish(make_event(STATUS_EVENT, **self.live_status(kind)))
                metrics = getattr(self.state, "metrics", None)
                if metrics is not None:
                    for kind in EMULATIONS:
                        metrics.emulation_connections_active.labels(kind=kind).set(self.live_status(kind)["active_connections"])
            except Exception:  # pragma: no cover - the safety net never dies
                log.warning("emulation poll failed", exc_info=True)

    async def _listen(self) -> None:
        bus = self.state.event_bus
        subscription = bus.subscribe()
        try:
            while True:
                event = await subscription.get()
                kind = event.get("type")
                if kind not in ADMIN_ONLY_EVENTS or event.get("replica") == self.replica:
                    continue
                if kind == CHANGED_EVENT:
                    await self.reconcile(force=True)
                elif kind == STATUS_EVENT and event.get("kind") in EMULATIONS:
                    self.remote[(str(event["replica"]), str(event["kind"]))] = (
                        {k: v for k, v in event.items() if k not in ("type", "ts")}, time.monotonic(),
                    )
        finally:
            subscription.close()
