"""Persisted contract for an assistant's specialists."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from eneo.assistants.assistant_update import AssistantUpdate
from eneo.database.tables.assistant_table import Assistants, AssistantSpecialists
from eneo.database.tables.spaces_table import SpacesUsers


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
