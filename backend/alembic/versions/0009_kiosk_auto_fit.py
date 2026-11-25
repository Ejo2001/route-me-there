"""Kiosk Auto-Fit to Screen switch

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-19
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0009

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0009(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("gateway_settings") as batch:
        batch.drop_column("kiosk_auto_fit")
