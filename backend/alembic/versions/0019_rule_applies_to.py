"""Routing rules that apply to some endpoints only

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0019

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0019(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("applies_to")
