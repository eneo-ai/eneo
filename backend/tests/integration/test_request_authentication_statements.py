"""Statements that authenticating a request sends, beyond what the route reads."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from eneo.authentication import api_key_resolver
from eneo.authentication.api_key_v2_repo import ApiKeysV2Repository
from eneo.database.database import sessionmanager
from eneo.database.tables.api_keys_v2_table import ApiKeysV2
from eneo.main.config import get_settings
from tests.log_capture import emitted

pytestmark = pytest.mark.integration

ME = "/api/v1/users/me/"


@contextmanager
def _statements() -> Iterator[list[str]]:
    sent: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _executemany) -> None:
        sent.append(statement)

    sa.event.listen(Engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        sa.event.remove(Engine, "before_cursor_execute", record)


def _minted(key) -> sa.ColumnElement[bool]:
    return ApiKeysV2.key_suffix == key.truncated_key


async def _last_used_at(db_container, key) -> datetime | None:
    async with db_container() as container:
        return await container.session().scalar(
            sa.select(ApiKeysV2.last_used_at).where(_minted(key))
        )


@pytest.fixture
async def admin_token(db_container, patch_auth_service_jwt, admin_user) -> str:
    async with db_container(user=admin_user) as container:
        return container.auth_service().create_access_token_for_user(admin_user)


async def test_a_recently_used_api_key_is_not_written_again(
    client, db_container, admin_user_api_key
) -> None:
    headers = {"X-API-Key": admin_user_api_key.key}
    first = await client.get("/api/v1/jobs/", headers=headers)
    assert first.status_code == 200, first.text
    recorded = await _last_used_at(db_container, admin_user_api_key)
    assert recorded is not None

    with _statements() as sent:
        second = await client.get("/api/v1/jobs/", headers=headers)

    assert second.status_code == 200, second.text
    assert not [s for s in sent if s.lstrip().upper().startswith("UPDATE API_KEYS_V2")]
    assert await _last_used_at(db_container, admin_user_api_key) == recorded


async def test_a_due_api_key_records_its_use(
    client, db_container, admin_user_api_key
) -> None:
    interval = get_settings().api_key_last_used_min_interval_seconds
    stale = datetime.now(timezone.utc) - timedelta(seconds=interval + 60)
    async with db_container() as container:
        await container.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(admin_user_api_key))
            .values(last_used_at=stale)
        )

    response = await client.get(
        "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
    )

    assert response.status_code == 200, response.text
    recorded = await _last_used_at(db_container, admin_user_api_key)
    assert recorded is not None
    assert recorded > stale + timedelta(seconds=interval)


async def _hash_version(db_container, key) -> str:
    async with db_container() as container:
        return await container.session().scalar(
            sa.select(ApiKeysV2.hash_version).where(_minted(key))
        )


async def test_the_first_use_of_an_old_key_does_not_wait_for_its_own_request(
    client, db_container, admin_user_api_key, admin_token: str
) -> None:
    """Deleting a space signs in on two database sessions, and the first one's
    transaction lasts as long as the request."""
    space = await client.post(
        "/api/v1/spaces/",
        json={"name": "Old key"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert space.status_code == 201, space.text
    assert await _hash_version(db_container, admin_user_api_key) == "sha256"

    async with asyncio.timeout(20):
        deleted = await client.delete(
            f"/api/v1/spaces/{space.json()['id']}/",
            headers={"X-API-Key": admin_user_api_key.key},
        )

    assert deleted.status_code == 204, deleted.text
    assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"


async def test_an_old_key_is_found_while_another_request_replaces_its_hash(
    client, db_container, admin_user_api_key, monkeypatch
) -> None:
    """A script's first requests after an upgrade come at the same time."""
    look_up = ApiKeysV2Repository.get_by_hash

    async def then_another_request(self, *args, **kwargs):
        monkeypatch.setattr(ApiKeysV2Repository, "get_by_hash", look_up)
        found = await look_up(self, *args, **kwargs)
        async with db_container() as container:
            await container.api_key_auth_resolver().resolve(admin_user_api_key.key)
        assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"
        return found

    monkeypatch.setattr(ApiKeysV2Repository, "get_by_hash", then_another_request)

    response = await client.get(
        "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
    )

    assert response.status_code == 200, response.text


async def test_the_first_use_of_an_old_key_goes_on_with_the_key_as_stored(
    db_container, admin_user_api_key
) -> None:
    async with db_container() as container:
        resolved = await container.api_key_auth_resolver().resolve(
            admin_user_api_key.key
        )
    assert resolved.key.hash_version == "hmac_sha256"


async def test_an_old_key_does_not_wait_for_a_row_that_points_to_it(
    client, db_container, setup_database, admin_user_api_key
) -> None:
    """A conversation saved with the key holds a lock on it until it commits."""
    headers = {"X-API-Key": admin_user_api_key.key}
    async with sessionmanager.session() as other, other.begin():
        await other.execute(
            sa.select(ApiKeysV2.id)
            .where(_minted(admin_user_api_key))
            .with_for_update(read=True, key_share=True)
        )
        with emitted(api_key_resolver.logger) as records:
            meanwhile = await client.get("/api/v1/jobs/", headers=headers)
    assert meanwhile.status_code == 200, meanwhile.text
    assert not [r for r in records if r.name == api_key_resolver.__name__]
    assert await _hash_version(db_container, admin_user_api_key) == "sha256"

    later = await client.get("/api/v1/jobs/", headers=headers)

    assert later.status_code == 200, later.text
    assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"


async def test_the_profile_read_loads_its_caller_once(client, admin_token: str) -> None:
    with _statements() as sent:
        response = await client.get(
            ME, headers={"Authorization": f"Bearer {admin_token}"}
        )

    assert response.status_code == 200, response.text
    principal_reads = [s for s in sent if "\nFROM users \n" in s]
    assert len(principal_reads) == 1, principal_reads


async def _service_key_secret(client, admin_token: str) -> str:
    expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    created = await client.post(
        "/api/v1/api-keys",
        json={
            "name": f"svc-key-{uuid4().hex[:8]}",
            "key_type": "sk_",
            "permission": "admin",
            "scope_type": "tenant",
            "ownership": "service",
            "expires_at": expires,
        },
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert created.status_code == 201, created.text
    return created.json()["secret"]


async def test_the_profile_read_refuses_each_principal_as_before(
    client, admin_token: str, admin_user, admin_user_api_key
) -> None:
    service_secret = await _service_key_secret(client, admin_token)

    bearer = await client.get(ME, headers={"Authorization": f"Bearer {admin_token}"})
    user_key = await client.get(ME, headers={"X-API-Key": admin_user_api_key.key})
    service_key = await client.get(ME, headers={"X-API-Key": service_secret})
    unknown_key = await client.get(ME, headers={"X-API-Key": "sk_" + "0" * 48})
    anonymous = await client.get(ME)

    assert bearer.status_code == 200, bearer.text
    assert bearer.json()["id"] == str(admin_user.id)
    assert user_key.status_code == 200, user_key.text
    assert user_key.json()["id"] == str(admin_user.id)
    assert service_key.status_code == 403, service_key.text
    assert service_key.json()["detail"]["code"] == "user_identity_required"
    assert unknown_key.status_code == 401, unknown_key.text
    assert anonymous.status_code == 401, anonymous.text
