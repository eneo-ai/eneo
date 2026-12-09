"""Only a change of a space's security level removes links below the level.
The preview follows the same rule."""

from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.mcp_server_table import MCPServers, SpacesMCPServers
from eneo.database.tables.security_classifications_table import SecurityClassification
from eneo.database.tables.spaces_table import Spaces, SpacesCompletionModels
from eneo.database.tables.tenant_table import Tenants
from tests.integration.fixtures.locks import wait_until_blocked

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def admin_headers(db_container, patch_auth_service_jwt, admin_user):
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin_user)
        return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def setup(
    db_container, admin_user, completion_model_factory, client, admin_headers
):
    """A shared space with one model and one general MCP server linked."""
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(Tenants)
            .where(Tenants.id == admin_user.tenant_id)
            .values(security_enabled=True)
        )
        levels = {}
        for name, level in (("zero", 0), ("low", 1), ("high", 2), ("top", 3)):
            row = SecurityClassification(
                name=f"{name}-{uuid4().hex[:6]}",
                security_level=level,
                tenant_id=admin_user.tenant_id,
            )
            session.add(row)
            await session.flush()
            levels[name] = row.id
        model = await completion_model_factory(session, "model")
        model_id = model.id
        server_id = uuid4()
        await session.execute(
            sa.insert(MCPServers).values(
                id=server_id,
                tenant_id=admin_user.tenant_id,
                name="Server",
                http_url="https://example.org/mcp",
                http_auth_type="none",
            )
        )
    response = await client.post(
        "/api/v1/spaces/", headers=admin_headers, json={"name": f"s-{uuid4().hex[:6]}"}
    )
    assert response.status_code == 201, response.text
    space_id = UUID(response.json()["id"])
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.delete(SpacesCompletionModels).where(
                SpacesCompletionModels.space_id == space_id
            )
        )
        await session.execute(
            sa.delete(SpacesMCPServers).where(SpacesMCPServers.space_id == space_id)
        )
        await session.execute(
            sa.insert(SpacesCompletionModels).values(
                space_id=space_id, completion_model_id=model_id
            )
        )
        await session.execute(
            sa.insert(SpacesMCPServers).values(
                space_id=space_id, mcp_server_id=server_id
            )
        )
    return {"space_id": space_id, "model_id": model_id, "server_id": server_id} | levels


async def _links(db_container, setup) -> tuple[bool, bool]:
    """Whether the model link and the MCP server link are in the database."""
    async with db_container() as container:
        session = container.session()
        model = await session.scalar(
            sa.select(sa.func.count())
            .select_from(SpacesCompletionModels)
            .where(
                SpacesCompletionModels.space_id == setup["space_id"],
                SpacesCompletionModels.completion_model_id == setup["model_id"],
            )
        )
        server = await session.scalar(
            sa.select(sa.func.count())
            .select_from(SpacesMCPServers)
            .where(
                SpacesMCPServers.space_id == setup["space_id"],
                SpacesMCPServers.mcp_server_id == setup["server_id"],
            )
        )
        return bool(model), bool(server)


async def _classify_resources(db_container, setup, classification_id) -> None:
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id == setup["model_id"])
            .values(security_classification_id=classification_id)
        )
        await session.execute(
            sa.update(MCPServers)
            .where(MCPServers.id == setup["server_id"])
            .values(security_classification_id=classification_id)
        )


async def _classify_space(db_container, setup, classification_id) -> None:
    """Set the space's classification directly, with its links as they are."""
    async with db_container() as container:
        await container.session().execute(
            sa.update(Spaces)
            .where(Spaces.id == setup["space_id"])
            .values(security_classification_id=classification_id)
        )


async def _patch(client, headers, setup, body):
    response = await client.patch(
        f"/api/v1/spaces/{setup['space_id']}/", headers=headers, json=body
    )
    assert response.status_code == 200, response.text


def _classification(classification_id):
    return {
        "security_classification": (
            {"id": str(classification_id)} if classification_id else None
        )
    }


