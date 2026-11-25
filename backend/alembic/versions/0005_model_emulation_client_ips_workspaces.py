"""requested-model emulation, friction-free defaults, upstream model + client IP logging, flow workspaces

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-16
"""
from __future__ import annotations

from alembic import op

from app.db.schema_sync import apply_0005

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Shared with the startup schema sync (app.db.schema_sync) and idempotent, so it does not matter which runs first.
    apply_0005(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("workspace")
    with op.batch_alter_table("request_logs") as batch:
        batch.drop_column("client_ip")
        batch.drop_column("upstream_model")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_column("recent_ips")
        batch.drop_column("last_ip")
    with op.batch_alter_table("gateway_settings") as batch:
        batch.drop_column("emulate_requested_model")
