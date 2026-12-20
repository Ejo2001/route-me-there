"""SQLite table rebuilds never delete the rows that point at the rebuilt table.

SQLite's DROP TABLE deletes every row first when foreign keys are on, and that runs the ON DELETE actions of the
tables pointing at it. Two places rebuild tables: schema_sync's 0021 step (a model_routes with a UNIQUE constraint on
the name, as hand-made schemas have it) on RMT's own engine, which switches foreign keys on, and every Alembic
migration in batch mode (downgrades drop columns of model_routes and backend_servers). Both switch foreign keys off
for the rebuild, verify it added no violation and switch them back on, also when it fails."""
from __future__ import annotations

import asyncio
import re

import pytest
import sqlalchemy as sa
from alembic import command

from app.db import schema_sync
from app.db.schema_sync import apply_0021, unique_on_public_model_name
from app.db.session import Database
from tests.test_upgrade_no_regression import BACKENDS, _alembic, database_at_0016, sync_url  # noqa: F401 - fixture

# A column's own UNIQUE, an unnamed table-level one and a named one: every shape SQLite keeps as a constraint.
SHAPES = {
    "column": "public_model_name VARCHAR(255) NOT NULL UNIQUE, applies_to JSON",
    "table": "public_model_name VARCHAR(255) NOT NULL, applies_to JSON, UNIQUE (public_model_name)",
    "named": "public_model_name VARCHAR(255) NOT NULL, applies_to JSON, CONSTRAINT uq_hand_made UNIQUE (public_model_name)",
}


def _foreign_keys_on(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _engine_with_foreign_keys(url: str) -> sa.Engine:
    """An engine whose connections have foreign keys on, as RMT's own engine does (app/db/session.py)."""
    engine = sa.create_engine(url)

    sa.event.listen(engine, "connect", _foreign_keys_on)

    return engine


def _hand_made(engine: sa.Engine, columns: str) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text(f"CREATE TABLE model_routes (id INTEGER PRIMARY KEY, {columns})"))
        conn.execute(sa.text(
            "CREATE TABLE model_route_race_targets (id INTEGER PRIMARY KEY, route_id INTEGER NOT NULL REFERENCES model_routes(id) ON DELETE CASCADE)"
        ))
        conn.execute(sa.text("INSERT INTO model_routes (id, public_model_name) VALUES (1, 'a'), (2, 'b')"))
        conn.execute(sa.text("INSERT INTO model_route_race_targets (route_id) VALUES (1), (1), (2)"))


def _count(conn, table: str) -> int:
    return conn.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar_one()


@pytest.mark.parametrize("shape", SHAPES)
def test_the_0021_rebuild_keeps_every_member_with_foreign_keys_on(tmp_path, shape):
    engine = _engine_with_foreign_keys(f"sqlite:///{tmp_path / 'hand.db'}")
    _hand_made(engine, SHAPES[shape])
    with engine.begin() as conn:
        assert unique_on_public_model_name(conn)[1], "the hand-made table has a UNIQUE constraint on the name"
        apply_0021(conn)  # inside a transaction, as the startup upgrade runs it
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1  # switched back on
    with engine.begin() as conn:
        assert _count(conn, "model_routes") == 2
        assert _count(conn, "model_route_race_targets") == 3  # nothing cascaded
        assert unique_on_public_model_name(conn) == ([], [])
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        # the members still point at the rebuilt table, and foreign keys still hold
        with pytest.raises(sa.exc.IntegrityError):
            with conn.begin_nested():
                conn.execute(sa.text("INSERT INTO model_route_race_targets (route_id) VALUES (99)"))
        conn.execute(sa.text("DELETE FROM model_routes WHERE id = 2"))
        assert _count(conn, "model_route_race_targets") == 2  # deleting a rule still takes its members along
    engine.dispose()


def test_a_failed_rebuild_changes_nothing_and_switches_foreign_keys_back_on(tmp_path, monkeypatch):
    engine = _engine_with_foreign_keys(f"sqlite:///{tmp_path / 'hand.db'}")
    _hand_made(engine, SHAPES["table"])
    calls = {"n": 0}
    real = schema_sync.foreign_key_violations

    def a_violation_after_the_rebuild(conn):
        calls["n"] += 1
        found = real(conn)
        return found | {("model_route_race_targets", 1, "model_routes", 0)} if calls["n"] > 1 else found

    monkeypatch.setattr(schema_sync, "foreign_key_violations", a_violation_after_the_rebuild)
    with engine.connect() as conn:
        with pytest.raises(RuntimeError, match="without their parent row"):
            with conn.begin():
                apply_0021(conn)
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        conn.rollback()
        assert _count(conn, "model_route_race_targets") == 3
        assert unique_on_public_model_name(conn)[1]  # the old table, rolled back whole
    engine.dispose()


