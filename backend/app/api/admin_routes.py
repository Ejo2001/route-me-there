"""Flow rule administration: explicit model rules (direct + fallback with offline policies) and race rules."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_permission, require_user
from app.api.schemas import RouteCreate, RouteGroupOut, RouteGroupSave, RouteOut, RouteTestRequest, RouteUpdate, TargetSettingsIn
from app.api.v1_proxy import ApiKeyRejected, enforce_user_quotas
from app.core.security import SecretBox
from app.db.models import BackendServer, GatewaySettings, ModelRoute, ModelRouteRaceTarget, OfflinePolicy, RoutingMode, User, acl_allows
from app.db.provider_matrix import CAPABILITIES, CAPABILITY_LABELS, scope_key
from app.services import target_settings
from app.services.multipart import UploadError, spool_upload
from app.services.router_engine import ProxyRequest, RoutingError
from app.services.translators import extract_delta_text

log = logging.getLogger("rmt.routes")

# Where reasoning models put their thinking: llama.cpp / vLLM / DeepSeek `reasoning_content`, Ollama / OpenRouter
# `reasoning`, some servers `thinking`.
REASONING_FIELDS = ("reasoning_content", "reasoning", "thinking")


def extract_reasoning_text(obj: dict) -> str:
    """Reasoning ("thought") text of one streamed chunk or one complete response, "" when there is none."""
    choices = obj.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    part = choices[0].get("delta")
    if not isinstance(part, dict):
        part = choices[0].get("message")
    if not isinstance(part, dict):
        return ""
    return "".join(part[key] for key in REASONING_FIELDS if isinstance(part.get(key), str))

# Every logged-in account may read the rules; changing them needs the `can_manage_routes` ACL (admins always have it).
router = APIRouter(prefix="/api/admin/routes", tags=["admin:routes"], dependencies=[Depends(require_user)])
manage = Depends(require_permission("can_manage_routes"))


async def _get_or_404(session: AsyncSession, route_id: int) -> ModelRoute:
    route = await session.get(ModelRoute, route_id)
    if route is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Route not found")
    return route


# Rule writes take turns, so the request types of a name are always checked against what is committed: in this
# process a lock, across replicas (PostgreSQL / MySQL) the gateway settings row, held FOR UPDATE until the commit.
_rules_write = asyncio.Lock()


async def _lock_rules(session: AsyncSession) -> None:
    """Take the rule-write lock in a transaction that starts with it. The request's session already read the account
    (authentication), and on MySQL / MariaDB (REPEATABLE READ) a transaction reads one snapshot from its first read on:
    a rule another replica committed while this one waited for the lock would stay invisible to the overlap check. So
    that read's transaction ends first (the session keeps its objects: expire_on_commit is off) and every read of the
    write sees what was committed before the lock was granted."""
    await session.commit()
    await session.execute(select(GatewaySettings.id).with_for_update())


def _scope_problem(name: str, rules: list[ModelRoute]) -> str | None:
    """Why the rules of one name cannot stand together (None when they can): at most one without a scope ("every
    other request type"), and each request type handled by one rule."""
    open_ended = [r for r in rules if r.applies_to is None]
    if len(open_ended) > 1:
        return "public_model_name already exists"  # the answer this always was for a second rule of a name
    for i, rule in enumerate(rules):
        for other in rules[:i]:
            shared = [c for c in CAPABILITIES if c in (rule.applies_to or ()) and c in (other.applies_to or ())]
            if shared:
                first, second = sorted((rule, other), key=lambda r: (r.id is None, r.id or 0))
                return (
                    f"Rule #{first.id} for '{name}' already handles {', '.join(CAPABILITY_LABELS[c] for c in shared)} requests"
                    f"{f' (rule #{second.id} too)' if second.id else ''}: each request type of a name goes to one rule"
                )
    return None


async def _check_scope(session: AsyncSession, route: ModelRoute) -> None:
    """409 when `route` (about to be saved) would share a request type with another rule of its name."""
    with session.no_autoflush:
        others = (
            await session.execute(select(ModelRoute).where(ModelRoute.public_model_name == route.public_model_name, ModelRoute.id != route.id))
        ).scalars().unique().all()
    problem = _scope_problem(route.public_model_name, [*others, route])
    if problem:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=problem)


