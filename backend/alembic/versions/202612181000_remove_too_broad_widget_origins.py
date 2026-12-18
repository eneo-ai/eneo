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
            WITH cleaned AS (
                SELECT w.id,
                       coalesce(
                           jsonb_agg(entry.origin ORDER BY entry.position)
                               FILTER (WHERE entry.origin !~ :too_broad),
                           '[]'::jsonb
                       ) AS origins,
                       w.status = 'active' AND bool_and(entry.origin ~ :too_broad)
                           AS must_pause
                FROM widgets AS w
                CROSS JOIN LATERAL jsonb_array_elements_text(w.allowed_origins)
                    WITH ORDINALITY AS entry(origin, position)
                GROUP BY w.id
                HAVING bool_or(entry.origin ~ :too_broad)
            )
            UPDATE widgets AS w
            SET allowed_origins = cleaned.origins,
                revision = w.revision + 1,
                status = CASE WHEN cleaned.must_pause THEN 'paused' ELSE w.status END,
                paused_at = CASE WHEN cleaned.must_pause THEN now() ELSE w.paused_at END,
                token_generation = w.token_generation +
                    CASE WHEN cleaned.must_pause THEN 1 ELSE 0 END
            FROM cleaned
            WHERE w.id = cleaned.id
            """
        ).bindparams(too_broad=_TOO_BROAD)
    )


def downgrade() -> None:
    # Never reinstate unsafe origins or reactivate a widget without review.
    pass