def test_the_startup_upgrade_of_a_hand_made_sqlite_database_keeps_every_member(database_at_0016, monkeypatch):
    """The real startup path (Database.init_schema: aiosqlite, foreign keys on) on a 1.1.0 database whose
    model_routes was rebuilt by hand with a table-level UNIQUE on the name."""
    url = database_at_0016
    if not url.startswith("sqlite"):
        pytest.skip("SQLite only")
    plain = sa.create_engine(sync_url(url))  # foreign keys off: the hand-made shape is built without side effects
    with plain.begin() as conn:
        members, routes = _count(conn, "model_route_race_targets"), _count(conn, "model_routes")
        primaries = conn.execute(sa.text("SELECT id, primary_backend_id FROM model_routes ORDER BY id")).all()
        sql = conn.execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'model_routes'")).scalar_one()
        body = re.sub(r'^CREATE TABLE "?model_routes"?', "CREATE TABLE model_routes_hand", sql[: sql.rstrip().rfind(")")], count=1)
        conn.execute(sa.text(f"{body}, UNIQUE (public_model_name))"))
        conn.execute(sa.text("INSERT INTO model_routes_hand SELECT * FROM model_routes"))
        conn.execute(sa.text("DROP TABLE model_routes"))
        conn.execute(sa.text("ALTER TABLE model_routes_hand RENAME TO model_routes"))
        assert unique_on_public_model_name(conn) == ([], [None])
    plain.dispose()
    assert members > 0

    async def start() -> None:
        db = Database(url)
        try:
            await db.init_schema()
        finally:
            await db.dispose()

    asyncio.run(start())
    plain = sa.create_engine(sync_url(url))
    with plain.connect() as conn:
        assert _count(conn, "model_route_race_targets") == members
        assert _count(conn, "model_routes") == routes
        assert conn.execute(sa.text("SELECT id, primary_backend_id FROM model_routes ORDER BY id")).all() == primaries
        assert unique_on_public_model_name(conn) == ([], [])
    plain.dispose()


def test_alembic_downgrades_keep_every_row_when_sqlite_has_foreign_keys_on(database_at_0016):
    """Downgrades rebuild model_routes and backend_servers (batch mode). Forced on for Alembic's own connections too
    (a SQLite built with foreign keys on by default), nothing may cascade: no member deleted, no primary set NULL."""
    url = database_at_0016
    if not url.startswith("sqlite"):
        pytest.skip("SQLite only")

    config = _alembic(url)
    command.upgrade(config, "head")
    plain = sa.create_engine(sync_url(url))
    with plain.begin() as conn:  # a logged request of a key and its owner: 0022's downgrade rebuilds request_logs
        conn.execute(sa.text(
            "INSERT INTO request_logs (timestamp, public_model_name, routing_mode, routed_backend_id, fallback_used, race_candidates_count, "
            "wol_triggered, status_code, prompt_tokens, completion_tokens, total_tokens, tokens_estimated, api_key_id, user_id, endpoint, "
            "streamed, source) VALUES ('2026-12-18 10:00:00.000000', 'model-a', 'PRIMARY_FALLBACK', 1, 0, 0, 0, 200, 1, 2, 3, 0, 1, 1, 'chat', 0, 'ollama')"
        ))
    with plain.connect() as conn:
        members, routes = _count(conn, "model_route_race_targets"), conn.execute(sa.text("SELECT id, primary_backend_id, fallback_backend_id FROM model_routes ORDER BY id")).all()
        logs = conn.execute(sa.text("SELECT id, routed_backend_id, api_key_id, user_id FROM request_logs ORDER BY id")).all()
    sa.event.listen(sa.Engine, "connect", _foreign_keys_on)
    try:
        command.downgrade(config, "0016")
    finally:
        sa.event.remove(sa.Engine, "connect", _foreign_keys_on)
    with plain.connect() as conn:
        assert _count(conn, "backend_servers") == len(BACKENDS)
        assert _count(conn, "model_route_race_targets") == members
        assert conn.execute(sa.text("SELECT id, primary_backend_id, fallback_backend_id FROM model_routes ORDER BY id")).all() == routes
        assert conn.execute(sa.text("SELECT id, routed_backend_id, api_key_id, user_id FROM request_logs ORDER BY id")).all() == logs
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    plain.dispose()
