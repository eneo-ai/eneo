"""Enable specialist packages on ordinary widget activation."""

import sqlalchemy as sa

from alembic import op

revision = "202612081200"
down_revision = "202612081100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("specialists_enabled", "show_specialist_answers"):
        op.add_column(
            "widgets",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    op.drop_column("widgets", "show_specialist_answers")
    op.drop_column("widgets", "specialists_enabled")
