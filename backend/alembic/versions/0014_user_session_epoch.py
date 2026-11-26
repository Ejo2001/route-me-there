"""Per-user session epoch

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-26
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0014

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0014(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_column("session_epoch")
