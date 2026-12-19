"""Idempotent in-place schema upgrades for databases created by an older RMT.

`Base.metadata.create_all` only creates missing tables, so an existing install would be missing the columns newer
code expects. The steps here mirror the Alembic revisions from 0005 on; both the startup path
(`Database.init_schema`) and `alembic upgrade head` call the same functions, and every step checks before it acts.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.db.provider_matrix import scope_key

log = logging.getLogger("rmt.db")


def _missing(conn: Connection, table: str, columns: list[sa.Column]) -> list[sa.Column]:
    inspector = sa.inspect(conn)
    if not inspector.has_table(table):
        return []
    existing = {c["name"] for c in inspector.get_columns(table)}
    return [c for c in columns if c.name not in existing]


def _add_columns(conn: Connection, table: str, columns: list[sa.Column]) -> list[str]:
    added = []
    for column in _missing(conn, table, columns):
        ddl = sa.schema.CreateColumn(column).compile(dialect=conn.dialect)
        conn.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))
        added.append(column.name)
    return added


def apply_0005(conn: Connection) -> None:
    """Revision 0005: model-name emulation, upstream model + client IP on logs, key IP history, flow workspaces.

    Installs that predate it also get "/v1 on the admin port" switched off (the inference port is the one RMT
    advertises). "Require API keys" is left as the admin had it: only new installs default to open."""
    upgraded = _add_columns(
        conn, "gateway_settings",
        [sa.Column("emulate_requested_model", sa.Boolean(), nullable=False, server_default=sa.true())],
    )
    if upgraded and not _missing(conn, "gateway_settings", [sa.Column("allow_v1_on_admin_port", sa.Boolean())]):
        conn.execute(sa.text("UPDATE gateway_settings SET allow_v1_on_admin_port = :off"), {"off": False})
    _add_columns(
        conn, "api_keys",
        [sa.Column("last_ip", sa.String(length=64), nullable=True), sa.Column("recent_ips", sa.JSON(), nullable=False, server_default="[]")],
    )
    _add_columns(
        conn, "request_logs",
        [sa.Column("upstream_model", sa.String(length=255), nullable=True), sa.Column("client_ip", sa.String(length=64), nullable=True)],
    )
    _add_columns(conn, "model_routes", [sa.Column("workspace", sa.String(length=64), nullable=False, server_default="Default")])


def apply_0006(conn: Connection) -> None:
    """Revision 0006: race win condition + timeout switch on rules, Smart Auto-Routing switch, kiosk display."""
    _add_columns(
        conn, "model_routes",
        [
            sa.Column("race_strategy", sa.String(length=16), nullable=False, server_default="complete"),
            sa.Column("timeout_seconds", sa.Float(), nullable=True),
        ],
    )
    _add_columns(
        conn, "gateway_settings",
        [
            sa.Column("smart_auto_routing_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("kiosk_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("kiosk_show_users", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("kiosk_hidden_users", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("kiosk_show_keys", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("kiosk_hidden_keys", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("kiosk_show_models", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("kiosk_passcode_hash", sa.String(length=255), nullable=True),
            sa.Column("kiosk_passcode_set_at", sa.DateTime(timezone=True), nullable=True),
        ],
    )


def apply_0007(conn: Connection) -> None:
    """Revision 0007: per-server concurrency limit (busy-server overflow to fallbacks / other group members)."""
    _add_columns(conn, "backend_servers", [sa.Column("max_concurrent_requests", sa.Integer(), nullable=True)])


def apply_0008(conn: Connection) -> None:
    """Revision 0008: Load Balancer block (BALANCER rules list the models they balance)."""
    _add_columns(conn, "model_routes", [sa.Column("balanced_models", sa.JSON(), nullable=False, server_default="[]")])



def apply_0009(conn: Connection) -> None:
    """Revision 0009: kiosk Auto-Fit to Screen switch."""
    _add_columns(conn, "gateway_settings", [sa.Column("kiosk_auto_fit", sa.Boolean(), nullable=False, server_default=sa.true())])


def apply_0010(conn: Connection) -> None:
    """Revision 0010: "Show specific users on kiosk" (inverted from the hidden list) and the topology lane cap."""
    added = _add_columns(
        conn, "gateway_settings",
        [
            sa.Column("kiosk_shown_users", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("topology_max_lanes", sa.Integer(), nullable=False, server_default="5"),
        ],
    )
    if "kiosk_shown_users" not in added:
        return
    # Keep what existing displays show: every user who was not hidden is now ticked as shown.
    inspector = sa.inspect(conn)
    if not inspector.has_table("users") or "kiosk_hidden_users" not in {c["name"] for c in inspector.get_columns("gateway_settings")}:
        return
    user_ids = [row[0] for row in conn.execute(sa.text("SELECT id FROM users ORDER BY id"))]
    for settings_id, hidden in conn.execute(sa.text("SELECT id, kiosk_hidden_users FROM gateway_settings")).all():
        if isinstance(hidden, str):
            hidden = json.loads(hidden or "[]")
        hidden_ids = {int(v) for v in hidden or []}
        shown = [uid for uid in user_ids if uid not in hidden_ids]
        conn.execute(sa.text("UPDATE gateway_settings SET kiosk_shown_users = :shown WHERE id = :id"), {"shown": json.dumps(shown), "id": settings_id})


def apply_0011(conn: Connection) -> None:
    """Revision 0011: "Show Cable Labels on Kiosk" switch (off by default)."""
    _add_columns(conn, "gateway_settings", [sa.Column("kiosk_show_tags", sa.Boolean(), nullable=False, server_default=sa.false())])


def apply_0012(conn: Connection) -> None:
    """Revision 0012: "Show Hardware Metrics on Kiosk" switch (off by default)."""
    _add_columns(conn, "gateway_settings", [sa.Column("kiosk_show_hardware", sa.Boolean(), nullable=False, server_default=sa.false())])


def apply_0013(conn: Connection) -> None:
    """Revision 0013: user and backend avatars (file names inside {data_dir}/avatars)."""
    _add_columns(conn, "users", [sa.Column("avatar_path", sa.String(length=255), nullable=True)])
    _add_columns(conn, "backend_servers", [sa.Column("avatar_path", sa.String(length=255), nullable=True)])


def apply_0014(conn: Connection) -> None:
    """Revision 0014: per-user session epoch (logout, password change / reset and deactivation end older sessions).
    Existing sessions carry no epoch and count as 0, so an upgrade signs nobody out."""
    _add_columns(conn, "users", [sa.Column("session_epoch", sa.Integer(), nullable=False, server_default="0")])


def apply_0015(conn: Connection) -> None:
    """Revision 0015: limits an admin set on another account's API key, binding for its owner. Existing keys start
    without any: nothing records who set their limits."""
    _add_columns(conn, "api_keys", [sa.Column("admin_limits", sa.JSON(), nullable=False, server_default="{}")])


def apply_0016(conn: Connection) -> None:
    """Revision 0016: per-target Advanced Settings (generation parameters, thinking, extra body, custom headers) on the
    primary, the fallback and every race / group / load balancer member. Existing rules start without any (NULL)."""
    _add_columns(
        conn, "model_routes",
        [sa.Column("primary_params", sa.JSON(), nullable=True), sa.Column("fallback_params", sa.JSON(), nullable=True)],
    )
    _add_columns(conn, "model_route_race_targets", [sa.Column("params", sa.JSON(), nullable=True)])


def apply_0017(conn: Connection) -> None:
    """Revision 0017: media foundation. Backend capabilities (NULL = the provider's default, chat / completions /
    embeddings for every existing server, so nothing they are sent changes) and a hand-written model / voice list."""
    _add_columns(
        conn, "backend_servers",
        [sa.Column("capabilities", sa.JSON(), nullable=True), sa.Column("manual_models", sa.JSON(), nullable=True)],
    )


def apply_0018(conn: Connection) -> None:
    """Revision 0018: media_jobs (video jobs started through RMT, read back on the same server by the same key, with
    the current custom headers of the rule target that started them)."""
    target = [sa.Column("route_id", sa.Integer(), nullable=True), sa.Column("target_slot", sa.String(length=64), nullable=True)]
    if sa.inspect(conn).has_table("media_jobs"):
        # Unreleased first drafts of this revision stored a copy of the headers (upstream_headers, left unused).
        _add_columns(conn, "media_jobs", target)
        return
    metadata = sa.MetaData()
    for referenced in ("backend_servers", "api_keys", "users", "model_routes"):  # stand-ins so the foreign keys compile
        sa.Table(referenced, metadata, sa.Column("id", sa.Integer(), primary_key=True))
    table = sa.Table(
        "media_jobs", metadata,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("public_id", sa.String(length=64), nullable=False),
        sa.Column("endpoint", sa.String(length=64), nullable=False),
        sa.Column("backend_id", sa.Integer(), sa.ForeignKey("backend_servers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("upstream_id", sa.String(length=255), nullable=False),
        sa.Column("requested_model", sa.String(length=255), nullable=False),
        sa.Column("upstream_model", sa.String(length=255), nullable=True),
        sa.Column("api_key_id", sa.Integer(), sa.ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("anonymous", sa.Boolean(), nullable=False),
        sa.Column("route_id", sa.Integer(), sa.ForeignKey("model_routes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_slot", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Index("ix_media_jobs_public_id", "public_id", unique=True),
        sa.Index("ix_media_jobs_backend_id", "backend_id"),
        sa.Index("ix_media_jobs_api_key_id", "api_key_id"),
        sa.Index("ix_media_jobs_expires_at", "expires_at"),
    )
    table.create(conn)


def apply_0019(conn: Connection) -> None:
    """Revision 0019: a routing rule may apply to some endpoints only (`applies_to`, capability names). NULL = every
    endpoint, which is what every existing rule keeps, so nothing about how it routes changes."""
    _add_columns(conn, "model_routes", [sa.Column("applies_to", sa.JSON(), nullable=True)])


def apply_0020(conn: Connection) -> None:
    """Revision 0020: a health check path set by hand (`health_check_path_custom`) is probed for every provider. NULL
    for every existing server, which keeps probing exactly what it probed before (Ollama and Gemini their fixed URL)."""
    _add_columns(conn, "backend_servers", [sa.Column("health_check_path_custom", sa.Boolean(), nullable=True)])


def _pragma(conn: Connection, name: str) -> int:
    return int(conn.exec_driver_sql(f"PRAGMA {name}").scalar() or 0)


def foreign_key_violations(conn: Connection) -> set[tuple]:
    """Every row SQLite's PRAGMA foreign_key_check reports: (table, rowid, parent table, constraint index)."""
    return {tuple(row) for row in conn.exec_driver_sql("PRAGMA foreign_key_check").all()}


