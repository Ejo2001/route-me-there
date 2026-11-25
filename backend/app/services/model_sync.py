"""Discovered-model sync: every model a backend reports is remembered on the BackendServer row.

RMT does *not* create a ModelRoute per discovered model any more. Instead the router resolves a requested
model name that has no explicit rule against `BackendServer.discovered_models` (smart auto-routing).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BackendServer

log = logging.getLogger("rmt.sync")


def clean_model_ids(model_ids: list[str]) -> list[str]:
    return sorted({m.strip() for m in model_ids if isinstance(m, str) and m.strip()})


async def sync_discovered_models(session: AsyncSession, backend: BackendServer, model_ids: list[str]) -> list[str]:
    """Replace the backend's discovered model list. Returns the model names that are new for this server."""
    names = clean_model_ids(model_ids)
    previous = set(backend.discovered_models or [])
    new = [n for n in names if n not in previous]
    backend.discovered_models = names
    backend.models_synced_at = datetime.now(timezone.utc)
    await session.commit()
    if new:
        log.info("%s now hosts %d model(s); new: %s", backend.name, len(names), ", ".join(new))
    return new
