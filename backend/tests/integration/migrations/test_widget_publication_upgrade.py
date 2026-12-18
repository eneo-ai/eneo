"""Widgets saved under the earlier rules survive the publication upgrade.

A widget activated before specialist packages answers through its assistant
alone until its next activation, and the upgrade drops the column that said
so. A wildcard origin over a whole top-level domain could be saved before the
two-label rule, and the entity no longer reads one.
"""

import json
from collections.abc import Generator
from contextlib import closing
from uuid import uuid4

import pytest
from testcontainers.postgres import PostgresContainer

from alembic import command
from eneo.widgets.domain.widget import normalize_allowed_origins
from tests.integration.migrations import test_file_icon_staged_backfill_expand as expand

cleanup_database = expand.cleanup_database
encryption_service = expand.encryption_service
override_settings_for_session = expand.override_settings_for_session
seed_default_models = expand.seed_default_models

pytestmark = [pytest.mark.integration, pytest.mark.migration_isolation]

BEFORE_PUBLICATION = "202612161100"


@pytest.fixture(scope="module")
def postgres() -> Generator[PostgresContainer, None, None]:
    with PostgresContainer(
        image=expand._POSTGRES_13_IMAGE,
        username="widget_publication",
        password="widget_publication_password",
        dbname="widget_publication",
    ) as container:
        command.upgrade(
            expand._alembic_config(container.get_connection_url()), BEFORE_PUBLICATION
        )
        yield container


@pytest.fixture
def database(postgres: PostgresContainer) -> Generator[str, None, None]:
    database_url = postgres.get_connection_url()
    try:
        yield database_url
    finally:
        command.downgrade(expand._alembic_config(database_url), BEFORE_PUBLICATION)


def _autocommit(database_url: str):
    connection = expand._connect(database_url)
    connection.autocommit = True
    return connection


def _seed_space(cursor) -> tuple[str, str, str]:
    tenant_id, user_id = str(uuid4()), str(uuid4())
    cursor.execute(
        "INSERT INTO tenants (id, name, quota_limit, state) "
        "VALUES (%s, %s, 1000000, 'active')",
        (tenant_id, f"widget-publication-{tenant_id}"),
    )
    cursor.execute(
        "INSERT INTO users (id, tenant_id, username, email, used_tokens, state) "
        "VALUES (%s, %s, %s, %s, 0, 'active')",
        (user_id, tenant_id, f"member-{user_id}", f"{user_id}@example.test"),
    )
    cursor.execute(
        "INSERT INTO spaces (name, tenant_id) VALUES ('Public', %s) RETURNING id",
        (tenant_id,),
    )
    (space_id,) = cursor.fetchone()
    return tenant_id, user_id, space_id


def _assistant(cursor, user_id: str, space_id: str) -> str:
    assistant_id = str(uuid4())
    cursor.execute(
        "INSERT INTO assistants (id, name, completion_model_kwargs, logging_enabled, "
        "guardrail_active, user_id, space_id, is_default, published, type, "
        "insight_enabled) VALUES (%s, 'Assistant', '{}'::jsonb, false, false, %s, %s, "
        "false, true, 'assistant', false)",
        (assistant_id, user_id, space_id),
    )
    return assistant_id


def _widget(
    cursor,
    tenant_id: str,
    space_id: str,
    target_id: str,
    *,
    status: str = "active",
    specialists_enabled: bool = False,
    origins: tuple[str, ...] = ("https://www.kommun.se",),
) -> str:
    cursor.execute(
        "INSERT INTO widgets (public_id, tenant_id, space_id, target_type, target_id, "
        "name, status, activated_at, specialists_enabled, allowed_origins) "
        "VALUES (%s, %s, %s, 'assistant', %s, 'Help', %s, now(), %s, %s::jsonb) "
        "RETURNING id",
        (
            f"wdg_{uuid4().hex}",
            tenant_id,
            space_id,
            target_id,
            status,
            specialists_enabled,
            json.dumps(origins),
        ),
    )
    (widget_id,) = cursor.fetchone()
    return widget_id


def test_upgrade_pauses_live_widgets_whose_specialists_were_never_approved(database):
    with closing(_autocommit(database)) as connection, connection.cursor() as cursor:
        tenant_id, user_id, space_id = _seed_space(cursor)
        orchestrator = _assistant(cursor, user_id, space_id)
        specialist = _assistant(cursor, user_id, space_id)
        alone = _assistant(cursor, user_id, space_id)
        cursor.execute(
            "INSERT INTO assistants_specialists (assistant_id, specialist_id) "
            "VALUES (%s, %s)",
            (orchestrator, specialist),
        )
        widgets = {
            "never approved": _widget(cursor, tenant_id, space_id, orchestrator),
            "approved": _widget(
                cursor, tenant_id, space_id, orchestrator, specialists_enabled=True
            ),
            "no specialists": _widget(cursor, tenant_id, space_id, alone),
            "draft": _widget(cursor, tenant_id, space_id, orchestrator, status="draft"),
        }

    command.upgrade(expand._alembic_config(database), "head")

    with closing(_autocommit(database)) as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, status, paused_at IS NOT NULL, token_generation "
            "FROM widgets WHERE tenant_id = %s",
            (tenant_id,),
        )
        after = {row[0]: row[1:] for row in cursor.fetchall()}
    assert {name: after[widget_id] for name, widget_id in widgets.items()} == {
        # Outstanding visitor tokens stop validating, as on any pause.
        "never approved": ("paused", True, 1),
        "approved": ("active", False, 0),
        "no specialists": ("active", False, 0),
        "draft": ("draft", False, 0),
    }


def test_upgrade_removes_wildcards_over_a_whole_top_level_domain(database):
    with pytest.raises(ValueError):
        normalize_allowed_origins(["https://*.se"])
    with closing(_autocommit(database)) as connection, connection.cursor() as cursor:
        tenant_id, user_id, space_id = _seed_space(cursor)
        target = _assistant(cursor, user_id, space_id)
        mixed = _widget(
            cursor,
            tenant_id,
            space_id,
            target,
            origins=(
                "https://*.se",
                "https://www.kommun.se",
                "http://*.localhost:5173",
                "https://*.kommun.se:*",
            ),
        )
        only_broad = _widget(
            cursor, tenant_id, space_id, target, origins=("https://*.se:*",)
        )
        draft = _widget(
            cursor,
            tenant_id,
            space_id,
            target,
            status="draft",
            origins=("https://*.se",),
        )
        paused = _widget(
            cursor,
            tenant_id,
            space_id,
            target,
            status="paused",
            origins=("https://*.se",),
        )
        untouched = _widget(
            cursor, tenant_id, space_id, target, origins=("https://*.kommun.se",)
        )

    command.upgrade(expand._alembic_config(database), "head")

    with closing(_autocommit(database)) as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, allowed_origins, revision, status, paused_at IS NOT NULL, "
            "token_generation FROM widgets WHERE tenant_id = %s",
            (tenant_id,),
        )
        after = {row[0]: row[1:] for row in cursor.fetchall()}
    assert after == {
        mixed: (
            ["https://www.kommun.se", "https://*.kommun.se:*"],
            1,
            "active",
            False,
            0,
        ),
        only_broad: ([], 1, "paused", True, 1),
        draft: ([], 1, "draft", False, 0),
        paused: ([], 1, "paused", False, 0),
        untouched: (["https://*.kommun.se"], 0, "active", False, 0),
    }
    for origins, *_ in after.values():
        assert normalize_allowed_origins(origins) == origins
