"""Group chats survive an upgrade to head, and a database without them gets
their schema back."""

from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg2
import pytest
from testcontainers.postgres import PostgresContainer

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

pytestmark = pytest.mark.migration_isolation

# The specialists revision that the group chat revision 202610221200 follows,
# and the head of the 2.3 release line.
_SPECIALISTS = "202610201100"
_RELEASE = "202611201300"
_BEFORE_REPAIR = "202611251000"
_REPAIR = "202612011000"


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


def _alembic_config(url: str) -> Config:
    backend = Path(__file__).resolve().parents[3]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def _connect(url: str) -> Any:
    connection = psycopg2.connect(url.replace("+psycopg2", ""))
    # Alembic changes the schema on its own connection; an open transaction
    # here would hold locks that its ALTER TABLE waits for.
    connection.autocommit = True
    return connection


def _rows(cursor: Any, query: str) -> list[tuple[Any, ...]]:
    cursor.execute(query)
    return cursor.fetchall()


def _schema(cursor: Any) -> dict[str, list[tuple[Any, ...]]]:
    """Every column, constraint and index that belongs to group chats."""
    return {
        "columns": _rows(
            cursor,
            """
            SELECT table_name, column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND (
                  table_name IN ('group_chats', 'group_chats_assistants_mapping')
                  OR (table_name = 'sessions' AND column_name = 'group_chat_id')
              )
            ORDER BY table_name, ordinal_position
            """,
        ),
        "constraints": _rows(
            cursor,
            """
            SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
            FROM pg_constraint
            WHERE conrelid::regclass::text IN
                    ('group_chats', 'group_chats_assistants_mapping')
               OR confrelid::regclass::text = 'group_chats'
            ORDER BY 1, 2
            """,
        ),
        "indexes": _rows(
            cursor,
            """
            SELECT tablename, indexname, indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND (
                  tablename IN ('group_chats', 'group_chats_assistants_mapping')
                  OR indexdef LIKE '%group_chat_id%'
              )
            ORDER BY 1, 2
            """,
        ),
    }


def _seed_group_chat(cursor: Any) -> dict[str, str]:
    ids = {
        key: str(uuid4())
        for key in (
            "tenant",
            "user",
            "space",
            "first_member",
            "second_member",
            "group",
            "session",
            "question",
            "role",
        )
    }
    cursor.execute(
        "INSERT INTO tenants (id, name, quota_limit, state)"
        " VALUES (%(tenant)s, 'Group chat tenant', 1000000, 'active')",
        ids,
    )
    cursor.execute(
        "INSERT INTO users (id, tenant_id, email, used_tokens, state)"
        " VALUES (%(user)s, %(tenant)s, 'group-chat@example.test', 0, 'active')",
        ids,
    )
    cursor.execute(
        "INSERT INTO spaces (id, tenant_id, name)"
        " VALUES (%(space)s, %(tenant)s, 'Group chat space')",
        ids,
    )
    for member in ("first_member", "second_member"):
        cursor.execute(
            """
            INSERT INTO assistants (
                id, name, completion_model_kwargs, logging_enabled,
                guardrail_active, user_id, space_id, is_default, published,
                type, insight_enabled
            )
            VALUES (
                %(id)s, %(name)s, '{}'::jsonb, false, false, %(user)s, %(space)s,
                false, true, 'assistant', false
            )
            """,
            {**ids, "id": ids[member], "name": member},
        )
    cursor.execute(
        """
        INSERT INTO group_chats (
            id, name, space_id, user_id, allow_mentions, show_response_label,
            published, type, insight_enabled, metadata_json
        )
        VALUES (
            %(group)s, 'Group chat', %(space)s, %(user)s, true, true, true,
            'group-chat', true, '{"label": "kept"}'::jsonb
        )
        """,
        ids,
    )
    cursor.execute(
        """
        INSERT INTO group_chats_assistants_mapping
            (group_chat_id, assistant_id, user_description)
        VALUES
            (%(group)s, %(first_member)s, 'Answers about the first topic'),
            (%(group)s, %(second_member)s, NULL)
        """,
        ids,
    )
    cursor.execute(
        """
        INSERT INTO sessions (id, name, user_id, group_chat_id, created_at)
        VALUES (
            %(session)s, 'Group conversation', %(user)s, %(group)s,
            '2025-01-01T00:00:00Z'
        )
        """,
        ids,
    )
    cursor.execute(
        """
        INSERT INTO questions (
            id, tenant_id, session_id, assistant_id, question, answer,
            num_tokens_question, num_tokens_answer
        )
        VALUES (
            %(question)s, %(tenant)s, %(session)s, %(first_member)s,
            'Original question', 'Original answer', 2, 2
        )
        """,
        ids,
    )
    cursor.execute(
        "INSERT INTO roles (id, name, permissions, tenant_id)"
        " VALUES (%(role)s, 'Group chat editors',"
        " ARRAY['assistants', 'group_chats'], %(tenant)s)",
        ids,
    )
    return ids