class SqliteForeignKeysOff:
    """What `sqlite_foreign_keys_off` hands its caller (see there)."""

    def __init__(self, conn: Connection, switched: bool):
        self.conn = conn
        # Foreign keys were on and this guard switched them off: the caller's transaction was committed first, so
        # the rebuild runs in a transaction of its own (`transaction`).
        self.switched = switched
        self.sqlite = conn.dialect.name == "sqlite"
        self.before = foreign_key_violations(conn) if self.sqlite else set()

    def check(self) -> None:
        """Refuse a rebuild that left a row pointing at nothing (one that was not there before it). SQLite only."""
        if not self.sqlite:
            return
        added = foreign_key_violations(self.conn) - self.before
        if added:
            tables = sorted({row[0] for row in added})
            raise RuntimeError(f"schema upgrade refused: rebuilding left {len(added)} row(s) of {', '.join(tables)} without their parent row")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """The rebuild in one transaction: its own when this guard committed the caller's, else the caller's."""
        if not self.switched:
            yield
            return
        dbapi = self.conn.connection.dbapi_connection
        self.conn.exec_driver_sql("BEGIN")
        try:
            yield
        except BaseException:
            dbapi.rollback()
            raise
        dbapi.commit()


@contextmanager
def sqlite_foreign_keys_off(conn: Connection) -> Iterator[SqliteForeignKeysOff]:
    """Foreign keys off around a SQLite table rebuild (a copy, then DROP TABLE of the old table, then a rename).

    With foreign keys on, SQLite's DROP TABLE first deletes every row, and that runs the ON DELETE actions of the
    tables that point at it: rebuilding model_routes would delete every rule's members (CASCADE), rebuilding
    backend_servers every member and media job and every rule's primary / fallback (SET NULL). The pragma only changes
    outside a transaction, so what this connection has open is committed first (the steps before are idempotent),
    the switch is verified (refused rather than rebuilt with them on), and foreign keys are switched back on
    afterwards, also when the rebuild fails. Already off (Alembic's own connections): nothing to switch, the rebuild
    runs in the caller's transaction. The caller checks (`check`) that the rebuild added no foreign key violation."""
    if conn.dialect.name != "sqlite" or not _pragma(conn, "foreign_keys"):
        yield SqliteForeignKeysOff(conn, switched=False)
        return
    dbapi = conn.connection.dbapi_connection
    dbapi.commit()
    conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        if _pragma(conn, "foreign_keys"):
            raise RuntimeError("schema upgrade refused: SQLite kept foreign keys on, so rebuilding a table would delete the rows that point at it")
        yield SqliteForeignKeysOff(conn, switched=True)
    finally:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        if not _pragma(conn, "foreign_keys"):  # still inside a transaction the rebuild left open
            dbapi.rollback()
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def _routes_table() -> sa.Table:
    """The model_routes columns the 0021 indexes use, for dialect-correct CREATE / DROP INDEX statements."""
    return sa.Table("model_routes", sa.MetaData(), sa.Column("public_model_name", sa.String(255)), sa.Column("scope_key", sa.String(160)))


