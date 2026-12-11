"""Persist ordered, full-ID citations on new chat answers.

Older readers use questions.answer. Existing rows need no backfill.
Downgrade drops the structured projection and retains the legacy answer.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "202612031320"
down_revision: str | None = "202611271000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("answer_parts", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "answer_parts")
