"""
Integration tests for the model migration lifecycle.

These tests verify end-to-end that:
1. Questions are NOT migrated — their completion_model_id stays unchanged
2. The source model is marked with migrated_to_model_id after migration
3. Soft-deleted models are hidden from listings but preserved in DB
4. The RESTRICT FK on questions prevents hard-delete of referenced models
5. Already-migrated models are rejected for re-migration
6. Lifecycle cleanup removes migrated or soft-deleted models only when safe
7. Migration history remains readable after cleanup via tenant/migration history
"""

import asyncio
import logging
import re
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.ai_models.migration import base_migration_service
from eneo.ai_models.migration.base_migration_service import BaseModelMigrationService
from eneo.ai_models.migration.model_migration_history_repo import (
    ModelMigrationHistoryRepo,
)
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.actor_types import ActorType
from eneo.completion_models.application.completion_model_migration_service import (
    CompletionModelMigrationService,
)
from eneo.completion_models.application.completion_model_usage_service import (
    CompletionModelUsageService,
)
from eneo.completion_models.constants import MIGRATABLE_ENTITY_TYPES
from eneo.completion_models.domain.completion_model_repo import (
    CompletionModelRepository,
)
from eneo.completion_models.infrastructure.model_cleanup_worker import (
    cleanup_orphaned_models,
)
from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.app_table import Apps
from eneo.database.tables.app_template_table import AppTemplates
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.assistant_template_table import AssistantTemplates
from eneo.database.tables.completion_model_migration_history_table import (
    CompletionModelMigrationHistory,
)
from eneo.database.tables.questions_table import Questions
from eneo.database.tables.security_classifications_table import SecurityClassification
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.spaces_table import SpacesCompletionModels
from eneo.database.tables.tenant_table import Tenants
from eneo.events import (
    EventHandler,
    EventPublisher,
    ModelMigrationCompleted,
    ModelMigrationFailed,
    ModelMigrationStarted,
)
from eneo.events.model_events import DomainEvent
from eneo.main.exceptions import ValidationException
from eneo.sysadmin import sysadmin_router
from tests.log_capture import SENTINEL, chained_error, emitted, logged_errors

both_operator_routes = pytest.mark.parametrize(
    "all_tenants", [False, True], ids=["one", "all"]
)


async def _migrate_as_operator(
    client: AsyncClient,
    token: str,
    *,
    all_tenants: bool,
    tenant_id: UUID,
    source_id: UUID,
    target_id: UUID,
    confirm: bool = False,
    override: bool = False,
    entity_types: list[str] | None = None,
    failure_status: int = 422,
) -> dict[str, Any] | str:
    """The tenant's migration result, or the text it was refused with."""
    path = (
        f"system/completion-models/{source_id}/migrate-all-tenants"
        if all_tenants
        else f"tenants/{tenant_id}/completion-models/{source_id}/migrate"
    )
    response = await client.post(
        f"/api/v1/sysadmin/{path}",
        headers={"X-API-Key": token},
        json={
            "to_model_id": str(target_id),
            "confirm_migration": confirm,
            "force_override": override,
            "entity_types": entity_types,
        },
    )
    body = response.json()
    if not all_tenants:
        assert response.status_code in (200, failure_status), response.text
        return body if response.status_code == 200 else body["message"]
    assert response.status_code == 200, response.text
    [row] = [row for row in body["results"] if row["tenant_id"] == str(tenant_id)]
    return row if row["success"] else row["error"]


async def _migration_history(db_container) -> list[Any]:
    """Every recorded attempt, oldest first."""
    history = CompletionModelMigrationHistory
    async with db_container() as container:
        rows = await container.session().execute(
            select(
                history.migration_id,
                history.status,
                history.error_message,
                history.initiated_by,
            ).order_by(history.started_at)
        )
        return list(rows)


@pytest.fixture
def audit_log(monkeypatch) -> AsyncMock:
    """Stands in for the queue that saves the audit entries."""
    log_async = AsyncMock(return_value=None)
    monkeypatch.setattr(AuditService, "log_async", log_async)
    return log_async


def _audited_migrations(audit_log: AsyncMock) -> list[dict[str, Any]]:
    entries = [call.kwargs for call in audit_log.await_args_list]
    return [
        entry
        for entry in entries
        if entry["action"] == ActionType.COMPLETION_MODEL_MIGRATED
    ]


