"""Gateway settings: identity & network (name, alias slug, public base URL, /v1 on the admin port),
authentication mode (API keys required or not), privacy (chat content logging, OFF by default), the Smart
Auto-Routing default rule and the kiosk display (switch, privacy filters, 10-digit passcode)."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_admin, require_user
from app.api.schemas import GatewaySettingsOut, GatewaySettingsUpdate, KioskPasscodeOut
from app.core.security import hash_password_async
from app.db import references
from app.db.models import GatewaySettings, utcnow
from app.db.urls import engine_of

router = APIRouter(prefix="/api/admin/gateway", tags=["admin:gateway"])


async def get_or_create_gateway_settings(session: AsyncSession) -> GatewaySettings:
    row = await session.get(GatewaySettings, 1)
    if row is None:
        row = GatewaySettings(id=1, name="RMT Gateway")
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row


def api_paths(slug: str | None) -> list[str]:
    paths = ["/v1"]
    if slug:
        paths.append(f"/api/{slug}/v1")
    return paths


def settings_out(request: Request, row: GatewaySettings) -> GatewaySettingsOut:
    app_settings = request.app.state.settings
    return GatewaySettingsOut(
        name=row.name,
        endpoint_slug=row.endpoint_slug,
        api_paths=api_paths(row.endpoint_slug),
        public_base_url=row.public_base_url or None,
        allow_v1_on_admin_port=bool(row.allow_v1_on_admin_port),
        require_api_keys=bool(row.require_api_keys),
        emulate_requested_model=bool(row.emulate_requested_model),
        log_chat_content=bool(row.log_chat_content),
        smart_auto_routing_enabled=bool(row.smart_auto_routing_enabled),
        kiosk_enabled=bool(row.kiosk_enabled),
        kiosk_show_users=bool(row.kiosk_show_users),
        kiosk_shown_users=list(row.kiosk_shown_users or []),
        kiosk_show_keys=bool(row.kiosk_show_keys),
        kiosk_hidden_keys=list(row.kiosk_hidden_keys or []),
        kiosk_show_models=bool(row.kiosk_show_models),
        kiosk_show_tags=bool(row.kiosk_show_tags),
        kiosk_show_hardware=bool(row.kiosk_show_hardware),
        kiosk_auto_fit=bool(row.kiosk_auto_fit),
        topology_max_lanes=int(row.topology_max_lanes or 5),
        kiosk_passcode_set=bool(row.kiosk_passcode_hash),
        kiosk_passcode_set_at=row.kiosk_passcode_set_at,
        admin_port=app_settings.effective_port,
        admin_tls=app_settings.tls_enabled,
        api_port=app_settings.effective_api_port,
        api_tls=app_settings.api_tls_enabled,
        api_enabled=app_settings.effective_api_port is not None,
        database_engine=engine_of(app_settings.effective_database_url),
        database_url_forced=app_settings.database_url_is_forced,
        updated_at=row.updated_at,
    )


@router.get("", response_model=GatewaySettingsOut, dependencies=[Depends(require_user)])
async def read_gateway_settings(request: Request, session: AsyncSession = Depends(get_db)):
    """Readable by every logged-in account: the endpoint banner needs the URL layout."""
    return settings_out(request, await get_or_create_gateway_settings(session))


@router.put("", response_model=GatewaySettingsOut, dependencies=[Depends(require_admin)])
async def update_gateway_settings(body: GatewaySettingsUpdate, request: Request, session: AsyncSession = Depends(get_db)):
    lists = ("kiosk_shown_users", "kiosk_hidden_keys")
    async with references.turn(session, needed=any(getattr(body, listing) is not None for listing in lists)):
        return await _update_gateway_settings(body, request, session, lists)


async def _update_gateway_settings(body: GatewaySettingsUpdate, request: Request, session: AsyncSession, lists: tuple[str, ...]) -> GatewaySettingsOut:
    row = await get_or_create_gateway_settings(session)
    if body.name is not None:
        row.name = body.name
    if "endpoint_slug" in body.model_fields_set:
        row.endpoint_slug = body.endpoint_slug or None
    if "public_base_url" in body.model_fields_set:
        row.public_base_url = body.public_base_url or None
    for flag in (
        "allow_v1_on_admin_port", "require_api_keys", "emulate_requested_model", "log_chat_content",
        "smart_auto_routing_enabled", "kiosk_enabled", "kiosk_show_users", "kiosk_show_keys", "kiosk_show_models",
        "kiosk_show_tags", "kiosk_show_hardware", "kiosk_auto_fit", "topology_max_lanes",
    ):
        value = getattr(body, flag)
        if value is not None:
            setattr(row, flag, value)
    for listing in lists:
        value = getattr(body, listing)
        if value is not None:
            # A user or key deleted while the settings page was open is dropped, never stored for a later row to inherit.
            setattr(row, listing, sorted(set(await references.keep_existing(session, getattr(GatewaySettings, listing), value))))
    await session.commit()
    await session.refresh(row)
    request.app.state.gateway_slug = row.endpoint_slug
    request.app.state.gateway.update_from_row(row)
    return settings_out(request, row)


# 10 digits = 10^10 codes; with the per-IP failure limit on /api/auth/kiosk-login that is not guessable.
KIOSK_PASSCODE_DIGITS = 10


def generate_kiosk_passcode() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(KIOSK_PASSCODE_DIGITS))


@router.post("/kiosk-passcode", response_model=KioskPasscodeOut, dependencies=[Depends(require_admin)])
async def generate_kiosk_passcode_endpoint(session: AsyncSession = Depends(get_db)):
    """Create a new kiosk passcode. It is returned exactly once; only its hash is stored, and every kiosk
    session unlocked with the previous code ends."""
    row = await get_or_create_gateway_settings(session)
    passcode = generate_kiosk_passcode()
    row.kiosk_passcode_hash = await hash_password_async(passcode)
    row.kiosk_passcode_set_at = utcnow()
    await session.commit()
    return KioskPasscodeOut(passcode=passcode, set_at=row.kiosk_passcode_set_at)
