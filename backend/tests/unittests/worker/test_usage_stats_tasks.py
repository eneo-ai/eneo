"""Unit tests for tenant usage statistics task helpers."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest

from eneo.jobs.job_models import Task
from eneo.jobs.task_models import UpdateUsageStatsTaskParams
from eneo.tenants.tenant import TenantInDB, TenantState
from eneo.users.user import UserInDB
from eneo.worker.usage_stats_tasks import (
    recalculate_all_tenants_usage_stats,
    recalculate_tenant_usage_stats,
)


class ProviderStub:
    def __init__(self):
        self._value = None

    def override(self, new_value):
        self._value = new_value
        return new_value

    def reset(self):
        self._value = None

    def reset_override(self):
        self._value = None

    def value(self):
        if callable(self._value):
            return self._value()
        return self._value

    def __call__(self):
        return self.value()


class FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):  # noqa: D401
        return False


class FakeSession:
    def begin(self):  # noqa: D401
        return FakeTransaction()


@asynccontextmanager
async def fake_session():
    yield FakeSession()


class FakeTenantRepo:
    def __init__(self, primary_tenant, tenants=None):
        self._primary = primary_tenant
        self._tenants = (
            tenants
            if tenants is not None
            else ([primary_tenant] if primary_tenant else [])
        )

    async def get(self, tenant_id):
        for tenant in self._tenants:
            if tenant and tenant.id == tenant_id:
                return tenant
        if self._primary and self._primary.id == tenant_id:
            return self._primary
        return None

    async def get_all_tenants(self):
        return self._tenants


class FakeUserRepo:
    def __init__(self, users):
        self._users = {user.tenant_id: user for user in users}

    async def get_oldest_user_in_tenant(self, tenant_id):
        return self._users.get(tenant_id)


class FakeJobService:
    def __init__(self):
        self.calls = []

    async def queue_job(self, task, *, name, task_params):
        self.calls.append((task, name, task_params))


class FakeUsageService:
    def __init__(self, user_provider, tenant_provider):
        self.calls = []
        self.user_provider = user_provider
        self.tenant_provider = tenant_provider

    async def recalculate_all_usage_stats_in_transaction(self, tenant_id):
        self.calls.append((tenant_id, self.user_provider(), self.tenant_provider()))


class FakeContainer:
    def __init__(self, *, tenant, users, job_service, tenant_list=None):
        self.user = ProviderStub()
        self.tenant = ProviderStub()
        self.session = ProviderStub()

        self._tenant_repo = FakeTenantRepo(tenant, tenant_list)
        self._user_repo = FakeUserRepo(users)
        self._job_service = job_service
        self._usage_service = FakeUsageService(self.user, self.tenant)

    def tenant_repo(self):
        return self._tenant_repo

    def user_repo(self):
        return self._user_repo

    def job_service(self):
        return self._job_service

    def completion_model_usage_service(self):
        return self._usage_service


def build_tenant():
    return TenantInDB(
        id=uuid4(),
        name="Tenant",
        display_name="Tenant",
        slug="tenant",
        quota_limit=1024**3,
        state=TenantState.ACTIVE,
        modules=[],
        api_credentials={},
        federation_config={},
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


def build_user(tenant_id, tenant=None):
    return UserInDB(
        id=uuid4(),
        username="ops",
        email="ops@example.com",
        salt="salt",
        password="hashed123",
        used_tokens=0,
        tenant_id=tenant_id,
        tenant=tenant,
        quota_limit=1024**3,
        user_groups=[],
        roles=[],
        state="active",
    )


@pytest.mark.asyncio
async def test_recalculate_tenant_usage_stats_success():
    tenant = build_tenant()
    user = build_user(tenant.id, tenant)
    job_service = FakeJobService()
    container = FakeContainer(tenant=tenant, users=[user], job_service=job_service)

    result = await recalculate_tenant_usage_stats(container, tenant.id)

    assert result is True
    assert job_service.calls  # one call queued
    task, _, params = job_service.calls[0]
    assert task == Task.UPDATE_MODEL_USAGE_STATS
    assert isinstance(params, UpdateUsageStatsTaskParams)
    assert params.tenant_id == tenant.id
    assert params.user_id == user.id
    assert container.user() is None
    assert container.tenant() is None


@pytest.mark.asyncio
async def test_recalculate_tenant_usage_stats_handles_missing_user():
    tenant = build_tenant()
    job_service = FakeJobService()
    container = FakeContainer(tenant=tenant, users=[], job_service=job_service)

    result = await recalculate_tenant_usage_stats(container, tenant.id)

    assert result is False
    assert not job_service.calls


@pytest.mark.asyncio
async def test_recalculate_tenant_usage_stats_isolated_between_tenants():
    tenant_a = build_tenant()
    tenant_b = build_tenant()

    user_a = build_user(tenant_a.id, tenant_a)
    user_b = build_user(tenant_b.id, tenant_b)

    job_service = FakeJobService()

    container_a = FakeContainer(
        tenant=tenant_a, users=[user_a], job_service=job_service
    )
    container_b = FakeContainer(
        tenant=tenant_b, users=[user_b], job_service=job_service
    )

    result_a = await recalculate_tenant_usage_stats(container_a, tenant_a.id)
    result_b = await recalculate_tenant_usage_stats(container_b, tenant_b.id)

    assert result_a is True
    assert result_b is True
    assert len(job_service.calls) == 2

    first_task, _, first_params = job_service.calls[0]
    second_task, _, second_params = job_service.calls[1]

    assert first_task == Task.UPDATE_MODEL_USAGE_STATS
    assert second_task == Task.UPDATE_MODEL_USAGE_STATS
    assert first_params.tenant_id == tenant_a.id
    assert second_params.tenant_id == tenant_b.id

    # The queued jobs carry their tenant/user context in params, while provider
    # overrides are reset after queuing so contexts do not leak across tenants.
    assert first_params.user_id == user_a.id
    assert second_params.user_id == user_b.id
    assert container_a.tenant() is None
    assert container_b.tenant() is None
    assert container_a.user() is None
    assert container_b.user() is None


@pytest.mark.asyncio
async def test_recalculate_all_tenants_usage_stats_processes_active_tenants_only():
    tenant_a = build_tenant()
    tenant_b = build_tenant()
    suspended_tenant = build_tenant()
    suspended_tenant.state = TenantState.SUSPENDED

    user_a = build_user(tenant_a.id, tenant_a)
    user_b = build_user(tenant_b.id, tenant_b)

    container = FakeContainer(
        tenant=tenant_a,
        users=[user_a, user_b],
        job_service=FakeJobService(),
        tenant_list=[tenant_a, tenant_b, suspended_tenant],
    )

    with patch("eneo.worker.usage_stats_tasks.sessionmanager") as mock_sm:
        mock_sm.session = fake_session
        result = await recalculate_all_tenants_usage_stats(container)

    assert result is True
    usage_calls = container.completion_model_usage_service().calls
    assert len(usage_calls) == 2

    processed_ids = {tenant_id for tenant_id, _, _ in usage_calls}
    assert processed_ids == {tenant_a.id, tenant_b.id}

    for tenant_id, user_ctx, tenant_ctx in usage_calls:
        assert tenant_ctx.id == tenant_id
        assert user_ctx.tenant_id == tenant_id

    assert suspended_tenant.id not in processed_ids


@pytest.mark.asyncio
async def test_recalculate_all_tenants_usage_stats_balances_multiple_tenants():
    tenants = [build_tenant() for _ in range(5)]
    users = [build_user(t.id, t) for t in tenants]

    container = FakeContainer(
        tenant=tenants[0],
        users=users,
        job_service=FakeJobService(),
        tenant_list=tenants,
    )

    with patch("eneo.worker.usage_stats_tasks.sessionmanager") as mock_sm:
        mock_sm.session = fake_session
        result = await recalculate_all_tenants_usage_stats(container)

    assert result is True
    usage_calls = container.completion_model_usage_service().calls
    assert len(usage_calls) == len(tenants)
    ordered_ids = [tenant_id for tenant_id, _, _ in usage_calls]
    expected_order = [t.id for t in tenants]
    assert ordered_ids == expected_order
    assert {tenant_id for tenant_id in ordered_ids} == set(expected_order)
