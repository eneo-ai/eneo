"""Bound each new widget conversation by its original retention period."""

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


def downgrade() -> None:
    with op.get_context().autocommit_block():
        _alter_sessions("DROP COLUMN IF EXISTS widget_retention_days")
