"""Join develop's specialists, group chat retirement and provider change with the Flows head

Revision ID: 202611301000
Revises: 202611241100, 202611251000
"""

from collections.abc import Sequence

revision: str = "202611301000"
down_revision: tuple[str, str] = ("202611241100", "202611251000")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
