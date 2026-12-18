"""A health check path set by hand applies to every provider

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0020

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0020(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("backend_servers") as batch:
        batch.drop_column("health_check_path_custom")
