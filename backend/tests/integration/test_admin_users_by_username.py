"""``/api/v1/admin/users/{username}`` names an account in the administrator's
own organisation.

Usernames have no unique index: another organisation can have the same one,
and so can two accounts in one organisation.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response

from eneo.database.database import sessionmanager
from eneo.database.tables.roles_table import Roles
from eneo.database.tables.users_table import Users
from eneo.main.models import ModelId
from eneo.tenants.tenant import TenantBase
from eneo.users.user import UserAdd, UserState

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

USERS = "/api/v1/admin/users"
CREATED = datetime(2026, 1, 2, tzinfo=timezone.utc)
REMOVED = datetime(2026, 2, 3, tzinfo=timezone.utc)
SHARED = "More than one user in your tenant has the username 'anna'"

# Every request that names an account by its username.
BY_USERNAME = {
    "read": ("GET", "/", None),
    "update": ("POST", "/", {"quota_limit": 5000}),
    "deactivate": ("POST", "/deactivate", None),
    "reactivate": ("POST", "/reactivate", None),
    "remove": ("DELETE", "", None),
}


@dataclass(frozen=True)
class Organisation:
    id: UUID
    headers: dict[str, str]


@pytest.fixture
async def organisations(
    db_container, patch_auth_service_jwt, admin_user
) -> tuple[Organisation, Organisation]:
    """Two organisations, each with an administrator who is signed in."""
    async with db_container() as container:
        other = await container.tenant_repo().add(
            TenantBase(name=f"by-username-{uuid4().hex[:8]}")
        )
        role_id = await container.session().scalar(
            sa.insert(Roles)
            .values(name="Administrator", permissions=["admin"], tenant_id=other.id)
            .returning(Roles.id)
        )
        other_admin = await container.user_repo().add(
            UserAdd(
                email="other.admin@example.com",
                username="other.admin",
                tenant_id=other.id,
                state=UserState.ACTIVE,
                roles=[ModelId(id=role_id)],
            )
        )
        first, second = (
            Organisation(
                id=admin.tenant_id,
                headers={
                    "Authorization": "Bearer "
                    + container.auth_service().create_access_token_for_user(admin)
                },
            )
            for admin in (admin_user, other_admin)
        )
    return first, second


async def _account(
    organisation: Organisation,
    email: str,
    *,
    username: str = "anna",
    age: int = 0,
    removed: bool = False,
) -> UUID:
    """An account with this username; a higher ``age`` was created earlier."""
    async with sessionmanager.session() as session, session.begin():
        account = await session.scalar(
            sa.insert(Users)
            .values(
                email=email,
                username=username,
                tenant_id=organisation.id,
                state=(UserState.DELETED if removed else UserState.ACTIVE).value,
                deleted_at=REMOVED if removed else None,
                created_at=CREATED - timedelta(days=age),
            )
            .returning(Users.id)
        )
    assert account is not None
    return account


async def _stored(account: UUID) -> tuple[str, bool, int | None]:
    """The account's state, whether it is removed, and its quota."""
    async with sessionmanager.session() as session, session.begin():
        row = (
            await session.execute(
                sa.select(Users.state, Users.deleted_at, Users.quota_limit).where(
                    Users.id == account
                )
            )
        ).one()
    return row.state, row.deleted_at is not None, row.quota_limit


async def _ask(
    client: AsyncClient,
    organisation: Organisation,
    operation: str,
    username: str = "anna",
) -> Response:
    method, path, body = BY_USERNAME[operation]
    return await client.request(
        method,
        f"{USERS}/{username}{path}",
        json=body,
        headers=organisation.headers,
    )


@pytest.mark.parametrize("own_is_older", [True, False])
async def test_an_administrator_reaches_the_user_of_their_own_organisation(
    client, organisations, own_is_older
) -> None:
    own, other = organisations
    mine = await _account(own, "anna@own.example.com", age=int(own_is_older))
    theirs = await _account(other, "anna@other.example.com", age=int(not own_is_older))

    for organisation, account, untouched in (
        (own, mine, theirs),
        (other, theirs, mine),
    ):
        before = await _stored(untouched)
        for operation, stored in (
            ("read", ("active", False, None)),
            ("update", ("active", False, 5000)),
            ("deactivate", ("inactive", False, 5000)),
            ("reactivate", ("active", False, 5000)),
            ("remove", ("deleted", True, 5000)),
            ("reactivate", ("active", False, 5000)),
        ):
            response = await _ask(client, organisation, operation)

            assert response.status_code == 200, (operation, response.text)
            if operation != "remove":
                assert response.json()["id"] == str(account), operation
            assert await _stored(account) == stored, operation
            assert await _stored(untouched) == before, operation


