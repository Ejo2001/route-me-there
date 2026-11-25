"""per-server concurrency limit (busy-server overflow) and the LOAD_BALANCE routing mode

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-17
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0007

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # routing_mode is a plain string column (non-native enum), so LOAD_BALANCE needs no schema change.
    apply_0007(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("backend_servers") as batch:
        batch.drop_column("max_concurrent_requests")
