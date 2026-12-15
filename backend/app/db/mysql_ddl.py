"""MySQL 8 refuses a literal default on a JSON, TEXT or BLOB column ("can't have a default value"): since 8.0.13 it
takes one written as an expression, `DEFAULT ('[]')`. RMT's migrations give JSON columns literal defaults
(`server_default="[]"`, Alembic 0003 / 0004 and schema_sync 0005 on), so without this an existing MySQL 8 database
could not be upgraded through them. This module makes SQLAlchemy's MySQL DDL write those defaults as expressions; it
applies to every CREATE TABLE / ADD COLUMN for MySQL and MariaDB (which takes both forms), and nothing else: SQLite and
PostgreSQL DDL is unchanged. Imported by `app.db`, so the app, schema_sync and Alembic all use it."""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.mysql.base import MySQLDDLCompiler

# Column types MySQL only gives an expression default.
EXPRESSION_DEFAULT_TYPES = (sa.JSON, sa.Text, sa.LargeBinary)
_literal_default = MySQLDDLCompiler.get_column_default_string


def _expression_default(self: MySQLDDLCompiler, column: sa.Column) -> str | None:
    default = _literal_default(self, column)
    if default is not None and default.startswith("'") and isinstance(column.type, EXPRESSION_DEFAULT_TYPES):
        return f"({default})"
    return default


if getattr(MySQLDDLCompiler.get_column_default_string, "__name__", "") != "_expression_default":
    MySQLDDLCompiler.get_column_default_string = _expression_default
