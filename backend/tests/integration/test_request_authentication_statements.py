"""Statements that authenticating a request sends, beyond what the route reads."""

import asyncio
import hashlib
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import redis.asyncio as aioredis
import sqlalchemy as sa
from dependency_injector import providers
from sqlalchemy.engine import Engine
from starlette.requests import Request

from eneo.authentication import (
    api_key_rate_limiter,
    api_key_resolver,
    browser_session_service,
)
from eneo.authentication.api_key_v2_repo import ApiKeysV2Repository
from eneo.database import database
from eneo.database.database import sessionmanager
from eneo.database.tables.api_keys_v2_table import ApiKeysV2
from eneo.database.tables.tenant_table import Tenants
from eneo.jobs.job_service import JobService
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.redis.connection import build_redis_pool_kwargs
from eneo.users.user_service import UserService
from tests.fixtures import mint_v2_api_key
from tests.log_capture import emitted
from tests.silent_server import silent_server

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
    assert not [s for s in sent if "UPDATE api_keys_v2" in s]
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


async def test_a_request_that_fails_records_the_use_of_its_key(
    client, db_container, admin_user_api_key
) -> None:
    response = await client.get(
        f"/api/v1/spaces/{uuid4()}/", headers={"X-API-Key": admin_user_api_key.key}
    )

    assert response.status_code == 404, response.text
    assert await _last_used_at(db_container, admin_user_api_key) is not None


async def test_a_key_can_delete_the_space_that_it_is_limited_to(
    client, db_container, admin_user, admin_token: str
) -> None:
    """The request signs in, which records the key's use, on one database session
    and revokes the key on another."""
    headers = {"Authorization": f"Bearer {admin_token}"}
    space = await client.post(
        "/api/v1/spaces/", json={"name": "Own key"}, headers=headers
    )
    assert space.status_code == 201, space.text
    created = await client.post(
        "/api/v1/api-keys",
        json={
            "name": "Own key",
            "key_type": "sk_",
            "permission": "admin",
            "scope_type": "space",
            "scope_id": space.json()["id"],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text

    async with asyncio.timeout(20):
        deleted = await client.delete(
            f"/api/v1/spaces/{space.json()['id']}/",
            headers={"X-API-Key": created.json()["secret"]},
        )

    assert deleted.status_code == 204, deleted.text
    async with db_container() as container:
        key = await container.api_key_v2_repo().get(
            key_id=UUID(created.json()["api_key"]["id"]),
            tenant_id=admin_user.tenant_id,
        )
    assert key.state == "revoked"
    assert key.last_used_at is not None


async def test_a_request_does_not_wait_for_another_with_the_same_key(
    client, db_container, admin_user_api_key, monkeypatch
) -> None:
    """One that runs a model keeps its transaction open until it has an answer."""
    headers = {"X-API-Key": admin_user_api_key.key}
    running, answered = asyncio.Event(), asyncio.Event()
    get_running_jobs = JobService.get_running_jobs

    async def long_running(self):
        monkeypatch.setattr(JobService, "get_running_jobs", get_running_jobs)
        running.set()
        await answered.wait()
        return await get_running_jobs(self)

    monkeypatch.setattr(JobService, "get_running_jobs", long_running)
    long_request = asyncio.create_task(client.get("/api/v1/jobs/", headers=headers))
    try:
        async with asyncio.timeout(20):
            await running.wait()
            assert await _last_used_at(db_container, admin_user_api_key) is not None
            meanwhile = await client.get("/api/v1/jobs/", headers=headers)
    finally:
        answered.set()
        first = await long_request

    assert meanwhile.status_code == 200, meanwhile.text
    assert first.status_code == 200, first.text


@asynccontextmanager
async def _limited_pool(test_settings, monkeypatch, size: int) -> AsyncGenerator[None]:
    settings = test_settings.model_copy(
        update={"db_pool_size": size, "db_pool_max_overflow": 0}
    )
    pool = database.DatabaseSessionManager()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(database, "get_settings", lambda: settings)
            pool.init(test_settings.database_url)
            patch.setattr(sessionmanager, "session", pool.session)
            yield
    finally:
        await pool.close()


@pytest.mark.parametrize("size", [1, 2])
async def test_each_reader_can_record_a_use_when_the_pool_is_full(
    size, client, test_settings, db_container, admin_user, monkeypatch
) -> None:
    """Every request holds a connection after the lookup. Neither upgrading
    an old key nor recording its use may require another one."""
    stale = datetime.now(timezone.utc) - timedelta(days=10)
    owner = ApiKeysV2.owner_user_id == admin_user.id

    async def assert_all_recorded():
        async with db_container() as container:
            rows = await container.session().execute(
                sa.select(ApiKeysV2.hash_version, ApiKeysV2.last_used_at).where(owner)
            )
            stored = rows.all()
        assert len(stored) == size
        for version, stamp in stored:
            assert version == "hmac_sha256"
            assert stamp is not None and stamp > stale

    async with db_container() as container:
        keys = [
            await mint_v2_api_key(
                container.api_key_v2_repo(),
                tenant_id=admin_user.tenant_id,
                user_id=admin_user.id,
            )
            for _ in range(size)
        ]
        await container.session().execute(
            sa.update(Tenants)
            .where(Tenants.id == admin_user.tenant_id)
            .values(api_key_policy={"auto_expire_unused_days": 7})
        )
        await container.session().execute(
            sa.update(ApiKeysV2)
            .where(owner)
            .values(last_used_at=stale, created_at=stale)
        )

    readers = asyncio.Barrier(size)
    lookup = ApiKeysV2Repository.get_by_hash

    async def read_together(self, *args, **kwargs):
        key = await lookup(self, *args, **kwargs)
        await readers.wait()
        return key

    async with _limited_pool(test_settings, monkeypatch, size):
        with monkeypatch.context() as together:
            together.setattr(ApiKeysV2Repository, "get_by_hash", read_together)
            async with asyncio.timeout(20), asyncio.TaskGroup() as group:
                calls = [
                    group.create_task(
                        client.get("/api/v1/jobs/", headers={"X-API-Key": key.key})
                    )
                    for key in keys
                ]
        for call in calls:
            assert call.result().status_code == 200, call.result().text
        await assert_all_recorded()
        async with db_container() as container:
            maintenance = container.api_key_maintenance_service()
            result = await maintenance.run_daily_maintenance()
        assert result["errors"] == []
        assert result["auto_expired"] == 0
        # A later use is due again, this time with the current hash.
        async with db_container() as container:
            await container.session().execute(
                sa.update(ApiKeysV2).where(owner).values(last_used_at=stale)
            )
        for key in keys:
            again = await client.get("/api/v1/jobs/", headers={"X-API-Key": key.key})
            assert again.status_code == 200, again.text
        await assert_all_recorded()


@pytest.fixture
async def limited_read_key(db_container, admin_user_api_key):
    async with db_container() as container:
        await container.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(admin_user_api_key))
            .values(rate_limit=1, permission="read")
        )
    return admin_user_api_key


