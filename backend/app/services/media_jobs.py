"""Asynchronous media jobs started through RMT (EXPERIMENTAL: video).

OpenAI shut its own Videos API down in September 2026, so there is no standard to follow: RMT keeps that API's job
shape (`POST /v1/videos` answers a job object with an `id`, `GET /v1/videos/{id}` polls it, `GET .../content`
downloads the result) without assuming more. A job lives on the server that started it, so RMT hands out its own id
(`MediaJob.public_id`) and sends every read of it to that server, with that server's id and the custom headers the
rule target that started it has at the time of the read (the job stores a reference, rule id + slot, never a copy).
Only the key that started a job (or an admin's key) can read it; everyone else gets 404, as for a job that does not
exist. Jobs expire after `JOB_TTL` and are purged every `PURGE_EVERY_SECONDS`.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import MediaJob, ModelRoute
from app.services.target_settings import slot_settings

log = logging.getLogger("rmt.jobs")

JOB_TTL = timedelta(hours=24)
PURGE_EVERY_SECONDS = 600.0
PUBLIC_ID_PREFIX = "video_"


def new_public_id() -> str:
    return PUBLIC_ID_PREFIX + secrets.token_hex(16)  # 128 random bits: never guessable, never sequential


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def may_read(job: MediaJob, api_key_id: int | None, user_id: int | None, is_admin: bool) -> bool:
    """The key that started the job, or an admin's key. A job started without a key belongs to anonymous callers."""
    if is_admin:
        return True
    if job.anonymous:
        return api_key_id is None and user_id is None
    return job.api_key_id is not None and job.api_key_id == api_key_id


async def create_job(
    sessions: async_sessionmaker[AsyncSession], *, endpoint: str, backend_id: int, upstream_id: str, requested_model: str,
    upstream_model: str | None, api_key_id: int | None, user_id: int | None, route_id: int | None = None, target_slot: str | None = None,
) -> MediaJob:
    now = datetime.now(timezone.utc)
    job = MediaJob(
        public_id=new_public_id(), endpoint=endpoint, backend_id=backend_id, upstream_id=upstream_id[:255],
        requested_model=requested_model[:255], upstream_model=(upstream_model or None) and upstream_model[:255],
        api_key_id=api_key_id, user_id=user_id, anonymous=api_key_id is None and user_id is None,
        route_id=route_id if target_slot else None, target_slot=target_slot if route_id is not None else None,
        created_at=now, expires_at=now + JOB_TTL,
    )
    async with sessions() as session:
        session.add(job)
        await session.commit()
        await session.refresh(job)
        session.expunge(job)
    return job


async def find_job(sessions: async_sessionmaker[AsyncSession], public_id: str) -> MediaJob | None:
    """The job behind `public_id` unless it expired."""
    if not public_id.startswith(PUBLIC_ID_PREFIX) or len(public_id) > 64:
        return None
    async with sessions() as session:
        job = (await session.execute(select(MediaJob).where(MediaJob.public_id == public_id))).scalar_one_or_none()
        if job is not None:
            session.expunge(job)
    if job is None or _aware(job.expires_at) <= datetime.now(timezone.utc):
        return None
    return job


async def current_target_settings(sessions: async_sessionmaker[AsyncSession], job: MediaJob) -> dict[str, Any] | None:
    """The Advanced Settings the target that started `job` has now (a read sends its custom headers), or None: an
    auto-routed job, a deleted rule, or a slot that now sends to another server."""
    if job.route_id is None or not job.target_slot:
        return None
    async with sessions() as session:
        route = await session.get(ModelRoute, job.route_id)  # race targets are loaded with it (selectin)
        return slot_settings(route, job.target_slot, job.backend_id) if route is not None else None


async def purge_expired(sessions: async_sessionmaker[AsyncSession], now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    async with sessions() as session:
        result = await session.execute(delete(MediaJob).where(MediaJob.expires_at <= now))
        await session.commit()
    if result.rowcount:
        log.info("purged %d expired media job(s)", result.rowcount)
    return int(result.rowcount or 0)


class MediaJobJanitor:
    """Purges expired jobs in the background (per replica; a purge is one DELETE, so replicas never conflict)."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], interval: float = PURGE_EVERY_SECONDS):
        self._sessions = sessions
        self._interval = interval
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def rebind_sessions(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await purge_expired(self._sessions)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("media job purge failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                continue

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="rmt-media-jobs")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
