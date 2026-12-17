"""Use one grant set for specialists and all other widget resources."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "202612161110"
down_revision = "202612161100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("widgets", sa.Column("approved_access", JSONB(), nullable=True))
    op.drop_column("widgets", "specialists_enabled")


def downgrade() -> None:
    op.add_column(
        "widgets",
        sa.Column(
            "specialists_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.drop_column("widgets", "approved_access")
