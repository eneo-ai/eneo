"""Bound each widget conversation by its original retention period.

Existing conversations inherit the schedule in force at upgrade. Release
the catalog lock before touching any data in this shared chat table.
"""

from time import monotonic, sleep

from sqlalchemy.exc import DBAPIError

from alembic import op

revision = "202612161120"
down_revision = "202612161110"
branch_labels = None
depends_on = None


def _alter_sessions(statement: str) -> None:
    # As in 202610291001, never queue an exclusive lock behind chat writes.
    deadline = monotonic() + 30
    while True:
        try:
            op.execute(f"""
                DO $$
                BEGIN
                    LOCK TABLE sessions IN ACCESS EXCLUSIVE MODE NOWAIT;
                    ALTER TABLE sessions {statement};
                END $$;
            """)
            return
        except DBAPIError as error:
            code = getattr(error.orig, "sqlstate", None) or getattr(
                error.orig, "pgcode", None
            )
            if code != "55P03" or monotonic() >= deadline:
                raise
            sleep(0.05)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        _alter_sessions("ADD COLUMN IF NOT EXISTS widget_retention_days INTEGER")
        # Only widget conversations. Keep the existing nightly job's minimum
        # and maximum for rows written before this field existed.
        op.execute("""
            UPDATE sessions s
            SET widget_retention_days = LEAST(
                GREATEST(COALESCE((w.privacy->>'retention_days')::integer,30),
                         COALESCE((t.widget_policy->>'min_retention_days')::integer,0)),
                COALESCE((t.widget_policy->>'max_retention_days')::integer,365))
            FROM widgets w JOIN tenants t ON t.id = w.tenant_id
            WHERE s.widget_id = w.id AND s.widget_retention_days IS NULL
        """)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        _alter_sessions("DROP COLUMN IF EXISTS widget_retention_days")
