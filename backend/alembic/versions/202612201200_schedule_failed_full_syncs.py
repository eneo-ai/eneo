"""Only new, retryable full-sync failures request another pass."""

import sqlalchemy as sa

from alembic import op

revision = "202612201200"
down_revision = "202612201100"
branch_labels = None
depends_on = None

_TABLE = "integration_knowledge"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("full_sync_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        _TABLE,
        sa.Column(
            "full_sync_retry_count", sa.Integer(), nullable=False, server_default="0"
        ),
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "full_sync_retry_count")
    op.drop_column(_TABLE, "full_sync_retry_at")