async def test_a_removed_user_is_restored_while_another_organisation_has_the_name(
    client, organisations
) -> None:
    own, other = organisations
    mine = await _account(own, "anna@own.example.com", removed=True)
    theirs = await _account(other, "anna@other.example.com", age=1)

    assert (await _ask(client, own, "read")).status_code == 404
    response = await _ask(client, own, "reactivate")

    assert response.status_code == 200, response.text
    assert response.json()["id"] == str(mine)
    assert await _stored(mine) == ("active", False, None)
    assert await _stored(theirs) == ("active", False, None)


@pytest.mark.parametrize("removed", [False, True])
@pytest.mark.parametrize("operation", BY_USERNAME)
async def test_another_organisations_username_is_not_found(
    client, organisations, operation, removed
) -> None:
    own, other = organisations
    theirs = await _account(other, "anna@other.example.com", removed=removed)
    before = await _stored(theirs)

    response = await _ask(client, own, operation)
    unknown = await _ask(client, own, operation, username="nobody")

    assert response.status_code == unknown.status_code == 404, response.text
    assert response.json()["message"] == unknown.json()["message"]
    assert await _stored(theirs) == before


async def test_a_new_user_cannot_take_a_username_that_is_in_use(
    client, organisations
) -> None:
    """In the own organisation or in another one."""
    own, other = organisations
    await _account(own, "anna@own.example.com")
    await _account(other, "anna@other.example.com", age=1)
    await _account(other, "bo@other.example.com", username="bo")

    for username, message in (
        ("anna", "Username 'anna' is already taken"),
        ("bo", "That username is already taken."),
    ):
        response = await client.post(
            f"{USERS}/",
            json={"email": f"new.{username}@example.com", "username": username},
            headers=own.headers,
        )
        assert response.status_code == 400, response.text
        assert response.json()["message"] == message


@pytest.mark.parametrize("operation", BY_USERNAME)
async def test_a_username_that_two_users_have_is_refused(
    client, organisations, operation
) -> None:
    own, _ = organisations
    accounts = [
        await _account(own, "anna@one.example.com"),
        await _account(own, "anna@two.example.com", age=1),
    ]

    response = await _ask(client, own, operation)

    assert response.status_code == 400, response.text
    assert response.json()["message"] == SHARED
    for account in accounts:
        assert await _stored(account) == ("active", False, None)


async def test_removing_one_of_two_by_id_leaves_the_username_to_the_other(
    client, organisations
) -> None:
    own, _ = organisations
    kept = await _account(own, "anna@one.example.com")
    removed = await _account(own, "anna@two.example.com", age=1)

    response = await client.delete(
        f"/api/v1/users/admin/{removed}/", headers=own.headers
    )
    assert response.status_code == 204, response.text

    # The live account goes before the removed one, also where both are found.
    for operation in ("read", "deactivate", "reactivate"):
        response = await _ask(client, own, operation)
        assert response.status_code == 200, (operation, response.text)
        assert response.json()["id"] == str(kept), operation

    # With the live one active, the request may mean the removed one.
    response = await _ask(client, own, "reactivate")
    assert response.status_code == 400, response.text
    assert response.json()["message"] == SHARED
    assert await _stored(kept) == ("active", False, None)
    assert await _stored(removed) == ("deleted", True, None)


async def test_a_username_that_two_removed_users_had_is_not_restored(
    client, organisations
) -> None:
    own, _ = organisations
    accounts = [
        await _account(own, "anna@one.example.com", removed=True),
        await _account(own, "anna@two.example.com", age=1, removed=True),
    ]

    response = await _ask(client, own, "reactivate")

    assert response.status_code == 400, response.text
    assert response.json()["message"] == SHARED
    for account in accounts:
        assert await _stored(account) == ("deleted", True, None)