async def _validate(session: AsyncSession, body: RouteCreate | RouteUpdate) -> None:
    ids = {t.backend_id for t in body.race_targets}
    if body.primary_backend_id is not None:
        ids.add(body.primary_backend_id)
    if body.fallback_backend_id is not None:
        ids.add(body.fallback_backend_id)
    backends: dict[int, BackendServer] = {}
    if ids:
        rows = (await session.execute(select(BackendServer).where(BackendServer.id.in_(ids)))).scalars().all()
        backends = {b.id: b for b in rows}
        missing = sorted(ids - set(backends))
        if missing:
            raise HTTPException(status_code=422, detail=f"Unknown backend id(s): {', '.join(str(m) for m in missing)}")
    if body.offline_policy == OfflinePolicy.WAKE_ON_DEMAND:
        if body.routing_mode == RoutingMode.PRIMARY_FALLBACK:
            primary = backends.get(body.primary_backend_id) if body.primary_backend_id is not None else None
            if primary is None or not primary.wol_enabled:
                raise HTTPException(
                    status_code=422,
                    detail="WAKE_ON_DEMAND requires a primary backend with Wake-on-LAN enabled",
                )
        elif not any(backends[t.backend_id].wol_enabled for t in body.race_targets):
            raise HTTPException(status_code=422, detail="WAKE_ON_DEMAND requires at least one race target with Wake-on-LAN enabled")
    if body.fallback_wake_if_sleeping and body.fallback_backend_id is not None:
        fb = backends.get(body.fallback_backend_id)
        if fb is None or not fb.wol_enabled:
            raise HTTPException(status_code=422, detail="fallback_wake_if_sleeping requires a fallback backend with Wake-on-LAN enabled")
    for target in body.race_targets:
        if target.wake_if_sleeping and not backends[target.backend_id].wol_enabled:
            raise HTTPException(status_code=422, detail=f"wake_if_sleeping requires Wake-on-LAN on {backends[target.backend_id].name}")
    _check_applies_to(body, backends)


def _check_applies_to(body: RouteCreate | RouteUpdate, backends: dict[int, BackendServer]) -> None:
    """422 when the `applies_to` a request sends names a request type none of the rule's servers serves (the servers
    the engine may send it to: the primary or the members, and the fallback). Such a rule would answer that type with
    a 400 instead of leaving it to the "*" rule / Smart Auto-Routing. NULL and a list left out are never checked: a rule
    for every request type stays as it always was, and an update without the field keeps what is stored."""
    if body.applies_to is None:
        return
    targets = [body.primary_backend_id] if body.routing_mode == RoutingMode.PRIMARY_FALLBACK else [t.backend_id for t in body.race_targets]
    servers = [backends[i] for i in dict.fromkeys([*targets, body.fallback_backend_id]) if i is not None and i in backends]
    unserved = [c for c in body.applies_to if not any(b.supports(c) for b in servers)]
    if unserved:
        one = len(unserved) == 1
        names = ", ".join(b.name for b in servers) or "none"
        raise HTTPException(
            status_code=422,
            detail=(
                f"applies_to names {', '.join(CAPABILITY_LABELS[c] for c in unserved)}, which none of this rule's servers ({names}) "
                f"serves: leave {'it' if one else 'them'} out, or add a server that serves {'it' if one else 'them'}"
            ),
        )


# A target whose settings the request body left out keeps what is stored.
KEEP: Any = object()


@dataclass
class EncodedSettings:
    """Every target's Advanced Settings in stored form (or KEEP), ready for `_apply`."""

    primary: Any = KEEP
    fallback: Any = KEEP
    members: dict[int, Any] = field(default_factory=dict)  # backend id -> stored settings or KEEP


def _slots(route: ModelRoute) -> dict[str, Any]:
    """A saved rule's stored settings by slot (primary, fallback, b<backend id>)."""
    return {
        "primary": route.primary_params,
        "fallback": route.fallback_params,
        **{f"b{t.backend_id}": t.params for t in route.race_targets},
    }


def _slot_label(slot: str) -> str:
    return {"primary": "primary", "fallback": "fallback"}.get(slot, f"member (server {slot[1:]})")


