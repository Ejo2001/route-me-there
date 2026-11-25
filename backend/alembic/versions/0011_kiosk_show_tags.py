"""Kiosk "Show Cable Labels on Kiosk" switch

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-20
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0011

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0011(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("gateway_settings") as batch:
        batch.drop_column("kiosk_show_tags")