def unique_on_public_model_name(conn: Connection) -> tuple[list[str], list[str | None]]:
    """The unique indexes and unique constraints of model_routes on `public_model_name` alone, found by inspecting
    the database (their names differ between create_all, Alembic 0001 and hand-made schemas, and between dialects):
    (droppable index names, constraint names: None for one SQLite has no name for, e.g. a column's own UNIQUE)."""
    inspector = sa.inspect(conn)
    reflected = [c["name"] for c in inspector.get_unique_constraints("model_routes") if list(c["column_names"]) == ["public_model_name"]]
    if conn.dialect.name == "sqlite":
        # SQLite's own catalogue sees every unique index, the automatic ones behind a UNIQUE constraint too
        # (SQLAlchemy does not report a column's own UNIQUE): origin "c" = CREATE INDEX, "u" = a UNIQUE constraint.
        indexes: list[str] = []
        constraint = False
        for row in conn.execute(sa.text("PRAGMA index_list('model_routes')")).mappings().all():
            columns = [r["name"] for r in conn.execute(sa.text(f"PRAGMA index_info('{row['name']}')")).mappings().all()]
            if not row["unique"] or columns != ["public_model_name"]:
                continue
            if row["origin"] == "c":
                indexes.append(row["name"])
            else:
                constraint = True
        return indexes, (reflected or [None]) if constraint else []
    indexes = [
        i["name"] for i in inspector.get_indexes("model_routes")
        if i.get("unique") and list(i["column_names"]) == ["public_model_name"] and not i.get("duplicates_constraint")
    ]
    return indexes, [name for name in reflected if name not in indexes]  # MySQL lists a unique index as both


