"""Settings → Emulate other providers: one card per emulated provider (Ollama API, Wyoming speech), every one off
until an admin turns it on. A save is applied at once on this replica (the listener starts, stops or rebinds) and
announced to the others (services/emulation/manager.py). Admin only, and only on the admin listener."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_admin
from app.api.v1_proxy import ClientIdentity, _aware
from app.api.schemas import EmulationList, EmulationOut, EmulationStatusOut, EmulationUpdate, EmulationVisibleOut
from app.db.models import ApiKey, EmulationSettings, User
from app.services.emulation.access import identity_ref
from app.services.emulation.config import EMULATIONS, SettingsProblem, check_bind_host, check_cidrs, check_config, config_from_row
from app.services.emulation.ollama_api import advertised as ollama_advertised
from app.services.emulation.wyoming_server import advertised as wyoming_advertised

router = APIRouter(prefix="/api/admin/emulations", tags=["admin:emulations"], dependencies=[Depends(require_admin)])


async def _rows(session: AsyncSession) -> dict[str, EmulationSettings]:
    rows = (await session.execute(select(EmulationSettings))).scalars().all()
    return {row.kind: row for row in rows if row.kind in EMULATIONS}


async def _out(request: Request, session: AsyncSession, kind: str, row: EmulationSettings | None) -> EmulationOut:
    spec = EMULATIONS[kind]
    config = config_from_row(kind, row)
    name, unrestricted, missing = None, False, config.identity_missing
    if config.acting_kind == "user" and config.acting_user_id is not None:
        user = await session.get(User, config.acting_user_id)
        if user is not None and identity_ref("user", user) == config.acting_ref:
            name, unrestricted = user.username, user.is_admin
        else:
            missing = True  # deleted, and maybe its id given to someone else since
    elif config.acting_kind == "key" and config.acting_api_key_id is not None:
        key = await session.get(ApiKey, config.acting_api_key_id)
        if key is not None and identity_ref("key", key) == config.acting_ref:
            # A key an admin owns (or one from before accounts, which is an admin's) has no user quota above it.
            name, unrestricted = key.name, key.user is None or key.user.is_admin
        else:
            missing = True
    manager = request.app.state.emulations
    return EmulationOut(
        kind=kind, label=spec.label, enabled=config.enabled, bind_host=config.bind_host, port=config.port, default_port=spec.default_port,
        allow_cidrs=list(config.allow_cidrs), auth_mode=config.auth_mode, auth_modes=list(spec.auth_modes), acting_kind=config.acting_kind,
        acting_user_id=config.acting_user_id, acting_api_key_id=config.acting_api_key_id, acting_name=name, acting_unrestricted=unrestricted,
        identity_missing=missing, options=config.options.model_dump(),
        status=[EmulationStatusOut(**status) for status in manager.replica_statuses(kind)], updated_at=row.updated_at if row else None,
    )


@router.get("", response_model=EmulationList)
async def list_emulations(request: Request, session: AsyncSession = Depends(get_db)):
    rows = await _rows(session)
    return EmulationList(emulations=[await _out(request, session, kind, rows.get(kind)) for kind in EMULATIONS], replica=request.app.state.emulations.replica)


# kind -> what a client running as an identity is offered (the card's preview)
PREVIEWS = {"ollama": ollama_advertised, "wyoming": wyoming_advertised}


@router.get("/{kind}/visible", response_model=EmulationVisibleOut)
async def visible_to(kind: str, request: Request, user_id: int | None = None, api_key_id: int | None = None, session: AsyncSession = Depends(get_db)):
    """What the emulation would offer a client running as this user or API key (Ollama: the chat models in its list;
    Wyoming: the speech to text models and voices describe advertises). Read only: nothing is counted or remembered
    about the key."""
    if kind not in PREVIEWS:
        raise HTTPException(status_code=404, detail=f"There is no '{kind}' emulation to preview.")
    if (user_id is None) == (api_key_id is None):
        raise HTTPException(status_code=422, detail="Give either user_id or api_key_id.")
    if api_key_id is not None:
        key = await session.get(ApiKey, api_key_id)
        if key is None:
            raise HTTPException(status_code=404, detail=f"There is no API key {api_key_id}.")
        identity, name, refused = ClientIdentity(api_key=key, user=key.user), f"the API key '{key.name}'", _key_problem(key)
    else:
        user = await session.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail=f"There is no user {user_id}.")
        refused = None if user.is_active else f"The account '{user.username}' is disabled."
        identity, name = ClientIdentity(user=user), f"the user '{user.username}'"
    return EmulationVisibleOut(identity=name, refused=refused, models=await PREVIEWS[kind](request.app.state, identity))


def _problem(exc: SettingsProblem) -> HTTPException:
    return HTTPException(status_code=422, detail=exc.detail())


@router.put("/{kind}", response_model=EmulationOut)
async def update_emulation(kind: str, body: EmulationUpdate, request: Request, session: AsyncSession = Depends(get_db)):
    if kind not in EMULATIONS:
        raise HTTPException(status_code=404, detail=f"There is no '{kind}' emulation.")
    spec = EMULATIONS[kind]
    rows = await _rows(session)
    row = rows.get(kind)
    if row is None:
        row = EmulationSettings(kind=kind, enabled=False, bind_host="0.0.0.0", port=spec.default_port, allow_cidrs=[], auth_mode=spec.default_auth, revision=0)
        session.add(row)
    given = body.model_fields_set
    try:
        auth_mode = body.auth_mode if "auth_mode" in given and body.auth_mode is not None else row.auth_mode
        if auth_mode not in spec.auth_modes:
            if kind == "wyoming":
                raise SettingsProblem("auth_mode", "The Wyoming protocol has no authentication: the allow-list is what decides who may connect.")
            raise SettingsProblem("auth_mode", f"Choose one of: {', '.join(spec.auth_modes)}.")
        row.auth_mode = auth_mode
        if "enabled" in given and body.enabled is not None:
            row.enabled = body.enabled
        if "bind_host" in given and body.bind_host is not None:
            row.bind_host = check_bind_host(body.bind_host)
        if "port" in given and body.port is not None:
            row.port = body.port
        if "allow_cidrs" in given:
            row.allow_cidrs = check_cidrs(body.allow_cidrs or [], auth_mode)
        elif "auth_mode" in given:
            row.allow_cidrs = check_cidrs(list(row.allow_cidrs or []), auth_mode)
        if "acting_kind" in given:
            await _set_acting(session, row, body)
        if "options" in given:
            current = config_from_row(kind, row).options.model_dump()
            try:
                row.options = spec.options.model_validate({**current, **(body.options or {})}).model_dump()
            except ValueError as exc:
                raise _options_problem(exc) from None
        config = config_from_row(kind, row)
        others = [config_from_row(k, rows.get(k)) for k in EMULATIONS if k != kind]
        check_config(config, others, request.app.state.emulations.reserved_ports)
    except SettingsProblem as exc:
        await session.rollback()
        raise _problem(exc) from None
    # In SQL, so two saves (on two replicas, or within MySQL's one second of `updated_at`) never share a revision.
    row.revision = EmulationSettings.revision + 1 if row.id is not None else 1
    await session.commit()
    await session.refresh(row)
    await request.app.state.emulations.notify_changed()
    return await _out(request, session, kind, row)


async def _set_acting(session: AsyncSession, row: EmulationSettings, body: EmulationUpdate) -> None:
    if body.acting_kind is None:
        row.acting_kind, row.acting_user_id, row.acting_api_key_id, row.acting_ref = None, None, None, None
        return
    if body.acting_kind == "user":
        user = await session.get(User, body.acting_user_id) if body.acting_user_id is not None else None
        if user is None:
            raise SettingsProblem("acting_user_id", "Choose an existing user to act as.")
        if not user.is_active:
            raise SettingsProblem("acting_user_id", f"The account '{user.username}' is disabled.")
        row.acting_kind, row.acting_user_id, row.acting_api_key_id, row.acting_ref = "user", user.id, None, identity_ref("user", user)
        return
    key = await session.get(ApiKey, body.acting_api_key_id) if body.acting_api_key_id is not None else None
    if key is None:
        raise SettingsProblem("acting_api_key_id", "Choose an existing API key to act as.")
    # A key that would refuse every request is no choice.
    problem = _key_problem(key)
    if problem is not None:
        raise SettingsProblem("acting_api_key_id", problem)
    row.acting_kind, row.acting_user_id, row.acting_api_key_id, row.acting_ref = "key", None, key.id, identity_ref("key", key)


def _key_problem(key: ApiKey) -> str | None:
    """Why every use of the key is refused (the checks of the key itself that v1_proxy.check_key makes), or None."""
    if not key.is_active:
        return f"The API key '{key.name}' is paused or revoked."
    expires = _aware(key.expires_at)
    if expires is not None and expires <= datetime.now(timezone.utc):
        return f"The API key '{key.name}' has expired."
    if key.user is not None and not key.user.is_active:
        return f"The account owning the API key '{key.name}' is disabled."
    return None


def _options_problem(exc: ValueError) -> SettingsProblem:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        first = errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ()))
        message = str(first.get("msg", "invalid value")).replace("Value error, ", "")
        return SettingsProblem(f"options.{where}" if where else "options", message)
    return SettingsProblem("options", str(exc))

