"""Kiosk display (`/kioskTopology`): a wall-mounted screen that shows the live topology without any admin access.

The kiosk is OFF until an admin enables it in Settings. A screen is unlocked only with the 10-digit kiosk passcode
(`POST /api/auth/kiosk-login`, checked against its stored Argon2 hash); that ends the admin session in that browser
and sets a separate, read-only kiosk cookie. That token is only accepted by
`/api/kiosk/topology` (snapshot) and `/api/kiosk/topology/stream` (live events), and both apply the admin's privacy
choices server side: users not ticked as shown and hidden keys are stripped from every payload, model names too
when they are off, and the gateway host's CPU / memory are only sent while "Show Hardware Metrics on Kiosk" is on. The kiosk is strictly isolated from the admin session: an admin cookie never unlocks it, a
browser carrying one is always shown the keypad (and an admin login drops any kiosk cookie).
A new passcode or switching the kiosk off ends every kiosk session at once (`pcv` in the token)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from typing import Any

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_gateway import KIOSK_PASSCODE_DIGITS, get_or_create_gateway_settings
from app.api.admin_keys import compute_stats
from app.api.auth import LoginRateLimiter, client_ip
from app.api.deps import get_db
from app.api.schemas import KioskLoginRequest, MessageOut
from app.api.ws import Heartbeat, hardware_event, hardware_sample, in_flight_ids, in_flight_snapshot
from app.core.security import create_kiosk_token, decode_kiosk_token, verify_password_async
from app.db.models import ApiKey, BackendServer, GatewaySettings, ModelRoute, User
from app.services.avatars import avatar_url
from app.services.emulation.manager import ADMIN_ONLY_EVENTS
from app.services.endpoints import TEXT_ENDPOINTS
from app.services.event_bus import make_event

log = logging.getLogger("rmt.kiosk")

router = APIRouter(prefix="/api/kiosk", tags=["kiosk"])
auth_router = APIRouter(prefix="/api/auth", tags=["auth"])

KIOSK_TOKEN_MINUTES = 60 * 24 * 30  # a wall display stays unlocked for a month (or until the passcode changes)
KIOSK_DISABLED = "Kiosk Mode is disabled in Settings."
HIDDEN_MODEL = "model hidden"
HEARTBEAT_SECONDS = 20.0
HARDWARE_SECONDS = 2.0
KIOSK_PASSCODE_RE = re.compile(rf"[0-9]{{{KIOSK_PASSCODE_DIGITS}}}")
# Event fields that carry model names / free text that may contain them.
MODEL_FIELDS = ("model", "requested_model", "upstream_model")


class KioskStatus(BaseModel):
    enabled: bool
    passcode_set: bool
    unlocked: bool
    gateway_name: str


def kiosk_cookie_name(request: Request | WebSocket) -> str:
    return f"{request.app.state.settings.cookie_name}_kiosk"


def passcode_version(row: GatewaySettings) -> str:
    """Changes whenever a new passcode is generated: tokens carrying an older version are no longer accepted."""
    return hashlib.sha256((row.kiosk_passcode_hash or "").encode()).hexdigest()[:16]


def _kiosk_limiter(request: Request) -> LoginRateLimiter:
    limiter = getattr(request.app.state, "kiosk_limiter", None)
    if limiter is None:
        limiter = request.app.state.kiosk_limiter = LoginRateLimiter(request.app.state.settings.login_max_failures_per_minute)
    return limiter


def _token_valid(conn: Request | WebSocket, row: GatewaySettings) -> bool:
    """A kiosk session exists only while the kiosk is on and the passcode it was unlocked with is still current
    (and unexpired: `decode_kiosk_token` checks `exp`). Without a stored passcode no kiosk token is ever valid, and
    a browser that also carries an admin session cookie is locked: the kiosk never runs on an admin's session."""
    app = conn.app
    token = conn.cookies.get(kiosk_cookie_name(conn))
    if not token or not row.kiosk_enabled or not row.kiosk_passcode_hash:
        return False
    if conn.cookies.get(app.state.settings.cookie_name):
        return False
    try:
        payload = decode_kiosk_token(app.state.secret, token)
    except jwt.PyJWTError:
        return False
    return payload.get("pcv") == passcode_version(row)


