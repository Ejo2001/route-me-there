"""Limits an admin set on another account's API key

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-26
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0015

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0015(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_column("admin_limits")
