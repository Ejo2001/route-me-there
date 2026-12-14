"""Per-target Advanced Settings on routing rules

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0016

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0016(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("model_route_race_targets") as batch:
        batch.drop_column("params")
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("fallback_params")
        batch.drop_column("primary_params")