@pytest.mark.integration
@pytest.mark.asyncio
@both_operator_routes
async def test_sysadmin_migration_is_attributed_to_the_system(
    client,
    super_admin_token,
    admin_user,
    admin_user_api_key,
    db_container,
    completion_model_factory,
    assistant_factory,
    audit_log,
    monkeypatch,
    all_tenants,
):
    """The person providing tenant context did not request the migration."""
    started: list[ModelMigrationStarted] = []

    class Subscriber(EventHandler):
        async def handle(self, event: DomainEvent) -> None:
            if isinstance(event, ModelMigrationStarted):
                started.append(event)

    publisher = EventPublisher()
    publisher.register_handler("ModelMigrationStarted", Subscriber())
    monkeypatch.setattr(
        base_migration_service, "get_event_publisher", lambda: publisher
    )
    monkeypatch.setattr(
        CompletionModelUsageService,
        "recalculate_all_usage_stats",
        AsyncMock(side_effect=RuntimeError("count failed")),
    )
    tenant_id = admin_user.tenant_id
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(
            session, "gpt-3.5-turbo", provider="openai"
        )
        target = await completion_model_factory(session, "gpt-4", provider="openai")
        await assistant_factory(session, "Assistant", source.id)
        source_id, target_id = source.id, target.id
        if all_tenants:
            await container.user_repo().get_or_create_system_user_id_for_tenant(
                tenant_id
            )

    result = await _migrate_as_operator(
        client,
        super_admin_token,
        all_tenants=all_tenants,
        tenant_id=tenant_id,
        source_id=source_id,
        target_id=target_id,
        confirm=True,
    )
    assert isinstance(result, dict), result
    # The models have moved, but the operator has to know that the counts are old.
    assert result["success"] and result["requires_manual_recalculation"], result
    migration_id = result["migration_id"]
    history = await client.get(
        f"/api/v1/completion-models/migration-history/{migration_id}",
        headers={"X-API-Key": admin_user_api_key.key},
    )
    assert history.status_code == 200, history.text
    async with db_container() as container:
        system_id = await container.user_repo().get_system_user_id_for_tenant(tenant_id)
    assert system_id is not None
    assert history.json()["initiated_by_id"] == str(system_id)
    assert history.json()["initiated_by_name"] == "System"
    [event] = [event for event in started if event.migration_id == UUID(migration_id)]
    assert event.initiated_by == system_id
    # The organisation's own administrators find it in their audit log.
    [entry] = _audited_migrations(audit_log)
    assert entry["tenant_id"] == tenant_id
    assert (entry["actor_type"], entry["actor_id"]) == (ActorType.SYSTEM, None)
    assert entry["entity_id"] == source_id
    assert entry["description"] == (
        "Sysadmin migrated model usage from gpt-3.5-turbo to gpt-4 (1 entities)"
    )
    assert entry["metadata"]["actor"] == {
        "type": "sysadmin",
        "via": "eneo_super_api_key",
    }
    changes = entry["metadata"]["changes"]
    assert changes["migration_id"] == migration_id
    assert (changes["migrated_count"], changes["force_override"]) == (1, False)


@pytest.mark.integration
@pytest.mark.asyncio
@both_operator_routes
async def test_a_type_that_is_named_twice_is_moved_and_counted_once(
    client,
    super_admin_token,
    admin_user,
    db_container,
    completion_model_factory,
    app_factory,
    audit_log,
    all_tenants,
):
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-3.5-turbo")
        target = await completion_model_factory(session, "gpt-4")
        app = await app_factory(session, "App", source.id)
        app_id, source_id, target_id = app.id, source.id, target.id
        await container.user_repo().get_or_create_system_user_id_for_tenant(
            admin_user.tenant_id
        )

    result = await _migrate_as_operator(
        client,
        super_admin_token,
        all_tenants=all_tenants,
        tenant_id=admin_user.tenant_id,
        source_id=source_id,
        target_id=target_id,
        confirm=True,
        entity_types=["apps", "apps"],
    )

    assert isinstance(result, dict), result
    assert result["migrated_count"] == 1
    async with db_container() as container:
        session = container.session()
        moved_to = await session.scalar(
            select(Apps.completion_model_id).where(Apps.id == app_id)
        )
        [recorded] = await session.scalars(select(CompletionModelMigrationHistory))
        assert moved_to == target_id
        assert recorded.entity_types == ["apps"]
        assert (recorded.affected_count, recorded.migrated_count) == (1, 1)
        assert recorded.migration_details == {"apps": 1, "total": 1}
    [entry] = _audited_migrations(audit_log)
    assert entry["metadata"]["changes"]["migrated_count"] == 1
    assert entry["metadata"]["changes"]["details"] == {"apps": 1, "total": 1}


@pytest.mark.integration
@pytest.mark.asyncio
@both_operator_routes
async def test_a_saved_migration_is_not_reported_as_failed_without_its_audit_entry(
    client,
    super_admin_token,
    admin_user,
    db_container,
    completion_model_factory,
    audit_log,
    all_tenants,
):
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-4", provider="openai")
        target = await completion_model_factory(session, "gpt-5", provider="openai")
        source_id, target_id = source.id, target.id
    audit_log.side_effect = chained_error()

    with emitted(sysadmin_router.logger) as records:
        result = await _migrate_as_operator(
            client,
            super_admin_token,
            all_tenants=all_tenants,
            tenant_id=admin_user.tenant_id,
            source_id=source_id,
            target_id=target_id,
            confirm=True,
        )

    assert isinstance(result, dict), result
    assert len(_audited_migrations(audit_log)) == 1
    assert any(
        result["migration_id"] in record.getMessage()
        for record in logged_errors(records)
    ), [record.getMessage() for record in records]


