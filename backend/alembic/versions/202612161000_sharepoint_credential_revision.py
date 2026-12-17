"""Bind background token writes to the sign-in that started them."""

import sqlalchemy as sa

from alembic import op

revision = "202612161000"
down_revision = "202612081200"
branch_labels = None
depends_on = None

_TABLE = "tenant_sharepoint_apps"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "credential_revision",
            sa.UUID(),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
    )
    op.add_column(
        _TABLE,
        sa.Column("auth_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "auth_version")
    op.drop_column(_TABLE, "credential_revision")
