"""A lead's detail response says which of its specialists is a Help Assistant.

A Help Assistant can be linked as a specialist in the organisation space, but
it is left out of every question and has no ordinary chat. The client needs to
tell it from an ordinary specialist to not offer it as a chat destination.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.tables.assistant_table import Assistants, AssistantSpecialists
from eneo.database.tables.spaces_table import Spaces
from eneo.help_assistants.domain.helper_kind import HelperKind


async def _insert_assistant(
    session: sa.ext.asyncio.AsyncSession,
    *,
    owner_user_id: UUID,
    space_id: UUID,
    name: str,
) -> UUID:
    assistant_id = uuid4()
    await session.execute(
        sa.insert(Assistants).values(
            id=assistant_id,
            name=name,
            user_id=owner_user_id,
            space_id=space_id,
            completion_model_id=None,
            logging_enabled=False,
            is_default=False,
            published=False,
        )
    )
    return assistant_id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_detail_response_flags_the_specialist_that_is_a_help_assistant(
    db_container, admin_user, client, patch_auth_service_jwt
):
    async with db_container() as container:
        await container.space_service().get_or_create_tenant_space()
        session = container.session()
        org_space_id = await session.scalar(
            sa.select(Spaces.id).where(
                Spaces.tenant_id == admin_user.tenant_id,
                Spaces.user_id.is_(None),
                Spaces.tenant_space_id.is_(None),
            )
        )
        assert org_space_id is not None
        ids = {
            name: await _insert_assistant(
                session,
                owner_user_id=admin_user.id,
                space_id=org_space_id,
                name=name,
            )
            for name in ("Lead", "Helper", "Ordinary")
        }
        await container.org_space_assistant_role_repo().add(
            container.helper_assistants_factory().create_role_assignment(
                org_space_id=org_space_id,
                kind=HelperKind.PROMPT_GUIDE,
                assistant_id=ids["Helper"],
                created_by_user_id=admin_user.id,
            )
        )
        await session.execute(
            sa.insert(AssistantSpecialists).values(
                [
                    {"assistant_id": ids["Lead"], "specialist_id": ids["Helper"]},
                    {"assistant_id": ids["Lead"], "specialist_id": ids["Ordinary"]},
                ]
            )
        )
        await session.flush()
        token = container.auth_service().create_access_token_for_user(admin_user)

    headers = {"Authorization": f"Bearer {token}"}
    response = await client.get(f"/api/v1/assistants/{ids['Lead']}/", headers=headers)

    assert response.status_code == 200, response.text
    flags = {
        specialist["handle"]: specialist["is_help_assistant"]
        for specialist in response.json()["specialists"]
    }
    assert flags == {"Helper": True, "Ordinary": False}

    # The lead of the two is not a Help Assistant, and neither is an ordinary
    # specialist read on its own.
    assert response.json()["is_help_assistant"] is False
    ordinary = await client.get(
        f"/api/v1/assistants/{ids['Ordinary']}/", headers=headers
    )
    assert ordinary.status_code == 200, ordinary.text
    assert ordinary.json()["specialists"] == []
