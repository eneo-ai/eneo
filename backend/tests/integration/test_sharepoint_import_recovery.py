"""The import request, transaction boundary and worker use the same job."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from arq.constants import result_key_prefix
from arq.jobs import Job as ArqJob
from arq.jobs import JobStatus
from arq.worker import create_worker
from redis.exceptions import ConnectionError as RedisConnectionError

from eneo.database.tables.integration_table import (
    IntegrationKnowledge,
    OauthToken,
    UserIntegration,
)
from eneo.database.tables.job_table import Jobs
from eneo.database.tables.sync_log_table import SyncLog
from eneo.database.tables.users_table import Users
from eneo.integration.infrastructure import (
    sharepoint_subscription_worker as maintenance,
)
from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
    TenantAppAuthService,
)
from eneo.integration.infrastructure.content_service.sharepoint_content_service import (
    SharePointContentService,
)
from eneo.integration.infrastructure.repo_impl.integration_knowledge_repo_impl import (
    fail_unstarted_sharepoint_imports,
    unstarted_sharepoint_imports,
)
from eneo.integration.infrastructure.sharepoint_subscription_service import (
    SharePointSubscriptionService,
)
from eneo.integration.infrastructure.sharepoint_subscription_worker import (
    fail_stale_sharepoint_sync_jobs,
)
from eneo.integration.infrastructure.sharepoint_sync_keys import (
    sync_lock_key,
    sync_pending_full_key,
)
from eneo.integration.tasks import integration_task
from eneo.integration.tasks.integration_task import pull_sharepoint_content
from eneo.jobs.durable_dispatch import DISPATCH_STALE_AFTER, redispatch_stale_jobs
from eneo.jobs.job_manager import JobManager, job_manager
from eneo.jobs.job_models import Task
from eneo.jobs.task_models import SharePointImport, build_dispatch_envelope
from eneo.worker.arq import WorkerSettings
from tests.integration import test_sharepoint_sync_catch_up as catch_up
from tests.integration.spaces import test_integration_knowledge_writes as writes
from tests.unittests.integration.infrastructure.content_service.helpers import (
    http_error,
    mock_graph_client,
)

import_spaces = writes.setup
retry_graph = catch_up.retry_graph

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
        # Who the job runs as and two stable references, nothing else.
        assert set(job.dispatch_envelope["params"]) == {
            "user_id",
            "service_principal_id",
            "api_key_id",
            "tenant_id",
            "acting_space_id",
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
            source = await c.session().get(IntegrationKnowledge, source_id)
            if change == "delete":
                assert source is None
            else:
                assert source.last_sync_status == "error"
                assert "Full Sync" in source.last_sync_error
                assert source.full_sync_retry_at is None


@pytest.mark.parametrize("newer_sync", [False, True])
async def test_rejected_import_waits_for_a_writer_and_preserves_a_later_result(
    db_container, lost_import, newer_sync
):
    job_id, params = lost_import
    sid = params.integration_knowledge_id
    ctx = {"job_id": str(job_id)}
    async with db_container() as c:
        (await c.session().get(UserIntegration, params.id)).authenticated = False

    async with db_container() as writer:
        repo = writer.integration_knowledge_repo()
        await repo.rename(sid, "Renamed")
        async with asyncio.timeout(5):
            assert not await pull_sharepoint_content(ctx, params)
        async with db_container() as c:
            job = await c.session().get(Jobs, job_id)
            assert job.status == "queued" and job.dispatch_envelope is not None
        if newer_sync:
            await repo.update_sync_state(
                sid, last_sync_status="success", delta_token="later"
            )

    assert not await pull_sharepoint_content(ctx, params)
    async with db_container() as c:
        job = await c.session().get(Jobs, job_id)
        assert job.status == "failed" and job.dispatch_envelope is None
        source = await c.session().get(IntegrationKnowledge, sid)
        assert source.name == "Renamed"
        if newer_sync:
            assert (
                source.last_sync_status == "success" and source.delta_token == "later"
            )
        else:
            assert source.last_sync_status == "error"
            assert "Full Sync" in source.last_sync_error


@pytest.mark.parametrize("old_worker", [False, True])
async def test_redis_redelivery_keeps_the_original_import_identity(
    db_container, lost_import, old_worker
):
    job_id, original = lost_import
    manager = JobManager()
    await manager.init()
    try:
        job = ArqJob(str(job_id), redis=manager._redis)
        assert await job.status() == JobStatus.not_found
        if old_worker:
            # ARQ caches deserialization failures before it knows the function's
            # keep_result setting. Normal enqueue cannot replace that result.
            await manager._redis.set(
                result_key_prefix + str(job_id), b"unreadable import", ex=3600
            )
            assert (
                await manager.enqueue(Task.PULL_SHAREPOINT_CONTENT, job_id, original)
                is None
            )
        async with db_container() as c:
            due = datetime.now(timezone.utc) + DISPATCH_STALE_AFTER
            result = await redispatch_stale_jobs(
                c.session(), enqueue=manager.redispatch_knowledge, now=due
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
                c.session(),
                enqueue=manager.redispatch_knowledge,
                now=due + DISPATCH_STALE_AFTER,
            )
        assert repeated.enqueued == 0
        assert await job.status() == JobStatus.queued
    finally:
        await manager.close()


@pytest.mark.parametrize("failure", ["lease", "markers", "cancel", "timeout"])
async def test_interrupted_import_can_be_delivered_again_with_the_same_id(
    db_container, redis_client, lost_import, monkeypatch, failure
):
    """Run ARQ itself. A cached result would block redelivery of this id."""
    job_id, params = lost_import
    sid = params.integration_knowledge_id
    graph = mock_graph_client(MagicMock())
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    marker = sync_pending_full_key(str(sid))
    interrupted = failure in {"cancel", "timeout"}
    if not interrupted:
        await redis_client.set(marker, "1", ex=300)
    manager = JobManager()
    await manager.init()
    try:
        job = ArqJob(str(job_id), redis=manager._redis)
        worker = create_worker(
            WorkerSettings, redis_pool=manager._redis, handle_signals=False, max_jobs=1
        )

        async def deliver():
            await worker.start_jobs([str(job_id).encode()])
            await worker.tasks[str(job_id)]

        async with db_container() as c:
            original = (await c.session().get(Jobs, job_id)).updated_at
        await manager.enqueue(Task.PULL_SHAREPOINT_CONTENT, job_id, params)
        client = await integration_task._open_redis()
        with monkeypatch.context() as patch:
            patch.setattr(
                integration_task, "_open_redis", AsyncMock(return_value=client)
            )
            if interrupted:
                # Interrupt the actual ARQ task after the source and user checks.
                reached_graph = asyncio.Event()
                if failure == "timeout":
                    patch.setattr(worker, "job_timeout_s", 2)

                async def interrupt_sync(drive_id):
                    reached_graph.set()
                    if failure == "cancel":
                        worker.job_tasks[str(job_id)].cancel()
                    await asyncio.Event().wait()

                patch.setattr(graph, "initialize_delta_token", interrupt_sync)
            elif failure == "lease":
                patch.setattr(
                    client, "set", AsyncMock(side_effect=RedisConnectionError())
                )
            else:
                delete = client.delete

                async def fail_ack(*keys):
                    if sync_pending_full_key(str(sid)) in keys:
                        raise RedisConnectionError()
                    return await delete(*keys)

                patch.setattr(client, "delete", fail_ack)
            await deliver()
        async with asyncio.timeout(5):
            while await redis_client.exists(sync_lock_key(str(sid))):
                await asyncio.sleep(0.01)
        assert await job.status() == JobStatus.not_found
        if interrupted:
            # ARQ saw the cancellation, but the database still owns delivery.
            assert reached_graph.is_set()
            assert worker.jobs_failed == 1
        else:
            assert await redis_client.exists(marker)
        graph.initialize_delta_token.assert_not_awaited()
        async with db_container() as c:
            stored = await c.session().get(Jobs, job_id)
            source = await c.session().get(IntegrationKnowledge, sid)
            assert stored.status == "queued" and stored.updated_at == original
            assert stored.failure_code is None and stored.finished_at is None
            assert stored.dispatch_envelope is not None
            assert (
                source.last_sync_attempted_at is None
                and source.full_sync_retry_count == 0
            )
            result = await redispatch_stale_jobs(
                c.session(),
                enqueue=manager.enqueue,
                now=datetime.now(timezone.utc) + DISPATCH_STALE_AFTER,
            )
            assert result.enqueued == 1
        await deliver()
        async with db_container() as c:
            stored = await c.session().get(Jobs, job_id)
            assert stored.status == "complete" and stored.dispatch_envelope is None
            assert (
                await c.session().get(IntegrationKnowledge, sid)
            ).last_sync_status == "success"
        graph.initialize_delta_token.assert_awaited_once()
        assert not await redis_client.exists(marker)
    finally:
        await manager.close()


async def test_redelivery_skips_a_live_import_until_rollback(
    db_container, lost_import, retry_graph
):
    job_id, params = lost_import
    entered = asyncio.Event()

    async def hold_sync(drive_id):
        entered.set()
        await asyncio.Event().wait()

    retry_graph.initialize_delta_token.side_effect = hold_sync
    due = datetime.now(timezone.utc) + DISPATCH_STALE_AFTER
    enqueue = AsyncMock()
    running = asyncio.create_task(
        pull_sharepoint_content({"job_id": str(job_id)}, params)
    )
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            async with db_container() as c:
                result = await redispatch_stale_jobs(
                    c.session(), enqueue=enqueue, now=due
                )
                assert result.claimed == 0
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    async with db_container() as c:
        result = await redispatch_stale_jobs(c.session(), enqueue=enqueue, now=due)
        assert result.enqueued == 1
    enqueue.assert_awaited_once_with(Task.PULL_SHAREPOINT_CONTENT, job_id, params)


async def test_cancelled_manual_sync_does_not_inherit_initial_import_recovery(
    db_container, import_spaces, lost_import, retry_graph, monkeypatch
):
    original_id, original = lost_import
    deliveries = catch_up._Dispatches()
    monkeypatch.setattr(job_manager, "enqueue", deliveries.record)
    async with db_container() as c:
        await c.integration_knowledge_service().trigger_full_sync(
            import_spaces.personal_space, original.integration_knowledge_id
        )
    await deliveries.wait_for(1)
    manual_id, params = deliveries.deliveries[0]
    retry_graph.initialize_delta_token.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await pull_sharepoint_content({"job_id": str(manual_id)}, params)

    async with db_container() as c:
        manual = await c.session().get(Jobs, manual_id)
        assert manual.status == "failed" and manual.failure_code == "cancelled"
        initial = await c.session().get(Jobs, original_id)
        assert initial.status == "queued" and initial.dispatch_envelope is not None


async def test_repeated_delivery_does_not_extend_the_job_deadline(
    db_container, lost_import, retry_graph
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
    # A late delivery can beat the next scheduled cleanup after an interruption.
    assert not await pull_sharepoint_content({"job_id": str(job_id)}, params)
    retry_graph.initialize_delta_token.assert_not_awaited()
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
    "writer", ["rename", "rollback", "success", "scheduled", "deleted"]
)
async def test_timeout_waits_for_the_source_but_never_restarts_the_job(
    db_container, lost_import, writer
):
    job_id, params = lost_import
    sid = params.integration_knowledge_id
    now = datetime.now(timezone.utc)
    async with db_container() as c:
        (await c.session().get(Jobs, job_id)).updated_at = now - timedelta(hours=3)

    async with db_container() as other:
        session = other.session()
        await other.integration_knowledge_repo().rename(sid, "Renamed")
        if writer == "deleted":
            await other.integration_knowledge_repo().remove(sid)
        elif writer == "success":
            await other.integration_knowledge_repo().update_sync_state(
                sid, last_sync_status="success", last_synced_at=now, delta_token="later"
            )
        elif writer == "scheduled":
            await other.integration_knowledge_repo().update_sync_state(
                sid,
                last_sync_status="error",
                last_sync_error="later",
                full_sync_retry_at=now + timedelta(hours=1),
            )

        async with asyncio.timeout(5):
            assert (await fail_stale_sharepoint_sync_jobs({}))["failed_stale_jobs"] == 1
            assert not await pull_sharepoint_content({"job_id": str(job_id)}, params)
            async with db_container() as c:
                job = await c.session().get(Jobs, job_id)
                assert job.status == "failed" and job.failure_code == "timed_out"
                assert job.dispatch_envelope is not None
                assert await c.job_repo().pending_sharepoint_import_timeouts() == (
                    1,
                    job.finished_at,
                )
                assert (
                    await redispatch_stale_jobs(c.session(), enqueue=AsyncMock())
                ).claimed == 0
        if writer == "rollback":
            await session.rollback()

    assert (await fail_stale_sharepoint_sync_jobs({}))["failed_stale_jobs"] == 0
    async with db_container() as c:
        assert (await c.session().get(Jobs, job_id)).dispatch_envelope is None
        assert await c.job_repo().pending_sharepoint_import_timeouts() == (0, None)
        src = await c.session().get(IntegrationKnowledge, sid)
        if writer == "deleted":
            assert src is None
        elif writer == "success":
            assert src.last_sync_status == "success" and src.delta_token == "later"
        elif writer == "scheduled":
            assert (
                src.last_sync_error == "later"
                and src.full_sync_retry_at == now + timedelta(hours=1)
            )
        else:
            assert src.name == ("Renamed" if writer == "rename" else "Reports")
            assert (
                src.last_sync_status == "error" and "Full Sync" in src.last_sync_error
            )


async def test_large_import_batch_keeps_source_identity_and_user_together(
    db_container, lost_import
):
    """Three SQL parameters per import would exceed the driver limit."""
    _, params = lost_import
    async with db_container() as c:
        imports = [
            params.model_copy(update={"integration_knowledge_id": uuid4()})
            for _ in range(11000)
        ]
        imports.append(params.model_copy(update={"user_id": uuid4()}))
        assert not await fail_unstarted_sharepoint_imports(
            c.session(), imports, error="expired"
        )
        source = await c.session().get(
            IntegrationKnowledge, params.integration_knowledge_id
        )
        assert source.last_sync_status == "never"
        assert not await fail_unstarted_sharepoint_imports(
            c.session(), [params], error="expired"
        )
        await c.session().refresh(source)
        assert source.last_sync_status == "error"


async def test_an_import_a_service_key_staged_is_bound_to_its_organisation(
    db_container,
):
    """It names no person: the organisation and its own connection identify it."""
    async with db_container() as c:
        app_id = await catch_up._tenant_app(c, active=True)
        org = await catch_up._source(c, auth_type="tenant_app", tenant_app_id=app_id)
        personal = await catch_up._source(c)
        connections = {}
        for source_id in (org, personal):
            source = await c.session().get(IntegrationKnowledge, source_id)
            source.delta_token = None
            source.last_synced_at = source.last_sync_attempted_at = None
            source.last_sync_status = "never"
            connections[source_id] = source.user_integration_id
        await c.session().flush()

        def staged(source_id, tenant_id):
            return SharePointImport(
                id=connections[source_id],
                integration_knowledge_id=source_id,
                service_principal_id=uuid4(),
                api_key_id=uuid4(),
                tenant_id=tenant_id,
            )

        async def unstarted(*imports):
            return set(await c.session().scalars(unstarted_sharepoint_imports(imports)))

        tenant_id = c.user().tenant_id
        assert await unstarted(staged(org, tenant_id), staged(personal, tenant_id)) == {
            org
        }
        assert not await unstarted(staged(org, uuid4()))


async def test_stale_job_pages_progress_past_a_locked_source_and_leave_recent_jobs(
    db_container, lost_import, monkeypatch
):
    job_id, params = lost_import
    now = datetime.now(timezone.utc)
    second = uuid4()
    async with db_container() as c:
        session = c.session()
        (await session.get(Jobs, job_id)).updated_at = now - timedelta(hours=4)
        src = await session.get(IntegrationKnowledge, params.integration_knowledge_id)
        session.add(
            IntegrationKnowledge(
                id=second,
                name="Second",
                space_id=src.space_id,
                embedding_model_id=src.embedding_model_id,
                user_integration_id=src.user_integration_id,
                tenant_id=src.tenant_id,
                site_id="site-2",
            )
        )
        session.add(
            Jobs(
                user_id=params.user_id,
                task=Task.PULL_SHAREPOINT_CONTENT,
                status="queued",
                updated_at=now - timedelta(hours=3),
                dispatch_envelope=build_dispatch_envelope(
                    Task.PULL_SHAREPOINT_CONTENT,
                    params.model_copy(update={"integration_knowledge_id": second}),
                ).model_dump(mode="json"),
            )
        )
        for age in (121, 119):
            session.add(
                Jobs(
                    user_id=params.user_id,
                    task=Task.SYNC_SHAREPOINT_DELTA,
                    status="in progress",
                    updated_at=now - timedelta(minutes=age),
                )
            )
    monkeypatch.setattr(maintenance, "_REAPER_PAGE_SIZE", 1)
    monkeypatch.setattr(maintenance, "_REAPER_MAX_PAGES", 1)
    async with db_container() as writer:
        await writer.integration_knowledge_repo().rename(
            params.integration_knowledge_id, "Held"
        )
        # Even with a one-page budget, the locked row moves behind the other import.
        for expected in [1, 1, 1, 0]:
            assert (await fail_stale_sharepoint_sync_jobs({}))[
                "failed_stale_jobs"
            ] == expected
        async with db_container() as c:
            assert (
                await c.session().get(IntegrationKnowledge, second)
            ).last_sync_status == "error"
            assert (await c.session().get(Jobs, job_id)).dispatch_envelope is not None
            deltas = await c.session().scalars(
                sa.select(Jobs.status).where(Jobs.task == Task.SYNC_SHAREPOINT_DELTA)
            )
            assert sorted(deltas) == ["failed", "in progress"]
    await fail_stale_sharepoint_sync_jobs({})
    async with db_container() as c:
        assert (await c.session().get(Jobs, job_id)).dispatch_envelope is None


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
@pytest.mark.parametrize("change", ["rotated", "disabled", "removed_admin"])
async def test_organization_import_requires_the_original_admin_and_an_active_app(
    db_container, import_spaces, monkeypatch, change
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
        existing = await service.get_active_app_for_tenant(user.tenant_id)
        return await service.configure_tenant_app(
            tenant_id=user.tenant_id,
            created_by=user.id,
            client_id="client",
            client_secret=secret,
            tenant_domain="test.onmicrosoft.com",
            expected_revision=existing.credential_revision if existing else None,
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
        if change == "rotated":
            await configure(c, "changed")
        elif change == "removed_admin":
            await c.user_repo().soft_delete(params.user_id)
        else:
            await c.tenant_sharepoint_app_service().deactivate_app(c.user().tenant_id)
    graph = mock_graph_client(MagicMock())
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    active = change == "rotated"
    assert await pull_sharepoint_content({"job_id": str(job_id)}, params) == active
    async with db_container() as c:
        stored = await c.session().get(IntegrationKnowledge, source.id)
        assert bool(stored.delta_token) == active
        if not active:
            assert stored.last_sync_status == "error"
            assert "Full Sync" in stored.last_sync_error
    assert verified_secrets == (["initial", "changed"] if active else ["initial"])


def _outcome(source: IntegrationKnowledge):
    return (
        source.last_sync_status,
        source.last_sync_attempted_at,
        source.last_synced_at,
        source.delta_token,
        source.full_sync_retry_count,
        source.full_sync_retry_at,
    )


@pytest.mark.parametrize("path", ["manual", "notification"])
@pytest.mark.parametrize("failure", [None, 503, 403], ids=["success", "retry", "stop"])
async def test_a_late_import_preserves_a_newer_outcome(
    db_container, import_spaces, lost_import, retry_graph, monkeypatch, path, failure
):
    """The job id is still queued but another job already attempted this source."""
    original_id, original = lost_import
    sid = original.integration_knowledge_id
    deliveries = catch_up._Dispatches()
    monkeypatch.setattr(job_manager, "enqueue", deliveries.record)
    if failure:
        retry_graph.initialize_delta_token.side_effect = http_error(
            failure, "baseline failed"
        )
    async with db_container() as c:
        if path == "manual":
            await c.integration_knowledge_service().trigger_full_sync(
                import_spaces.personal_space, sid
            )
        else:
            assert await catch_up._queue_by_path(c, path, sid) == 1
    await deliveries.wait_for(1)
    job_id, incoming = deliveries.deliveries[0]
    assert job_id != original_id
    result = await pull_sharepoint_content({"job_id": str(job_id)}, incoming)
    assert result == (failure is None)

    enqueue = AsyncMock()
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledge, sid)
        assert bool(source.delta_token) == (failure is None)
        assert bool(source.full_sync_retry_at) == (failure == 503)
        before = _outcome(source)
        due = datetime.now(timezone.utc) + DISPATCH_STALE_AFTER
        await redispatch_stale_jobs(c.session(), enqueue=enqueue, now=due)

    if failure is None:
        retry_graph.get_drive_root_children.side_effect = http_error(503, "unavailable")
    _, outgoing_id, original = enqueue.await_args.args
    assert outgoing_id == original_id
    await pull_sharepoint_content({"job_id": str(original_id)}, original)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledge, sid)
        count = await c.session().scalar(
            sa.select(sa.func.count())
            .select_from(SyncLog)
            .where(SyncLog.integration_knowledge_id == sid)
        )
        assert (count, _outcome(source)) == (1, before)
        job = await c.session().get(Jobs, original_id)
        assert job.status == "complete"
        assert job.dispatch_envelope is None


async def test_busy_import_cannot_force_a_manual_retry(
    db_container, import_spaces, lost_import, retry_graph, monkeypatch, redis_client
):
    """Keep the other sync inside Graph until the first import has been delivered."""
    first_id, initial = lost_import
    sid = initial.integration_knowledge_id
    deliveries = catch_up._Dispatches()
    monkeypatch.setattr(job_manager, "enqueue", deliveries.record)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def fail_after_delivery(*args, **kwargs):
        entered.set()
        await finish.wait()
        raise http_error(503, "failed")

    retry_graph.initialize_delta_token.side_effect = fail_after_delivery
    async with db_container() as c:
        await c.integration_knowledge_service().trigger_full_sync(
            import_spaces.personal_space, sid
        )
    await deliveries.wait_for(1)
    job_id, params = deliveries.deliveries[0]
    running = asyncio.create_task(
        pull_sharepoint_content({"job_id": str(job_id)}, params)
    )
    try:
        async with asyncio.timeout(10):
            await entered.wait()
            await pull_sharepoint_content({"job_id": str(first_id)}, initial)
            manual_requested = await redis_client.exists(
                sync_pending_full_key(str(sid))
            )
    finally:
        finish.set()
        result = await running
    assert not result
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledge, sid)
        assert source.full_sync_retry_count == 1
        assert source.full_sync_retry_at is not None
    assert not manual_requested
    async with db_container() as c:
        job = await c.session().get(Jobs, first_id)
        assert job.status == "queued" and job.dispatch_envelope is not None
    assert await pull_sharepoint_content({"job_id": str(first_id)}, initial)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledge, sid)
        assert source.full_sync_retry_count == 1
        assert (await c.session().get(Jobs, first_id)).status == "complete"
