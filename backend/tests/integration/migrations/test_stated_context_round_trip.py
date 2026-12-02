"""Round trip for 202611271000: what a chat turn told the model about the present.

    pytest -m migration_isolation \
        tests/integration/migrations/test_stated_context_round_trip.py
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import psycopg2
import pytest
from testcontainers.community.postgres import PostgresContainer

from alembic import command
from alembic.config import Config
from eneo.database.tables.questions_table import Questions

pytestmark = [pytest.mark.integration, pytest.mark.migration_isolation]

PRE_REVISION = "202612011000"
REVISION = "202611271000"


@pytest.fixture(scope="session", autouse=True)
def override_settings_for_session() -> Generator[None, None, None]:
    yield


@pytest.fixture(autouse=True)
def cleanup_database() -> Generator[None, None, None]:
    yield


@pytest.fixture(autouse=True)
def seed_default_models() -> Generator[None, None, None]:
    yield


@pytest.fixture(autouse=True)
def encryption_service() -> Generator[None, None, None]:
    yield


def _alembic_config(database_url: str) -> Config:
    backend_dir = Path(__file__).resolve().parents[3]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture(scope="module")
def migrated_db():
    postgres = PostgresContainer(
        image="pgvector/pgvector:pg16",
        username="stated_context",
        password="stated_context_password",
        dbname="stated_context",
    )
    with postgres:
        database_url = postgres.get_connection_url()
        config = _alembic_config(database_url)
        command.upgrade(config, REVISION)
        conn = psycopg2.connect(database_url.replace("+psycopg2", ""))
        conn.autocommit = True
        try:
            yield conn, config
        finally:
            conn.close()


def _column(conn) -> tuple[str, str] | None:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'questions' AND column_name = 'stated_context'"
        )
        return cursor.fetchone()


def test_upgrade_adds_a_nullable_column_the_model_agrees_with(migrated_db):
    conn, _config = migrated_db

    assert _column(conn) == ("jsonb", "YES")
    mapped = Questions.__table__.c.stated_context
    assert mapped.type.__class__.__name__ == "JSONB"
    assert mapped.nullable


def test_downgrade_drops_the_column_and_upgrade_restores_it(migrated_db):
    conn, config = migrated_db

    command.downgrade(config, PRE_REVISION)
    assert _column(conn) is None

    command.upgrade(config, REVISION)
    assert _column(conn) == ("jsonb", "YES")
