"""Store textbook image provenance and embeddings for unit-scoped retrieval."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    op.create_table(
        "textbook_libraries",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("library_key", sa.String(120), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(80), nullable=False),
        sa.Column("grade", sa.String(80), nullable=False),
        sa.Column("volume", sa.String(80), nullable=False),
        sa.Column("publisher", sa.Text(), nullable=False),
        sa.Column("edition", sa.Text(), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("units", sa.JSON(), nullable=False),
    )
    op.create_table(
        "textbook_images",
        sa.Column(
            "library_id", sa.String(64), sa.ForeignKey("textbook_libraries.id"), primary_key=True
        ),
        sa.Column("source_id", sa.String(120), primary_key=True),
        sa.Column("asset_id", sa.String(40), sa.ForeignKey("assets.id"), nullable=False),
        sa.Column("unit", sa.String(24), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("pdf_page", sa.Integer(), nullable=False),
        sa.Column("printed_page", sa.Integer(), nullable=True),
        sa.Column("markdown_line", sa.Integer(), nullable=True),
        sa.Column("section", sa.Text(), nullable=True),
    )
    op.create_index("ix_textbook_images_unit", "textbook_images", ["library_id", "unit"])
    op.create_table(
        "textbook_image_embeddings",
        sa.Column("asset_id", sa.String(40), sa.ForeignKey("assets.id"), primary_key=True),
        sa.Column("profile", sa.String(64), primary_key=True),
        sa.Column("model", sa.String(160), nullable=False),
        sa.Column("embedding", VECTOR(1024).with_variant(sa.JSON(), "sqlite"), nullable=False),
    )


def downgrade():
    op.drop_table("textbook_image_embeddings")
    op.drop_table("textbook_images")
    op.drop_table("textbook_libraries")