@pytest.mark.integration
@pytest.mark.asyncio
@both_operator_routes
async def test_operator_is_told_why_a_migration_was_refused(
    client,
    super_admin_token,
    admin_user,
    db_container,
    completion_model_factory,
    all_tenants,
):
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-4", provider="openai")
        claude = await completion_model_factory(
            session, "claude-3", provider="anthropic"
        )
        disabled = await completion_model_factory(
            session, "gpt-5", provider="openai", is_enabled=False
        )
        source_id, claude_id, disabled_id = source.id, claude.id, disabled.id

    async def migrate(target_id: UUID, *, confirm: bool = False):
        return await _migrate_as_operator(
            client,
            super_admin_token,
            all_tenants=all_tenants,
            tenant_id=admin_user.tenant_id,
            source_id=source_id,
            target_id=target_id,
            confirm=confirm,
        )

    missing_id = uuid4()
    assert await migrate(missing_id) == (
        f"Target model not found: your organization has no model with ID '{missing_id}'."
    )
    assert await migrate(disabled_id) == (
        "Target model not available: 'gpt-5' is not enabled for your organization."
    )
    unconfirmed = await migrate(claude_id)
    assert isinstance(unconfirmed, str)
    assert "Different model families: openai → claude" in unconfirmed
    assert unconfirmed.endswith("Set confirm_migration=true to proceed anyway.")
    # The refusal is kept in the history although the request failed.
    [refused] = await _migration_history(db_container)
    assert (refused.status, refused.error_message) == ("failed", unconfirmed)

    assert isinstance(await migrate(claude_id, confirm=True), dict)
    assert await migrate(claude_id, confirm=True) == (
        "Source model 'gpt-4' has already been migrated. "
        "A model can only be migrated once."
    )


async def _broken_statement(session: AsyncSession) -> None:
    # The driver quotes the value it could not read.
    await session.execute(sa.text(f"SELECT CAST('{SENTINEL}' AS integer)"))


async def _broken_code(session: AsyncSession) -> None:
    raise chained_error()


def _break(monkeypatch, step: str, failure) -> None:
    """Let `failure` strike before, while or after the references move."""
    if step == "before":

        async def check(self, *args) -> None:
            await failure(self.session)

        monkeypatch.setattr(
            CompletionModelMigrationService, "_validate_migration_compatibility", check
        )
    elif step == "while":
        migrate_entity_type = BaseModelMigrationService._migrate_entity_type

        async def migrate(self, entity_type, *args):
            if entity_type == MIGRATABLE_ENTITY_TYPES[-1]:
                await failure(self.session)
            return await migrate_entity_type(self, entity_type, *args)

        monkeypatch.setattr(BaseModelMigrationService, "_migrate_entity_type", migrate)
    else:
        update_history = ModelMigrationHistoryRepo.update_migration_history

        async def note(self, *args, **values):
            if values["status"] == "completed":
                await failure(self.session)
            return await update_history(self, *args, **values)

        monkeypatch.setattr(ModelMigrationHistoryRepo, "update_migration_history", note)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "step"),
    [
        ("operator", "before"),
        ("operator", "while"),
        ("operator", "after"),
        ("operator_all", "while"),
        ("administrator", "while"),
    ],
)
@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        (_broken_statement, "a database error"),
        (_broken_code, "an unexpected error"),
    ],
    ids=["database", "unexpected"],
)
async def test_a_technical_failure_moves_nothing_and_keeps_its_text_to_itself(
    client,
    super_admin_token,
    admin_user,
    patch_auth_service_jwt,
    db_container,
    completion_model_factory,
    assistant_factory,
    monkeypatch,
    route,
    step,
    failure,
    cause,
):
    failed: list[ModelMigrationFailed] = []

    class Subscriber(EventHandler):
        async def handle(self, event: DomainEvent) -> None:
            assert isinstance(event, ModelMigrationFailed)
            failed.append(event)

    publisher = EventPublisher()
    publisher.register_handler("ModelMigrationFailed", Subscriber())
    monkeypatch.setattr(
        base_migration_service, "get_event_publisher", lambda: publisher
    )
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-4", provider="openai")
        target = await completion_model_factory(session, "gpt-5", provider="openai")
        assistant = await assistant_factory(session, "Assistant", source.id)
        source_id, target_id, assistant_id = source.id, target.id, assistant.id
        token = container.auth_service().create_access_token_for_user(admin_user)

    model_of_assistant = select(Assistants.completion_model_id).where(
        Assistants.id == assistant_id
    )
    raised: list[str] = []

    async def fail(session: AsyncSession) -> None:
        moved = await session.scalar(model_of_assistant)
        assert moved == (source_id if step == "before" else target_id)
        try:
            await failure(session)
        except Exception as error:
            raised.append(type(error).__name__)
            raise

    _break(monkeypatch, step, fail)

    with emitted(logging.getLogger("eneo")) as records:
        if route == "administrator":
            response = await client.post(
                f"/api/v1/completion-models/{source_id}/migrate",
                headers={"Authorization": f"Bearer {token}"},
                json={"to_model_id": str(target_id), "confirm_migration": True},
            )
            assert response.status_code == 422, response.text
            answer = response.json()["message"]
        else:
            answer = await _migrate_as_operator(
                client,
                super_admin_token,
                all_tenants=route == "operator_all",
                tenant_id=admin_user.tenant_id,
                source_id=source_id,
                target_id=target_id,
                confirm=True,
                # A script must be able to tell this from a refusal.
                failure_status=500,
            )

    [history] = await _migration_history(db_container)
    assert answer == (
        f"Migration failed because of {cause}. The server log has the details "
        f"under migration ID {history.migration_id}."
    )
    assert (history.status, history.error_message) == ("failed", answer)
    assert [event.error_message for event in failed] == [answer]
    async with db_container() as container:
        assert await container.session().scalar(model_of_assistant) == source_id
    # The answer's id leads to the log entry in plain logs too.
    [error_type] = raised
    logged = logged_errors(records, chain=error_type)
    assert any(str(history.migration_id) in record.getMessage() for record in logged), [
        record.getMessage() for record in records
    ]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["operator", "administrator"])