async def _encode_settings(session: AsyncSession, box: SecretBox, body: RouteCreate | RouteUpdate, route: ModelRoute | None) -> EncodedSettings:
    """The stored form of the Advanced Settings in `body`: new header values encrypted, masked ones taken from where
    they are stored now, i.e. before this save (`ref`, else the same slot of `route`, the rule being saved). A `ref` may
    name another rule ("Copy to all members", shared blocks): whoever may save rules may already edit that one, and
    its value is only reused, never shown. Targets the body leaves out are KEEP."""
    wanted: list[tuple[str, TargetSettingsIn | None]] = []
    if "primary_params" in body.model_fields_set:
        wanted.append(("primary", body.primary_params))
    if "fallback_params" in body.model_fields_set:
        wanted.append(("fallback", body.fallback_params))
    for target in body.race_targets:
        if "params" in target.model_fields_set:
            wanted.append((f"b{target.backend_id}", target.params))

    own_id = route.id if route is not None else None
    stored: dict[tuple[int | None, str], Any] = {}
    if route is not None:
        stored.update({(own_id, slot): value for slot, value in _slots(route).items()})
    other_ids = {
        int(h.ref.split(":", 1)[0])
        for _, settings in wanted if settings is not None
        for h in settings.headers if h.value == target_settings.MASK and h.ref
    } - {own_id}
    if other_ids:
        for other in (await session.execute(select(ModelRoute).where(ModelRoute.id.in_(other_ids)))).scalars().unique():
            stored.update({(other.id, slot): value for slot, value in _slots(other).items()})

    encoded = EncodedSettings()
    for slot, settings in wanted:
        def stored_header(ref: str | None, name: str, slot: str = slot) -> str | None:
            if ref:
                route_id, ref_slot = ref.split(":", 1)
                return target_settings.stored_header_token(stored.get((int(route_id), ref_slot)), name)
            return target_settings.stored_header_token(stored.get((own_id, slot)), name)

        try:
            value = target_settings.encode(settings.model_dump() if settings is not None else None, box, stored_header)
        except target_settings.MissingStoredHeader as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Custom header '{exc.name}' on the {_slot_label(slot)}: its stored value is gone, enter it again.",
            ) from None
        if slot == "primary":
            encoded.primary = value
        elif slot == "fallback":
            encoded.fallback = value
        else:
            encoded.members[int(slot[1:])] = value
    return encoded


def _apply(route: ModelRoute, body: RouteCreate | RouteUpdate, settings: EncodedSettings | None = None) -> None:
    route.public_model_name = body.public_model_name
    route.routing_mode = body.routing_mode
    route.primary_backend_id = body.primary_backend_id
    route.primary_upstream_model = body.primary_upstream_model
    route.fallback_backend_id = body.fallback_backend_id
    route.fallback_upstream_model = body.fallback_upstream_model
    route.offline_policy = body.offline_policy
    route.fallback_wake_primary = body.fallback_wake_primary
    route.fallback_wake_if_sleeping = body.fallback_wake_if_sleeping
    route.is_enabled = body.is_enabled
    route.workspace = body.workspace
    route.race_strategy = body.race_strategy
    route.timeout_seconds = body.timeout_seconds
    route.balanced_models = []  # legacy model-list balancer, no longer used
    if "applies_to" in body.model_fields_set:  # left out (older clients): what is stored stays
        route.applies_to = body.applies_to
    settings = settings or EncodedSettings()
    if settings.primary is not KEEP:
        route.primary_params = settings.primary
    if settings.fallback is not KEEP:
        route.fallback_params = settings.fallback
    # Keep the row of a server that stays in the race: replacing it would insert the same (route, backend) pair
    # before the old row is deleted and trip the unique constraint. The row keeps its settings unless the body
    # sends new ones.
    existing = {t.backend_id: t for t in route.race_targets}
    targets = []
    for t in body.race_targets:
        target = existing.get(t.backend_id) or ModelRouteRaceTarget(backend_id=t.backend_id)
        target.upstream_model_name = t.upstream_model_name
        target.priority_weight = t.priority_weight
        target.wake_if_sleeping = t.wake_if_sleeping
        member = settings.members.get(t.backend_id, KEEP)
        if member is not KEEP:
            target.params = member
        targets.append(target)
    route.race_targets = targets


async def _reload(session: AsyncSession, route_id: int) -> ModelRoute:
    session.expire_all()
    route = await session.get(ModelRoute, route_id, populate_existing=True)
    assert route is not None
    return route


@router.get("", response_model=list[RouteOut])
async def list_routes(session: AsyncSession = Depends(get_db)):
    rows = (await session.execute(select(ModelRoute).order_by(ModelRoute.id))).scalars().unique().all()
    return [RouteOut.from_model(r) for r in rows]