def apply_0021(conn: Connection) -> None:
    """Revision 0021: several rules may share a model name, one per request type. `scope_key` ("" = NULL) is the rule's
    `applies_to` as one string; the database keeps (public_model_name, scope_key) unique instead of the name alone, so
    every existing rule (unique names, scope "") stays valid and a second "every request type" rule of a name is still
    refused. Every step checks first: re-running it changes nothing."""
    if not sa.inspect(conn).has_table("model_routes"):
        return
    _add_columns(conn, "model_routes", [sa.Column("scope_key", sa.String(length=160), nullable=False, server_default="")])
    for rid, raw, stored in conn.execute(sa.text("SELECT id, applies_to, scope_key FROM model_routes WHERE applies_to IS NOT NULL")).all():
        value = json.loads(raw) if isinstance(raw, str) else raw
        key = scope_key(value if isinstance(value, list) else None)
        if key != stored:
            conn.execute(sa.text("UPDATE model_routes SET scope_key = :key WHERE id = :id"), {"key": key, "id": rid})
    table = _routes_table()
    indexes, constraints = unique_on_public_model_name(conn)
    if constraints and conn.dialect.name == "sqlite":
        # A UNIQUE written into SQLite's CREATE TABLE cannot be dropped in place: the table is rebuilt from what
        # SQLAlchemy reflects (a column's own UNIQUE is not reflected, so it is simply not rebuilt; a table-level one is
        # dropped by name, an unnamed one by the name the convention gives it). Dropping the old table must not take
        # the rules' members with it: foreign keys are off for the rebuild.
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        convention = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
        with sqlite_foreign_keys_off(conn) as guard:
            with guard.transaction():
                with Operations(MigrationContext.configure(conn)).batch_alter_table("model_routes", recreate="always", naming_convention=convention) as batch:
                    for name in constraints:
                        if name is not None or sa.inspect(conn).get_unique_constraints("model_routes"):
                            batch.drop_constraint(name or "uq_model_routes_public_model_name", type_="unique")
                guard.check()
    else:
        for name in constraints:
            conn.execute(sa.schema.DropConstraint(sa.UniqueConstraint(table.c.public_model_name, name=name)))
    for name in indexes:
        sa.Index(name, table.c.public_model_name).drop(conn)
    if indexes or constraints:
        log.info("schema upgrade: model_routes.public_model_name is unique per request-type scope now (was: %s)", indexes + constraints)
    existing = sa.inspect(conn).get_indexes("model_routes")
    if not any(i["name"] == "uq_model_routes_name_scope" for i in existing):
        sa.Index("uq_model_routes_name_scope", table.c.public_model_name, table.c.scope_key, unique=True).create(conn)
    if not any(list(i["column_names"]) == ["public_model_name"] for i in existing):
        sa.Index("ix_model_routes_public_model_name", table.c.public_model_name).create(conn)


