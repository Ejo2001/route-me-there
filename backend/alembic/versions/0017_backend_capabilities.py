"""Backend capabilities and manual model lists (media foundation)

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0017

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0017(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("backend_servers") as batch:
        batch.drop_column("manual_models")
        batch.drop_column("capabilities")