@pytest.mark.parametrize("step", ["models", "history"])
async def test_a_failure_before_the_attempt_is_recorded_is_no_refusal(
    client,
    super_admin_token,
    admin_user,
    patch_auth_service_jwt,
    db_container,
    completion_model_factory,
    monkeypatch,
    route,
    step,
):
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-4", provider="openai")
        target = await completion_model_factory(session, "gpt-5", provider="openai")
        source_id, target_id = source.id, target.id
        token = container.auth_service().create_access_token_for_user(admin_user)

    broken = AsyncMock(side_effect=chained_error())
    if step == "models":
        monkeypatch.setattr(CompletionModelRepository, "one_or_none", broken)
    else:
        monkeypatch.setattr(
            ModelMigrationHistoryRepo, "create_migration_history", broken
        )

    with emitted(logging.getLogger("eneo")) as records:
        if route == "administrator":
            response = await client.post(
                f"/api/v1/completion-models/{source_id}/migrate",
                headers={"Authorization": f"Bearer {token}"},
                json={"to_model_id": str(target_id), "confirm_migration": True},
            )
            assert response.status_code == 422, response.text
            answer = response.json()["message"]
        else:
            answer = await _migrate_as_operator(
                client,
                super_admin_token,
                all_tenants=False,
                tenant_id=admin_user.tenant_id,
                source_id=source_id,
                target_id=target_id,
                confirm=True,
                failure_status=500,
            )

    found = re.fullmatch(
        r"Migration failed because of an unexpected error\. The server log has "
        r"the details under migration ID (\S+)\.",
        answer,
    )
    assert found, answer
    assert any(found[1] in record.getMessage() for record in logged_errors(records))
    assert await _migration_history(db_container) == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_migration_is_reported_as_done_only_when_it_is_saved(
    admin_user, db_container, completion_model_factory, monkeypatch
):
    done: list[DomainEvent] = []

    class Subscriber(EventHandler):
        async def handle(self, event: DomainEvent) -> None:
            done.append(event)

    publisher = EventPublisher()
    publisher.register_handler("ModelMigrationCompleted", Subscriber())
    monkeypatch.setattr(
        base_migration_service, "get_event_publisher", lambda: publisher
    )
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-4", provider="openai")
        target = await completion_model_factory(session, "gpt-5", provider="openai")
        source_id, target_id = source.id, target.id

    async def migrate(container) -> UUID:
        result = (
            await container.completion_model_migration_service().migrate_model_usage(
                from_model_id=source_id,
                to_model_id=target_id,
                entity_types=None,
                user=admin_user,
                confirm_migration=True,
            )
        )
        return result.migration_id

    with pytest.raises(RuntimeError, match="not saved"):
        async with db_container() as container:
            await migrate(container)
            raise RuntimeError("not saved")
    await asyncio.sleep(0.05)
    assert done == []

    async with db_container() as container:
        migration_id = await migrate(container)
        assert done == []
    async with asyncio.timeout(5):
        while not done:
            await asyncio.sleep(0.01)
    [event] = done
    assert isinstance(event, ModelMigrationCompleted)
    assert event.migration_id == migration_id


