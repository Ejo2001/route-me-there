"""Backend server administration: CRUD, connection test, manual WoL, model discovery."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.api.deps import get_db, get_secret_box, require_permission, require_user
from app.api.schemas import (
    BackendCreate,
    BackendOut,
    BackendTestConfig,
    BackendTestConfigResult,
    BackendUpdate,
    ConnectionTestResult,
    DEFAULT_HEALTH_PATHS,
    DiscoveredModel,
    DiscoverResult,
    WakeResult,
    capabilities_problem,
    capability_warnings,
)
from app.core.security import SecretBox
from app.db import references
from app.services.event_bus import make_event
from app.db.models import BackendServer, BackendStatus, User
from app.db.provider_matrix import matrix_payload
from app.services.avatars import clear_avatar, remove_avatar, replace_avatar
from app.services.model_sync import sync_discovered_models
from app.services import wol_service

log = logging.getLogger("rmt.backends")

WOL_DETECT_FAILED = (
    "Wake-on-LAN is on but the server's MAC address could not be detected automatically "
    "(it must be online on the same LAN as RMT). Open Advanced and enter the MAC address or a webhook URL."
)


def _with_warnings(backend: BackendServer, warnings: list[str]) -> BackendOut:
    """The saved server, with the capability warnings of this save (also logged): what the capability matrix does not
    offer for its provider, accepted because 1.2.0 accepted it (deprecated, refused in 2.0)."""
    out = BackendOut.from_model(backend)
    for warning in warnings:
        log.warning("backend %r: %s", backend.name, warning)
    out.capability_warnings = warnings or None
    return out


async def _ensure_wake_method(backend: BackendServer) -> None:
    """A WoL server needs a MAC or a webhook: fill the MAC in from the ARP table when the admin left both blank."""
    if not backend.wol_enabled or backend.mac_address or backend.wol_webhook_url:
        return
    mac = await wol_service.detect_mac(backend.base_url)
    if not mac:
        raise HTTPException(status_code=422, detail=WOL_DETECT_FAILED)
    backend.mac_address = mac


def _moves_server(backend: BackendServer, changes: dict) -> bool:
    """The update points the server at another address or speaks another provider's protocol to it."""
    return any(field in changes and changes[field] != getattr(backend, field) for field in ("base_url", "provider_type"))


def _moves_webhook(backend: BackendServer, changes: dict) -> bool:
    return "wol_webhook_url" in changes and (changes["wol_webhook_url"] or "").strip() != (backend.wol_webhook_url or "").strip()


# Reading is open to every logged-in account (scoped to the servers they may use); changing servers needs the
# `can_manage_backends` ACL (admins always have it).
router = APIRouter(prefix="/api/admin/backends", tags=["admin:backends"], dependencies=[Depends(require_user)])
manage = Depends(require_permission("can_manage_backends"))


