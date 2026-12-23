"""Restore the group chat schema on a database that retired it.

Who needs it: a database that ran develop between 23 November 2026 and this
fix. It ran the earlier version of 202610221200, which turned every group chat
into an assistant with specialists and dropped ``group_chats``,
``group_chats_assistants_mapping`` and ``sessions.group_chat_id``. This
revision recreates each missing object, empty, with the definition the
revisions that first built it gave it, so the schema matches a database that
never lost them. Only ``sessions.group_chat_id`` ends up as the last column of
its table instead of in its old position. A database that has an object
already keeps it untouched, so every 2.3 database passes through unchanged.

On such a database the converted assistants stay assistants. They carry
``migrated_from_group_chat`` in their metadata and their conversations point
at them; nothing turns them back into group chats. The earlier version also
removed the ``group_chats`` permission from every role, the roles made from
the predefined templates included. An administrator who wants group chats
there sets the permission again by hand.

``downgrade()`` changes nothing: no revision may drop group chats.

Revision ID: 202612011000
Revises: 202611251000
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "202612011000"
down_revision: str | None = "202611251000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _inspector() -> sa.Inspector:
    # A fresh inspector per question: each one caches what it has read.
    return sa.inspect(op.get_bind())


def _has_table(table: str) -> bool:
    return _inspector().has_table(table)


def _has_index(table: str, index: str) -> bool:
    return any(found["name"] == index for found in _inspector().get_indexes(table))


def _has_column(table: str, column: str) -> bool:
    return any(found["name"] == column for found in _inspector().get_columns(table))


def _has_foreign_key(table: str, column: str, referred_table: str) -> bool:
    return any(
        found["constrained_columns"] == [column]
        and found["referred_table"] == referred_table
        for found in _inspector().get_foreign_keys(table)
    )


def _timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name,
        sa.TIMESTAMP(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _create_group_chats() -> None:
    # 202503061248_bc194bf0cd99 with the columns later revisions added, in the
    # order they added them: type (202503141503_b8f9452a548a), insight_enabled
    # (202503180959_ff2f32a493f2), metadata_json (202505021131_1e58cb567f44)
    # and icon_id (20260318_add_icon_id_to_group_chats). The booleans and type
    # never had a server default; the application writes them.
    op.create_table(
        "group_chats",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("allow_mentions", sa.Boolean(), nullable=False),
        sa.Column("show_response_label", sa.Boolean(), nullable=False),
        sa.Column("published", sa.Boolean(), nullable=False),
        sa.Column("space_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("insight_enabled", sa.Boolean(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(), nullable=True),
        sa.Column("icon_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["spaces.id"],
            name="group_chats_space_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="group_chats_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["icon_id"],
            ["icons.id"],
            name="group_chats_icon_id_fkey",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="group_chats_pkey"),
    )


def _create_group_chat_members() -> None:
    # 202503061248_bc194bf0cd99, column order included.
    op.create_table(
        "group_chats_assistants_mapping",
        sa.Column("group_chat_id", sa.UUID(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("assistant_id", sa.UUID(), nullable=False),
        sa.Column("user_description", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(
            ["group_chat_id"],
            ["group_chats.id"],
            name="group_chats_assistants_mapping_group_chat_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assistant_id"],
            ["assistants.id"],
            name="group_chats_assistants_mapping_assistant_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "group_chat_id",
            "assistant_id",
            name="group_chats_assistants_mapping_pkey",
        ),
    )


def upgrade() -> None:
    if not _has_table("group_chats"):
        _create_group_chats()
    # 202610261220_index_icon_references.
    if not _has_index("group_chats", "ix_group_chats_icon_id"):
        op.create_index(
            "ix_group_chats_icon_id",
            "group_chats",
            ["icon_id"],
            postgresql_where=sa.text("icon_id IS NOT NULL"),
        )
    if not _has_table("group_chats_assistants_mapping"):
        _create_group_chat_members()
    # 202503111455_8371fe628586.
    if not _has_column("sessions", "group_chat_id"):
        op.add_column("sessions", sa.Column("group_chat_id", sa.UUID(), nullable=True))
    if not _has_foreign_key("sessions", "group_chat_id", "group_chats"):
        op.create_foreign_key(
            "sessions_group_chat_id_fkey",
            "sessions",
            "group_chats",
            ["group_chat_id"],
            ["id"],
            ondelete="CASCADE",
        )
    # 20260130_add_analytics_indexes.
    if not _has_index("sessions", "idx_sessions_group_chat_created_at"):
        op.create_index(
            "idx_sessions_group_chat_created_at",
            "sessions",
            ["group_chat_id", "created_at"],
            unique=False,
        )


def downgrade() -> None:
    pass