def apply_0022(conn: Connection) -> None:
    """Revision 0022: emulated providers (`emulation_settings`, one row per kind, every emulation off until an admin
    turns it on) and, per request log row, the emulation the request came through (`source`) and the per-sentence
    calls of a streamed-speech session (`detail`). Both are NULL for every existing row: /v1 and the live test write
    neither, so nothing an existing install logs or routes changes."""
    _add_columns(
        conn, "request_logs",
        [sa.Column("source", sa.String(length=32), nullable=True), sa.Column("detail", sa.JSON(), nullable=True)],
    )
    # The acting identity's stable reference and the save counter (see models.EmulationSettings).
    later = [sa.Column("acting_ref", sa.String(length=64), nullable=True), sa.Column("revision", sa.Integer(), nullable=False, server_default="0")]
    if sa.inspect(conn).has_table("emulation_settings"):
        _add_columns(conn, "emulation_settings", later)  # a table made by a development build before these columns
        return
    metadata = sa.MetaData()
    for referenced in ("users", "api_keys"):  # stand-ins so the foreign keys compile
        sa.Table(referenced, metadata, sa.Column("id", sa.Integer(), primary_key=True))
    table = sa.Table(
        "emulation_settings", metadata,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("bind_host", sa.String(length=64), nullable=False, server_default="0.0.0.0"),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("allow_cidrs", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("auth_mode", sa.String(length=16), nullable=False, server_default="none"),
        sa.Column("acting_kind", sa.String(length=8), nullable=True),
        sa.Column("acting_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("acting_api_key_id", sa.Integer(), sa.ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True),
        *later,
        sa.Column("options", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Index("ix_emulation_settings_kind", "kind", unique=True),
    )
    table.create(conn)


def sync_schema(conn: Connection) -> None:
    apply_0005(conn)
    apply_0006(conn)
    apply_0007(conn)
    apply_0008(conn)
    apply_0009(conn)
    apply_0010(conn)
    apply_0011(conn)
    apply_0012(conn)
    apply_0013(conn)
    apply_0014(conn)
    apply_0015(conn)
    apply_0016(conn)
    apply_0017(conn)
    apply_0018(conn)
    apply_0019(conn)
    apply_0020(conn)
    apply_0021(conn)
    apply_0022(conn)
