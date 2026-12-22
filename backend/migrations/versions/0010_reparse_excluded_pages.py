"""Reparse excluded native pages with singleton binding repair and bookend guards."""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    # Keep immutable packages, decks, source files and the previous import
    # evidence. An old failed recognition must not remain an enabled template.
    op.execute("""
        UPDATE native_templates
        SET status = 'queued',
            active_input = NULL,
            scan = '{}'::json,
            bindings = NULL,
            lease_until = NULL,
            dispatched_at = NULL,
            updated_at = CURRENT_TIMESTAMP,
            report = json_build_object(
                'stage', 'scanning',
                'completedPages', 0,
                'phaseAttempts', json_build_object(),
                'reparseReason', '自动绑定规则已修正，重新核对被排除的源页',
                'previousImport', json_build_object(
                    'activeInput', active_input,
                    'bindings', bindings,
                    'report', report
                )
            )
        WHERE status <> 'cancelled'
          AND jsonb_array_length(
              CASE WHEN jsonb_typeof(report::jsonb -> 'excludedPages') = 'array'
                   THEN report::jsonb -> 'excludedPages'
                   ELSE '[]'::jsonb END
          ) > 0
    """)


def downgrade():
    # Automatically recovered pairs cannot be safely replaced by stale ones.
    pass
