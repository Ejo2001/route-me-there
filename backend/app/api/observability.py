"""Prometheus metrics, Kubernetes probes and the Zabbix status summary."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.security import hash_api_key
from app.db.models import ApiKey, BackendServer, BackendStatus, RequestLog, User

router = APIRouter(tags=["observability"])


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    payload, content_type = request.app.state.metrics.render()
    return Response(content=payload, media_type=content_type)


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "alive"}


@router.get("/readyz")
async def readyz(request: Request) -> Response:
    started = time.perf_counter()
    try:
        await request.app.state.db.ping()
    except Exception as exc:  # database unreachable -> not ready
        return Response(
            content=f'{{"status": "not_ready", "detail": "{exc.__class__.__name__}"}}',
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            media_type="application/json",
        )
    latency = (time.perf_counter() - started) * 1000.0
    return Response(
        content=f'{{"status": "ready", "db_latency_ms": {latency:.2f}}}', media_type="application/json"
    )


def _key_usable(key: ApiKey) -> bool:
    """What /v1 checks before anything else (v1_proxy._authorize): enabled, not expired, owner not disabled."""
    expires = key.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    owner_active = key.user is None or key.user.is_active
    return key.is_active and owner_active and (expires is None or expires > datetime.now(timezone.utc))


async def _summary_authorized(request: Request, session: AsyncSession, user: User | None) -> None:
    if user is not None or request.app.state.settings.status_summary_public:
        return
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        key = (await session.execute(select(ApiKey).where(ApiKey.key_hash == hash_api_key(token.strip())))).scalar_one_or_none()
        if key is not None and _key_usable(key):
            return
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin session or client API key required")


@router.get("/api/v1/status/summary")
async def status_summary(
    request: Request, session: AsyncSession = Depends(get_db), user: User | None = Depends(get_current_user)
) -> dict:
    await _summary_authorized(request, session, user)
    started = time.perf_counter()
    backends = (await session.execute(select(BackendServer).order_by(BackendServer.id))).scalars().all()
    db_latency = (time.perf_counter() - started) * 1000.0
    five_min = datetime.now(timezone.utc) - timedelta(minutes=5)
    requests_last_5m = int(
        (await session.execute(select(func.count(RequestLog.id)).where(RequestLog.timestamp >= five_min))).scalar_one()
    )
    errors_last_5m = int(
        (
            await session.execute(
                select(func.count(RequestLog.id)).where(RequestLog.timestamp >= five_min, RequestLog.status_code >= 400)
            )
        ).scalar_one()
    )
    prompt_total, completion_total, tokens_total = (
        int(v)
        for v in (
            await session.execute(
                select(
                    func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
                    func.coalesce(func.sum(RequestLog.completion_tokens), 0),
                    func.coalesce(func.sum(RequestLog.total_tokens), 0),
                )
            )
        ).one()
    )
    counts = {s: 0 for s in BackendStatus}
    for b in backends:
        counts[b.status] += 1
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "backends_total": len(backends),
        "backends_online": counts[BackendStatus.ONLINE] + counts[BackendStatus.DEGRADED],
        "backends_offline": counts[BackendStatus.OFFLINE],
        "backends_waking": counts[BackendStatus.WAKING],
        "backends_degraded": counts[BackendStatus.DEGRADED],
        "active_streams": request.app.state.metrics.active_connections_total(),
        "requests_last_5m": requests_last_5m,
        "errors_last_5m": errors_last_5m,
        "prompt_tokens_total": prompt_total,
        "completion_tokens_total": completion_total,
        "tokens_total": tokens_total,
        "db_latency_ms": round(db_latency, 3),
        "backends": [
            {
                "id": b.id,
                "name": b.name,
                "provider_type": b.provider_type.value,
                "status": b.status.value,
                "up": 1 if b.status in (BackendStatus.ONLINE, BackendStatus.DEGRADED) else (2 if b.status == BackendStatus.WAKING else 0),
                "latency_ms": b.last_latency_ms,
                "last_checked_at": b.last_checked_at.isoformat() if b.last_checked_at else None,
                "wol_enabled": b.wol_enabled,
            }
            for b in backends
        ],
    }
