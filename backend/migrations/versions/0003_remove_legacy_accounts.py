"""Remove retired account tables and ownership metadata."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    naming_convention = {
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
    }
    for name in ("decks", "assets", "exports"):
        with op.batch_alter_table(name, naming_convention=naming_convention) as table:
            table.drop_index(f"ix_{name}_owner_id")
            for constraint in inspector.get_foreign_keys(name):
                if "owner_id" in constraint["constrained_columns"]:
                    table.drop_constraint(
                        constraint["name"] or f"fk_{name}_owner_id_users",
                        type_="foreignkey",
                    )
            for constraint in inspector.get_unique_constraints(name):
                if "owner_id" in constraint["column_names"]:
                    table.drop_constraint(
                        constraint["name"] or f"uq_{name}_owner_id", type_="unique"
                    )
            table.drop_column("owner_id")

    op.drop_table("login_attempts")
    op.drop_table("login_sessions")
    op.drop_table("users")


def downgrade():
    raise RuntimeError(
        "Removed account data cannot be restored by a schema downgrade. "
        "Restore a pre-upgrade database backup to recover accounts."
    )
