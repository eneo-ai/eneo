"""Group chats stay: this revision changes nothing.

On develop this revision once retired group chats: it turned every group chat
into an assistant with specialists and dropped the group chat tables. Group
chats now live side by side with assistants with specialists, so an upgrade
must leave them alone. The revision id stays because later merge revisions and
databases that already ran it depend on it.

A database that ran the earlier version lost its group chat schema. Revision
202612011000 (restore_group_chat_schema) puts the schema back.

Revision ID: 202610221200
Revises: 202610201100
"""

from collections.abc import Sequence

revision: str = "202610221200"
down_revision: str | None = "202610201100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
