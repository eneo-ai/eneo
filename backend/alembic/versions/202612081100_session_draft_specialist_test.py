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
    op.drop_column("sessions", "test_draft_specialists")