async def test_the_only_admitted_use_of_an_old_key_survives_maintenance(
    client, db_container, admin_user, limited_read_key, redis_client, monkeypatch
) -> None:
    """A reaches the quota check first, but B takes the only slot."""
    headers = {"X-API-Key": limited_read_key.key}
    stale = datetime.now(timezone.utc) - timedelta(days=10)
    async with db_container() as container:
        await container.session().execute(
            sa.update(Tenants)
            .where(Tenants.id == admin_user.tenant_id)
            .values(api_key_policy={"auto_expire_unused_days": 7})
        )
        await container.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(limited_read_key))
            .values(last_used_at=stale, created_at=stale)
        )
    assert await _hash_version(db_container, limited_read_key) == "sha256"

    waiting, resume = asyncio.Event(), asyncio.Event()
    check = api_key_rate_limiter.check_rate_limit
    windows: list[str] = []

    async def pause_first(redis, key, config):
        windows.append(key)
        if not waiting.is_set():
            waiting.set()
            await resume.wait()
        return await check(redis, key, config)

    monkeypatch.setattr(api_key_rate_limiter, "check_rate_limit", pause_first)
    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        a = group.create_task(client.get("/api/v1/jobs/", headers=headers))
        await waiting.wait()
        b = await client.get("/api/v1/jobs/", headers=headers)
        # Inspect the committed state while A is still waiting for Redis.
        recorded = await _last_used_at(db_container, limited_read_key)
        version = await _hash_version(db_container, limited_read_key)
        resume.set()

    assert b.status_code == 200, b.text
    assert a.result().status_code == 429, a.result().text
    assert len(windows) == 2 and windows[0] == windows[1]
    async with db_container() as container:
        result = await container.api_key_maintenance_service().run_daily_maintenance()
    assert result["errors"] == []
    assert result["auto_expired"] == 0
    assert recorded is not None and recorded > stale
    assert version == "hmac_sha256"
    assert await _last_used_at(db_container, limited_read_key) == recorded

    # End this key's quota window without a wall-clock wait.
    assert await redis_client.delete(windows[0]) == 1
    again = await client.get("/api/v1/jobs/", headers=headers)
    assert again.status_code == 200, again.text


