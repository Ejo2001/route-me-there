"""Several rules per model name, one per request type: unique per (public_model_name, scope_key)

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-15
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.schema_sync import apply_0021

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0021(op.get_bind())


def downgrade() -> None:
    conn = op.get_bind()
    shared = conn.execute(sa.text("SELECT public_model_name FROM model_routes GROUP BY public_model_name HAVING COUNT(*) > 1")).first()
    if shared is not None:
        raise RuntimeError(
            f"Cannot downgrade below 0021: several rules share the model name {shared[0]!r} (one per request type). "
            "Delete or merge them so every name has one rule, then downgrade again."
        )
    names = {i["name"] for i in sa.inspect(conn).get_indexes("model_routes")}
    if "uq_model_routes_name_scope" in names:
        op.drop_index("uq_model_routes_name_scope", table_name="model_routes")
    if "ix_model_routes_public_model_name" in names:
        op.drop_index("ix_model_routes_public_model_name", table_name="model_routes")
    op.create_index("ix_model_routes_public_model_name", "model_routes", ["public_model_name"], unique=True)
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("scope_key")
