"""Reparse template inputs with explicit native image-region support."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    templates = sa.table("native_templates", sa.column("status", sa.String()), sa.column("active_input", sa.JSON()), sa.column("scan", sa.JSON()), sa.column("bindings", sa.JSON()), sa.column("report", sa.JSON()), sa.column("lease_until", sa.DateTime()), sa.column("dispatched_at", sa.DateTime()))
    # Keep every source/package/deck/revision. Only publish a newly scanned,
    # fully validated pair; never silently add bindings to a pinned old input.
    op.execute(templates.update().where(templates.c.status != "cancelled").values(status="queued", active_input=None, scan={}, bindings=None, report={"stage": "scanning", "completedPages": 0, "phaseAttempts": {}}, lease_until=None, dispatched_at=None))


def downgrade():
    pass