async def test_a_permission_denial_counts_as_use_but_a_rate_limit_does_not(
    client, db_container, limited_read_key
) -> None:
    headers = {"X-API-Key": limited_read_key.key}
    denied = await client.post(
        "/api/v1/spaces/", json={"name": "Read"}, headers=headers
    )
    assert denied.status_code == 403, denied.text
    assert await _last_used_at(db_container, limited_read_key) is not None

    stale = datetime.now(timezone.utc) - timedelta(days=10)
    async with db_container() as container:
        await container.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(limited_read_key))
            .values(last_used_at=stale)
        )
    throttled = await client.get("/api/v1/jobs/", headers=headers)
    assert throttled.status_code == 429, throttled.text
    assert await _last_used_at(db_container, limited_read_key) == stale


async def test_quota_refusal_leaves_an_old_key_untouched(
    client, db_container, limited_read_key
) -> None:
    async with db_container() as container:
        resolved = await container.api_key_auth_resolver().resolve(limited_read_key.key)
        await container.api_key_rate_limiter().enforce(resolved.key)

    response = await client.get(
        "/api/v1/jobs/", headers={"X-API-Key": limited_read_key.key}
    )

    assert response.status_code == 429, response.text
    assert await _last_used_at(db_container, limited_read_key) is None
    assert await _hash_version(db_container, limited_read_key) == "sha256"


async def test_an_aborted_audit_does_not_hide_a_concurrent_use(
    client, db_container, admin_user_api_key, monkeypatch
) -> None:
    """The first sign-in fails after admission while the second one succeeds."""
    headers = {"X-API-Key": admin_user_api_key.key}
    waiting, resume = asyncio.Event(), asyncio.Event()
    audit = UserService._maybe_log_api_key_used

    async def pause_first(self, *args, **kwargs):
        monkeypatch.setattr(UserService, "_maybe_log_api_key_used", audit)
        waiting.set()
        await resume.wait()
        raise RuntimeError("interrupted audit")

    monkeypatch.setattr(UserService, "_maybe_log_api_key_used", pause_first)

    async def first_request():
        with pytest.raises(RuntimeError, match="interrupted audit"):
            await client.get("/api/v1/jobs/", headers=headers)

    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        group.create_task(first_request())
        await waiting.wait()
        second = await client.get("/api/v1/jobs/", headers=headers)
        resume.set()

    assert second.status_code == 200, second.text
    assert await _last_used_at(db_container, admin_user_api_key) is not None
    assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"


@pytest.fixture
def jobs_request() -> Request:
    return Request(
        {"type": "http", "method": "GET", "path": "/api/v1/jobs/", "headers": []}
    )


async def test_a_later_guard_reuses_the_connection_and_does_not_count_twice(
    test_settings, db_container, admin_user, limited_read_key, jobs_request, monkeypatch
) -> None:
    async with _limited_pool(test_settings, monkeypatch, 1):
        async with db_container(user=admin_user, tenant=admin_user.tenant) as container:
            await container.user_service().authenticate(
                api_key=limited_read_key.key, request=jobs_request
            )
            # A dependency holds the only connection and has uncommitted work.
            await container.session().execute(
                sa.update(ApiKeysV2)
                .where(_minted(limited_read_key))
                .values(name="Uncommitted")
            )
            jobs_request.state._required_api_key_permission = "admin"
            with pytest.raises(api_key_resolver.ApiKeyValidationError) as refused:
                await container.user_service().authenticate(
                    api_key=limited_read_key.key, request=jobs_request
                )
            assert refused.value.code == "insufficient_permission"
            await container.session().rollback()
        assert await _last_used_at(db_container, limited_read_key) is not None
        assert await _hash_version(db_container, limited_read_key) == "hmac_sha256"
        async with db_container() as container:
            stored = await container.api_key_auth_resolver().resolve(
                limited_read_key.key
            )
            assert stored.key.name != "Uncommitted"


