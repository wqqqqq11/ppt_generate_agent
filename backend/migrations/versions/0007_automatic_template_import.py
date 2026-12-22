"""Run template recognition automatically using the existing task dispatcher."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("native_templates", sa.Column("import_attempt", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("native_templates", sa.Column("lease_until", sa.DateTime(), nullable=True))
    op.add_column("native_templates", sa.Column("dispatched_at", sa.DateTime(), nullable=True))
    op.create_index("ix_native_templates_pending", "native_templates", ["status", "lease_until"])
    templates = sa.table("native_templates", sa.column("status", sa.String()), sa.column("active_input", sa.JSON()), sa.column("report", sa.JSON()))
    # Keep uploaded files, previous packages and business records. Reprocess the
    # previous manual drafts through the automatic importer, without user setup.
    op.execute(templates.update().where(templates.c.status.in_(["draft", "parse-failed", "enabled"])).values(status="queued", active_input=None, report={"stage": "scanning", "completedPages": 0, "phaseAttempts": {}}))


def downgrade():
    op.drop_index("ix_native_templates_pending", table_name="native_templates")
    op.drop_column("native_templates", "dispatched_at")
    op.drop_column("native_templates", "lease_until")
    op.drop_column("native_templates", "import_attempt")
