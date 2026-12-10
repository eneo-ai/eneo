"""Add operational messages: banners that tell users about disruptions.

Revision ID: 202611301000
Revises: 202611271000
A new table only; no existing row changes. Downgrade drops the table.

A message targets the whole organisation, or one space, assistant or model.
The column for its target is set and the others are null, so removing the
target removes its messages.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "202611301000"
down_revision: str = "202611271000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _fk(name: str, table: str, ondelete: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey(f"{table}.id", ondelete=ondelete),
        nullable=True,
    )


def upgrade() -> None:
    op.create_table(
        "operational_messages",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            primary_key=True,
        ),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("severity", sa.String(16), server_default="info", nullable=False),
        sa.Column("starts_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("ends_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "scope_type",
            sa.String(16),
            server_default="organisation",
            nullable=False,
        ),
        _fk("space_id", "spaces", "CASCADE"),
        _fk("assistant_id", "assistants", "CASCADE"),
        _fk("completion_model_id", "completion_models", "CASCADE"),
        sa.Column(
            "show_in_public",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        _fk("created_by_user_id", "users", "SET NULL"),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "severity IN ('info', 'warning')",
            name="ck_operational_messages_severity",
        ),
        sa.CheckConstraint(
            "ends_at IS NULL OR ends_at > starts_at",
            name="ck_operational_messages_window",
        ),
        sa.CheckConstraint(
            "(scope_type = 'organisation' AND space_id IS NULL"
            " AND assistant_id IS NULL AND completion_model_id IS NULL)"
            " OR (scope_type = 'space' AND space_id IS NOT NULL"
            " AND assistant_id IS NULL AND completion_model_id IS NULL)"
            " OR (scope_type = 'assistant' AND assistant_id IS NOT NULL"
            " AND space_id IS NULL AND completion_model_id IS NULL)"
            " OR (scope_type = 'model' AND completion_model_id IS NOT NULL"
            " AND space_id IS NULL AND assistant_id IS NULL)",
            name="ck_operational_messages_scope",
        ),
    )
    for column in ("tenant_id", "space_id", "assistant_id", "completion_model_id"):
        op.create_index(
            f"ix_operational_messages_{column}", "operational_messages", [column]
        )


def downgrade() -> None:
    for column in ("tenant_id", "space_id", "assistant_id", "completion_model_id"):
        op.drop_index(f"ix_operational_messages_{column}", "operational_messages")
    op.drop_table("operational_messages")
