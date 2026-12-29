"""Separate preview questions and tokens within the widget's daily totals."""

import sqlalchemy as sa

from alembic import op

revision = "202612161100"
down_revision = "202612081200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("preview_questions", "preview_tokens"):
        op.add_column(
            "widget_daily_usage",
            sa.Column(name, sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    op.drop_column("widget_daily_usage", "preview_tokens")
    op.drop_column("widget_daily_usage", "preview_questions")