async def _get_or_404(session: AsyncSession, backend_id: int, user: User | None = None) -> BackendServer:
    backend = await session.get(BackendServer, backend_id)
    if backend is None or (user is not None and not user.backend_allowed(backend.id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backend not found")
    return backend


@router.get("", response_model=list[BackendOut])
async def list_backends(session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    rows = (await session.execute(select(BackendServer).order_by(BackendServer.id))).scalars().all()
    return [BackendOut.from_model(b) for b in rows if user.backend_allowed(b.id)]


@router.get("/providers")
async def provider_matrix():
    """The capability matrix (`app/db/provider_matrix.py`), read-only: per provider type what may be ticked (`allowed`),
    what a new server starts with (`default`), what a server without stored capabilities is sent (`implicit`), why
    the rest is not offered (`reasons`) and where that was checked (`source`, `checked`). The UI reads it from here
    so it never disagrees with the server's validation."""
    return matrix_payload()


@router.post("/test-config", response_model=BackendTestConfigResult, dependencies=[manage])
async def test_backend_config(
    body: BackendTestConfig,
    request: Request,
    session: AsyncSession = Depends(get_db),
    box: SecretBox = Depends(get_secret_box),
    user: User = Depends(require_user),
):
    """Probe a server from the Add/Edit modal before saving it: reachability, latency and the models it hosts.

    A blank key reuses the stored key of `backend_id`, a server the caller may use, and only while the address and
    provider are still the saved ones: a stored key is never sent anywhere its owner did not point it."""
    from app.services.health_worker import probe_backend
    from app.services.proxy_stream import UpstreamError, discover_backend_models

    api_key = body.api_key or None
    key_note = ""
    existing = await _get_or_404(session, body.backend_id, user) if body.backend_id is not None else None
    if not api_key and existing is not None and existing.encrypted_api_key:
        if existing.base_url == body.base_url and existing.provider_type == body.provider:
            api_key = box.decrypt(existing.encrypted_api_key)
        else:
            key_note = " · the stored API key was not sent because the address or provider changed: enter the key to test with it"
    path = (body.health_check_path or "").strip() or DEFAULT_HEALTH_PATHS[body.provider]
    if not path.startswith("/"):
        path = "/" + path
    candidate = BackendServer(
        name="(unsaved)", provider_type=body.provider, base_url=body.base_url, health_check_path=path,
        health_check_path_custom=True if body.health_check_path_custom else None,
        encrypted_api_key=box.encrypt(api_key) if api_key else None,
    )
    settings = request.app.state.settings
    result = await probe_backend(
        request.app.state.http_client, candidate, api_key,
        timeout=settings.health_probe_timeout_seconds, degraded_latency_ms=settings.health_degraded_latency_ms,
    )
    if result.status not in (BackendStatus.ONLINE, BackendStatus.DEGRADED):
        return BackendTestConfigResult(ok=False, status=result.status, latency_ms=result.latency_ms, detail=(result.detail or "Connection failed") + key_note)
    models: list[str] = []
    note = ""
    discovery_error: str | None = None
    try:
        models = [m["id"] for m in await discover_backend_models(request.app.state.http_client, candidate, box)]
    except UpstreamError as exc:
        discovery_error = str(exc)
        note = f" · model discovery failed ({exc})"
    latency = f"{result.latency_ms:.0f} ms" if result.latency_ms is not None else "n/a"
    prefix = "Connected" if result.status == BackendStatus.ONLINE else f"Degraded ({result.detail})"
    return BackendTestConfigResult(
        ok=True, status=result.status, latency_ms=result.latency_ms,
        detail=f"{prefix} ({latency}) · {len(models)} model{'' if len(models) == 1 else 's'} discovered{note}{key_note}",
        discovered_models=models, discovery_error=discovery_error,
    )


async def _try_sync_models(request: Request, backend: BackendServer, session: AsyncSession) -> list[str]:
    """Best effort: probe, then remember which models the backend hosts (smart auto-routing uses this list)."""
    from app.services.proxy_stream import UpstreamError, discover_backend_models

    result = await request.app.state.health_worker.check_backend(backend, session=session, publish=True, force_http=True)
    if result.status not in (BackendStatus.ONLINE, BackendStatus.DEGRADED):
        return []
    try:
        models = await discover_backend_models(request.app.state.http_client, backend, request.app.state.secret_box)
    except UpstreamError:
        return []
    new = await sync_discovered_models(session, backend, [m["id"] for m in models])
    if new:
        await request.app.state.event_bus.publish(
            make_event("MODELS_SYNCED", backend_id=backend.id, backend=backend.name, models=new, all_models=backend.discovered_models)
        )
    return new


@router.post("", response_model=BackendOut, status_code=status.HTTP_201_CREATED, dependencies=[manage])
async def create_backend(
    body: BackendCreate,
    request: Request,
    session: AsyncSession = Depends(get_db),
    box: SecretBox = Depends(get_secret_box),
):
    data = body.model_dump(exclude={"api_key", "wol_webhook_token"})
    backend = BackendServer(**data)
    if body.api_key:
        backend.encrypted_api_key = box.encrypt(body.api_key)
    if body.wol_webhook_token:
        backend.encrypted_wol_webhook_token = box.encrypt(body.wol_webhook_token)
    await _ensure_wake_method(backend)
    session.add(backend)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A backend with this name already exists")
    await session.refresh(backend)
    await _try_sync_models(request, backend, session)
    return _with_warnings(backend, capability_warnings(body.provider_type, body.capabilities))


@router.get("/{backend_id}", response_model=BackendOut)
async def get_backend(backend_id: int, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    return BackendOut.from_model(await _get_or_404(session, backend_id, user))


@router.put("/{backend_id}", response_model=BackendOut, dependencies=[manage])
async def update_backend(
    backend_id: int,
    body: BackendUpdate,
    request: Request,
    session: AsyncSession = Depends(get_db),
    box: SecretBox = Depends(get_secret_box),
    user: User = Depends(require_user),
):
    backend = await _get_or_404(session, backend_id, user)
    # What the server is sent now (stored, or its provider's implicit set): an update that keeps the provider may keep
    # all of it, even what the capability matrix no longer offers. Only capabilities it adds are checked.
    kept = backend.effective_capabilities
    previous_provider = backend.provider_type
    changes = body.model_dump(exclude_unset=True)
    api_key = changes.pop("api_key", None) if "api_key" in changes else ...
    webhook_token = changes.pop("wol_webhook_token", None) if "wol_webhook_token" in changes else ...
    # A stored secret only ever goes where it was entered for: moving the server (or its wake webhook) drops it unless
    # the same request brings one, so nobody can redirect a key or token they cannot read to a host of their own.
    if api_key is ... and _moves_server(backend, changes):
        api_key = None
    if webhook_token is ... and _moves_webhook(backend, changes):
        webhook_token = None
    for field, value in changes.items():
        if field == "mac_address" and value == "":
            value = None
        if field == "health_check_path" and value is not None:
            value = value.strip() or "/v1/models"
            if not value.startswith("/"):
                value = "/" + value
        if field == "health_check_path_custom":
            value = True if value else None  # only True is stored: NULL is the provider's own check, as before 0020
        setattr(backend, field, value)
    still_sent = kept if backend.provider_type == previous_provider else ()
    problem = capabilities_problem(backend.provider_type, backend.capabilities, still_sent)
    warnings = capability_warnings(backend.provider_type, backend.capabilities, still_sent) if "capabilities" in changes or "provider_type" in changes else []
    if problem:
        await session.rollback()
        raise HTTPException(status_code=422, detail=f"{problem}: change the capabilities together with the provider")
    if api_key is not ...:
        backend.encrypted_api_key = box.encrypt(api_key) if api_key else None
    if webhook_token is not ...:
        backend.encrypted_wol_webhook_token = box.encrypt(webhook_token) if webhook_token else None
    try:
        await _ensure_wake_method(backend)
    except HTTPException:
        await session.rollback()
        raise
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A backend with this name already exists")
    await session.refresh(backend)
    engine = getattr(request.app.state, "router_engine", None)
    if "max_concurrent_requests" in changes and engine is not None:
        engine.load.set_limit(backend.id, backend.max_concurrent_requests)  # a raised limit lets queued requests go
    if {"base_url", "provider_type", "api_key"} & set(changes) or api_key is not ...:
        await _try_sync_models(request, backend, session)  # the model list may have changed with the address/key
    return _with_warnings(backend, warnings)


@router.delete("/{backend_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[manage])
async def delete_backend(backend_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    async with references.turn(session):
        backend = await _get_or_404(session, backend_id, user)
        # Admin-defined routes are kept (primary/fallback -> NULL, race targets cascade); discovered models vanish with
        # the row, its id leaves every access list.
        await references.release(session, backends=[backend.id])
        request.app.state.metrics.remove_backend(backend.name, backend.provider_type.value)
        avatar = backend.avatar_path
        await session.delete(backend)
        await session.commit()
    remove_avatar(request.app.state.settings, avatar)
    engine = getattr(request.app.state, "router_engine", None)
    if engine is not None:
        engine.load.forget_ttft(backend_id)  # a server that gets this id later starts without a first-token history
    return None


@router.put("/{backend_id}/avatar", response_model=BackendOut, dependencies=[manage])
async def set_avatar(backend_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    """Set the picture shown for this server on the topology: the raw PNG / JPEG / WebP / GIF image is the body."""
    backend = await _get_or_404(session, backend_id, user)
    await replace_avatar(request, session, backend, "backend")
    return BackendOut.from_model(backend)


@router.delete("/{backend_id}/avatar", response_model=BackendOut, dependencies=[manage])
async def remove_avatar_of(backend_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    backend = await _get_or_404(session, backend_id, user)
    await clear_avatar(request, session, backend)
    return BackendOut.from_model(backend)


@router.post("/{backend_id}/test", response_model=ConnectionTestResult)
async def test_backend(backend_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    backend = await _get_or_404(session, backend_id, user)
    health_worker = request.app.state.health_worker
    result = await health_worker.check_backend(backend, session=session, publish=True, force_http=True)
    if result.status in (BackendStatus.ONLINE, BackendStatus.DEGRADED):
        from app.services.proxy_stream import UpstreamError, discover_backend_models

        try:
            models = await discover_backend_models(request.app.state.http_client, backend, request.app.state.secret_box)
            await sync_discovered_models(session, backend, [m["id"] for m in models])
        except UpstreamError:
            pass
    return ConnectionTestResult(
        backend_id=backend.id, status=result.status, latency_ms=result.latency_ms, detail=result.detail,
        discovered_models=list(backend.discovered_models or []),
    )


@router.post("/{backend_id}/wake", response_model=WakeResult)
async def wake_backend(backend_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    backend = await _get_or_404(session, backend_id, user)
    if not (backend.mac_address or backend.wol_webhook_url):
        raise HTTPException(
            status_code=422,
            detail="Backend has no MAC address or webhook URL configured",
        )
    result = await request.app.state.wol_service.trigger(backend)
    if backend.status != BackendStatus.ONLINE:
        await request.app.state.health_worker.mark_waking(backend, session)
    return WakeResult(backend_id=backend.id, methods=result.methods, ok=result.ok, detail=result.detail)


@router.post("/{backend_id}/discover", response_model=DiscoverResult)
async def discover_models(backend_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    backend = await _get_or_404(session, backend_id, user)
    from app.services.proxy_stream import UpstreamError, discover_backend_models

    try:
        models = await discover_backend_models(
            request.app.state.http_client, backend, request.app.state.secret_box
        )
    except UpstreamError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Discovery failed: {exc}")
    new = await sync_discovered_models(session, backend, [m["id"] for m in models])
    if new:
        await request.app.state.event_bus.publish(
            make_event("MODELS_SYNCED", backend_id=backend.id, backend=backend.name, models=new, all_models=backend.discovered_models)
        )
    return DiscoverResult(
        backend_id=backend.id,
        models=[DiscoveredModel(id=m["id"], owned_by=m.get("owned_by"), raw=m.get("raw")) for m in models],
        new_models=new,
    )


@router.get("/models/all", response_model=list[str], include_in_schema=False)
async def all_discovered_models(session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    """Deduplicated union of every enabled (and, for standard users, permitted) server's discovered and manual models."""
    rows = (
        await session.execute(
            select(BackendServer.id, BackendServer.discovered_models, BackendServer.manual_models).where(BackendServer.is_enabled.is_(True))
        )
    ).all()
    return sorted({m for bid, models, manual in rows if user.backend_allowed(bid) for m in [*(models or []), *(manual or [])]})
