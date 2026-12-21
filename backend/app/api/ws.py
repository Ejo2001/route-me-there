"""Real-time topology WebSocket: streams event-bus events to authenticated sessions.

Admins receive everything. Standard users receive only the traffic of their own API keys (events tagged with their
user_id) plus status changes of the servers they are allowed to use, so the topology they see is their own.
Every socket also gets the gateway host's CPU / memory (`HARDWARE`, every `HARDWARE_SECONDS`, and in the SNAPSHOT):
sent per socket, never over the event bus, because each replica measures its own machine."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.api.deps import websocket_token, websocket_user
from app.db.models import BackendServer, User
from app.services.avatars import avatar_url
from app.services.emulation.manager import ADMIN_ONLY_EVENTS
from app.services.event_bus import make_event

log = logging.getLogger("rmt.ws")
router = APIRouter(tags=["realtime"])

HEARTBEAT_SECONDS = 20.0
HARDWARE_SECONDS = 2.0
ALWAYS_FORWARD = {"HEARTBEAT", "SNAPSHOT", "HARDWARE"}


def event_visible(event: dict, user: User) -> bool:
    """Scope rule for standard users: own traffic, permitted servers, nothing else (no emulation listener news)."""
    if event.get("type") in ADMIN_ONLY_EVENTS:
        return user.is_admin
    if user.is_admin or event.get("type") in ALWAYS_FORWARD:
        return True
    if "user_id" in event:
        return event.get("user_id") == user.id
    backend_id = event.get("backend_id")
    if backend_id is not None:
        return user.backend_allowed(int(backend_id))
    return True


def in_flight_snapshot(app, visible: Callable[[dict], bool], transform: Callable[[dict], dict] | None = None) -> list[dict]:
    """Requests already running when a topology connects (it missed their REQUEST_STARTED): replayed by the UI."""
    engine = getattr(app.state, "router_engine", None)
    if engine is None:
        return []
    requests = engine.in_flight.snapshot(visible)
    if transform is not None:
        for request in requests:
            request["events"] = [transform(event) for event in request["events"]]
    return requests


def in_flight_ids(app, visible: Callable[[dict], bool]) -> list[str]:
    """Requests still open on the gateway (queued ones included): the UI keeps them alive however silent they are."""
    engine = getattr(app.state, "router_engine", None)
    return engine.in_flight.ids(visible) if engine is not None else []


def hardware_sample(app) -> dict | None:
    """CPU / memory of the machine this gateway runs on (None before the services started)."""
    monitor = getattr(app.state, "hardware", None)
    return monitor.sample() if monitor is not None else None


def hardware_event(app) -> dict | None:
    sample = hardware_sample(app)
    return make_event("HARDWARE", **sample) if sample is not None else None


class Heartbeat:
    """A HEARTBEAT at least every `interval` seconds, also while other events keep the socket busy."""

    def __init__(self, interval: float | None = None) -> None:
        self.interval = HEARTBEAT_SECONDS if interval is None else interval
        self.last = time.monotonic()

    def timeout(self) -> float:
        return max(0.0, self.interval - (time.monotonic() - self.last))

    def due(self) -> bool:
        return self.timeout() <= 0

    def beat(self) -> None:
        self.last = time.monotonic()


async def _snapshot(websocket: WebSocket, user: User) -> dict:
    async with websocket.app.state.db.session_factory() as session:
        backends = (await session.execute(select(BackendServer).order_by(BackendServer.id))).scalars().all()
    return make_event(
        "SNAPSHOT",
        backends=[
            {
                "id": b.id,
                "name": b.name,
                "provider_type": b.provider_type.value,
                "status": b.status.value,
                "latency_ms": b.last_latency_ms,
                "wol_enabled": b.wol_enabled,
                "mac_address": b.mac_address,
                "avatar_url": avatar_url(b.avatar_path),
                "last_checked_at": b.last_checked_at.isoformat() if b.last_checked_at else None,
            }
            for b in backends
            if user.backend_allowed(b.id)
        ],
        active_connections=websocket.app.state.metrics.active_connections_total(),
        in_flight=in_flight_snapshot(websocket.app, lambda event: event_visible(event, user)),
        hardware=hardware_sample(websocket.app),
        user_id=user.id,
        username=user.username,
        role=user.role.value,
    )


@router.websocket("/api/ws/events")
async def events_websocket(websocket: WebSocket) -> None:
    token = websocket_token(websocket)
    user = await websocket_user(websocket, token)
    if user is None:
        await websocket.close(code=1008, reason="authentication required")
        return
    await websocket.accept()
    bus = websocket.app.state.event_bus
    subscription = bus.subscribe()
    try:
        await websocket.send_json(await _snapshot(websocket, user))

        async def reader() -> None:
            # Drain client frames (pings / ignored messages) and detect disconnects.
            while True:
                message = await websocket.receive_text()
                if message == "snapshot":
                    await websocket.send_json(await _snapshot(websocket, user))

        async def writer() -> None:
            nonlocal user
            heartbeat = Heartbeat()
            hardware = Heartbeat(HARDWARE_SECONDS)
            visible = lambda event: event_visible(event, user)  # noqa: E731
            while True:
                try:
                    event = await asyncio.wait_for(subscription.get(), timeout=min(heartbeat.timeout(), hardware.timeout()))
                    if event_visible(event, user):
                        await websocket.send_json(event)
                except asyncio.TimeoutError:
                    pass
                if hardware.due():
                    hardware.beat()
                    frame = hardware_event(websocket.app)
                    if frame is not None:
                        await websocket.send_json(frame)
                if not heartbeat.due():
                    continue
                # The session is checked again: a deleted, deactivated or signed-out account's stream ends here, and
                # an account that got a deleted one's id never sees its traffic on the deleted account's socket. A
                # changed role or server list applies from here on.
                current = await websocket_user(websocket, token)
                if current is None:
                    await websocket.close(code=1008, reason="session ended")
                    return
                user = current
                heartbeat.beat()
                await websocket.send_json(make_event(
                    "HEARTBEAT", active_connections=websocket.app.state.metrics.active_connections_total(),
                    in_flight_ids=in_flight_ids(websocket.app, visible),
                ))

        reader_task = asyncio.create_task(reader())
        writer_task = asyncio.create_task(writer())
        done, pending = await asyncio.wait({reader_task, writer_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (WebSocketDisconnect, RuntimeError)):
                log.debug("websocket task ended: %r", exc)
    except WebSocketDisconnect:
        pass
    finally:
        subscription.close()