@router.post("", response_model=RouteOut, status_code=status.HTTP_201_CREATED, dependencies=[manage])
async def create_route(body: RouteCreate, request: Request, session: AsyncSession = Depends(get_db)):
    """Create a rule. A name may have several rules when their `applies_to` do not overlap (409 otherwise, and for a
    second rule of a name without one, as always)."""
    async with _rules_write:
        await _lock_rules(session)
        await _validate(session, body)
        settings = await _encode_settings(session, request.app.state.secret_box, body, None)
        route = ModelRoute()
        _apply(route, body, settings)
        await _check_scope(session, route)
        session.add(route)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="public_model_name already exists")
    return RouteOut.from_model(await _reload(session, route.id))


@router.put("/group", response_model=RouteGroupOut, dependencies=[manage])
async def save_route_group(body: RouteGroupSave, request: Request, session: AsyncSession = Depends(get_db)):
    """Every rule of one model name (the cards of one Incoming Model Request block) in ONE transaction: create the
    rules without an id, update those with one, delete the ids in `delete`. The name's rules are checked as they end
    up (request types do not overlap; at most one rule without applies_to) before anything is committed, so a request
    type can move from one rule to another in one save, and a save that fails anywhere changes nothing."""
    async with _rules_write:
        await _lock_rules(session)
        ids = [rule.id for rule in body.rules if rule.id is not None] + body.delete
        stored: dict[int, ModelRoute] = {}
        if ids:
            stored = {r.id: r for r in (await session.execute(select(ModelRoute).where(ModelRoute.id.in_(ids)))).scalars().unique()}
            missing = [i for i in ids if i not in stored]
            if missing:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Route not found: {', '.join(f'#{i}' for i in missing)}")
            # A group save deletes rules of its own name only (a rule it updates may be renamed into it: its body says so).
            foreign = [i for i in body.delete if stored[i].public_model_name != body.public_model_name]
            if foreign:
                raise HTTPException(
                    status_code=422,
                    detail="; ".join(f"Rule #{i} is a rule for '{stored[i].public_model_name}', not '{body.public_model_name}'" for i in foreign)
                    + ": a group save only deletes rules of its own name",
                )
        box = request.app.state.secret_box
        encoded = []
        for rule in body.rules:
            await _validate(session, rule)
            encoded.append(await _encode_settings(session, box, rule, stored.get(rule.id) if rule.id is not None else None))
        try:
            for route_id in body.delete:
                await session.delete(stored[route_id])
            # A request type moving from one rule to another would meet itself halfway (the database keeps one rule per
            # name and scope): the rules being changed let go of their scopes first, then take the new ones.
            for rule in body.rules:
                if rule.id is not None:
                    stored[rule.id].scope_key = f"~{rule.id}"
            await session.flush()
            saved: list[ModelRoute] = []
            for rule, settings in zip(body.rules, encoded):
                route = stored[rule.id] if rule.id is not None else ModelRoute()
                _apply(route, rule, settings)
                route.scope_key = scope_key(route.applies_to)
                if rule.id is None:
                    session.add(route)
                saved.append(route)
            # Checked before the new scopes are written: a rule of the name this save leaves alone may hold one of them,
            # and the database's unique index would only say "already exists".
            with session.no_autoflush:
                untouched = (
                    await session.execute(select(ModelRoute).where(ModelRoute.public_model_name == body.public_model_name, ModelRoute.id.not_in(list(stored) or [-1])))
                ).scalars().unique().all()
            problem = _scope_problem(body.public_model_name, [*untouched, *saved])
            if problem:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=problem)
            await session.flush()
            final = (await session.execute(select(ModelRoute).where(ModelRoute.public_model_name == body.public_model_name))).scalars().unique().all()
            problem = _scope_problem(body.public_model_name, list(final))
            if problem:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=problem)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="public_model_name already exists")
        except BaseException:
            await session.rollback()
            raise
        saved_ids = [route.id for route in saved]
    rules = [RouteOut.from_model(await _reload(session, route_id)) for route_id in saved_ids]
    return RouteGroupOut(public_model_name=body.public_model_name, rules=rules, deleted=body.delete)


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")


