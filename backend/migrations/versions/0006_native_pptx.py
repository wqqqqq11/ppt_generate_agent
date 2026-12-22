"""Managed native template pairs and immutable document files."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("deck_revisions", sa.Column("pptx_key", sa.Text(), nullable=True))
    op.add_column("deck_revisions", sa.Column("pptx_sha256", sa.String(64), nullable=True))
    op.add_column("generation_jobs", sa.Column("template_input", sa.JSON(), nullable=True))
    op.create_table(
        "native_templates",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("etag", sa.String(64), nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("scan", sa.JSON(), nullable=False),
        sa.Column("bindings", sa.JSON(), nullable=True),
        sa.Column("active_input", sa.JSON(), nullable=True),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "document_engine_sessions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("deck_id", sa.String(40), sa.ForeignKey("decks.id"), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("document_key", sa.String(128), nullable=False, unique=True),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("saved_sha256", sa.String(64), nullable=True),
        sa.Column("result_revision", sa.Integer(), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
        sa.Column("engine_info", sa.JSON(), nullable=True),
        sa.Column("pending_key", sa.Text(), nullable=True),
        sa.Column("pending_sha256", sa.String(64), nullable=True),
        sa.Column("save_attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("save_lease_until", sa.DateTime(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_engine_active", "document_engine_sessions", ["deck_id", "state", "expires_at"])
    op.create_index("ix_engine_pending", "document_engine_sessions", ["state", "save_lease_until"])


def downgrade():
    op.drop_table("document_engine_sessions")
    op.drop_table("native_templates")
    op.drop_column("generation_jobs", "template_input")
    op.drop_column("deck_revisions", "pptx_sha256")
    op.drop_column("deck_revisions", "pptx_key")
