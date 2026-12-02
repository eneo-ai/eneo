"""Keep what each chat turn told the model about the present.

A question records the date, time and time zone its turn stated to the model,
so a reader can still see them later. Questions older than this column stay
NULL: nothing is known about what their turns stated. Downgrade drops the
column and the recorded values with it.

Revision ID: 202611271000
Revises: 202612011000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "202611271000"
down_revision: str | None = "202612011000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("stated_context", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "stated_context")
