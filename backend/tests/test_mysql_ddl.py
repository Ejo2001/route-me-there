"""MySQL 8 takes a JSON column's default only as an expression (8.0.13+): RMT's migrations give JSON columns literal
defaults, so their MySQL DDL writes them as `DEFAULT ('[]')`. SQLite and PostgreSQL DDL stays exactly as it was. (The
migrations themselves run against MySQL 8.4, MariaDB 11.4 and PostgreSQL 17 in CI: ci-tests.yml, job "Migrations".)"""
from __future__ import annotations

import sqlalchemy as sa
from alembic.ddl.base import AddColumn
from sqlalchemy.dialects import mysql, postgresql, sqlite

import app.db  # noqa: F401 - applies app.db.mysql_ddl
from app.db.models import Base


def _ddl(column: sa.Column, dialect) -> tuple[str, str]:
    return str(sa.schema.CreateColumn(column).compile(dialect=dialect)), str(AddColumn("t", column).compile(dialect=dialect))


def test_mysql_writes_json_defaults_as_expressions_in_create_table_and_add_column():
    for default, expected in (("[]", "DEFAULT ('[]')"), ('["*"]', """DEFAULT ('["*"]')"""), ("{}", "DEFAULT ('{}')")):
        create, add = _ddl(sa.Column("x", sa.JSON(), nullable=False, server_default=default), mysql.dialect())
        assert expected in create and expected in add, (create, add)
    # other columns keep their literal defaults; an expression default is left as it is
    assert "DEFAULT 'Default'" in _ddl(sa.Column("w", sa.String(64), nullable=False, server_default="Default"), mysql.dialect())[1]
    assert "DEFAULT ''" in _ddl(sa.Column("k", sa.String(160), nullable=False, server_default=""), mysql.dialect())[1]
    assert "DEFAULT true" in _ddl(sa.Column("b", sa.Boolean(), nullable=False, server_default=sa.true()), mysql.dialect())[1]
    assert "DEFAULT (now())" in _ddl(sa.Column("d", sa.JSON(), server_default=sa.text("(now())")), mysql.dialect())[1]


def test_sqlite_and_postgresql_ddl_is_unchanged():
    column = sa.Column("x", sa.JSON(), nullable=False, server_default="[]")
    for dialect in (sqlite.dialect(), postgresql.dialect()):
        create, add = _ddl(column, dialect)
        assert "DEFAULT '[]'" in create and "DEFAULT '[]'" in add


def test_every_table_of_rmt_compiles_for_mysql():
    for table in Base.metadata.sorted_tables:
        ddl = str(sa.schema.CreateTable(table).compile(dialect=mysql.dialect()))
        assert "JSON NOT NULL DEFAULT '" not in ddl and "JSON DEFAULT '" not in ddl, table.name