async def test_a_later_guard_cannot_switch_the_authenticated_key(
    db_container, admin_user, admin_user_api_key, jobs_request
) -> None:
    async with db_container() as container:
        other = await mint_v2_api_key(
            container.api_key_v2_repo(),
            tenant_id=admin_user.tenant_id,
            user_id=admin_user.id,
        )
    async with db_container(user=admin_user, tenant=admin_user.tenant) as container:
        service = container.user_service()
        user = await service.authenticate(
            api_key=admin_user_api_key.key, request=jobs_request
        )
        with pytest.raises(api_key_resolver.ApiKeyValidationError) as refused:
            await service.authenticate(api_key=other.key, request=jobs_request)
        assert refused.value.code == "invalid_api_key"
        assert jobs_request.state.api_key.id == user.active_api_key.id
        lookup = await container.api_key_auth_resolver().resolve(other.key)
        assert lookup.key.hash_version == "sha256"
        assert lookup.key.last_used_at is None


@pytest.mark.parametrize("write", ["replace_hash", "update_last_used_at"])
async def test_a_failed_write_leaves_the_hash_for_the_next_sign_in(
    client, db_container, admin_user_api_key, monkeypatch, write: str
) -> None:
    async def fail(self, **kwargs):
        await self.session.execute(sa.text("SELECT 1/0"))

    headers = {"X-API-Key": admin_user_api_key.key}
    with monkeypatch.context() as patch, emitted(api_key_resolver.logger) as records:
        patch.setattr(ApiKeysV2Repository, write, fail)
        response = await client.get("/api/v1/jobs/", headers=headers)
    assert response.status_code == 200, response.text
    assert any("Could not" in record.getMessage() for record in records)
    assert await _hash_version(db_container, admin_user_api_key) == "sha256"
    recorded = await _last_used_at(db_container, admin_user_api_key)
    assert (recorded is None) == (write == "update_last_used_at")

    later = await client.get("/api/v1/jobs/", headers=headers)
    assert later.status_code == 200, later.text
    assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"
    assert await _last_used_at(db_container, admin_user_api_key) is not None


async def test_a_rename_does_not_block_sign_in_and_the_next_use_is_recorded(
    client, db_container, admin_user_api_key
) -> None:
    headers = {"X-API-Key": admin_user_api_key.key}
    async with db_container() as editing:
        await editing.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(admin_user_api_key))
            .values(name="Renamed")
        )
        with emitted(api_key_resolver.logger) as records:
            async with asyncio.timeout(20):
                response = await client.get("/api/v1/jobs/", headers=headers)
        assert response.status_code == 200, response.text
        assert any(
            getattr(record, "api_key_use", None) == "skipped"
            and getattr(record, "hash_upgrade", None) == "deferred"
            for record in records
        )

    assert await _last_used_at(db_container, admin_user_api_key) is None
    assert await _hash_version(db_container, admin_user_api_key) == "sha256"
    later = await client.get("/api/v1/jobs/", headers=headers)
    assert later.status_code == 200, later.text
    assert await _last_used_at(db_container, admin_user_api_key) is not None
    assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"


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
        other = await client.get(
            "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
        )
        assert other.status_code == 200, other.text
        assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"
        return found

    monkeypatch.setattr(ApiKeysV2Repository, "get_by_hash", then_another_request)

    response = await client.get(
        "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
    )

    assert response.status_code == 200, response.text


async def test_looking_up_an_old_key_does_not_change_it(
    db_container, admin_user_api_key
) -> None:
    async with db_container() as container:
        await container.api_key_auth_resolver().resolve(admin_user_api_key.key)
    assert await _hash_version(db_container, admin_user_api_key) == "sha256"
    assert await _last_used_at(db_container, admin_user_api_key) is None


@pytest.mark.parametrize("recent", [False, True])
async def test_a_suspension_after_lookup_prevents_both_writes(
    db_container, admin_user_api_key, recent: bool
) -> None:
    """A recent use exercises the hash update without a timestamp update."""
    stamp = datetime.now(timezone.utc) if recent else None
    async with db_container() as setup:
        await setup.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(admin_user_api_key))
            .values(last_used_at=stamp)
        )
    async with db_container() as signing_in:
        resolver = signing_in.api_key_auth_resolver()
        resolved = await resolver.resolve(admin_user_api_key.key)
        async with db_container() as admin:
            await admin.session().execute(
                sa.update(ApiKeysV2)
                .where(_minted(admin_user_api_key))
                .values(suspended_at=datetime.now(timezone.utc))
            )
        await resolver.record_use(resolved)

    assert await _hash_version(db_container, admin_user_api_key) == "sha256"
    assert await _last_used_at(db_container, admin_user_api_key) == stamp