async def _draft_route(request: Request, body: RouteCreate) -> ModelRoute:
    """A detached, never stored ModelRoute built from an unsaved canvas draft, with its servers loaded."""
    async with request.app.state.db.session_factory() as session:
        await _validate(session, body)
        # The draft's settings apply too; masked header values come from the saved rules they were copied from.
        settings = await _encode_settings(session, request.app.state.secret_box, body, None)
        ids = {t.backend_id for t in body.race_targets} | {i for i in (body.primary_backend_id, body.fallback_backend_id) if i is not None}
        rows = (await session.execute(select(BackendServer).where(BackendServer.id.in_(ids)))).scalars().all() if ids else []
        session.expunge_all()
    backends = {b.id: b for b in rows}
    route = ModelRoute()
    _apply(route, body, settings)
    route.primary_backend = backends.get(body.primary_backend_id) if body.primary_backend_id is not None else None
    route.fallback_backend = backends.get(body.fallback_backend_id) if body.fallback_backend_id is not None else None
    for target in route.race_targets:
        target.backend = backends[target.backend_id]
    return route


def _test_backend_ids(user: User) -> set[int] | None:
    if user.is_admin or acl_allows(user.allowed_backends, "*"):
        return None
    return {int(v) for v in user.allowed_backends or [] if str(v).isdigit()}


# How long the simulator waits for the engine's closing REQUEST_COMPLETED event once the response has ended.
TEST_SETTLE_SECONDS = 1.0
# The most of a media answer (audio, an image as JSON) the live test hands back to the browser.
TEST_MAX_MEDIA_BYTES = 16 * 1024 * 1024
# Image types the test shows (recognised by their first bytes, never by what the server claims).
IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))


def _image_type(data: bytes) -> str | None:
    for magic, kind in IMAGE_MAGIC:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class UnshownAnswer(ValueError):
    """An answer the live test does not hand the browser, and why; `status_code` (502 when the server sent something
    it should not have) replaces the server's in the result."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


# Audio the live test plays: the server's Content-Type must name one of these formats AND the first bytes must be that
# format (never what the server merely claims); the type handed to the browser is the one the bytes show.
AUDIO_FORMATS = {
    "wav": ("audio/wav", {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"}),
    "mp3": ("audio/mpeg", {"audio/mpeg", "audio/mp3", "audio/mpeg3", "audio/x-mpeg"}),
    "ogg": ("audio/ogg", {"audio/ogg", "audio/opus", "audio/vorbis", "application/ogg"}),
    "flac": ("audio/flac", {"audio/flac", "audio/x-flac"}),
    "webm": ("audio/webm", {"audio/webm"}),
    "mp4": ("audio/mp4", {"audio/mp4", "audio/m4a", "audio/x-m4a"}),  # not audio/aac: that names a raw ADTS stream
}
AUDIO_NAMES = "WAV, MP3, Ogg, FLAC, WebM or MP4 / M4A"


def _audio_format(data: bytes) -> str | None:
    """The audio format the first bytes show, None for anything else."""
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:3] == b"ID3":
        return "mp3"
    # an MPEG audio frame: 11 sync bits, a version other than "reserved" and a layer (AAC's ADTS frames have none)
    if len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0 and data[1] & 0x18 != 0x08 and data[1] & 0x06:
        return "mp3"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:4] == b"\x1a\x45\xdf\xa3" and b"webm" in data[:64]:  # an EBML header whose DocType is webm
        return "webm"
    if data[4:8] == b"ftyp":
        return "mp4"
    return None


def playable_audio_type(content_type: str, data: bytes) -> str:
    """The Content-Type the live test hands the browser for a speech answer: the sniffed format's, when the server's
    own type names an allowed format and the bytes are that format. Else a 502 that says what was wrong."""
    claimed = (content_type or "").split(";")[0].strip().lower()
    named = next((fmt for fmt, (_, types) in AUDIO_FORMATS.items() if claimed in types), None)
    if named is None:
        raise UnshownAnswer(f"the server answered {claimed or 'no content type'}, which the test does not play ({AUDIO_NAMES} audio only)", 502)
    sniffed = _audio_format(data)
    if sniffed is None:
        raise UnshownAnswer(f"the server's answer says {claimed} but is not {AUDIO_NAMES} audio", 502)
    if sniffed != named:
        raise UnshownAnswer(f"the server's answer says {claimed} but its bytes are {sniffed.upper()} audio", 502)
    return AUDIO_FORMATS[sniffed][0]


async def _read_all(routed, limit: int = TEST_MAX_MEDIA_BYTES) -> bytes:
    """A routed answer's whole body (the live test shows it in one piece); refused above `limit`."""
    data = bytearray()
    try:
        async for chunk in routed.body_iter:
            data += chunk
            if len(data) > limit:
                raise ValueError(f"the answer is larger than {limit // (1024 * 1024)} MB, too big to show in the test")
    finally:
        close = getattr(routed.body_iter, "close", None)
        if close is not None:
            await close()
    return bytes(data)


