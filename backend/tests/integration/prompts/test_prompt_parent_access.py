"""A prompt is reached through the assistant it is a version of."""

from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.tables.prompts_table import Prompts, PromptsAssistants
from eneo.main.models import ModelId
from eneo.roles.permissions import Permission
from eneo.roles.role import RoleCreate
from eneo.users.user import UserAdd, UserState


@pytest.fixture
async def admin_token(db_container, patch_auth_service_jwt, admin_user):
    async with db_container() as container:
        return container.auth_service().create_access_token_for_user(admin_user)


@pytest.fixture
async def colleague(db_container, admin_user):
    """Someone in the tenant who is no administrator."""
    async with db_container() as container:
        role = await container.role_repo().create_role(
            RoleCreate(
                name=f"colleague-{uuid4().hex[:8]}",
                permissions=[Permission.ASSISTANTS],
                tenant_id=admin_user.tenant_id,
            )
        )
        return await container.user_repo().add(
            UserAdd(
                email=f"colleague-{uuid4().hex[:8]}@example.com",
                username=f"colleague_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=admin_user.tenant_id,
                roles=[ModelId(id=role.id)],
            )
        )


@pytest.fixture
async def colleague_token(db_container, patch_auth_service_jwt, colleague):
    async with db_container() as container:
        return container.auth_service().create_access_token_for_user(colleague)


async def test_prompt_is_reached_only_with_access_to_its_assistant(
    client, db_container, admin_user, admin_token, colleague, colleague_token
):
    """Whoever leaves a space loses its prompts with it, including the ones
    they wrote themselves."""
    as_admin = {"Authorization": f"Bearer {admin_token}"}
    as_colleague = {"Authorization": f"Bearer {colleague_token}"}

    created = await client.post(
        "/api/v1/spaces/", json={"name": "Prompt access"}, headers=as_admin
    )
    assert created.status_code == 201, created.text
    space_id = created.json()["id"]
    created = await client.post(
        "/api/v1/assistants/",
        json={"name": "Prompt access", "space_id": space_id},
        headers=as_admin,
    )
    assert created.status_code == 200, created.text
    assistant_id = created.json()["id"]
    async with db_container() as container:
        session = container.session()
        prompt_id = await session.scalar(
            sa.insert(Prompts)
            .values(
                text="Answer briefly.",
                description=None,
                user_id=colleague.id,
                tenant_id=admin_user.tenant_id,
            )
            .returning(Prompts.id)
        )
        await session.execute(
            sa.insert(PromptsAssistants).values(
                prompt_id=prompt_id, assistant_id=UUID(assistant_id), is_selected=False
            )
        )
        await session.commit()
    prompt_url = f"/api/v1/prompts/{prompt_id}/"

    outside = await client.get(prompt_url, headers=as_colleague)
    assert outside.status_code == 403, outside.text
    assert "Answer briefly." not in outside.text

    added = await client.post(
        f"/api/v1/spaces/{space_id}/members/",
        json={"id": str(colleague.id), "role": "editor"},
        headers=as_admin,
    )
    assert added.status_code == 200, added.text
    inside = await client.get(prompt_url, headers=as_colleague)
    assert inside.status_code == 200, inside.text
    assert inside.json()["text"] == "Answer briefly."
    described = await client.patch(
        prompt_url, json={"description": "Short answers"}, headers=as_colleague
    )
    assert described.status_code == 200, described.text

    removed = await client.delete(
        f"/api/v1/spaces/{space_id}/members/{colleague.id}/", headers=as_admin
    )
    assert removed.status_code == 204, removed.text
    for request in (
        client.get(prompt_url, headers=as_colleague),
        client.patch(prompt_url, json={"description": "x"}, headers=as_colleague),
        client.delete(prompt_url, headers=as_colleague),
    ):
        refused = await request
        assert refused.status_code == 403, refused.text
    kept = await client.get(prompt_url, headers=as_admin)
    assert kept.status_code == 200, kept.text
    assert kept.json()["description"] == "Short answers"
