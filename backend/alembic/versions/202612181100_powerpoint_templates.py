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
    # The earlier schema has one default per organisation and one choice per
    # assistant, so PowerPoint rows have no place in it. They are the operator's
    # to delete: nothing is removed from here.
    kept: dict[str, int] = {}
    for table in (LIBRARY, CHOICES):
        rows = sa.table(table, sa.column("family"))
        query = sa.select(sa.func.count()).where(rows.c.family != "word")
        kept[table] = op.get_bind().execute(query).scalar_one()
    if any(kept.values()):
        raise RuntimeError(
            "Cannot downgrade while PowerPoint templates or choices are stored: "
            f"{kept[LIBRARY]} rows in {LIBRARY} and {kept[CHOICES]} in {CHOICES}. "
            "A template removed in Eneo keeps its row, so removing it there is not "
            "enough. No data or schema was changed by this step. See 'PowerPoint "
            "templates' in the 2.4 upgrade notes for how to back up and delete the "
            "rows, then downgrade again."
        )
    _keys([])
    for table in (LIBRARY, CHOICES):
        op.drop_column(table, "family")
