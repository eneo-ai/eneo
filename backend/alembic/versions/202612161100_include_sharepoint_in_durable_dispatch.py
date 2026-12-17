"""Include first SharePoint imports in the queued dispatch index.

Build the replacement before dropping the old index. Both directions can
resume after an interrupted concurrent build. Drain queued imports before
switching back to workers that cannot interpret their parameters.
"""

from alembic import op

revision = "202612161100"
down_revision = "202612161000"
branch_labels = None
depends_on = None

_UPLOADS = "ix_jobs_durable_dispatch"
_IMPORTS = "ix_jobs_durable_dispatch_with_imports"


def _replace_index(*, old: str, new: str, tasks: str) -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {new}")
        op.execute(
            f"""
            CREATE INDEX CONCURRENTLY {new}
            ON jobs (dispatch_attempted_at ASC NULLS FIRST, id ASC)
            WHERE status = 'queued'
              AND dispatch_envelope IS NOT NULL
              AND task IN ({tasks})
            """
        )
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {old}")


def upgrade() -> None:
    _replace_index(
        old=_UPLOADS,
        new=_IMPORTS,
        tasks="'upload_info_blob', 'transcription', 'pull_sharepoint_content'",
    )


def downgrade() -> None:
    _replace_index(
        old=_IMPORTS, new=_UPLOADS, tasks="'upload_info_blob', 'transcription'"
    )
