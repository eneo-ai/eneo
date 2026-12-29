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
    # A widget activated before specialist packages answers through its
    # assistant alone until its next activation. Access now follows the
    # assistant's links, so that activation, with its review, has to come
    # before visitors reach the linked specialists.
    op.execute(
        """
        UPDATE widgets
        SET status = 'paused',
            paused_at = now(),
            token_generation = token_generation + 1
        WHERE status = 'active'
          AND NOT specialists_enabled
          AND target_type = 'assistant'
          AND EXISTS (
              SELECT 1
              FROM assistants_specialists AS link
              WHERE link.assistant_id = widgets.target_id
          )
        """
    )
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
