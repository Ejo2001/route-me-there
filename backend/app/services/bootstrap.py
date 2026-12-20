"""Wiring of shared clients, background services and auxiliary routers into the FastAPI app."""
from __future__ import annotations

import logging

from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import observability, v1_media, v1_proxy, ws
from app.api.v1_proxy import ApiKeyRateLimiter, ApiKeyRejected
from app.core.config import Settings
from app.services.emulation.manager import EmulationManager
from app.services.event_bus import create_event_bus
from app.services.gateway_state import GatewayRuntime
from app.services.hardware import HardwareMonitor
from app.services.health_worker import HealthWorker
from app.services.media_jobs import MediaJobJanitor
from app.services.metrics import Metrics
from app.services.router_engine import MediaStreamAborted, RouterEngine, RoutingError
from app.services.target_settings import redact_validation_error
from app.services.wol_service import WolService

log = logging.getLogger("rmt.bootstrap")


def build_http_client(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """Shared upstream client. Long read timeout so slow prefill on local LLMs does not abort before the first token."""
    timeout = httpx.Timeout(
        connect=settings.upstream_connect_timeout,
        read=settings.upstream_read_timeout,
        write=settings.upstream_write_timeout,
        pool=settings.upstream_pool_timeout,
    )
    limits = httpx.Limits(max_connections=256, max_keepalive_connections=64, keepalive_expiry=60.0)
    kwargs: dict = {"timeout": timeout, "limits": limits, "follow_redirects": False, "http2": False}
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.AsyncClient(**kwargs)


async def start_services(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    state = app.state
    state.metrics = Metrics()
    state.http_client = build_http_client(settings, getattr(state, "http_transport", None))
    state.event_bus = create_event_bus(settings.redis_url)
    await state.event_bus.start()
    state.wol_service = WolService(state.http_client, state.secret_box, state.event_bus, state.metrics)
    state.health_worker = HealthWorker(
        settings, state.db.session_factory, state.http_client, state.secret_box, state.event_bus, state.metrics
    )
    state.router_engine = RouterEngine(
        settings, state.db.session_factory, state.http_client, state.secret_box, state.event_bus, state.metrics,
        state.wol_service, state.health_worker, gateway=state.gateway,
    )
    state.api_key_limiter = ApiKeyRateLimiter()
    state.hardware = HardwareMonitor()
    state.media_jobs = MediaJobJanitor(state.db.session_factory)
    await load_gateway_state(app)
    # Emulated providers (all off unless an admin turned one on): their listeners run in this loop, next to the admin
    # and inference listeners; the poll and the cross-replica announcements are background work like the health loop.
    state.emulations = EmulationManager(state, settings)
    try:
        await state.emulations.start(background=not getattr(state, "disable_health_loop", False))
    except Exception:  # an emulation never stops RMT or its admin UI from starting
        log.exception("the emulated providers could not be started; RMT runs without them")
    if not getattr(state, "disable_health_loop", False):
        await state.health_worker.start()
        await state.media_jobs.start()


async def load_gateway_state(app: FastAPI) -> None:
    """Mirror the gateway_settings row into app.state (alias slug, auth mode, privacy flags); the settings API keeps it current."""
    from app.db.models import GatewaySettings

    async with app.state.db.session_factory() as session:
        row = await session.get(GatewaySettings, 1)
    app.state.gateway_slug = row.endpoint_slug if row else None
    if getattr(app.state, "gateway", None) is None:
        app.state.gateway = GatewayRuntime()
    app.state.gateway.update_from_row(row)


async def swap_database(app: FastAPI, new_db) -> None:
    """Re-point every service at `new_db` (first-run wizard chose PostgreSQL/MySQL) and dispose the old engine."""
    old = app.state.db
    app.state.db = new_db
    state = app.state
    if getattr(state, "health_worker", None):
        state.health_worker.rebind_sessions(new_db.session_factory)
    if getattr(state, "router_engine", None):
        state.router_engine.rebind_sessions(new_db.session_factory)
    if getattr(state, "media_jobs", None):
        state.media_jobs.rebind_sessions(new_db.session_factory)
    await load_gateway_state(app)
    log.info("switched database to %s", new_db.url.split("@")[-1] if "@" in new_db.url else new_db.url)
    if old is not None and old is not new_db:
        await old.dispose()


async def stop_services(app: FastAPI) -> None:
    state = app.state
    if getattr(state, "emulations", None):
        await state.emulations.stop()
    if getattr(state, "health_worker", None):
        await state.health_worker.stop()
    if getattr(state, "media_jobs", None):
        await state.media_jobs.stop()
    if getattr(state, "wol_service", None):
        await state.wol_service.shutdown()
    if getattr(state, "event_bus", None):
        await state.event_bus.stop()
    if getattr(state, "http_client", None):
        await state.http_client.aclose()


class _QuietAbortedMediaStreams(logging.Filter):
    """Drops the ASGI server's "Exception in ASGI application" record for a media answer cut off upstream: the engine
    logged it as one warning, and the exception only exists to end the response without its last chunk."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _aborted_media_stream(record.exc_info[1] if record.exc_info else None)


def _aborted_media_stream(exc: BaseException | None) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return all(_aborted_media_stream(inner) for inner in exc.exceptions)
    return isinstance(exc, MediaStreamAborted)


def quiet_aborted_media_streams() -> None:
    """Install that filter on Uvicorn's error logger, once per process (Uvicorn's dictConfig keeps logger filters)."""
    logger = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, _QuietAbortedMediaStreams) for f in logger.filters):
        logger.addFilter(_QuietAbortedMediaStreams())


def include_routers(app: FastAPI) -> None:
    app.include_router(v1_proxy.router)
    app.include_router(v1_media.router)
    app.include_router(observability.router)
    app.include_router(ws.router)

    @app.exception_handler(RoutingError)
    async def _routing_error(_: Request, exc: RoutingError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @app.exception_handler(ApiKeyRejected)
    async def _key_rejected(_: Request, exc: ApiKeyRejected):
        return exc.response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's own 422, except that a custom header value (Advanced Settings) is never echoed back.
        errors = [redact_validation_error(error) for error in exc.errors()]
        return await request_validation_exception_handler(request, RequestValidationError(errors, body=exc.body))


RESERVED_PREFIXES = ("/api", "/v1", "/metrics", "/healthz", "/readyz", "/openapi.json")
# The web UI's pages (index.html and the files beside it) keep their URLs to themselves and are never MIME-sniffed,
UI_HEADERS = {"Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff"}
# and no other page may frame them (clickjacking), except the kiosk display: a dashboard (a Home Assistant iframe
# card) may embed it. Inside a frame the app shows nothing but the kiosk (App.tsx `KioskOnlyInFrames`), so in-app
# navigation from there (Lock / Exit Kiosk) never draws the admin UI in the frame.
FRAME_HEADERS = {"Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY"}
KIOSK_PAGE = "kioskTopology"


def mount_frontend(app: FastAPI, settings: Settings) -> None:
    """Serve the built React UI (frontend/dist) with SPA fallback; API paths keep JSON 404s."""
    dist = settings.effective_frontend_dist
    if dist is None:
        return
    dist = Path(dist).resolve()
    index = dist / "index.html"
    if not index.is_file():
        log.warning("FRONTEND_DIST=%s has no index.html; UI will not be served", dist)
        return
    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")
    log.info("Serving web UI from %s", dist)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str):
        path = "/" + full_path
        if path.startswith(RESERVED_PREFIXES):
            raise HTTPException(status_code=404, detail="Not found")
        if full_path:
            candidate = (dist / full_path).resolve()
            if candidate.is_file() and dist in candidate.parents:
                return FileResponse(candidate, headers={**UI_HEADERS, **FRAME_HEADERS})
        framing = {} if full_path == KIOSK_PAGE else FRAME_HEADERS
        return FileResponse(index, headers={"Cache-Control": "no-cache", **UI_HEADERS, **framing})
