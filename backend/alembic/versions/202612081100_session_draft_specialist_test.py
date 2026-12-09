"""Keep an editor's specialist test separate from ordinary conversations."""

import sqlalchemy as sa

from alembic import op

revision = "202612081100"
down_revision = "202611271000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column(
            "test_draft_specialists",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    # Keep a concurrent first test from committing between the check and DDL.
    op.execute("LOCK TABLE sessions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM sessions WHERE test_draft_specialists) THEN
                RAISE EXCEPTION 'Cannot discard the classification of saved specialist draft tests';
            END IF;
        END $$;
    """)
    op.drop_column("sessions", "test_draft_specialists")
