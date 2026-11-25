"""Kiosk "Show Hardware Metrics on Kiosk" switch

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-24
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0012

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0012(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("gateway_settings") as batch:
        batch.drop_column("kiosk_show_hardware")