@pytest.mark.integration
@pytest.mark.asyncio
@both_operator_routes
async def test_operator_override_of_a_classification_needs_both_flags(
    client,
    super_admin_token,
    admin_user,
    db_container,
    completion_model_factory,
    space_factory,
    audit_log,
    all_tenants,
):
    async with db_container() as container:
        session = container.session()
        source = await completion_model_factory(session, "gpt-4", provider="openai")
        target = await completion_model_factory(session, "gpt-5", provider="openai")
        await session.execute(
            sa.update(Tenants)
            .where(Tenants.id == admin_user.tenant_id)
            .values(security_enabled=True)
        )
        classification = SecurityClassification(
            tenant_id=admin_user.tenant_id, name="Lowest", security_level=0
        )
        session.add(classification)
        await session.flush()
        space = await space_factory(
            session,
            "Classified space",
            [source.id],
            security_classification_id=classification.id,
        )
        source_id, target_id, space_id = source.id, target.id, space.id

    async def migrate(*, confirm: bool, override: bool):
        return await _migrate_as_operator(
            client,
            super_admin_token,
            all_tenants=all_tenants,
            tenant_id=admin_user.tenant_id,
            source_id=source_id,
            target_id=target_id,
            confirm=confirm,
            override=override,
        )

    async def space_models() -> list[UUID]:
        async with db_container() as container:
            rows = await container.session().scalars(
                select(SpacesCompletionModels.completion_model_id).where(
                    SpacesCompletionModels.space_id == space_id
                )
            )
            return list(rows)

    blocker = (
        "1 space requires a security classification, and the target model has none"
    )
    for confirm in (False, True):
        refusal = await migrate(confirm=confirm, override=False)
        assert refusal == f"Migration blocked by security classification: {blocker}"
    with emitted(logging.getLogger("eneo")) as records:
        unconfirmed = await migrate(confirm=False, override=True)
        assert isinstance(unconfirmed, str)
        assert unconfirmed.endswith("Set confirm_migration=true to proceed anyway.")
        assert await space_models() == [source_id]
        overrides = [r for r in records if "force-overrode" in r.getMessage()]
        assert overrides == []

        assert isinstance(await migrate(confirm=True, override=True), dict)
        assert await space_models() == [target_id]
        assert any("force-overrode" in record.getMessage() for record in records)
    [entry] = _audited_migrations(audit_log)
    assert entry["metadata"]["changes"]["force_override"] is True
    async with db_container() as container:
        system_id = await container.user_repo().get_system_user_id_for_tenant(
            admin_user.tenant_id
        )
    history = await _migration_history(db_container)
    assert [row.status for row in history] == ["failed"] * 3 + ["completed"]
    assert [row.error_message for row in history] == [
        refusal,
        refusal,
        unconfirmed,
        None,
    ]
    assert {row.initiated_by for row in history} == {system_id}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_one_pair_of_models_migrates_one_tenant_and_explains_the_rest(
    client,
    super_admin_token,
    admin_user,
    db_container,
    completion_model_factory,
    tenant_factory,
    user_factory,
):
    """One tenant's refusal neither stops nor hides behind another's result."""
    async with db_container() as container:
        session = container.session()
        other = await tenant_factory(session, name="Other tenant")
        await user_factory(session, tenant_id=other.id)
        tenant_ids = (admin_user.tenant_id, other.id)
        pairs = {
            tenant_id: [
                (
                    await completion_model_factory(
                        session, name, provider="openai", tenant_id=tenant_id
                    )
                ).id
                for name in ("gpt-4", "gpt-5")
            ]
            for tenant_id in tenant_ids
        }

    for owner, (source_id, target_id) in pairs.items():
        [stranger] = set(tenant_ids) - {owner}
        response = await client.post(
            f"/api/v1/sysadmin/system/completion-models/{source_id}/migrate-all-tenants",
            headers={"X-API-Key": super_admin_token},
            json={"to_model_id": str(target_id), "confirm_migration": True},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["successful_migrations"], body["failed_migrations"]) == (1, 1)
        rows = {row["tenant_id"]: row for row in body["results"]}
        assert rows[str(owner)]["success"], body
        assert rows[str(stranger)]["error"] == (
            "Source model not found: your organization has no model with ID "
            f"'{source_id}'."
        )


