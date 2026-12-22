"""Separate Word and presentation template selections."""

import sqlalchemy as sa

from alembic import op

revision = "202612181100"
down_revision = "202612201200"
branch_labels = None
depends_on = None

LIBRARY = "document_templates"
CHOICES = "assistant_document_templates"
INDEX = "ix_document_templates_tenant_default"
PK = "assistant_document_templates_pkey"


def _keys(extra: list[str]) -> None:
    op.drop_constraint(PK, CHOICES, type_="primary")
    op.create_primary_key(PK, CHOICES, ["assistant_id", *extra])
    op.drop_index(INDEX, table_name=LIBRARY)
    op.create_index(
        INDEX,
        LIBRARY,
        ["tenant_id", *extra],
        unique=True,
        postgresql_where=sa.text("is_default AND deleted_at IS NULL"),
    )


def upgrade() -> None:
    for table in (LIBRARY, CHOICES):
        op.add_column(
            table,
            sa.Column("family", sa.String(), nullable=False, server_default="word"),
        )
    _keys(["family"])


def downgrade() -> None:
    for table in (LIBRARY, CHOICES):
        rows = sa.table(table, sa.column("family"))
        if op.get_bind().scalar(
            sa.select(sa.func.count()).select_from(rows).where(rows.c.family != "word")
        ):
            raise RuntimeError(
                "Archive PowerPoint templates and choices before downgrading"
            )
    _keys([])
    for table in (LIBRARY, CHOICES):
        op.drop_column(table, "family")
