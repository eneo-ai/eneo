"""The import request, transaction boundary and worker use the same job."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from arq.jobs import Job as ArqJob
from arq.jobs import JobStatus

from eneo.database.tables.integration_table import (
    IntegrationKnowledge,
    OauthToken,
    UserIntegration,
)
from eneo.database.tables.job_table import Jobs
from eneo.database.tables.users_table import Users
from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
    TenantAppAuthService,
)
from eneo.integration.infrastructure.content_service.sharepoint_content_service import (
    SharePointContentService,
)
from eneo.integration.infrastructure.sharepoint_subscription_service import (
    SharePointSubscriptionService,
)
from eneo.integration.infrastructure.sharepoint_subscription_worker import (
    fail_stale_sharepoint_sync_jobs,
)
from eneo.integration.tasks.integration_task import pull_sharepoint_content
from eneo.jobs.durable_dispatch import DISPATCH_STALE_AFTER, redispatch_stale_jobs
from eneo.jobs.job_manager import JobManager, job_manager
from eneo.jobs.job_models import Task
from eneo.jobs.task_models import SharePointImport
from tests.integration.spaces import test_integration_knowledge_writes as writes
from tests.unittests.integration.infrastructure.content_service.helpers import (
    mock_graph_client,
)

import_spaces = writes.setup

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("sharepoint_webhook_configured"),
]


@pytest.fixture
async def lost_import(
    db_container, client, admin_user, patch_auth_service_jwt, import_spaces, monkeypatch
):
    attempted = asyncio.get_running_loop().create_future()

    async def lose_delivery(task, job_id, params):
        if task == Task.PULL_SHAREPOINT_CONTENT:
            attempted.set_result((job_id, params))
            raise ConnectionError("Queue delivery failed")

    monkeypatch.setattr(job_manager, "enqueue", lose_delivery)
    monkeypatch.setattr(
        SharePointSubscriptionService,
        "ensure_subscription_for_site",
        AsyncMock(return_value=None),
    )
    async with db_container() as c:
        owner_token = c.auth_service().create_access_token_for_user(admin_user)
        c.session().add(
            OauthToken(
                access_token="access",
                token_type="sharepoint",
                refresh_token="refresh",
                resources={},
                user_integration_id=import_spaces.connection,
            )
        )
    response = await client.post(
        f"/api/v1/spaces/{import_spaces.personal_space}/knowledge/integrations/add/{import_spaces.connection}/batch/",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={
            "items": [
                {
                    "name": "Reports",
                    "key": "contoso.sharepoint.com,site,web",
                    "selected_item_type": "site_root",
                    "resource_type": "site",
                    "url": "https://contoso.sharepoint.com/sites/Reports",
                }
            ],
            "embedding_model": {"id": str(import_spaces.embedding_model)},
        },
    )
    assert response.status_code == 202
    assert response.json()["created_count"] == 1
    return await asyncio.wait_for(attempted, timeout=5)


@pytest.mark.parametrize("change", ["rotate", "disconnect", "delete", "deactivate"])
async def test_recover_import_after_commit(
    db_container, lost_import, monkeypatch, change
):
    job_id, original = lost_import
    source_id = original.integration_knowledge_id
    enqueue = AsyncMock()
    now = datetime.now(timezone.utc)
    async with db_container() as c:
        session = c.session()
        assert (
            await redispatch_stale_jobs(session, enqueue=enqueue, now=now)
        ).claimed == 0
        if change == "delete":
            await session.execute(
                sa.delete(IntegrationKnowledge).where(
                    IntegrationKnowledge.id == source_id
                )
            )
        elif change == "deactivate":
            await session.execute(
                sa.update(Users)
                .where(Users.id == original.user_id)
                .values(state="inactive")
            )
        elif change == "disconnect":
            await session.execute(
                sa.update(UserIntegration)
                .where(UserIntegration.id == original.id)
                .values(authenticated=False)
            )
        else:
            await session.execute(
                sa.delete(OauthToken).where(
                    OauthToken.user_integration_id == original.id
                )
            )
            session.add(
                OauthToken(
                    access_token="replacement",
                    token_type="sharepoint",
                    refresh_token="new-refresh",
                    resources={},
                    user_integration_id=original.id,
                )
            )

    due = now + DISPATCH_STALE_AFTER
    async with db_container() as c:
        session = c.session()
        job = await session.get(Jobs, job_id)
        before = job.updated_at
        result = await redispatch_stale_jobs(session, enqueue=enqueue, now=due)
        assert result.enqueued == 1
        await session.refresh(job)
        assert job.updated_at == before
        assert set(job.dispatch_envelope["params"]) == {
            "user_id",
            "id",
            "integration_knowledge_id",
        }
        assert (
            await redispatch_stale_jobs(session, enqueue=enqueue, now=due)
        ).claimed == 0
    task, delivery_id, params = enqueue.await_args.args
    assert (task, delivery_id, params) == (
        Task.PULL_SHAREPOINT_CONTENT,
        job_id,
        original,
    )
    graph = mock_graph_client(MagicMock())
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    ctx = {"job_id": str(job_id)}
    assert await pull_sharepoint_content(ctx, params) == (change == "rotate")
    assert not await pull_sharepoint_content(ctx, original)
    async with db_container() as c:
        job = await c.session().get(Jobs, job_id)
        assert job.dispatch_envelope is None
        if change == "rotate":
            assert job.status == "complete"
            assert (
                await c.session().get(IntegrationKnowledge, source_id)
            ).delta_token == "delta-token"
            graph.initialize_delta_token.assert_awaited_once()
        else:
            assert job.status == "failed"
            graph.initialize_delta_token.assert_not_awaited()


async def test_redis_redelivery_keeps_the_original_import_identity(
    db_container, lost_import
):
    job_id, original = lost_import
    manager = JobManager()
    await manager.init()
    try:
        job = ArqJob(str(job_id), redis=manager._redis)
        assert await job.status() == JobStatus.not_found
        async with db_container() as c:
            due = datetime.now(timezone.utc) + DISPATCH_STALE_AFTER
            result = await redispatch_stale_jobs(
                c.session(), enqueue=manager.enqueue, now=due
            )
        assert result.enqueued == 1
        assert await job.status() == JobStatus.queued
        delivery = await job.info()
        assert delivery is not None
        assert delivery.function == Task.PULL_SHAREPOINT_CONTENT.value
        assert isinstance(delivery.args[0], SharePointImport)
        assert delivery.args[0] == original
        async with db_container() as c:
            repeated = await redispatch_stale_jobs(
                c.session(), enqueue=manager.enqueue, now=due + DISPATCH_STALE_AFTER
            )
        assert repeated.enqueued == 0
    finally:
        await manager.close()


async def test_repeated_delivery_does_not_extend_the_job_deadline(
    db_container, lost_import
):
    job_id, params = lost_import
    expired = datetime.now(timezone.utc) - timedelta(hours=3)
    async with db_container() as c:
        session = c.session()
        await session.execute(
            sa.update(Jobs)
            .where(Jobs.id == job_id)
            .values(created_at=expired, updated_at=expired)
        )
        result = await redispatch_stale_jobs(
            session, enqueue=AsyncMock(return_value=None)
        )
        assert result.claimed == 1
    assert (await fail_stale_sharepoint_sync_jobs({}))["failed_stale_jobs"] == 1
    assert not await pull_sharepoint_content({"job_id": str(job_id)}, params)
    async with db_container() as c:
        job = await c.session().get(Jobs, job_id)
        assert job.status == "failed"
        assert job.dispatch_envelope is None
        source = await c.session().get(
            IntegrationKnowledge, params.integration_knowledge_id
        )
        assert source.last_sync_status == "error"
        assert "Full Sync" in source.last_sync_error
        assert source.last_sync_attempted_at is None
        assert source.full_sync_retry_at is None


@pytest.mark.parametrize(
    "later", ["success", "scheduled", "deleted", "wrong_user", "wrong_connection"]
)
async def test_expired_import_only_changes_its_own_untouched_source(
    db_container, lost_import, later
):
    job_id, params = lost_import
    source_id = params.integration_knowledge_id
    now = datetime.now(timezone.utc)
    async with db_container() as c:
        session = c.session()
        job = await session.get(Jobs, job_id)
        source = await session.get(IntegrationKnowledge, source_id)
        if later == "success":
            source.last_synced_at = now
            source.last_sync_status = "success"
            source.delta_token = "newer"
        elif later == "scheduled":
            source.last_sync_status = "error"
            source.last_sync_error = "Temporary failure"
            source.full_sync_retry_at = now + timedelta(hours=6)
        elif later == "deleted":
            await session.delete(source)
        else:
            field = "user_id" if later == "wrong_user" else "id"
            envelope = job.dispatch_envelope
            job.dispatch_envelope = {
                **envelope,
                "params": {**envelope["params"], field: str(uuid4())},
            }
        job.updated_at = now - timedelta(hours=3)
    assert (await fail_stale_sharepoint_sync_jobs({}))["failed_stale_jobs"] == 1
    async with db_container() as c:
        job = await c.session().get(Jobs, job_id)
        assert job.status == "failed"
        assert job.dispatch_envelope is None
        stored = await c.session().get(IntegrationKnowledge, source_id)
        if later == "success":
            assert stored.last_sync_status == "success"
            assert stored.delta_token == "newer"
        elif later == "scheduled":
            assert stored.last_sync_error == "Temporary failure"
            assert stored.full_sync_retry_at == now + timedelta(hours=6)
        elif later == "deleted":
            assert stored is None
        else:
            assert stored.last_sync_status == "never"
            assert stored.last_sync_error is None


@pytest.mark.usefixtures("app")  # Keep the storage runtime active for the worker.
@pytest.mark.parametrize("active", [True, False])
async def test_organization_import_uses_the_current_app_and_stops_when_disabled(
    db_container, import_spaces, monkeypatch, active
):
    """The admin starts the import. The shared connection has no personal token."""
    received = asyncio.get_running_loop().create_future()

    async def record(task, job_id, params):
        if task == Task.PULL_SHAREPOINT_CONTENT:
            received.set_result((job_id, params))

    monkeypatch.setattr(job_manager, "enqueue", record)
    monkeypatch.setattr(
        SharePointSubscriptionService,
        "ensure_subscription_for_site",
        AsyncMock(return_value=None),
    )
    verified_secrets: list[str] = []

    async def acquire(self, app, *, force_refresh=False):
        verified_secrets.append(app.client_secret)
        return "access"

    monkeypatch.setattr(TenantAppAuthService, "get_access_token", acquire)

    async def configure(c, secret: str):
        user = c.user()
        service = c.tenant_sharepoint_app_service()
        return await service.configure_tenant_app(
            tenant_id=user.tenant_id,
            created_by=user.id,
            client_id="client",
            client_secret=secret,
            tenant_domain="test.onmicrosoft.com",
            expected_revision=await service.configuration_revision(user.tenant_id),
        )

    async with db_container() as c:
        configured = await configure(c, "initial")
        connection = await c.session().get(UserIntegration, import_spaces.connection)
        connection.auth_type = "tenant_app"
        connection.tenant_app_id = configured.id
        connection.user_id = None
    async with db_container() as c:
        service = c.integration_knowledge_service()
        source, _ = await service.create_space_integration_knowledge(
            user_integration_id=import_spaces.connection,
            name="Reports",
            embedding_model_id=import_spaces.embedding_model,
            space_id=import_spaces.organization_space,
            key="contoso.sharepoint.com,site,web",
            url="https://contoso.sharepoint.com/sites/Reports",
        )
    job_id, params = await asyncio.wait_for(received, timeout=5)
    async with db_container() as c:
        if active:
            await configure(c, "changed")
        else:
            await c.tenant_sharepoint_app_service().deactivate_app(c.user().tenant_id)
    graph = mock_graph_client(MagicMock())
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    assert await pull_sharepoint_content({"job_id": str(job_id)}, params) == active
    async with db_container() as c:
        stored = await c.session().get(IntegrationKnowledge, source.id)
        assert bool(stored.delta_token) == active
    assert verified_secrets == (["initial", "changed"] if active else ["initial"])