async def _check_test_quotas(request: Request, session: AsyncSession, user: User) -> None:
    """The account's own rate limits and token quotas, exactly as /v1 checks them for its keys (one shared count: the
    test's requests are logged for the account like any other), before anything is read or routed. Admins have none.
    The session's transaction ends here, so no database connection is held while the answer streams."""
    try:
        await enforce_user_quotas(request.app.state.api_key_limiter, session, user, datetime.now(timezone.utc))
    except ApiKeyRejected as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
        raise HTTPException(status_code=exc.status, detail=exc.message, headers=headers) from None
    finally:
        await session.commit()


async def _check_test_access(request: Request, user: User, model: str, route: RouteCreate | None) -> ModelRoute | None:
    """The live test's permissions (the same for every mode): the account's model ACL, and an unsaved draft needs
    the right to save rules. Returns the draft as a detached rule."""
    if not user.model_allowed(model):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"The model '{model}' is not permitted for your account.")
    if route is None:
        return None
    if not (user.is_admin or user.can_manage_routes):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Testing an unsaved rule needs the Manage Model Routes permission.")
    return await _draft_route(request, route)


def _test_proxy(request: Request, user: User, endpoint: str, payload: dict, draft: ModelRoute | None, upload: Any = None) -> ProxyRequest:
    return ProxyRequest(
        endpoint=endpoint,
        payload=payload,
        stream=endpoint == "chat",
        request_id=uuid.uuid4().hex,
        api_key_name="Test Request",
        user_id=user.id,
        username=user.username,
        allowed_backend_ids=_test_backend_ids(user),
        client_ip=request.client.host if request.client else None,
        route_override=draft,
        upload=upload,
        # A media or classification test never leaves its content in the request log, whatever chat logging says.
        store_content=endpoint == "chat",
    )


def _run_test(request: Request, proxy: ProxyRequest, consume, on_close=None) -> StreamingResponse:
    """Send one test request through the routing engine and stream it back as SSE: `route` (every engine event of the
    request), what `consume(routed, result, queue)` reads from the answer (`delta` / `reasoning` text for chat; the
    label, audio, image or transcript goes into `result`) and the final `result`. Nothing of the content is logged."""
    engine = request.app.state.router_engine
    subscription = request.app.state.event_bus.subscribe()
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()
    result: dict = {"request_id": proxy.request_id, "requested_model": proxy.payload.get("model"), "endpoint": proxy.endpoint, "status_code": None}
    failure: dict = {}
    started = time.perf_counter()

    async def pump_events() -> None:
        async for event in subscription:
            if event.get("request_id") != proxy.request_id:
                continue
            await queue.put(("route", event))
            if event.get("type") == "REQUEST_COMPLETED":
                for field in ("backend", "backend_id", "upstream_model", "routing_mode", "fallback_used", "status_code", "ttft_ms", "duration_ms", "prompt_tokens", "completion_tokens", "total_tokens"):
                    result[field] = event.get(field)
                return

    async def run_request() -> None:
        try:
            routed = await engine.handle(proxy)
        except RoutingError as exc:
            failure.update(status_code=exc.status_code, error=exc.message)
            return
        finally:
            if on_close is not None:
                on_close()
        result.update(status_code=routed.status_code, backend=routed.headers.get("X-RMT-Routed-Backend"), upstream_model=routed.headers.get("X-RMT-Upstream-Model"))
        await consume(routed, result, queue)

    async def drive() -> None:
        events_task = asyncio.create_task(pump_events())
        try:
            await run_request()
            # The engine publishes REQUEST_COMPLETED before the body ends / the error is raised, so this is
            # normally immediate (requests rejected before routing, e.g. unknown model, publish nothing).
            await asyncio.wait_for(asyncio.shield(events_task), timeout=0.2 if failure else TEST_SETTLE_SECONDS)
        except asyncio.TimeoutError:
            pass
        except ValueError as exc:  # an answer the test cannot show (too big, not what the endpoint returns)
            failure.update(error=str(exc))
            if isinstance(exc, UnshownAnswer) and exc.status_code is not None:
                failure.update(status_code=exc.status_code)
        except Exception:  # the simulator must always answer with a result, but internals stay in the server log
            log.exception("Test request %s failed", proxy.request_id)
            failure.update(status_code=500, error="Internal error while running the test request (see the gateway log)")
        finally:
            if on_close is not None:
                on_close()  # also when the browser left before the request was routed
            events_task.cancel()
            subscription.close()
            result.update(failure)
            if result.get("backend") == "none":
                result["backend"] = None
            result.setdefault("duration_ms", round((time.perf_counter() - started) * 1000.0, 2))
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(drive())
        try:
            while (item := await queue.get()) is not None:
                yield _sse(*item)
            yield _sse("result", result)
        finally:
            task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _consume_chat(routed, result: dict, queue: asyncio.Queue) -> None:
    buffer = b""
    async for chunk in routed.body_iter:
        buffer += chunk
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            line = line.strip()
            if not line.startswith(b"data:") or line[5:].strip() in (b"", b"[DONE]"):
                continue
            try:
                obj = json.loads(line[5:])
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("error"):
                result["error"] = str((obj["error"] or {}).get("message") if isinstance(obj["error"], dict) else obj["error"])
            if not isinstance(obj, dict):
                continue
            thought = extract_reasoning_text(obj)
            if thought:
                await queue.put(("reasoning", {"text": thought}))
            text = extract_delta_text(obj)
            if text:
                await queue.put(("delta", {"text": text}))


