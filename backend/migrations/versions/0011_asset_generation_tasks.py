"""Durable external asset jobs and courseware media references."""

from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "asset_generation_tasks",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("service_url", sa.String(500), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("tool_name", sa.String(80), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("submitted_arguments", sa.JSON(), nullable=True),
        sa.Column("tool_schema", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("remote_job_id", sa.String(200), nullable=True),
        sa.Column("progress", sa.JSON(), nullable=False),
        sa.Column("timings", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("asset_id", sa.String(40), sa.ForeignKey("assets.id"), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(40), nullable=True),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.Column("next_poll_at", sa.DateTime(), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("service_url", "request_hash", name="uq_asset_service_request"),
        sa.UniqueConstraint("service_url", "remote_job_id", name="uq_asset_remote_job"),
    )
    op.create_index("ix_asset_tasks_due", "asset_generation_tasks", ["status", "next_poll_at", "lease_until"])
    op.create_table(
        "generation_materials",
        sa.Column("job_id", sa.String(40), sa.ForeignKey("generation_jobs.id"), primary_key=True),
        sa.Column("page_id", sa.String(80), primary_key=True),
        sa.Column("slot_id", sa.String(80), primary_key=True),
        sa.Column("task_id", sa.String(40), sa.ForeignKey("asset_generation_tasks.id"), nullable=False),
        sa.Column("requirement", sa.JSON(), nullable=False),
    )
    op.create_index("ix_generation_material_task", "generation_materials", ["task_id"])


def downgrade():
    op.drop_table("generation_materials")
    op.drop_table("asset_generation_tasks")
