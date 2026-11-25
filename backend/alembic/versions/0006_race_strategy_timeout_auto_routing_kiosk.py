"""race win condition + timeout switch on rules, Smart Auto-Routing switch, kiosk display settings

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-17
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0006

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Shared with the startup schema sync (app.db.schema_sync) and idempotent, so it does not matter which runs first.
    apply_0006(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("gateway_settings") as batch:
        for column in (
            "kiosk_passcode_set_at", "kiosk_passcode_hash", "kiosk_show_models", "kiosk_hidden_keys", "kiosk_show_keys",
            "kiosk_hidden_users", "kiosk_show_users", "kiosk_enabled", "smart_auto_routing_enabled",
        ):
            batch.drop_column(column)
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("timeout_seconds")
        batch.drop_column("race_strategy")
