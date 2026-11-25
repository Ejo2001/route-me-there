"""discovered models per server, per-step wake flags, gateway settings; drop auto-created passthrough routes

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-15
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("backend_servers") as batch:
        batch.add_column(sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("discovered_models", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("models_synced_at", sa.DateTime(timezone=True), nullable=True))
    # Passthrough routes RMT used to create for every discovered model are redundant: smart auto-routing now
    # resolves those models from backend_servers.discovered_models. Admin-defined routes are untouched.
    routes = sa.table("model_routes", sa.column("auto_created", sa.Boolean()))
    op.execute(routes.delete().where(routes.c.auto_created.is_(True)))
    with op.batch_alter_table("model_routes") as batch:
        batch.add_column(sa.Column("fallback_wake_if_sleeping", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.drop_column("auto_created")
    with op.batch_alter_table("model_route_race_targets") as batch:
        batch.add_column(sa.Column("wake_if_sleeping", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "gateway_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False, server_default="RMT Gateway"),
        sa.Column("endpoint_slug", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("gateway_settings")
    with op.batch_alter_table("model_route_race_targets") as batch:
        batch.drop_column("wake_if_sleeping")
    with op.batch_alter_table("model_routes") as batch:
        batch.add_column(sa.Column("auto_created", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.drop_column("fallback_wake_if_sleeping")
    with op.batch_alter_table("backend_servers") as batch:
        batch.drop_column("models_synced_at")
        batch.drop_column("discovered_models")
        batch.drop_column("is_enabled")
