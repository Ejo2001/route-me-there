"""Load Balancer block: BALANCER routing mode and the models a balancer rule answers

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-18
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0008

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # routing_mode is a plain string column (non-native enum), so BALANCER needs no schema change.
    apply_0008(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("balanced_models")
