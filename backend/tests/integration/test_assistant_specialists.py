"""Persisted contract for an assistant's specialists."""

from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModelResponse,
    ResponseType,
)
from eneo.assistants.assistant_update import AssistantUpdate
from eneo.assistants.delegation import current_assistant_delegation
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.database.tables.assistant_table import Assistants, AssistantSpecialists
from eneo.database.tables.spaces_table import SpacesCompletionModels, SpacesUsers


async def _links(session, assistant_id):
    rows = await session.execute(
        sa.select(
            AssistantSpecialists.specialist_id, AssistantSpecialists.description
        ).where(AssistantSpecialists.assistant_id == assistant_id)
    )
    return {specialist_id: description for specialist_id, description in rows}


async def test_specialists_are_stored_replaced_and_loaded_with_the_space(
    db_container, admin_user, space_factory, assistant_factory, completion_model_factory
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4")
        space = await space_factory(session, "Source", [model.id])
        lead = await assistant_factory(session, "Lead", model.id, space_id=space.id)
        hr = await assistant_factory(
            session, "HR", model.id, space_id=space.id, description="Leave and pay"
        )
        it = await assistant_factory(session, "IT", model.id, space_id=space.id)
        space_id, lead_id, hr_id, it_id = space.id, lead.id, hr.id, it.id

    async with db_container() as container:
        repo = container.assistant_repo()
        await repo.apply_update(
            lead_id,
            space_id,
            AssistantUpdate(specialists={hr_id: None, it_id: "Accounts and access"}),
        )

    async with db_container() as container:
        session = container.session()
        assert await _links(session, lead_id) == {
            hr_id: None,
            it_id: "Accounts and access",
        }
        loaded = await container.space_repo().get_space_by_assistant(
            assistant_id=lead_id
        )
        specialists = {
            specialist.id: specialist
            for specialist in loaded.get_assistant(lead_id).specialists
        }
        assert specialists[hr_id].description == "Leave and pay"
        assert specialists[it_id].description == "Accounts and access"
        assert loaded.get_assistant(hr_id).specialists == []

    # The list replaces; an empty list clears.
    async with db_container() as container:
        repo = container.assistant_repo()
        await repo.apply_update(
            lead_id, space_id, AssistantUpdate(specialists={hr_id: "Only HR"})
        )
    async with db_container() as container:
        assert await _links(container.session(), lead_id) == {hr_id: "Only HR"}
    async with db_container() as container:
        await container.assistant_repo().apply_update(
            lead_id, space_id, AssistantUpdate(specialists={})
        )
    async with db_container() as container:
        assert await _links(container.session(), lead_id) == {}


async def test_space_applications_hide_configured_drafts_after_editor_becomes_viewer(
    db_container, admin_user, space_factory, assistant_factory, completion_model_factory
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4")
        space = await space_factory(session, "Source", [model.id])
        session.add(
            SpacesUsers(space_id=space.id, user_id=admin_user.id, role="editor")
        )
        lead = await assistant_factory(
            session, "Lead", model.id, space_id=space.id, published=True
        )
        hr = await assistant_factory(
            session, "HR", model.id, space_id=space.id, published=True
        )
        draft = await assistant_factory(session, "Draft", model.id, space_id=space.id)
        space_id, lead_id, hr_id, draft_id = space.id, lead.id, hr.id, draft.id
        await container.assistant_repo().apply_update(
            lead_id,
            space_id,
            AssistantUpdate(specialists={hr_id: None, draft_id: None}),
        )

    async with db_container() as container:
        service = container.space_service()
        assembler = container.space_assembler()
        projection = await service.get_applications_projection(space_id)
        applications = assembler.from_applications_projection(projection)
        lead = next(
            item for item in applications.assistants.items if item.id == lead_id
        )
        assert lead.specialist_ids == [hr_id]
        assert set(lead.configured_specialist_ids) == {hr_id, draft_id}

        # Published-only listings never expose the editor configuration.
        sparse = assembler.from_space_to_sparse_model(
            await service.get_space(space_id), include_applications=True
        )
        assert all(
            item.configured_specialist_ids is None
            for item in sparse.applications.assistants.items
        )
        await container.session().execute(
            sa.update(SpacesUsers)
            .where(
                SpacesUsers.space_id == space_id, SpacesUsers.user_id == admin_user.id
            )
            .values(role="viewer")
        )

    async with db_container() as container:
        projection = await container.space_service().get_applications_projection(
            space_id
        )
        applications = container.space_assembler().from_applications_projection(
            projection
        )
        by_id = {item.id: item for item in applications.assistants.items}
        assert set(by_id) == {lead_id, hr_id}
        assert by_id[lead_id].specialist_ids == [hr_id]
        assert all(item.configured_specialist_ids is None for item in by_id.values())


async def test_self_reference_is_rejected_by_the_database(
    db_container, space_factory, assistant_factory, completion_model_factory
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4")
        space = await space_factory(session, "Source", [model.id])
        lead = await assistant_factory(session, "Lead", model.id, space_id=space.id)
        lead_id = lead.id
    async with db_container() as container:
        session = container.session()
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                await session.execute(
                    sa.insert(AssistantSpecialists).values(
                        assistant_id=lead_id, specialist_id=lead_id
                    )
                )


async def test_links_follow_deletion_and_are_dropped_on_move(
    db_container, space_factory, assistant_factory, completion_model_factory
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4")
        source = await space_factory(session, "Source", [model.id])
        target = await space_factory(session, "Target", [model.id])
        lead = await assistant_factory(session, "Lead", model.id, space_id=source.id)
        hr = await assistant_factory(session, "HR", model.id, space_id=source.id)
        it = await assistant_factory(session, "IT", model.id, space_id=source.id)
        source_id, target_id = source.id, target.id
        lead_id, hr_id, it_id = lead.id, hr.id, it.id
    async with db_container() as container:
        repo = container.assistant_repo()
        await repo.apply_update(
            lead_id, source_id, AssistantUpdate(specialists={hr_id: None, it_id: None})
        )
        await repo.apply_update(
            it_id, source_id, AssistantUpdate(specialists={hr_id: None})
        )

    # Deleting a specialist removes every link to it; the orchestrator keeps the rest.
    async with db_container() as container:
        await container.assistant_repo().delete(hr_id, source_id)
    async with db_container() as container:
        session = container.session()
        assert await _links(session, lead_id) == {it_id: None}
        assert await _links(session, it_id) == {}

    # Moving an assistant to another space drops its links in both directions.
    async with db_container() as container:
        await container.assistant_repo().move(it_id, source_id, target_id)
    async with db_container() as container:
        session = container.session()
        assert await _links(session, lead_id) == {}
        assert (
            await session.scalar(
                sa.select(Assistants.space_id).where(Assistants.id == it_id)
            )
            == target_id
        )


@pytest.fixture
async def admin_token(db_container, patch_auth_service_jwt, admin_user) -> str:
    async with db_container() as container:
        return container.auth_service().create_access_token_for_user(admin_user)


@pytest.fixture
async def lead_with_a_specialist(
    client, db_container, admin_token, completion_model_factory
) -> tuple[str, str, str]:
    """A space with an assistant that has one specialist, both on a model
    that can call tools: the space, the lead and the specialist."""
    headers = {"Authorization": f"Bearer {admin_token}"}
    space = await client.post(
        "/api/v1/spaces/", json={"name": f"desk-{uuid4().hex[:6]}"}, headers=headers
    )
    assert space.status_code == 201, space.text
    space_id = space.json()["id"]
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(
            session, f"tools-{uuid4().hex[:6]}", is_default=True
        )
        # Only an assistant whose model can call tools consults its specialists.
        model.supports_tool_calling = True
        session.add(
            SpacesCompletionModels(
                space_id=UUID(space_id), completion_model_id=model.id
            )
        )
        model_id = str(model.id)
    assistants = []
    for name in ("Lead", "Payroll"):
        created = await client.post(
            "/api/v1/assistants/",
            json={"name": f"{name}-{uuid4().hex[:6]}", "space_id": space_id},
            headers=headers,
        )
        assert created.status_code == 200, created.text
        configured = await client.post(
            f"/api/v1/assistants/{created.json()['id']}/",
            json={"completion_model": {"id": model_id}},
            headers=headers,
        )
        assert configured.status_code == 200, configured.text
        assistants.append(created.json()["id"])
    lead, specialist = assistants
    # An ordinary conversation in a shared space consults published specialists.
    published = await client.post(
        f"/api/v1/assistants/{specialist}/publish/",
        params={"published": "true"},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    async with db_container() as container:
        await container.assistant_repo().apply_update(
            UUID(lead),
            UUID(space_id),
            AssistantUpdate(specialists={UUID(specialist): "Leave and pay"}),
        )
    return space_id, lead, specialist


@pytest.fixture
def consulting(monkeypatch) -> list[bool]:
    """Answers for the model, and notes for each request whether the assistant
    had its specialists to consult."""
    with_specialists: list[bool] = []

    async def fake_get_response(self: CompletionService, **kwargs: Any):
        with_specialists.append(current_assistant_delegation() is not None)

        async def chunks() -> AsyncGenerator[Completion, None]:
            yield Completion(text="answer", response_type=ResponseType.TEXT)
            yield Completion(stop=True)

        return CompletionModelResponse(
            completion=chunks()
            if kwargs.get("stream")
            else Completion(text="answer", response_type=ResponseType.TEXT),
            model=kwargs["model"],
            extended_logging=None,
            total_token_count=1,
            usage=None,
        )

    monkeypatch.setattr(CompletionService, "get_response", fake_get_response)
    return with_specialists


@pytest.mark.parametrize("ownership", ["user", "service"])
@pytest.mark.parametrize("scope_type", ["tenant", "space", "assistant"])
async def test_an_api_key_asks_an_assistant_that_has_specialists(
    client, admin_token, lead_with_a_specialist, consulting, ownership, scope_type
) -> None:
    """A key asks the assistant as it is set up, whatever its scope: also a
    key of that one assistant, which never reaches the specialist itself."""
    space_id, lead, specialist = lead_with_a_specialist
    created = await client.post(
        "/api/v1/api-keys",
        json={
            "name": f"desk-{uuid4().hex[:6]}",
            "key_type": "sk_",
            "permission": "write",
            "ownership": ownership,
            "scope_type": scope_type,
            "scope_id": {"tenant": None, "space": space_id, "assistant": lead}[
                scope_type
            ],
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        },
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert created.status_code == 201, created.text
    key = {"X-API-Key": created.json()["secret"]}

    asked = await client.post(
        "/api/v1/conversations/",
        json={"question": "Who handles leave?", "assistant_id": lead, "stream": False},
        headers=key,
    )

    assert asked.status_code == 200, asked.text
    assert asked.json()["answer"] == "answer"
    assert consulting == [True]
    if scope_type == "assistant":
        direct = await client.post(
            "/api/v1/conversations/",
            json={"question": "Hello", "assistant_id": specialist, "stream": False},
            headers=key,
        )
        assert direct.status_code == 403, direct.text
        assert direct.json()["code"] == "insufficient_scope"