@pytest.mark.integration
@pytest.mark.asyncio
class TestQuestionsNotMigrated:
    """Core invariant: questions must keep their original completion_model_id."""

    async def test_migration_does_not_touch_questions(
        self,
        db_container,
        completion_model_factory,
        assistant_factory,
        admin_user,
    ):
        """
        Create a question referencing model A, migrate A → B.
        Verify the question still points to A.
        """
        async with db_container() as container:
            session = container.session()

            old_model = await completion_model_factory(
                session, "gpt-3.5-turbo", provider="openai"
            )
            new_model = await completion_model_factory(
                session, "gpt-4", provider="openai"
            )

            # Create an assistant and a session for the question
            assistant = await assistant_factory(session, "Test Assistant", old_model.id)

            test_session = Sessions(
                name="Test Session",
                user_id=admin_user.id,
                assistant_id=assistant.id,
            )
            session.add(test_session)
            await session.flush()

            # Create a question referencing old_model
            question = Questions(
                question="What is the meaning of life?",
                answer="42",
                num_tokens_question=10,
                num_tokens_answer=5,
                tenant_id=admin_user.tenant_id,
                assistant_id=assistant.id,
                session_id=test_session.id,
                completion_model_id=old_model.id,
            )
            session.add(question)
            await session.flush()
            question_id = question.id

            # Migrate all entity types (including the default which now
            # excludes questions)
            migration_service = container.completion_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                user=admin_user,
                confirm_migration=True,
            )

            assert result.success is True
            # Questions should NOT appear in migration details
            assert "questions" not in result.details

            # Verify: question still points to old_model
            stmt = select(Questions).where(Questions.id == question_id)
            updated_question = (await session.execute(stmt)).scalar_one()
            assert updated_question.completion_model_id == old_model.id, (
                "Question must retain its original completion_model_id after migration"
            )


@pytest.mark.integration
@pytest.mark.asyncio
class TestSourceModelMarkedAsMigrated:
    """After migration, the source model must have migrated_to_model_id set."""

    async def test_source_model_gets_migrated_to_model_id(
        self,
        db_container,
        completion_model_factory,
        assistant_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            old_model = await completion_model_factory(
                session, "gpt-3.5-turbo", provider="openai"
            )
            new_model = await completion_model_factory(
                session, "gpt-4", provider="openai"
            )

            await assistant_factory(session, "Test Assistant", old_model.id)

            migration_service = container.completion_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                user=admin_user,
                confirm_migration=True,
            )

            assert result.success is True

            # Verify source model is marked
            stmt = select(CompletionModels).where(CompletionModels.id == old_model.id)
            source = (await session.execute(stmt)).scalar_one()
            assert source.migrated_to_model_id == new_model.id

    async def test_the_default_moves_with_its_model(
        self,
        db_container,
        completion_model_factory,
        admin_user,
    ):
        """Not to the newest model, which is what is used without a default."""
        async with db_container() as container:
            session = container.session()
            source = (
                await completion_model_factory(
                    session, "gpt-3.5-turbo", provider="openai", is_default=True
                )
            ).id
            target = (
                await completion_model_factory(session, "gpt-4", provider="openai")
            ).id
        async with db_container() as container:
            newest = (
                await completion_model_factory(
                    container.session(), "gpt-5", provider="openai"
                )
            ).id
        async with db_container() as container:
            await container.completion_model_migration_service().migrate_model_usage(
                from_model_id=source,
                to_model_id=target,
                user=admin_user,
                confirm_migration=True,
            )
        async with db_container() as container:
            defaults = await container.session().scalars(
                select(CompletionModels.id).where(
                    CompletionModels.id.in_([source, target, newest]),
                    CompletionModels.is_default,
                )
            )
            assert defaults.all() == [target]

    async def test_already_migrated_model_rejected(
        self,
        db_container,
        completion_model_factory,
        admin_user,
    ):
        """A model that has already been migrated cannot be migrated again."""
        async with db_container() as container:
            session = container.session()

            model_a = await completion_model_factory(
                session, "gpt-3.5-turbo", provider="openai"
            )
            model_b = await completion_model_factory(
                session, "gpt-4", provider="openai"
            )
            model_c = await completion_model_factory(
                session, "gpt-4o", provider="openai"
            )

            # Migrate A → B
            migration_service = container.completion_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=model_a.id,
                to_model_id=model_b.id,
                user=admin_user,
                confirm_migration=True,
            )
            assert result.success is True

            # Try to migrate A → C — should fail
            with pytest.raises(ValidationException) as exc_info:
                await migration_service.migrate_model_usage(
                    from_model_id=model_a.id,
                    to_model_id=model_c.id,
                    user=admin_user,
                    confirm_migration=True,
                )

            assert "already been migrated" in str(exc_info.value)

    async def test_preflight_validation_catches_already_migrated(
        self,
        db_container,
        completion_model_factory,
        admin_user,
    ):
        """validate_migration() must also catch already-migrated models."""
        async with db_container() as container:
            session = container.session()

            model_a = await completion_model_factory(
                session, "gpt-3.5-turbo", provider="openai"
            )
            model_b = await completion_model_factory(
                session, "gpt-4", provider="openai"
            )
            model_c = await completion_model_factory(
                session, "gpt-4o", provider="openai"
            )

            # Migrate A → B
            migration_service = container.completion_model_migration_service()
            await migration_service.migrate_model_usage(
                from_model_id=model_a.id,
                to_model_id=model_b.id,
                user=admin_user,
                confirm_migration=True,
            )

            # Preflight A → C — should fail
            with pytest.raises(ValidationException) as exc_info:
                await migration_service.validate_migration(
                    model_a.id, model_c.id, admin_user.tenant_id
                )

            assert "already been migrated" in str(exc_info.value)


