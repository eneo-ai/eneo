"""``POST /admin/users/{username}/reactivate`` for an account without a username.

The lists of removed and inactive users name such an account by its email, so
that is the name an administrator has to reactivate it with.
"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
import sqlalchemy as sa

from eneo.database.tables.users_table import Users
from eneo.tenants.tenant import TenantBase

pytestmark = pytest.mark.integration

EMAIL = "no.username@kommun.se"


@pytest.fixture
async def headers(db_container, patch_auth_service_jwt, admin_user) -> dict[str, str]:
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin_user)
    return {"Authorization": f"Bearer {token}"}


async def test_a_removed_user_is_reactivated_by_the_name_the_list_gives(
    client, headers
) -> None:
    created = await client.post(
        "/api/v1/admin/users/", json={"email": EMAIL}, headers=headers
    )
    assert created.status_code in (200, 201), created.text
    assert created.json()["username"] is None
    removed = await client.delete(
        f"/api/v1/users/admin/{created.json()['id']}/", headers=headers
    )
    assert removed.status_code == 204, removed.text
    listed = await client.get("/api/v1/admin/users/deleted", headers=headers)
    assert listed.status_code == 200, listed.text
    [name] = [user["username"] for user in listed.json() if user["email"] == EMAIL]

    reactivated = await client.post(
        f"/api/v1/admin/users/{name}/reactivate", headers=headers
    )

    assert reactivated.status_code == 200, reactivated.text
    assert reactivated.json()["id"] == created.json()["id"]
    assert reactivated.json()["state"] == "active"
    listed = await client.get("/api/v1/admin/users/deleted", headers=headers)
    assert EMAIL not in [user["email"] for user in listed.json()]


async def test_another_tenants_user_is_not_found_by_its_email(
    client, headers, db_container
) -> None:
    async with db_container() as container:
        other = await container.tenant_repo().add(
            TenantBase(name=f"reactivate-other-{uuid4().hex[:8]}")
        )
        await container.session().execute(
            sa.insert(Users).values(
                email=EMAIL,
                username=None,
                state="deleted",
                tenant_id=other.id,
                deleted_at=datetime.now(timezone.utc),
            )
        )

    reactivated = await client.post(
        f"/api/v1/admin/users/{EMAIL}/reactivate", headers=headers
    )

    assert reactivated.status_code == 404, reactivated.text
    async with db_container() as container:
        state = await container.session().scalar(
            sa.select(Users.state).where(Users.email == EMAIL)
        )
    assert state == "deleted"