def _group_chat_rows(cursor: Any) -> dict[str, list[tuple[Any, ...]]]:
    return {
        "group_chats": _rows(cursor, "SELECT * FROM group_chats ORDER BY id"),
        "members": _rows(
            cursor,
            "SELECT * FROM group_chats_assistants_mapping"
            " ORDER BY group_chat_id, assistant_id",
        ),
        "sessions": _rows(
            cursor,
            "SELECT id, name, user_id, assistant_id, group_chat_id, created_at"
            " FROM sessions ORDER BY id",
        ),
        "questions": _rows(
            cursor,
            "SELECT id, session_id, assistant_id, question, answer"
            " FROM questions ORDER BY id",
        ),
        "assistants": _rows(
            cursor,
            "SELECT id, name, space_id, metadata_json FROM assistants ORDER BY id",
        ),
    }


@pytest.mark.parametrize("start", [_SPECIALISTS, _RELEASE])
def test_upgrade_to_head_leaves_group_chats_as_they_are(start: str) -> None:
    with PostgresContainer("pgvector/pgvector:pg16").with_kwargs(
        mem_limit="512m"
    ) as postgres:
        url = postgres.get_connection_url()
        config = _alembic_config(url)
        command.upgrade(config, start)
        with closing(_connect(url)) as db, db.cursor() as cursor:
            ids = _seed_group_chat(cursor)
            before = _group_chat_rows(cursor)

            command.upgrade(config, "head")

            # Whatever comes after the repair leaves group chats alone too.
            head = ScriptDirectory.from_config(config).get_current_head()
            assert _rows(cursor, "SELECT version_num FROM alembic_version") == [(head,)]
            assert _group_chat_rows(cursor) == before
            cursor.execute(
                "SELECT permissions FROM roles WHERE id = %(role)s",
                ids,
            )
            (permissions,) = cursor.fetchone()
            assert {"assistants", "group_chats"} <= set(permissions)
            # Nothing turns the group chat or its members into specialists.
            assert _rows(cursor, "SELECT * FROM assistants_specialists") == []
            schema = _schema(cursor)
            assert {name for _, name, _ in schema["indexes"]} >= {
                "ix_group_chats_icon_id",
                "idx_sessions_group_chat_created_at",
            }


@pytest.fixture(scope="module")
def database_before_repair() -> Generator[tuple[str, Config], None, None]:
    with PostgresContainer("pgvector/pgvector:pg16").with_kwargs(
        mem_limit="512m"
    ) as postgres:
        url = postgres.get_connection_url()
        config = _alembic_config(url)
        command.upgrade(config, _BEFORE_REPAIR)
        yield url, config


# What a database is missing when it ran the earlier version of 202610221200,
# and smaller gaps that the repair also closes one object at a time.
_MISSING = {
    "retired": """
        ALTER TABLE sessions DROP CONSTRAINT sessions_group_chat_id_fkey;
        ALTER TABLE sessions DROP COLUMN group_chat_id;
        DROP TABLE group_chats_assistants_mapping;
        DROP TABLE group_chats;
    """,
    "session_column": """
        ALTER TABLE sessions DROP COLUMN group_chat_id;
    """,
    "indexes": """
        DROP INDEX ix_group_chats_icon_id;
        DROP INDEX idx_sessions_group_chat_created_at;
    """,
}


@pytest.mark.parametrize("missing", list(_MISSING))
def test_repair_restores_the_schema_of_a_database_that_never_lost_it(
    database_before_repair: tuple[str, Config], missing: str
) -> None:
    url, config = database_before_repair
    with closing(_connect(url)) as db, db.cursor() as cursor:
        never_lost = _schema(cursor)
        cursor.execute(_MISSING[missing])
        assert _schema(cursor) != never_lost

        command.upgrade(config, "head")

        restored = _schema(cursor)
        assert restored == never_lost
        assert (
            "sessions",
            "sessions_group_chat_id_fkey",
            "FOREIGN KEY (group_chat_id) REFERENCES group_chats(id) ON DELETE CASCADE",
        ) in restored["constraints"]
        assert {name for _, name, _ in restored["indexes"]} >= {
            "ix_group_chats_icon_id",
            "idx_sessions_group_chat_created_at",
        }

        # Stepping back over the repair drops nothing.
        command.downgrade(config, _BEFORE_REPAIR)
        assert _schema(cursor) == never_lost
