"""Client API keys (fine-grained ACLs, quotas, expiry), request logs and dashboard statistics.

Admins see everything. Standard users see and manage only their own keys, their own logs and their own stats."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ACCESS_DENIED, get_db, require_user
from app.api.schemas import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    ApiKeyUpdate,
    RequestLogOut,
    RequestLogPage,
    StatsOut,
)
from app.core.security import display_api_key, generate_api_key, hash_api_key
from app.db.models import ApiKey, BackendServer, BackendStatus, RequestLog, User

router = APIRouter(prefix="/api/admin", tags=["admin:keys"], dependencies=[Depends(require_user)])


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def _token_sums(session: AsyncSession, since: datetime) -> dict[int, int]:
    rows = (
        await session.execute(
            select(RequestLog.api_key_id, func.coalesce(func.sum(RequestLog.total_tokens), 0))
            .where(RequestLog.timestamp >= since, RequestLog.api_key_id.isnot(None))
            .group_by(RequestLog.api_key_id)
        )
    ).all()
    return {int(k): int(v) for k, v in rows}


async def token_breakdown(session: AsyncSession, column, *where) -> dict[int, dict[str, int]]:
    """All-time spend grouped by `column` (api_key_id / user_id): prompt, completion, total tokens and requests."""
    rows = (
        await session.execute(
            select(
                column,
                func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
                func.coalesce(func.sum(RequestLog.completion_tokens), 0),
                func.coalesce(func.sum(RequestLog.total_tokens), 0),
                func.count(RequestLog.id),
            )
            .where(column.isnot(None), *where)
            .group_by(column)
        )
    ).all()
    return {int(k): {"prompt": int(p), "completion": int(c), "total": int(t), "requests": int(n)} for k, p, c, t, n in rows}


def _key_out(
    key: ApiKey, day: dict[int, int] | None = None, month: dict[int, int] | None = None,
    spend: dict[int, dict[str, int]] | None = None,
) -> ApiKeyOut:
    out = ApiKeyOut.model_validate(key)
    out.display_key = display_api_key(key.key_prefix)
    out.username = key.user.username if key.user else None
    out.full_access = key.full_access
    expires = _aware(key.expires_at)
    out.expired = expires is not None and expires <= datetime.now(timezone.utc)
    out.tokens_last_day = (day or {}).get(key.id, 0)
    out.tokens_last_month = (month or {}).get(key.id, 0)
    totals = (spend or {}).get(key.id, {})
    out.prompt_tokens_total = totals.get("prompt", 0)
    out.completion_tokens_total = totals.get("completion", 0)
    out.tokens_total = totals.get("total", 0)
    out.requests_total = totals.get("requests", 0)
    return out


async def _get_key_for(session: AsyncSession, key_id: int, user: User) -> ApiKey:
    key = await session.get(ApiKey, key_id)
    if key is None or (not user.is_admin and key.user_id != user.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    return key


@router.get("/keys", response_model=list[ApiKeyOut])
async def list_keys(session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    stmt = select(ApiKey).order_by(ApiKey.id)
    if not user.is_admin:
        stmt = stmt.where(ApiKey.user_id == user.id)
    rows = (await session.execute(stmt)).scalars().all()
    now = datetime.now(timezone.utc)
    day = await _token_sums(session, now - timedelta(days=1))
    month = await _token_sums(session, now - timedelta(days=30))
    spend = await token_breakdown(session, RequestLog.api_key_id)
    return [_key_out(k, day, month, spend) for k in rows]


@router.post("/keys", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_key(body: ApiKeyCreate, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    if not user.is_admin and not user.can_create_keys:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED)
    owner_id = user.id
    if body.user_id is not None and body.user_id != user.id:
        if not user.is_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only admins can create keys for other users")
        if await session.get(User, body.user_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        owner_id = body.user_id
    raw, prefix = generate_api_key()
    data = body.model_dump(exclude={"user_id"})
    key = ApiKey(key_prefix=prefix, key_hash=hash_api_key(raw), user_id=owner_id, **data)
    session.add(key)
    await session.commit()
    await session.refresh(key)
    base = _key_out(key).model_dump()
    base.update(raw_key=raw)
    return ApiKeyCreated(**base)


@router.patch("/keys/{key_id}", response_model=ApiKeyOut)
async def update_key(key_id: int, body: ApiKeyUpdate, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    key = await _get_key_for(session, key_id, user)
    changes = body.model_dump(exclude_unset=True)
    if changes.pop("clear_rate_limit", False):
        key.rate_limit_rpm = None
    if changes.pop("reset_uses", False):
        key.uses_count = 0
    for field, value in changes.items():
        if field == "rate_limit_rpm" and value is None and "rate_limit_rpm" not in body.model_fields_set:
            continue
        setattr(key, field, value)
    await session.commit()
    await session.refresh(key)
    limiter = getattr(request.app.state, "api_key_limiter", None)
    if limiter is not None:
        limiter.forget(f"key:{key.id}")
    return _key_out(key)


@router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
@router.delete("/keys/{key_id}/permanent", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
async def delete_key(key_id: int, request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    """Revoke = delete: the key is removed for good (pausing a key is `PATCH {"is_active": false}`).
    Its request logs stay, with `api_key_id` set to NULL."""
    key = await _get_key_for(session, key_id, user)
    await session.delete(key)
    await session.commit()
    limiter = getattr(request.app.state, "api_key_limiter", None)
    if limiter is not None:
        limiter.forget(f"key:{key_id}")
    return None


@router.get("/logs", response_model=RequestLogPage)
async def list_logs(
    session: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
    model: str | None = Query(default=None),
    backend_id: int | None = Query(default=None),
    api_key_id: int | None = Query(default=None),
    user_id: int | None = Query(default=None),
    routing_mode: str | None = Query(default=None),
    status_code: int | None = Query(default=None),
    fallback_used: bool | None = Query(default=None),
    has_content: bool | None = Query(default=None),
    since: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    stmt = select(RequestLog)
    if not user.is_admin:
        stmt = stmt.where(RequestLog.user_id == user.id)
    elif user_id is not None:
        stmt = stmt.where(RequestLog.user_id == user_id)
    if model:
        stmt = stmt.where(RequestLog.public_model_name == model)
    if backend_id is not None:
        stmt = stmt.where(RequestLog.routed_backend_id == backend_id)
    if api_key_id is not None:
        stmt = stmt.where(RequestLog.api_key_id == api_key_id)
    if routing_mode:
        stmt = stmt.where(RequestLog.routing_mode == routing_mode)
    if status_code is not None:
        stmt = stmt.where(RequestLog.status_code == status_code)
    if fallback_used is not None:
        stmt = stmt.where(RequestLog.fallback_used == fallback_used)
    if has_content is not None:
        cond = RequestLog.request_content.isnot(None)
        stmt = stmt.where(cond if has_content else ~cond)
    if since is not None:
        stmt = stmt.where(RequestLog.timestamp >= since)
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        (await session.execute(stmt.order_by(RequestLog.timestamp.desc(), RequestLog.id.desc()).limit(limit).offset(offset)))
        .scalars()
        .all()
    )
    return RequestLogPage(items=[RequestLogOut.from_model(r) for r in rows], total=int(total), limit=limit, offset=offset)


@router.get("/stats", response_model=StatsOut)
async def stats(request: Request, session: AsyncSession = Depends(get_db), user: User = Depends(require_user)):
    return await compute_stats(request, session, user)


async def compute_stats(request: Request, session: AsyncSession, user: User | None) -> StatsOut:
    """Dashboard counters scoped to `user` (standard users: their own traffic); None = everything (kiosk)."""
    now = datetime.now(timezone.utc)
    one_min = now - timedelta(minutes=1)
    five_min = now - timedelta(minutes=5)
    scope = [] if user is None or user.is_admin else [RequestLog.user_id == user.id]

    async def count(*where) -> int:
        return int((await session.execute(select(func.count(RequestLog.id)).where(*scope, *where))).scalar_one())

    async def total(column) -> int:
        return int((await session.execute(select(func.coalesce(func.sum(column), 0)).where(*scope))).scalar_one())

    async def grouped(column) -> dict[int, int]:
        rows = (await session.execute(select(column, func.count(RequestLog.id)).where(*scope, column.isnot(None)).group_by(column))).all()
        return {int(k): int(v) for k, v in rows}

    requests_last_minute = await count(RequestLog.timestamp >= one_min)
    requests_last_5m = await count(RequestLog.timestamp >= five_min)
    errors_5m = await count(RequestLog.timestamp >= five_min, RequestLog.status_code >= 400)
    avg_ttft = (
        await session.execute(
            select(func.avg(RequestLog.ttft_ms)).where(*scope, RequestLog.timestamp >= five_min, RequestLog.ttft_ms.isnot(None))
        )
    ).scalar_one()
    race_wins = await count(RequestLog.routing_mode == "race")
    fallbacks = await count(RequestLog.fallback_used.is_(True))
    wol_triggers = await count(RequestLog.wol_triggered.is_(True))
    backend_stmt = select(BackendServer.id, BackendServer.status)
    backend_rows = (await session.execute(backend_stmt)).all()
    if user is not None and not user.is_admin:
        backend_rows = [(bid, st) for bid, st in backend_rows if user.backend_allowed(bid)]
    backends_total = len(backend_rows)
    backends_online = sum(1 for _, st in backend_rows if st in (BackendStatus.ONLINE, BackendStatus.DEGRADED))
    metrics = getattr(request.app.state, "metrics", None)
    active = metrics.active_connections_total() if metrics is not None else 0
    return StatsOut(
        active_connections=active,
        requests_last_minute=requests_last_minute,
        requests_last_5m=requests_last_5m,
        avg_ttft_ms=float(avg_ttft) if avg_ttft is not None else None,
        backends_online=backends_online,
        backends_total=backends_total,
        race_wins=race_wins,
        fallbacks=fallbacks,
        wol_triggers=wol_triggers,
        error_count_last_5m=errors_5m,
        requests_total=await count(),
        tokens_total=await total(RequestLog.total_tokens),
        prompt_tokens_total=await total(RequestLog.prompt_tokens),
        completion_tokens_total=await total(RequestLog.completion_tokens),
        requests_by_backend=await grouped(RequestLog.routed_backend_id),
        requests_by_api_key=await grouped(RequestLog.api_key_id),
        requests_by_user=await grouped(RequestLog.user_id),
        requests_anonymous=await count(RequestLog.api_key_id.is_(None), RequestLog.user_id.is_(None)),
        tokens_by_api_key={k: {f: v[f] for f in ("prompt", "completion", "total")} for k, v in (await token_breakdown(session, RequestLog.api_key_id, *scope)).items()},
        tokens_by_user={k: {f: v[f] for f in ("prompt", "completion", "total")} for k, v in (await token_breakdown(session, RequestLog.user_id, *scope)).items()},
    )