async def _preview(client, headers, setup, classification_id) -> dict:
    response = await client.get(
        f"/api/v1/spaces/{setup['space_id']}/security_classification/"
        f"{classification_id}/impact-analysis/",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_same_classification_keeps_the_links_below_its_level(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["high"])

    await _patch(client, admin_headers, setup, _classification(setup["high"]))

    assert await _links(db_container, setup) == (True, True)


async def test_another_classification_at_the_same_level_keeps_the_links(
    client, admin_headers, db_container, admin_user, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["high"])
    async with db_container() as container:
        session = container.session()
        twin = SecurityClassification(
            name=f"twin-{uuid4().hex[:6]}",
            security_level=2,
            tenant_id=admin_user.tenant_id,
        )
        session.add(twin)
        await session.flush()
        twin_id = twin.id

    await _patch(client, admin_headers, setup, _classification(twin_id))

    assert await _links(db_container, setup) == (True, True)
    async with db_container() as container:
        saved = await container.session().scalar(
            sa.select(Spaces.security_classification_id).where(
                Spaces.id == setup["space_id"]
            )
        )
    assert saved == twin_id


async def test_the_preview_of_the_same_level_reports_nothing(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["high"])

    preview = await _preview(client, admin_headers, setup, setup["high"])

    assert preview["completion_models"] == []
    assert preview["mcp_servers"] == []


async def test_the_preview_of_a_higher_level_reports_what_the_update_removes(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["high"])
    await _classify_space(db_container, setup, setup["high"])

    preview = await _preview(client, admin_headers, setup, setup["top"])

    assert [m["id"] for m in preview["completion_models"]] == [str(setup["model_id"])]
    assert [s["id"] for s in preview["mcp_servers"]] == [str(setup["server_id"])]


async def test_raising_the_level_removes_the_links_below_it(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["high"])
    await _classify_space(db_container, setup, setup["high"])

    await _patch(client, admin_headers, setup, _classification(setup["top"]))

    assert await _links(db_container, setup) == (False, False)


async def test_lowering_the_level_removes_the_links_below_the_new_level(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["top"])

    await _patch(client, admin_headers, setup, _classification(setup["high"]))

    assert await _links(db_container, setup) == (False, False)


async def test_lowering_the_level_keeps_the_links_that_meet_the_new_level(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["high"])
    await _classify_space(db_container, setup, setup["top"])

    await _patch(client, admin_headers, setup, _classification(setup["high"]))

    assert await _links(db_container, setup) == (True, True)


async def test_no_classification_to_level_zero_is_a_change(
    client, admin_headers, db_container, setup
):
    # The resources have no classification, so they do not meet level 0.
    await _patch(client, admin_headers, setup, _classification(setup["zero"]))

    assert await _links(db_container, setup) == (False, False)


async def test_removing_the_classification_keeps_the_links(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["high"])

    await _patch(client, admin_headers, setup, _classification(None))

    assert await _links(db_container, setup) == (True, True)


async def test_an_update_without_the_classification_keeps_the_links(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["high"])

    await _patch(client, admin_headers, setup, {"name": "Renamed"})

    assert await _links(db_container, setup) == (True, True)


async def test_the_preview_of_the_same_level_reports_no_assistant(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["high"])
    await _classify_space(db_container, setup, setup["high"])
    response = await client.post(
        f"/api/v1/spaces/{setup['space_id']}/applications/assistants/",
        headers=admin_headers,
        json={"name": "Assistant"},
    )
    assert response.status_code == 201, response.text
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(Assistants)
            .where(Assistants.id == UUID(response.json()["id"]))
            .values(completion_model_id=setup["model_id"])
        )
        # The assistant keeps a model that the space no longer links.
        await session.execute(
            sa.delete(SpacesCompletionModels).where(
                SpacesCompletionModels.space_id == setup["space_id"]
            )
        )

    preview = await _preview(client, admin_headers, setup, setup["high"])

    assert preview["assistants"] == []


async def test_the_same_classification_is_saved_with_a_switched_off_model(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["high"])
    await _classify_space(db_container, setup, setup["high"])
    async with db_container() as container:
        await container.session().execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id == setup["model_id"])
            .values(is_enabled=False)
        )

    await _patch(client, admin_headers, setup, _classification(setup["high"]))

    assert await _links(db_container, setup) == (True, True)


async def test_a_save_that_waits_compares_with_the_level_the_other_save_left(
    client, admin_headers, db_container, setup
):
    await _classify_resources(db_container, setup, setup["low"])
    await _classify_space(db_container, setup, setup["high"])

    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.select(Spaces.id).where(Spaces.id == setup["space_id"]).with_for_update()
        )
        waiting = asyncio.create_task(
            _patch(client, admin_headers, setup, _classification(setup["high"]))
        )
        await wait_until_blocked(session, waiting)
        await session.execute(
            sa.update(Spaces)
            .where(Spaces.id == setup["space_id"])
            .values(security_classification_id=setup["top"])
        )
    await waiting

    # From "top" down to "high" is a change, so the links below "high" go.
    assert await _links(db_container, setup) == (False, False)
