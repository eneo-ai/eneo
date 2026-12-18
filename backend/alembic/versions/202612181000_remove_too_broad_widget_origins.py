"""Remove widget origins whose wildcard covers a whole top-level domain."""

import sqlalchemy as sa

from alembic import op

revision = "202612181000"
down_revision = "202612161120"
branch_labels = None
depends_on = None

# A wildcard with one label after `*.`, such as `https://*.se`, could be saved
# before wildcards needed two. Visitors were never served such a pattern, and
# a widget that keeps one no longer loads.
_TOO_BROAD = r"^[^:]+://\*\.[^.:/]+(:[^/]*)?$"


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE widgets
            SET allowed_origins = COALESCE(
                    (
                        SELECT jsonb_agg(kept.origin ORDER BY kept.position)
                        FROM jsonb_array_elements_text(widgets.allowed_origins)
                            WITH ORDINALITY AS kept(origin, position)
                        WHERE kept.origin !~ :too_broad
                    ),
                    '[]'::jsonb
                ),
                revision = revision + 1
            WHERE EXISTS (
                SELECT 1
                FROM jsonb_array_elements_text(widgets.allowed_origins) AS origin
                WHERE origin ~ :too_broad
            )
            """
        ).bindparams(too_broad=_TOO_BROAD)
    )


def downgrade() -> None:
    # The removed patterns were never served, so there is nothing to restore.
    pass
