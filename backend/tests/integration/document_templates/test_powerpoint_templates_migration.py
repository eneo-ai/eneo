"""Going back past the revision that keeps Word and PowerPoint templates apart."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

TABLES = ("document_templates", "assistant_document_templates")


def _migration():
    root = Path(__file__).resolve().parents[3]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    revision = ScriptDirectory.from_config(config).get_revision("202612181100")
    assert revision is not None
    return revision.module


def _downgrade(connection):
    with Operations.context(MigrationContext.configure(connection)):
        _migration().downgrade()


def _families(connection) -> list[bool]:
    inspector = sa.inspect(connection)
    return [
        "family" in {column["name"] for column in inspector.get_columns(table)}
        for table in TABLES
    ]


async def test_downgrade_keeps_removed_powerpoint_templates_until_they_are_deleted(
    db_container, admin_user
):
    async with db_container() as container:
        connection = await container.session().connection()
        # Removed in the app: the row stays, marked as deleted.
        await connection.execute(
            sa.text(
                "INSERT INTO document_templates (tenant_id, family, name, filename,"
                " content, sha256, size_bytes, deleted_at)"
                " VALUES (:tenant, 'powerpoint', 'Mall', 'mall.pptx', '', '', 0, now())"
            ),
            {"tenant": admin_user.tenant_id},
        )

        with pytest.raises(RuntimeError, match="1 rows in document_templates") as error:
            await connection.run_sync(_downgrade)
        assert "0 in assistant_document_templates" in str(error.value)
        assert "removing it there is not enough" in str(error.value)
        # Refused before anything was changed.
        assert await connection.run_sync(_families) == [True, True]

        # The statements of the upgrade notes.
        for table in reversed(TABLES):
            await connection.execute(
                sa.text(f"DELETE FROM {table} WHERE family = 'powerpoint'")
            )

        def round_trip(sync_connection):
            _downgrade(sync_connection)
            assert _families(sync_connection) == [False, False]
            with Operations.context(MigrationContext.configure(sync_connection)):
                _migration().upgrade()
            assert _families(sync_connection) == [True, True]

        await connection.run_sync(round_trip)
