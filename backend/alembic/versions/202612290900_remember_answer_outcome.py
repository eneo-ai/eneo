"""Keep a partial answer distinguishable from a finished one on reload."""

import sqlalchemy as sa

from alembic import op

revision = "202612290900"
down_revision = "202612211200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("answer_status", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "answer_status")
