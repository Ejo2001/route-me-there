"""Kiosk "show specific users" and the topology lane cap

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-20
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0010

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0010(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("gateway_settings") as batch:
        batch.drop_column("topology_max_lanes")
        batch.drop_column("kiosk_shown_users")
