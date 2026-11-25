"""offline policy, passthrough routes, sleep-safe WoL checks

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-13
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_LEGACY_TO_POLICY = {
    "WAKE_AND_HOLD": "WAKE_ON_DEMAND",
    "WAKE_AND_FALLBACK": "FALLBACK_MODEL",
    "FALLBACK_ONLY": "FALLBACK_MODEL",
}


def upgrade() -> None:
    with op.batch_alter_table("backend_servers") as batch:
        batch.add_column(sa.Column("wol_check_interval_seconds", sa.Integer(), nullable=False, server_default="60"))
    with op.batch_alter_table("model_routes") as batch:
        batch.add_column(sa.Column("offline_policy", sa.String(length=32), nullable=False, server_default="FAIL_IMMEDIATELY"))
        batch.add_column(sa.Column("fallback_wake_primary", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("auto_created", sa.Boolean(), nullable=False, server_default=sa.false()))
    routes = sa.table(
        "model_routes",
        sa.column("wol_strategy", sa.String()),
        sa.column("offline_policy", sa.String()),
        sa.column("fallback_wake_primary", sa.Boolean()),
    )
    for legacy, policy in _LEGACY_TO_POLICY.items():
        op.execute(
            routes.update()
            .where(routes.c.wol_strategy == legacy)
            .values(offline_policy=policy, fallback_wake_primary=(legacy == "WAKE_AND_FALLBACK"))
        )
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("wol_strategy")


def downgrade() -> None:
    with op.batch_alter_table("model_routes") as batch:
        batch.add_column(sa.Column("wol_strategy", sa.String(length=32), nullable=False, server_default="WAKE_AND_HOLD"))
        batch.drop_column("auto_created")
        batch.drop_column("fallback_wake_primary")
        batch.drop_column("offline_policy")
    with op.batch_alter_table("backend_servers") as batch:
        batch.drop_column("wol_check_interval_seconds")
