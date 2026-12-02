"""Join develop's stated context column with the Flows head

Revision ID: 202612021000
Revises: 202612011100, 202611271000
"""

from collections.abc import Sequence

revision: str = "202612021000"
down_revision: tuple[str, str] = ("202612011100", "202611271000")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
