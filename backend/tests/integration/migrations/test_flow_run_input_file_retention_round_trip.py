"""Round trip for 202612071000: no flow gets a time for its uploaded files.

    pytest -m migration_isolation \
        tests/integration/migrations/test_flow_run_input_file_retention_round_trip.py
"""

from __future__ import annotations

from pathlib import Path

import psycopg2
import pytest

from alembic import command
from alembic.config import Config
from tests.integration.migrations.alembic_test_utils import at_revision

pytestmark = pytest.mark.migration_isolation

PRE_REVISION = "202612021000"
REVISION = "202612071000"

_COLUMNS = (
    ("flows", "flow_run_input_file_retention_hours"),
    ("flow_step_results", "runtime_input_files_removed_at"),
)


@pytest.fixture(autouse=True)
def cleanup_database():
    """Keep the schema revision across the cycle within this module."""
    yield


@pytest.fixture(autouse=True)
def seed_default_models():
    yield


def _store_flow_with_a_finished_step(conn) -> tuple[str, str]:
    # Without the foreign-key triggers the rows need no tenant, space or run.
    with conn.cursor() as cur:
        cur.execute("SET session_replication_role = replica")
        try:
            cur.execute(
                "INSERT INTO flows (name, tenant_id, space_id) "
                "VALUES ('Uploads', gen_random_uuid(), gen_random_uuid()) "
                "RETURNING id, tenant_id"
            )
            flow_id, tenant_id = cur.fetchone()
            cur.execute(
                "INSERT INTO flow_step_results (flow_run_id, flow_id, tenant_id, "
                "step_id, step_order, status) VALUES (gen_random_uuid(), %s, %s, "
                "gen_random_uuid(), 1, 'completed') RETURNING id",
                (flow_id, tenant_id),
            )
            return flow_id, cur.fetchone()[0]
        finally:
            cur.execute("SET session_replication_role = DEFAULT")


def _has_columns(conn) -> list[bool]:
    with conn.cursor() as cur:
        found = []
        for table, column in _COLUMNS:
            cur.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = %s",
                (table, column),
            )
            found.append(cur.fetchone() is not None)
        return found


def _values(conn, flow_id: str, step_result_id: str) -> tuple[object, object]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT flow_run_input_file_retention_hours FROM flows WHERE id = %s",
            (flow_id,),
        )
        (hours,) = cur.fetchone()
        cur.execute(
            "SELECT runtime_input_files_removed_at FROM flow_step_results "
            "WHERE id = %s",
            (step_result_id,),
        )
        return hours, cur.fetchone()[0]


def _set_hours(conn, flow_id: str, hours: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE flows SET flow_run_input_file_retention_hours = %s WHERE id = %s",
            (hours, flow_id),
        )


def test_existing_flows_get_no_time_and_downgrade_drops_the_columns(test_settings):
    """Mutants: the upgrade gives existing flows a time or marks existing
    steps; the range accepts no hours or more than the longest time; the
    downgrade leaves a column behind."""
    cfg = Config(str(Path(__file__).parents[3] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", test_settings.sync_database_url)
    conn = psycopg2.connect(
        host=test_settings.postgres_host,
        port=test_settings.postgres_port,
        dbname=test_settings.postgres_db,
        user=test_settings.postgres_user,
        password=test_settings.postgres_password,
    )
    conn.autocommit = True
    try:
        with at_revision(cfg, PRE_REVISION):
            flow_id, step_result_id = _store_flow_with_a_finished_step(conn)
            assert _has_columns(conn) == [False, False]

            command.upgrade(cfg, REVISION)
            assert _values(conn, flow_id, step_result_id) == (None, None)
            for refused in (0, 2555 * 24 + 1):
                with pytest.raises(psycopg2.errors.CheckViolation):
                    _set_hours(conn, flow_id, refused)
            _set_hours(conn, flow_id, 70)

            command.downgrade(cfg, PRE_REVISION)
            assert _has_columns(conn) == [False, False]

            command.upgrade(cfg, REVISION)
            assert _values(conn, flow_id, step_result_id) == (None, None)
    finally:
        conn.close()
