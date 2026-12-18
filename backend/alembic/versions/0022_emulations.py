"""Emulated providers (Ollama API, Wyoming speech) and the request source / session detail on request logs

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-18
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0022

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0022(op.get_bind())


def downgrade() -> None:
    # Nothing to refuse: without the table every emulation is off, and the two columns only describe how a logged
    # request came in.
    op.drop_table("emulation_settings")
    with op.batch_alter_table("request_logs") as batch:
        batch.drop_column("detail")
        batch.drop_column("source")