@pytest.mark.integration
@pytest.mark.asyncio
class TestSoftDelete:
    """Soft-deleted models are hidden from listings but preserved in DB."""

    async def test_soft_deleted_model_hidden_from_repo_listing(
        self,
        db_container,
        completion_model_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            model = await completion_model_factory(
                session, "gpt-to-delete", provider="openai"
            )
            model_id = model.id

            # Soft-delete
            from datetime import datetime

            model.deleted_at = datetime.utcnow()
            await session.flush()

            # Verify hidden from domain repo
            repo = container.completion_model_repo2()
            all_models = await repo.all(with_deprecated=True)
            model_ids = [m.id for m in all_models]
            assert model_id not in model_ids

            # Verify still exists in DB
            stmt = select(CompletionModels).where(CompletionModels.id == model_id)
            db_model = (await session.execute(stmt)).scalar_one_or_none()
            assert db_model is not None
            assert db_model.deleted_at is not None


@pytest.mark.integration
@pytest.mark.asyncio
class TestRestrictForeignKey:
    """RESTRICT FK prevents hard-delete of models referenced by questions."""

    async def test_cannot_hard_delete_model_with_questions(
        self,
        db_container,
        completion_model_factory,
        assistant_factory,
        admin_user,
    ):
        """
        The RESTRICT FK on questions.completion_model_id must prevent
        hard-delete of a model that has question references.
        """
        async with db_container() as container:
            session = container.session()

            model = await completion_model_factory(
                session, "gpt-referenced", provider="openai"
            )
            assistant = await assistant_factory(session, "Test", model.id)

            test_session = Sessions(
                name="Test Session",
                user_id=admin_user.id,
                assistant_id=assistant.id,
            )
            session.add(test_session)
            await session.flush()

            question = Questions(
                question="Test",
                answer="Test",
                num_tokens_question=1,
                num_tokens_answer=1,
                tenant_id=admin_user.tenant_id,
                assistant_id=assistant.id,
                session_id=test_session.id,
                completion_model_id=model.id,
            )
            session.add(question)
            await session.flush()

            # Attempt hard-delete — should fail due to RESTRICT FK
            from sqlalchemy.exc import IntegrityError

            with pytest.raises(IntegrityError):
                await session.execute(
                    delete(CompletionModels).where(CompletionModels.id == model.id)
                )
                await session.flush()


@pytest.mark.integration
@pytest.mark.asyncio
class TestLifecycleCleanup:
    """Lifecycle cleanup should delete models only after all references are gone."""

    async def test_cleanup_removes_migrated_source_without_soft_delete(
        self,
        db_container,
        completion_model_factory,
        assistant_factory,
        admin_user,
    ):
        old_model_id = None

        async with db_container() as container:
            session = container.session()

            old_model = await completion_model_factory(
                session, "gpt-cleanup-old", provider="openai"
            )
            new_model = await completion_model_factory(
                session, "gpt-cleanup-new", provider="openai"
            )
            await assistant_factory(session, "Cleanup Assistant", old_model.id)

            migration_service = container.completion_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                user=admin_user,
                confirm_migration=True,
            )
            assert result.success is True
            old_model_id = old_model.id

        async with db_container() as container:
            cleanup_result = await cleanup_orphaned_models(container)
            session = container.session()

            assert any(
                model["id"] == str(old_model_id)
                for model in cleanup_result["removed_models"]
            )

            stmt = select(CompletionModels).where(CompletionModels.id == old_model_id)
            assert (await session.execute(stmt)).scalar_one_or_none() is None

    async def test_cleanup_keeps_migrated_source_while_questions_exist(
        self,
        db_container,
        completion_model_factory,
        assistant_factory,
        admin_user,
    ):
        old_model_id = None

        async with db_container() as container:
            session = container.session()

            old_model = await completion_model_factory(
                session, "gpt-history-old", provider="openai"
            )
            new_model = await completion_model_factory(
                session, "gpt-history-new", provider="openai"
            )

            assistant = await assistant_factory(
                session, "History Assistant", old_model.id
            )
            test_session = Sessions(
                name="History Session",
                user_id=admin_user.id,
                assistant_id=assistant.id,
            )
            session.add(test_session)
            await session.flush()

            session.add(
                Questions(
                    question="Keep historical attribution",
                    answer="Still on old model",
                    num_tokens_question=10,
                    num_tokens_answer=5,
                    tenant_id=admin_user.tenant_id,
                    assistant_id=assistant.id,
                    session_id=test_session.id,
                    completion_model_id=old_model.id,
                )
            )
            await session.flush()

            migration_service = container.completion_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                user=admin_user,
                confirm_migration=True,
            )
            assert result.success is True
            old_model_id = old_model.id

        async with db_container() as container:
            cleanup_result = await cleanup_orphaned_models(container)
            session = container.session()

            assert all(
                model["id"] != str(old_model_id)
                for model in cleanup_result["removed_models"]
            )

            stmt = select(CompletionModels).where(CompletionModels.id == old_model_id)
            assert (await session.execute(stmt)).scalar_one_or_none() is not None

    async def test_active_template_blocks_cleanup(
        self,
        db_container,
        completion_model_factory,
        admin_user,
    ):
        model_id = None

        async with db_container() as container:
            session = container.session()
            model = await completion_model_factory(
                session, "gpt-template-active", provider="openai"
            )
            model.deleted_at = datetime.utcnow()

            session.add(
                AssistantTemplates(
                    name="Template keeps model alive",
                    description="active template",
                    category="general",
                    prompt_text=None,
                    completion_model_kwargs=None,
                    wizard=None,
                    tenant_id=admin_user.tenant_id,
                    completion_model_id=model.id,
                )
            )
            await session.flush()
            model_id = model.id

        async with db_container() as container:
            cleanup_result = await cleanup_orphaned_models(container)
            session = container.session()

            assert any(
                model["id"] == str(model_id) and model["reason"] == "active_references"
                for model in cleanup_result["skipped_models"]
            )

            stmt = select(CompletionModels).where(CompletionModels.id == model_id)
            assert (await session.execute(stmt)).scalar_one_or_none() is not None

    async def test_soft_deleted_template_does_not_block_cleanup(
        self,
        db_container,
        completion_model_factory,
        admin_user,
    ):
        model_id = None

        async with db_container() as container:
            session = container.session()
            model = await completion_model_factory(
                session, "gpt-template-soft-deleted", provider="openai"
            )
            model.deleted_at = datetime.utcnow()

            session.add(
                AppTemplates(
                    name="Soft-deleted app template",
                    description="deleted template",
                    category="general",
                    prompt_text=None,
                    input_description=None,
                    input_type="text",
                    completion_model_kwargs=None,
                    wizard=None,
                    tenant_id=admin_user.tenant_id,
                    completion_model_id=model.id,
                    deleted_at=datetime.utcnow(),
                )
            )
            await session.flush()
            model_id = model.id

        async with db_container() as container:
            cleanup_result = await cleanup_orphaned_models(container)
            session = container.session()

            assert any(
                model["id"] == str(model_id)
                for model in cleanup_result["removed_models"]
            )

            stmt = select(CompletionModels).where(CompletionModels.id == model_id)
            assert (await session.execute(stmt)).scalar_one_or_none() is None

    async def test_migration_history_record_survives_cleanup_via_migration_id(
        self,
        db_container,
        completion_model_factory,
        assistant_factory,
        admin_user,
    ):
        old_model_id = None
        new_model_id = None
        old_model_name = None
        migration_id = None

        async with db_container() as container:
            session = container.session()

            old_model = await completion_model_factory(
                session, "gpt-history-query-old", provider="openai"
            )
            new_model = await completion_model_factory(
                session, "gpt-history-query-new", provider="openai"
            )
            await assistant_factory(session, "History Query Assistant", old_model.id)

            migration_service = container.completion_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                user=admin_user,
                confirm_migration=True,
            )
            assert result.success is True

            old_model_id = old_model.id
            new_model_id = new_model.id
            old_model_name = old_model.name
            migration_id = result.migration_id

        async with db_container() as container:
            cleanup_result = await cleanup_orphaned_models(container)
            assert any(
                model["id"] == str(old_model_id)
                for model in cleanup_result["removed_models"]
            )

        async with db_container() as container:
            session = container.session()
            history_service = container.completion_model_migration_history_service()

            by_id = await history_service.get_migration_history_by_id(
                migration_id, admin_user.tenant_id
            )
            count = await history_service.count_migration_history_for_model(
                old_model_id, admin_user.tenant_id
            )

            assert count == 0
            assert by_id is not None
            assert by_id.initiated_by_id == admin_user.id
            assert by_id.initiated_by_name == admin_user.email
            assert by_id.from_model_id is None
            assert by_id.to_model_id == new_model_id
            assert by_id.from_model_name == old_model_name

            stmt = select(CompletionModelMigrationHistory).where(
                CompletionModelMigrationHistory.migration_id == migration_id
            )
            record = (await session.execute(stmt)).scalar_one()
            assert record.from_model_name == old_model_name
            assert record.from_provider_type == "openai"