@pytest.mark.parametrize("column", ["revoked_at", "suspended_at", "expires_at"])
@pytest.mark.parametrize("version", ["sha256", "hmac_sha256"])
async def test_a_refused_key_keeps_its_hash_and_last_use(
    client, db_container, admin_user_api_key, column: str, version: str
) -> None:
    headers = {"X-API-Key": admin_user_api_key.key}
    if version == "hmac_sha256":
        first = await client.get("/api/v1/jobs/", headers=headers)
        assert first.status_code == 200, first.text
    assert await _hash_version(db_container, admin_user_api_key) == version
    stale = datetime.now(timezone.utc) - timedelta(days=10)
    async with db_container() as container:
        await container.session().execute(
            sa.update(ApiKeysV2)
            .where(_minted(admin_user_api_key))
            .values({column: stale, "last_used_at": stale})
        )

    response = await client.get("/api/v1/jobs/", headers=headers)
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "invalid_api_key"
    assert await _hash_version(db_container, admin_user_api_key) == version
    assert await _last_used_at(db_container, admin_user_api_key) == stale


async def test_a_key_stored_twice_is_the_one_with_the_current_hash(
    client, db_container, admin_user_api_key
) -> None:
    """Moving old keys over again adds one that has got the current hash since."""
    first = await client.get(
        "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
    )
    assert first.status_code == 200, first.text
    async with db_container() as container:
        keys = container.api_key_v2_repo()
        current = await container.api_key_auth_resolver().resolve(
            admin_user_api_key.key
        )
        assert current.key.hash_version == "hmac_sha256"
        await keys.create(
            **current.key.model_dump(
                include={"tenant_id", "owner_user_id", "scope_type", "permission"}
                | {"key_type", "key_prefix", "key_suffix", "name", "state"}
            ),
            key_hash=hashlib.sha256(admin_user_api_key.key.encode()).hexdigest(),
            hash_version="sha256",
        )

    async with db_container() as container:
        found = await container.api_key_auth_resolver().resolve(admin_user_api_key.key)

    assert found.key.id == current.key.id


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
        async with asyncio.timeout(20):
            meanwhile = await client.get("/api/v1/jobs/", headers=headers)
    assert meanwhile.status_code == 200, meanwhile.text
    recorded = await _last_used_at(db_container, admin_user_api_key)
    assert recorded is not None
    assert await _hash_version(db_container, admin_user_api_key) == "sha256"

    later = await client.get("/api/v1/jobs/", headers=headers)

    assert later.status_code == 200, later.text
    assert await _last_used_at(db_container, admin_user_api_key) == recorded
    assert await _hash_version(db_container, admin_user_api_key) == "hmac_sha256"


@pytest.fixture
def short_session_deadline(monkeypatch) -> None:
    """What follows takes longer than a browser session's sign-in may."""
    monkeypatch.setattr(browser_session_service, "STORE_DEADLINE_SECONDS", 0.2)


@pytest.mark.usefixtures("short_session_deadline")
async def test_a_slow_database_delays_a_request_but_does_not_fail_it(
    client, admin_user_api_key, monkeypatch
) -> None:
    lookup = ApiKeysV2Repository.get_by_hash

    async def slow(self, *args, **kwargs):
        await self.session.execute(sa.text("SELECT pg_sleep(0.5)"))
        return await lookup(self, *args, **kwargs)

    monkeypatch.setattr(ApiKeysV2Repository, "get_by_hash", slow)
    response = await client.get(
        "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
    )

    assert response.status_code == 200, response.text


@pytest.mark.usefixtures("short_session_deadline")
@pytest.mark.parametrize(
    ("fail_open", "status"), [(False, 503), (True, 200)], ids=["refuse", "go-on"]
)
async def test_a_silent_redis_gets_the_answer_the_operator_chose(
    client, admin_user_api_key, monkeypatch, fail_open: bool, status: int
) -> None:
    """Redis accepts the connection and never answers."""
    settings = get_settings().model_copy(
        update={"api_key_rate_limit_fail_open": fail_open, "redis_conn_timeout": 1}
    )
    monkeypatch.setattr(api_key_rate_limiter, "get_settings", lambda: settings)
    async with silent_server() as port:
        silent = aioredis.Redis(
            host="127.0.0.1",
            port=port,
            **build_redis_pool_kwargs(settings, decode_responses=False),
        )
        Container.redis_client.override(providers.Object(silent))
        try:
            response = await client.get(
                "/api/v1/jobs/", headers={"X-API-Key": admin_user_api_key.key}
            )
        finally:
            Container.redis_client.reset_last_overriding()
            await silent.aclose()

    assert response.status_code == status, response.text
    if status == 503:
        assert response.json()["code"] == "rate_limit_unavailable"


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
