"""Tell a version the reader saved from a file the answer made.

Versions saved before this stay as they are: which of them a reader made
cannot be told for certain, and only a reader's version is ever replaced.
"""

import sqlalchemy as sa

from alembic import op

revision = "202612221900"
down_revision = "202612181100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "questions_files",
        sa.Column(
            "saved_by_reader", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    op.drop_column("questions_files", "saved_by_reader")
