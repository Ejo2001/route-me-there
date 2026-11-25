"""multi-user RBAC + quotas, fine-grained API key ACLs, gateway network/auth/privacy settings, token totals

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-15
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("role", sa.String(length=32), nullable=False, server_default="admin"))
        batch.add_column(sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("can_create_keys", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("can_manage_routes", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("can_manage_backends", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("allowed_backends", sa.JSON(), nullable=False, server_default='["*"]'))
        batch.add_column(sa.Column("allowed_models", sa.JSON(), nullable=False, server_default='["*"]'))
        for col in ("rate_limit_rpm", "rate_limit_rph", "rate_limit_rpd", "token_limit_hour", "token_limit_day", "token_limit_week", "token_limit_month"):
            batch.add_column(sa.Column(col, sa.Integer(), nullable=True))
        batch.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))

    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_api_keys_user_id_users"), nullable=True))
        batch.add_column(sa.Column("allowed_models", sa.JSON(), nullable=False, server_default='["*"]'))
        batch.add_column(sa.Column("allowed_backends", sa.JSON(), nullable=False, server_default='["*"]'))
        batch.add_column(sa.Column("max_uses", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("uses_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("rate_limit_rpd", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("token_limit_day", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("token_limit_month", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_index("ix_api_keys_user_id", ["user_id"])

    with op.batch_alter_table("gateway_settings") as batch:
        batch.add_column(sa.Column("public_base_url", sa.String(length=1024), nullable=True))
        batch.add_column(sa.Column("allow_v1_on_admin_port", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("require_api_keys", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("log_chat_content", sa.Boolean(), nullable=False, server_default=sa.false()))

    with op.batch_alter_table("request_logs") as batch:
        batch.add_column(sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("tokens_estimated", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_request_logs_user_id_users"), nullable=True))
        batch.add_column(sa.Column("request_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("request_content", sa.Text(), nullable=True))
        batch.add_column(sa.Column("response_content", sa.Text(), nullable=True))
        batch.create_index("ix_request_logs_api_key_id", ["api_key_id"])
        batch.create_index("ix_request_logs_user_id", ["user_id"])
    logs = sa.table("request_logs", sa.column("total_tokens", sa.Integer()), sa.column("prompt_tokens", sa.Integer()), sa.column("completion_tokens", sa.Integer()))
    op.execute(logs.update().values(total_tokens=logs.c.prompt_tokens + logs.c.completion_tokens))


def downgrade() -> None:
    with op.batch_alter_table("request_logs") as batch:
        batch.drop_index("ix_request_logs_user_id")
        batch.drop_index("ix_request_logs_api_key_id")
        for col in ("response_content", "request_content", "request_id", "user_id", "tokens_estimated", "total_tokens"):
            batch.drop_column(col)
    with op.batch_alter_table("gateway_settings") as batch:
        for col in ("log_chat_content", "require_api_keys", "allow_v1_on_admin_port", "public_base_url"):
            batch.drop_column(col)
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_index("ix_api_keys_user_id")
        for col in ("expires_at", "token_limit_month", "token_limit_day", "rate_limit_rpd", "uses_count", "max_uses", "allowed_backends", "allowed_models", "user_id"):
            batch.drop_column(col)
    with op.batch_alter_table("users") as batch:
        for col in ("updated_at", "token_limit_month", "token_limit_week", "token_limit_day", "token_limit_hour", "rate_limit_rpd", "rate_limit_rph", "rate_limit_rpm", "allowed_models", "allowed_backends", "can_manage_backends", "can_manage_routes", "can_create_keys", "is_active", "role"):
            batch.drop_column(col)
