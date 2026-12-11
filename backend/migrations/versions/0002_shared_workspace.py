"""Allow one shared workspace without account provisioning.

Preserve legacy owner metadata and stored file locations on existing installations.
New records leave the historical owner column unset.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    workspace = op.create_table(
        "workspace_state", sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False)
    )
    op.bulk_insert(workspace, [{"id": 1}])
    for name in ("decks", "assets", "exports"):
        with op.batch_alter_table(name) as table:
            table.alter_column("owner_id", existing_type=sa.String(40), nullable=True)
            if name == "exports":
                table.create_unique_constraint(
                    "uq_exports_deck_idempotency", ["deck_id", "idempotency_key"]
                )


def downgrade():
    connection = op.get_bind()
    for name in ("decks", "assets", "exports"):
        table = sa.table(name, sa.column("owner_id"))
        if connection.execute(
            sa.select(1).select_from(table).where(table.c.owner_id.is_(None)).limit(1)
        ).first():
            raise RuntimeError(
                "Shared workspace data exists. Restore a pre-upgrade backup to downgrade."
            )
    for name in ("exports", "assets", "decks"):
        with op.batch_alter_table(name) as table:
            if name == "exports":
                table.drop_constraint("uq_exports_deck_idempotency", type_="unique")
            table.alter_column("owner_id", existing_type=sa.String(40), nullable=False)
    op.drop_table("workspace_state")