async def _consume_classify(routed, result: dict, queue: asyncio.Queue) -> None:
    data = (routed.json_body or {}).get("data")
    items = data if isinstance(data, list) else []
    keep = ("index", "label", "probs", "num_classes", "labels")
    result["classification"] = [{k: item[k] for k in keep if k in item} for item in items if isinstance(item, dict)]


async def _consume_speech(routed, result: dict, queue: asyncio.Queue) -> None:
    audio = await _read_all(routed)
    content_type = playable_audio_type(routed.media_type, audio)
    result["audio"] = {"content_type": content_type, "b64": base64.b64encode(audio).decode("ascii"), "bytes": len(audio)}


async def _consume_image(routed, result: dict, queue: asyncio.Queue) -> None:
    raw = await _read_all(routed)
    try:
        body = json.loads(raw)
    except ValueError:
        raise UnshownAnswer("the server did not answer with OpenAI's image JSON", 502) from None
    items = body.get("data") if isinstance(body, dict) else None
    first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
    encoded = first.get("b64_json")
    if isinstance(encoded, str) and encoded:
        try:
            image = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise UnshownAnswer("the server's b64_json is not valid base64", 502) from None
        kind = _image_type(image)
        if kind is None:
            raise UnshownAnswer("the server's image is not a PNG, JPEG, GIF or WebP", 502)
        result["image"] = {"content_type": kind, "b64": encoded, "count": len(items)}
    elif first.get("url"):
        # Never fetched or handed on: an address of the server's own network is no business of the browser.
        result["image"] = {"url_withheld": True, "count": len(items)}
    else:
        raise UnshownAnswer("the server's answer holds no image", 502)


async def _consume_transcript(routed, result: dict, queue: asyncio.Queue) -> None:
    raw = await _read_all(routed)
    text = raw.decode("utf-8", "replace")
    if "json" in routed.media_type:
        try:
            body = json.loads(raw)
            text = str(body.get("text", "")) if isinstance(body, dict) else text
        except ValueError:
            pass
    result["transcript"] = text.strip()


TEST_MODES = {
    "chat": ("chat", _consume_chat),
    "classify": ("classify", _consume_classify),
    "tts": ("audio.speech", _consume_speech),
    "image": ("images.generations", _consume_image),
}


