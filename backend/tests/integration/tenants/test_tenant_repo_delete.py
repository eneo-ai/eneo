"""Deleting an organisation removes what belongs to it and nothing else."""

from __future__ import annotations

from uuid import UUID, uuid4

import psycopg2
import pytest
import sqlalchemy as sa

from eneo.database.tables.api_keys_v2_table import ApiKeysV2
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.service_principals_table import ServicePrincipals
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.tenant_table import Tenants
from init_db import add_tenant_user


@pytest.fixture
async def doomed_tenant_user(db_container, test_settings):
    """A tenant of its own, so deleting it leaves the shared one alone."""
    suffix = uuid4().hex[:8]
    email = f"tenant_delete_user_{suffix}@example.com"
    conn = psycopg2.connect(
        host=test_settings.postgres_host,
        port=test_settings.postgres_port,
        dbname=test_settings.postgres_db,
        user=test_settings.postgres_user,
        password=test_settings.postgres_password,
    )
    add_tenant_user(
        conn,
        tenant_name=f"tenant_delete_{suffix}",
        quota_limit=1_000_000,
        user_name=f"tenant_delete_user_{suffix}",
        user_email=email,
        user_password="RepositoryTestPass123!",
    )
    conn.close()

    async with db_container() as container:
        return await container.user_repo().get_user_by_email(email)


async def _assistant(session, *, user_id: UUID, space_id: UUID) -> UUID:
    assistant_id = uuid4()
    await session.execute(
        sa.insert(Assistants).values(
            id=assistant_id,
            name=f"assistant-{uuid4().hex[:8]}",
            logging_enabled=False,
            is_default=False,
            published=False,
            user_id=user_id,
            space_id=space_id,
        )
    )
    return assistant_id


async def _space(session, *, tenant_id: UUID) -> UUID:
    """A shared space. Each organisation has one organisation space, which the
    shared ones point at; a new organisation gets it here."""
    organisation_space = await session.scalar(
        sa.select(Spaces.id).where(
            Spaces.tenant_id == tenant_id,
            Spaces.user_id.is_(None),
            Spaces.tenant_space_id.is_(None),
        )
    )
    if organisation_space is None:
        organisation_space = uuid4()
        await session.execute(
            sa.insert(Spaces).values(
                id=organisation_space, name="Organization space", tenant_id=tenant_id
            )
        )
    space_id = uuid4()
    await session.execute(
        sa.insert(Spaces).values(
            id=space_id,
            name=f"space-{uuid4().hex[:8]}",
            tenant_id=tenant_id,
            tenant_space_id=organisation_space,
        )
    )
    return space_id


async def _existing(session, table, ids: list[UUID]) -> set[UUID]:
    rows = await session.scalars(sa.select(table.id).where(table.id.in_(ids)))
    return set(rows)


async def _service_principal(session, *, tenant_id: UUID) -> UUID:
    principal_id = uuid4()
    await session.execute(
        sa.insert(ServicePrincipals).values(
            id=principal_id,
            tenant_id=tenant_id,
            display_name=f"principal-{uuid4().hex[:8]}",
            scope_type="tenant",
        )
    )
    return principal_id


async def _conversation(
    session, *, service_principal_id: UUID, assistant_id: UUID | None
) -> UUID:
    conversation_id = uuid4()
    await session.execute(
        sa.insert(Sessions).values(
            id=conversation_id,
            name="conversation",
            service_principal_id=service_principal_id,
            assistant_id=assistant_id,
        )
    )
    return conversation_id


async def _service_key(session, *, tenant_id: UUID, service_principal_id: UUID) -> UUID:
    key_id = uuid4()
    await session.execute(
        sa.insert(ApiKeysV2).values(
            id=key_id,
            tenant_id=tenant_id,
            ownership="service",
            service_principal_id=service_principal_id,
            scope_type="tenant",
            permission="read",
            key_type="sk_",
            key_hash=uuid4().hex,
            hash_version="hmac_sha256",
            key_prefix="sk_",
            key_suffix="abcd",
            name="service key",
        )
    )
    return key_id


async def test_deleting_an_organisation_removes_what_its_service_keys_left(
    db_container, admin_user, doomed_tenant_user
):
    """A service principal goes with its organisation, and so do the
    conversations held in its name: none of them may keep the organisation
    from going."""
    doomed = doomed_tenant_user
    async with db_container() as container:
        session = container.session()
        doomed_space = await _space(session, tenant_id=doomed.tenant_id)
        assistant = await _assistant(session, user_id=doomed.id, space_id=doomed_space)
        principal = await _service_principal(session, tenant_id=doomed.tenant_id)
        conversations = [
            await _conversation(
                session, service_principal_id=principal, assistant_id=assistant
            ),
            # Its assistant is gone; only the principal still ties it down.
            await _conversation(
                session, service_principal_id=principal, assistant_id=None
            ),
        ]
        key = await _service_key(
            session, tenant_id=doomed.tenant_id, service_principal_id=principal
        )
        kept_principal = await _service_principal(
            session, tenant_id=admin_user.tenant_id
        )
        kept_conversation = await _conversation(
            session, service_principal_id=kept_principal, assistant_id=None
        )
        await session.flush()

        await container.tenant_repo().delete_tenant_by_id(doomed.tenant_id)

        assert await _existing(session, Tenants, [doomed.tenant_id]) == set()
        assert await _existing(session, ServicePrincipals, [principal]) == set()
        assert await _existing(session, Sessions, conversations) == set()
        assert await _existing(session, ApiKeysV2, [key]) == set()
        # Another organisation keeps its principal and that principal's
        # conversations.
        assert await _existing(session, ServicePrincipals, [kept_principal]) == {
            kept_principal
        }
        assert await _existing(session, Sessions, [kept_conversation]) == {
            kept_conversation
        }
