"""Media jobs (experimental video jobs)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0018

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0018(op.get_bind())


def downgrade() -> None:
    op.drop_table("media_jobs")
