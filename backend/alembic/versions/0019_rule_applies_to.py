"""Routing rules that apply to some endpoints only

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-15
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.schema_sync import apply_0019

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_0019(op.get_bind())


def downgrade() -> None:
    # Dropping the column would turn every scoped rule into one for every request type (and, with several rules of a
    # name gone at 0021, the one left would take what the others handled): refused, like 0021's shared names.
    scoped = op.get_bind().execute(sa.text("SELECT id, public_model_name FROM model_routes WHERE applies_to IS NOT NULL ORDER BY id")).all()
    if scoped:
        named = ", ".join(f"#{rid} ({name!r})" for rid, name in scoped[:5]) + (f" and {len(scoped) - 5} more" if len(scoped) > 5 else "")
        raise RuntimeError(
            f"Cannot downgrade below 0019: {len(scoped)} rule(s) apply to some request types only: {named}. Older RMT versions "
            "would route every request type to them. Clear their scopes first (tick every request type under Handles, or set "
            "model_routes.applies_to to NULL) once you have decided where those request types should go, then downgrade again."
        )
    with op.batch_alter_table("model_routes") as batch:
        batch.drop_column("applies_to")
