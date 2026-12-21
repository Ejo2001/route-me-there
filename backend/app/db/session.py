"""Async SQLAlchemy engine/session management (SQLite via aiosqlite, PostgreSQL via asyncpg, MySQL/MariaDB via aiomysql)."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.db.models import Base
from app.db.references import prune_dangling
from app.db.schema_sync import sync_schema

log = logging.getLogger("rmt.db")


class Database:
    def __init__(self, url: str):
        self.url = url
        kwargs: dict = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
            db_path = url.split("///", 1)[-1]
            if db_path and db_path != ":memory:" and not db_path.startswith("file:"):
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.engine: AsyncEngine = create_async_engine(url, **kwargs)
        if url.startswith("sqlite"):

            @event.listens_for(self.engine.sync_engine, "connect")
            def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.close()

        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)

    async def init_schema(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # Bring databases created by an older RMT up to date (new columns, flipped defaults).
            await conn.run_sync(sync_schema)
        # Ids of deleted rows that an older RMT left in a list (references.py): a later row must not inherit them.
        async with self.session_factory() as session:
            await prune_dangling(session)

    async def ping(self) -> None:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def dispose(self) -> None:
        await self.engine.dispose()

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as session:
            yield session


_VERSION_SQL = {"postgresql": "SELECT version()", "mysql": "SELECT VERSION()", "sqlite": "SELECT sqlite_version()"}


async def probe_database(url: str, timeout: float = 10.0) -> tuple[float, str | None]:
    """Open a short-lived engine, run SELECT 1 and fetch the server version. Raises on any failure."""
    from app.db.urls import engine_of

    kind = engine_of(url)
    engine = create_async_engine(url, poolclass=NullPool) if not url.startswith("sqlite") else create_async_engine(url)
    started = time.perf_counter()
    try:
        async def _run() -> str | None:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                try:
                    return str((await conn.execute(text(_VERSION_SQL[kind]))).scalar_one())
                except Exception:  # version is informational only
                    return None

        version = await asyncio.wait_for(_run(), timeout=timeout)
    finally:
        await engine.dispose()
    return (time.perf_counter() - started) * 1000.0, version