def _drop_admin_session(request: Request, response: Response) -> None:
    settings = request.app.state.settings
    response.delete_cookie(key=settings.cookie_name, path="/", httponly=True, secure=settings.effective_cookie_secure, samesite="strict")


def _set_kiosk_cookie(request: Request, response: Response, row: GatewaySettings) -> None:
    settings = request.app.state.settings
    token = create_kiosk_token(request.app.state.secret, passcode_version(row), KIOSK_TOKEN_MINUTES)
    response.set_cookie(
        key=kiosk_cookie_name(request), value=token, max_age=KIOSK_TOKEN_MINUTES * 60, httponly=True,
        secure=settings.effective_cookie_secure, samesite="strict", path="/",
    )


async def require_kiosk(request: Request, session: AsyncSession = Depends(get_db)) -> GatewaySettings:
    row = await get_or_create_gateway_settings(session)
    if not row.kiosk_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=KIOSK_DISABLED)
    if not _token_valid(request, row):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Kiosk is locked. Enter the kiosk passcode.")
    return row


# ---------------------------------------------------------------------------------------------------- unlock / lock
@auth_router.post("/kiosk-login", response_model=MessageOut)
async def kiosk_login(body: KioskLoginRequest, request: Request, response: Response, session: AsyncSession = Depends(get_db)):
    limiter = _kiosk_limiter(request)
    ip = client_ip(request)
    row = await get_or_create_gateway_settings(session)
    if not row.kiosk_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=KIOSK_DISABLED)
    # Checked and counted in one step before the passcode is verified, so a concurrent burst is limited too.
    if not limiter.acquire(ip):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many wrong passcodes. Try again in a minute.", headers={"Retry-After": "60"})
    # Exactly the 10 digits that were generated: anything else is a wrong passcode, never normalised into one.
    passcode = body.passcode.strip()
    if not row.kiosk_passcode_hash or not KIOSK_PASSCODE_RE.fullmatch(passcode) or not await verify_password_async(passcode, row.kiosk_passcode_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong kiosk passcode.")
    limiter.reset(ip)
    _drop_admin_session(request, response)
    _set_kiosk_cookie(request, response, row)
    return MessageOut(message="Kiosk unlocked")


@auth_router.post("/kiosk-logout", response_model=MessageOut)
async def kiosk_logout(request: Request, response: Response):
    settings = request.app.state.settings
    response.delete_cookie(key=kiosk_cookie_name(request), path="/", httponly=True, secure=settings.effective_cookie_secure, samesite="strict")
    return MessageOut(message="Kiosk locked")


# ---------------------------------------------------------------------------------------------------- read-only data
@router.get("/status", response_model=KioskStatus)
async def kiosk_status(request: Request, session: AsyncSession = Depends(get_db)):
    """Public: whether the kiosk is enabled and whether this browser is unlocked (nothing else is revealed)."""
    row = await get_or_create_gateway_settings(session)
    return KioskStatus(
        enabled=bool(row.kiosk_enabled),
        passcode_set=bool(row.kiosk_passcode_hash),
        unlocked=_token_valid(request, row),
        gateway_name=row.name,
    )


class KioskPrivacy:
    """The admin's kiosk visibility choices, applied to every payload the kiosk receives."""

    def __init__(self, row: GatewaySettings):
        self.show_users = bool(row.kiosk_show_users)
        self.show_keys = bool(row.kiosk_show_keys)
        self.show_models = bool(row.kiosk_show_models)
        self.shown_users = {int(v) for v in row.kiosk_shown_users or []}
        self.hidden_keys = {int(v) for v in row.kiosk_hidden_keys or []}

    def user_visible(self, user_id: Any) -> bool:
        return self.show_users and user_id is not None and int(user_id) in self.shown_users

    def key_visible(self, key_id: Any) -> bool:
        return self.show_keys and key_id is not None and int(key_id) not in self.hidden_keys

    def event(self, event: dict) -> dict:
        out = dict(event)
        if "user_id" in out and not self.user_visible(out.get("user_id")):
            out["user_id"] = None
            out["username"] = None
        if "api_key_id" in out or "api_key" in out:
            if not self.key_visible(out.get("api_key_id")):
                out["api_key_id"] = None
                out["api_key"] = None
        out.pop("mac_address", None)
        if not self.show_models:
            for name in MODEL_FIELDS:
                if out.get(name):
                    out[name] = HIDDEN_MODEL
            out.pop("message", None)
            out.pop("reason", None)
            # Advanced Settings applied to a leg (names, a header count): hidden together with the models.
            out.pop("applied_params", None)
            out.pop("applied_headers", None)
            # So is what a media or classification leg carries (speech, a transcription, an image, a label): its
            # endpoint names it.
            if out.get("endpoint") and str(out["endpoint"]) not in TEXT_ENDPOINTS:
                out.pop("endpoint", None)
            # And the emulation a request came through ("via Wyoming" is speech): /v1 requests carry no source.
            out.pop("source", None)
        return out


def _backend_out(b: BackendServer) -> dict:
    return {
        "id": b.id, "name": b.name, "provider_type": b.provider_type.value, "status": b.status.value,
        "latency_ms": b.last_latency_ms, "wol_enabled": b.wol_enabled, "avatar_url": avatar_url(b.avatar_path),
        "last_checked_at": b.last_checked_at.isoformat() if b.last_checked_at else None,
    }


@router.get("/topology")
async def kiosk_topology(request: Request, row: GatewaySettings = Depends(require_kiosk), session: AsyncSession = Depends(get_db)):
    privacy = KioskPrivacy(row)
    backends = (await session.execute(select(BackendServer).where(BackendServer.is_enabled.is_(True)).order_by(BackendServer.id))).scalars().all()
    users = (await session.execute(select(User).where(User.is_active.is_(True)).order_by(User.id))).scalars().all()
    keys = (await session.execute(select(ApiKey).where(ApiKey.is_active.is_(True)).order_by(ApiKey.id))).scalars().all()
    routes = (await session.execute(select(ModelRoute).where(ModelRoute.is_enabled.is_(True)))).scalars().unique().all()

    models: dict[int, set[str]] = {b.id: set(b.model_names) for b in backends}
    for route in routes:
        ids = [route.primary_backend_id, route.fallback_backend_id, *(t.backend_id for t in route.race_targets)]
        for backend_id in ids:
            if backend_id in models and route.public_model_name != "*":
                models[backend_id].add(route.public_model_name)

    stats = (await compute_stats(request, session, None)).model_dump()
    stats["requests_by_user"] = {k: v for k, v in stats["requests_by_user"].items() if privacy.user_visible(k)}
    stats["tokens_by_user"] = {k: v for k, v in (stats.get("tokens_by_user") or {}).items() if privacy.user_visible(k)}
    stats["requests_by_api_key"] = {k: v for k, v in stats["requests_by_api_key"].items() if privacy.key_visible(k)}
    stats["tokens_by_api_key"] = {k: v for k, v in (stats.get("tokens_by_api_key") or {}).items() if privacy.key_visible(k)}
    all_models = sorted(set().union(*models.values())) if models else []
    return {
        "gateway_name": row.name,
        "show_users": privacy.show_users,
        "show_keys": privacy.show_keys,
        "show_models": privacy.show_models,
        "auto_fit": bool(row.kiosk_auto_fit),
        "show_tags": bool(row.kiosk_show_tags),
        "show_hardware": bool(row.kiosk_show_hardware),
        "max_lanes": int(row.topology_max_lanes or 5),
        "backends": [_backend_out(b) for b in backends],
        "users": [{"id": u.id, "username": u.username} for u in users if privacy.user_visible(u.id)],
        "keys": [
            {
                "id": k.id, "name": k.name, "is_active": k.is_active,
                "user_id": k.user_id if privacy.user_visible(k.user_id) else None,
            }
            for k in keys
            if privacy.key_visible(k.id)
        ],
        "models_by_backend": {str(bid): sorted(names) for bid, names in models.items()} if privacy.show_models else {},
        "total_models": len(all_models),
        "stats": stats,
    }


@router.websocket("/topology/stream")
async def kiosk_stream(websocket: WebSocket) -> None:
    async with websocket.app.state.db.session_factory() as session:
        row = await session.get(GatewaySettings, 1)
        backends = (await session.execute(select(BackendServer).where(BackendServer.is_enabled.is_(True)).order_by(BackendServer.id))).scalars().all()
    if row is None or not _token_valid(websocket, row):
        await websocket.close(code=1008, reason="kiosk locked")
        return
    privacy = KioskPrivacy(row)
    version = passcode_version(row)
    # "Show Hardware Metrics on Kiosk", re-read with every heartbeat so a change reaches open kiosks.
    show_hardware = bool(row.kiosk_show_hardware)
    await websocket.accept()
    subscription = websocket.app.state.event_bus.subscribe()
    metrics = websocket.app.state.metrics

    def snapshot_event(current: list[BackendServer]) -> dict:
        extra = {"hardware": hardware_sample(websocket.app)} if show_hardware else {}
        return make_event(
            "SNAPSHOT", backends=[_backend_out(b) for b in current], active_connections=metrics.active_connections_total(),
            in_flight=in_flight_snapshot(websocket.app, lambda _event: True, privacy.event), **extra,
        )

    async def snapshot() -> dict:
        async with websocket.app.state.db.session_factory() as session:
            current = (await session.execute(select(BackendServer).where(BackendServer.is_enabled.is_(True)).order_by(BackendServer.id))).scalars().all()
        return snapshot_event(current)

    try:
        # Pushed before any live event, so a kiosk opened mid-request draws every request already in flight.
        await websocket.send_json(snapshot_event(backends))

        async def reader() -> None:
            while True:
                if await websocket.receive_text() == "snapshot":
                    await websocket.send_json(await snapshot())

        async def current_settings() -> GatewaySettings | None:
            """The settings row while this kiosk session is still valid (kiosk on, same passcode), else None."""
            async with websocket.app.state.db.session_factory() as session:
                current = await session.get(GatewaySettings, 1)
            if current is None or not current.kiosk_enabled or passcode_version(current) != version:
                return None
            return current

        async def writer() -> None:
            nonlocal privacy, show_hardware
            heartbeat = Heartbeat(HEARTBEAT_SECONDS)
            hardware = Heartbeat(HARDWARE_SECONDS)
            while True:
                try:
                    timeout = min(heartbeat.timeout(), hardware.timeout()) if show_hardware else heartbeat.timeout()
                    event = await asyncio.wait_for(subscription.get(), timeout=timeout)
                    if event.get("type") not in ADMIN_ONLY_EVENTS:  # emulation listener news is for admins only
                        await websocket.send_json(privacy.event(event))
                except asyncio.TimeoutError:
                    pass
                if show_hardware and hardware.due():
                    hardware.beat()
                    frame = hardware_event(websocket.app)
                    if frame is not None:
                        await websocket.send_json(frame)
                if not heartbeat.due():
                    continue
                # A heartbeat is also the moment to notice a disabled kiosk, a new passcode or a changed setting.
                current = await current_settings()
                if current is None:
                    await websocket.close(code=1008, reason="kiosk locked")
                    return
                # The users and keys shown follow the settings too: a deleted user's id leaves the list, and a new user
                # who gets that id is not shown by a list read before.
                privacy = KioskPrivacy(current)
                show_hardware = bool(current.kiosk_show_hardware)
                heartbeat.beat()
                await websocket.send_json(make_event(
                    "HEARTBEAT", active_connections=metrics.active_connections_total(),
                    in_flight_ids=in_flight_ids(websocket.app, lambda _event: True),
                ))

        tasks = {asyncio.create_task(reader()), asyncio.create_task(writer())}
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (WebSocketDisconnect, RuntimeError)):
                log.debug("kiosk websocket task ended: %r", exc)
    except WebSocketDisconnect:
        pass
    finally:
        subscription.close()