@router.post("/test")
async def test_route(body: RouteTestRequest, request: Request, user: User = Depends(require_user), session: AsyncSession = Depends(get_db)):
    """Live flow simulator: sends one real request through the routing engine as the logged-in account (its model /
    server ACLs apply and the request is logged like any other) and streams back, as SSE, `route` events (every engine
    event of this request: ROUTE_DECISION, FALLBACK, WAKING, STREAM_STARTED, ...), `delta` events (answer text),
    `reasoning` events (thinking of reasoning models) and one final `result` event with server, upstream model,
    status, latency and the prompt / completion / total token counts.

    `mode` picks the endpoint: chat (default), classify (`result.classification`), tts (`result.audio`, base64) or image
    (`result.image`, base64 only: an image the server hands out as a URL is never fetched). Speech to text uploads a
    file to `/test/transcribe`. Only chat may land in the request log's content (with chat logging on).

    With `route` (an unsaved draft wired to the Test Request block) the request follows that rule instead of the
    saved ones; nothing is stored. Trying out a draft needs the same permission as saving it. The account's rate limits
    and token quotas apply as on /v1 (429), and the request is logged for it like a /v1 request."""
    await _check_test_quotas(request, session, user)
    draft = await _check_test_access(request, user, body.model, body.route)
    endpoint, consume = TEST_MODES[body.mode]
    if body.mode == "chat":
        payload: dict = {"model": body.model, "messages": [{"role": "user", "content": body.prompt}], "stream": True}
        if body.max_tokens is not None:
            payload["max_tokens"] = body.max_tokens  # unset by default: the model writes its whole answer
    elif body.mode == "classify":
        payload = {"model": body.model, "input": body.prompt}
    elif body.mode == "tts":
        payload = {"model": body.model, "input": body.prompt, "voice": (body.voice or "").strip() or "alloy"}
    else:
        payload = {"model": body.model, "prompt": body.prompt, "n": 1, **({"response_format": "b64_json"} if body.b64 else {})}
    return _run_test(request, _test_proxy(request, user, endpoint, payload, draft), consume)


@router.post("/test/transcribe")
async def test_transcribe(request: Request, user: User = Depends(require_user), session: AsyncSession = Depends(get_db)):
    """Speech to text for the live simulator: a multipart upload of `file` (at most MAX_UPLOAD_MB), `model`, an
    optional `language` and an optional `route` (an unsaved draft as JSON, like /test's). Answers like /test, with
    the transcript in `result.transcript`; the audio and the transcript are never logged or stored. Rate limits and
    quotas as /test, checked before the upload is read."""
    await _check_test_quotas(request, session, user)
    try:
        upload = await spool_upload(request, request.app.state.settings.max_upload_bytes)
    except UploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    try:
        model = (upload.field("model") or "").strip()
        if not model or len(model) > 255:
            raise HTTPException(status_code=422, detail="Name the model to transcribe with.")
        if not upload.has_file("file"):
            raise HTTPException(status_code=422, detail="Attach the audio file to transcribe (field 'file').")
        raw_route = upload.field("route")
        route = None
        if raw_route:
            try:
                route = RouteCreate.model_validate_json(raw_route)
            except ValidationError:
                raise HTTPException(status_code=422, detail="The draft rule ('route') is not a valid rule.") from None
        upload.drop("route")  # RMT's own field: never sent to the server
        draft = await _check_test_access(request, user, model, route)
    except BaseException:
        upload.close()
        raise
    fields = {"model": model, **({"language": upload.field("language")} if upload.field("language") else {})}
    return _run_test(request, _test_proxy(request, user, "audio.transcriptions", fields, draft, upload), _consume_transcript, on_close=upload.close)


@router.get("/{route_id}", response_model=RouteOut)
async def get_route(route_id: int, session: AsyncSession = Depends(get_db)):
    return RouteOut.from_model(await _get_or_404(session, route_id))


@router.put("/{route_id}", response_model=RouteOut, dependencies=[manage])
async def update_route(route_id: int, body: RouteUpdate, request: Request, session: AsyncSession = Depends(get_db)):
    async with _rules_write:
        await _lock_rules(session)
        route = await _get_or_404(session, route_id)
        await _validate(session, body)
        settings = await _encode_settings(session, request.app.state.secret_box, body, route)
        _apply(route, body, settings)
        try:
            await _check_scope(session, route)
        except HTTPException:
            await session.rollback()
            raise
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="public_model_name already exists")
    return RouteOut.from_model(await _reload(session, route.id))


@router.delete("/{route_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[manage])
async def delete_route(route_id: int, session: AsyncSession = Depends(get_db)):
    route = await _get_or_404(session, route_id)
    await session.delete(route)
    await session.commit()
    return None
