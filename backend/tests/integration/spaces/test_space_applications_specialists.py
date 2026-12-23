"""A space's application list says which assistants each assistant consults,
in one statement for the whole space."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from eneo.database.database import sessionmanager
from tests.integration.flows.statement_capture_support import capture_queries

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def headers(db_container, admin_user, patch_auth_service_jwt) -> dict[str, str]:
    _ = patch_auth_service_jwt
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin_user)
    return {"Authorization": f"Bearer {token}"}


async def _space(client, headers) -> UUID:
    created = await client.post(
        "/api/v1/spaces/", json={"name": f"team-{uuid4().hex[:8]}"}, headers=headers
    )
    assert created.status_code == 201, created.text
    return UUID(created.json()["id"])


async def _assistant(client, headers, space_id: UUID, *, publish: bool = True) -> UUID:
    created = await client.post(
        "/api/v1/assistants/",
        json={"name": f"a-{uuid4().hex[:6]}", "space_id": str(space_id)},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    assistant_id = UUID(created.json()["id"])
    if publish:
        published = await client.post(
            f"/api/v1/assistants/{assistant_id}/publish/",
            params={"published": "true"},
            headers=headers,
        )
        assert published.status_code == 200, published.text
    return assistant_id


async def _consult(client, headers, assistant_id: UUID, specialists: list[UUID]):
    updated = await client.post(
        f"/api/v1/assistants/{assistant_id}/",
        json={"specialists": [{"id": str(specialist)} for specialist in specialists]},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text


def _specialists(applications: dict) -> dict[UUID, set[UUID]]:
    return {
        UUID(item["id"]): {UUID(specialist) for specialist in item["specialist_ids"]}
        for item in applications["assistants"]["items"]
    }


async def test_application_lists_name_each_assistants_specialists(client, headers):
    space_id = await _space(client, headers)
    lead, hr, it = [await _assistant(client, headers, space_id) for _ in range(3)]
    draft = await _assistant(client, headers, space_id, publish=False)
    await _consult(client, headers, lead, [hr, it, draft])
    detail = await client.get(f"/api/v1/assistants/{lead}/", headers=headers)
    assert detail.status_code == 200, detail.text
    assert {
        UUID(link["id"]): link["available_in_chat"]
        for link in detail.json()["specialists"]
    } == {hr: True, it: True, draft: False}
    # A specialist may consult the assistant that consults it.
    await _consult(client, headers, hr, [lead])
    expected = {lead: {hr, it}, hr: {lead}, it: set(), draft: set()}

    applications = await client.get(
        f"/api/v1/spaces/{space_id}/applications/", headers=headers
    )
    assert applications.status_code == 200, applications.text
    assert _specialists(applications.json()) == expected

    space = await client.get(f"/api/v1/spaces/{space_id}/", headers=headers)
    assert space.status_code == 200, space.text
    assert _specialists(space.json()["applications"]) == expected


async def test_specialists_do_not_add_statements_per_assistant(client, headers):
    space_id = await _space(client, headers)
    engine = sessionmanager._engine
    assert engine is not None
    url = f"/api/v1/spaces/{space_id}/applications/"

    counts: list[int] = []
    linked: dict[UUID, set[UUID]] = {}
    for _ in range(2):
        lead, first, second = [
            await _assistant(client, headers, space_id) for _ in range(3)
        ]
        await _consult(client, headers, lead, [first, second])
        linked[lead] = {first, second}
        await client.get(url, headers=headers)  # warms caches
        with capture_queries(engine.sync_engine) as statements:
            response = await client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        counts.append(len(statements))

    assert counts[1] == counts[0], counts
    listed = _specialists(response.json())
    assert {lead: listed[lead] for lead in linked} == linked
