"""Persist template-first outline planning and its validated input checkpoint."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("generation_jobs", sa.Column("native_planning", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("generation_jobs", "native_planning")
