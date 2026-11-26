"""User and backend avatars

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-25
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0013

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0013(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("backend_servers") as batch:
        batch.drop_column("avatar_path")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("avatar_path")
