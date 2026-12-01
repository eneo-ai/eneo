"""Join develop's group chat schema restore with the Flows head

A Flows database ran the earlier version of 202610221200, which dropped the
group chat schema. On its way here it runs 202612011000, which puts the schema
back.

Revision ID: 202612011100
Revises: 202611301000, 202612011000
"""

from collections.abc import Sequence

revision: str = "202612011100"
down_revision: tuple[str, str] = ("202611301000", "202612011000")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
