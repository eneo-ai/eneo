"""Join develop's widget specialist columns with the Flows head

Revision ID: 202612151000
Revises: 202612071000, 202612081200
"""

from collections.abc import Sequence

revision: str = "202612151000"
down_revision: tuple[str, str] = ("202612071000", "202612081200")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
