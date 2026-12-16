"""Store the resources approved when a widget was activated."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "202612161110"
down_revision = "202612161100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("widgets", sa.Column("approved_access", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("widgets", "approved_access")
