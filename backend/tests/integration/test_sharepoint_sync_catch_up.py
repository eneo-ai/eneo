"""Which SharePoint sources the periodic catch-up may queue a sync for."""

import asyncio
from datetime import datetime, timedelta, timezone
from functools import partial
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from aiohttp import ClientResponseError
from dependency_injector import providers
from freezegun import freeze_time

from eneo.database.database import sessionmanager
from eneo.database.tables.ai_models_table import EmbeddingModels
from eneo.database.tables.integration_table import (
    Integration as IntegrationDB,
)
from eneo.database.tables.integration_table import (
    IntegrationKnowledge as IntegrationKnowledgeDB,
)
from eneo.database.tables.integration_table import (
    OauthToken as OauthTokenDB,
)
from eneo.database.tables.integration_table import (
    TenantIntegration as TenantIntegrationDB,
)
from eneo.database.tables.integration_table import (
    UserIntegration as UserIntegrationDB,
)
from eneo.database.tables.job_table import Jobs
from eneo.database.tables.model_providers_table import ModelProviders
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.sync_log_table import SyncLog
from eneo.database.tables.tenant_sharepoint_app_table import TenantSharePointApp
from eneo.database.tables.tenant_table import Tenants
from eneo.database.tables.users_table import Users, users_roles_table
from eneo.database.transaction_callbacks import after_outer_transaction
from eneo.integration.domain.entities.sharepoint_subscription import (
    SharePointSubscription,
)
from eneo.integration.domain.task_params import (
    SharepointContentTaskParam,
    SharePointSyncRetry,
)
from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
    TenantAppAuthService,
)
from eneo.integration.infrastructure.clients.sharepoint_content_client import (
    DeltaTokenExpiredException,
)
from eneo.integration.infrastructure.content_service.sharepoint_content_service import (
    SharePointContentService,
)
from eneo.integration.infrastructure.content_service.sharepoint_results import (
    DeltaBaselineUnavailable,
)
from eneo.integration.infrastructure.sharepoint_sync_keys import (
    sync_catch_up_key,
    sync_catch_up_marker_key,
    sync_lock_key,
    sync_pending_full_key,
    sync_pending_key,
    sync_pending_retry_key,
    sync_queued_key,
)
from eneo.integration.tasks.integration_task import (
    pull_sharepoint_content,
    sync_sharepoint_delta,
)
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from tests.integration.test_sharepoint_auth_revision import _configure_app
from tests.unittests.integration.infrastructure.content_service.helpers import (
    http_error,
    mock_graph_client,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("sharepoint_webhook_configured"),
]

STALE = datetime.now(timezone.utc) - timedelta(hours=30)


class _Dispatches:
    """Jobs handed to the worker; they are handed over only after a commit."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, UUID]] = []
        self.deliveries: list[
            tuple[UUID, SharepointContentTaskParam | SharePointSyncRetry]
        ] = []
        self._changed = asyncio.Event()

    async def record(self, task, job_id, params) -> None:
        self.deliveries.append((job_id, params))
        self.calls.append((task.value, params.integration_knowledge_id))
        self._changed.set()

    async def wait_for(self, count: int) -> None:
        async def reached() -> None:
            while len(self.calls) < count:
                self._changed.clear()
                await self._changed.wait()

        await asyncio.wait_for(reached(), timeout=5)


@pytest.fixture
def dispatches(monkeypatch) -> _Dispatches:
    recorder = _Dispatches()
    monkeypatch.setattr("eneo.jobs.job_service.job_manager.enqueue", recorder.record)
    return recorder


async def _space_and_model(container) -> tuple[UUID, UUID]:
    session = container.session()
    user = container.user()
    space_id = await session.scalar(
        sa.select(Spaces.id).where(Spaces.user_id == user.id).limit(1)
    )
    if space_id is None:
        space = Spaces(
            name=f"catch-up-{uuid4()}", tenant_id=user.tenant_id, user_id=user.id
        )
        session.add(space)
        await session.flush()
        space_id = space.id
    model = EmbeddingModels(
        name=f"catch-up-embedding-{uuid4()}",
        open_source=False,
        family="openai",
        stability="stable",
        hosting="usa",
        dimensions=1536,
        max_input=8192,
    )
    session.add(model)
    await session.flush()
    return space_id, model.id


async def _source(
    container,
    *,
    integration_type: str = "sharepoint",
    auth_type: str = "user_oauth",
    authenticated: bool = True,
    tenant_app_id: UUID | None = None,
    site_id: str | None = "site-1",
) -> UUID:
    session = container.session()
    user = container.user()
    integration = IntegrationDB(
        name=f"catch-up-{uuid4()}",
        description="catch-up test",
        integration_type=integration_type,
    )
    session.add(integration)
    await session.flush()
    tenant_integration = TenantIntegrationDB(
        tenant_id=user.tenant_id, integration_id=integration.id
    )
    session.add(tenant_integration)
    await session.flush()
    connection = UserIntegrationDB(
        user_id=user.id if auth_type == "user_oauth" else None,
        tenant_id=user.tenant_id,
        tenant_integration_id=tenant_integration.id,
        authenticated=authenticated,
        auth_type=auth_type,
        tenant_app_id=tenant_app_id,
    )
    session.add(connection)
    await session.flush()
    if auth_type == "user_oauth":
        session.add(
            OauthTokenDB(
                access_token="access",
                token_type="sharepoint",
                refresh_token="refresh",
                resources={},
                user_integration_id=connection.id,
            )
        )
        await session.flush()
    space_id, model_id = await _space_and_model(container)
    knowledge = IntegrationKnowledgeDB(
        name="Library",
        space_id=space_id,
        embedding_model_id=model_id,
        tenant_id=user.tenant_id,
        user_integration_id=connection.id,
        site_id=site_id,
        delta_token="token",
        last_synced_at=STALE,
        last_sync_attempted_at=STALE,
    )
    session.add(knowledge)
    await session.flush()
    return knowledge.id


async def _tenant_app(
    container,
    *,
    active: bool,
    failed_at: datetime | None = None,
    succeeded_at: datetime | None = None,
) -> UUID:
    session = container.session()
    user = container.user()
    app = TenantSharePointApp(
        id=uuid4(),
        tenant_id=user.tenant_id,
        client_id="client",
        client_secret_encrypted="secret",
        tenant_domain="contoso.onmicrosoft.com",
        is_active=active,
        created_by=user.id,
        last_auth_error="AADSTS7000222: the client secret has expired"
        if failed_at
        else None,
        last_auth_error_at=failed_at,
        last_auth_success_at=succeeded_at,
    )
    session.add(app)
    await session.flush()
    return app.id


async def _candidate_ids(container) -> set[UUID]:
    service = container.sharepoint_webhook_service()
    return {c.id for c in await service._catch_up_candidates()}  # pyright: ignore[reportPrivateUsage]


async def test_only_sources_that_can_still_sync_are_candidates(db_container):
    async with db_container() as container:
        personal = await _source(container)
        unauthenticated = await _source(container, authenticated=False)
        missing_token, token_id = await _personal_sync_source(container)
        await container.session().execute(
            sa.delete(OauthTokenDB).where(OauthTokenDB.id == token_id)
        )
        no_resource = await _source(container, site_id=None)
        confluence = await _source(container, integration_type="confluence")
        organization = await _source(
            container,
            auth_type="tenant_app",
            tenant_app_id=await _tenant_app(container, active=True),
        )

        candidates = await _candidate_ids(container)

    assert personal in candidates
    assert organization in candidates
    assert unauthenticated not in candidates
    assert missing_token not in candidates
    assert no_resource not in candidates
    assert confluence not in candidates


async def test_an_inactive_tenant_app_is_not_a_candidate(db_container):
    async with db_container() as container:
        organization = await _source(
            container,
            auth_type="tenant_app",
            tenant_app_id=await _tenant_app(container, active=False),
        )
        orphaned = await _source(container, auth_type="tenant_app")

        candidates = await _candidate_ids(container)

    assert organization not in candidates
    assert orphaned not in candidates


@pytest.mark.parametrize("change", ["deleted", "inactive"])
async def test_a_connection_whose_owner_cannot_sign_in_is_not_a_candidate(
    db_container, change
):
    async with db_container() as container:
        personal = await _source(container)
        values = (
            {"deleted_at": datetime.now(timezone.utc)}
            if change == "deleted"
            else {"state": "inactive"}
        )
        await container.session().execute(
            sa.update(Users).where(Users.id == container.user().id).values(**values)
        )

        candidates = await _candidate_ids(container)

    assert personal not in candidates


async def _subscribe(container, knowledge_id: UUID) -> SharePointSubscription:
    from eneo.database.tables.sharepoint_subscription_table import (
        SharePointSubscription as SubscriptionDB,
    )

    session = container.session()
    connection_id = await session.scalar(
        sa.select(IntegrationKnowledgeDB.user_integration_id).where(
            IntegrationKnowledgeDB.id == knowledge_id
        )
    )
    subscription = SubscriptionDB(
        user_integration_id=connection_id,
        site_id="site-1",
        subscription_id=f"graph-{uuid4()}",
        drive_id="drive-1",
        expires_at=datetime.now(timezone.utc) + timedelta(days=10),
    )
    session.add(subscription)
    await session.flush()
    await session.execute(
        sa.update(IntegrationKnowledgeDB)
        .where(IntegrationKnowledgeDB.id == knowledge_id)
        .values(sharepoint_subscription_id=subscription.id)
    )
    return SharePointSubscription(
        id=subscription.id,
        user_integration_id=subscription.user_integration_id,
        site_id=subscription.site_id,
        subscription_id=subscription.subscription_id,
        drive_id=subscription.drive_id,
        expires_at=subscription.expires_at,
    )


async def _queue_by_path(container, path: str, knowledge_id: UUID) -> int:
    """Queue a sync the way one path does; how many it queued."""
    service = container.sharepoint_webhook_service()
    if path == "follow-up":
        return int(await service.queue_sync_for_knowledge(knowledge_id) is not None)
    subscription = await _subscribe(container, knowledge_id)
    if path == "missed-notifications":
        return await service.queue_syncs_for_subscription(subscription)
    jobs = sa.select(sa.func.count()).select_from(Jobs)
    before = await container.session().scalar(jobs)
    await service._queue_refresh_for_subscription(  # pyright: ignore[reportPrivateUsage]
        subscription, [{"resourceData": {"id": f"item-{uuid4()}"}}]
    )
    return await container.session().scalar(jobs) - before


@pytest.mark.parametrize("path", ["notification", "missed-notifications", "follow-up"])
@pytest.mark.parametrize("owner", ["active", "deleted", "inactive"])
async def test_no_path_queues_a_sync_for_an_owner_who_cannot_sign_in(
    db_container, redis_client, path, owner
):
    """The catch-up rule above holds for every other path that queues a sync."""
    async with db_container() as container:
        personal = await _source(container)
        if owner != "active":
            values = (
                {"deleted_at": datetime.now(timezone.utc)}
                if owner == "deleted"
                else {"state": "inactive"}
            )
            await container.session().execute(
                sa.update(Users).where(Users.id == container.user().id).values(**values)
            )
        try:
            queued = await _queue_by_path(container, path, personal)
        finally:
            await redis_client.delete(sync_queued_key(str(personal)))

    assert queued == (1 if owner == "active" else 0)


@pytest.mark.parametrize("path", ["notification", "missed-notifications", "follow-up"])
async def test_only_active_sharepoint_bindings_can_be_queued(
    db_container, dispatches, path
):
    async with db_container() as c:
        disabled = await _source(
            c, auth_type="tenant_app", tenant_app_id=await _tenant_app(c, active=False)
        )
        unrelated = await _source(c, integration_type="confluence")
        for sid in (disabled, unrelated):
            assert await _queue_by_path(c, path, sid) == 0
    assert not dispatches.calls


async def test_a_suspended_tenant_has_no_candidates(db_container):
    async with db_container() as container:
        personal = await _source(container)
        await container.session().execute(
            sa.update(Tenants)
            .where(Tenants.id == container.user().tenant_id)
            .values(state="suspended")
        )

        candidates = await _candidate_ids(container)

    assert personal not in candidates


async def test_last_activity_is_the_latest_attempt_or_success(db_container):
    recent = datetime.now(timezone.utc) - timedelta(minutes=5)
    async with db_container() as container:
        personal = await _source(container)
        await container.session().execute(
            sa.update(IntegrationKnowledgeDB)
            .where(IntegrationKnowledgeDB.id == personal)
            .values(last_sync_attempted_at=recent)
        )
        service = container.sharepoint_webhook_service()

        [candidate] = [
            c
            for c in await service._catch_up_candidates()  # pyright: ignore[reportPrivateUsage]
            if c.id == personal
        ]

    assert abs((candidate.last_activity - recent).total_seconds()) < 1
    assert candidate.has_delta_token is True


async def test_a_stale_source_gets_one_delta_job_per_window(
    db_container, redis_client, dispatches
):
    stale_before = datetime.now(timezone.utc) - timedelta(hours=6)
    async with db_container() as container:
        personal = await _source(container)
    try:
        for _ in range(2):
            # As the cron runs it: a session with no transaction open.
            async with sessionmanager.session() as session:
                container = Container(session=providers.Object(session))
                summary = (
                    await container.sharepoint_webhook_service().queue_catch_up_syncs(
                        stale_before=stale_before, limit=25, window_seconds=3600
                    )
                )
            await dispatches.wait_for(1)
            # The first run's job has not started, and the window holds after.
            await redis_client.delete(sync_queued_key(str(personal)))
        async with db_container() as container:
            tasks = (
                await container.session().scalars(
                    sa.select(Jobs.task).where(Jobs.task == "sync_sharepoint_delta")
                )
            ).all()
    finally:
        await redis_client.delete(
            sync_queued_key(str(personal)), sync_catch_up_key(str(personal))
        )

    assert summary["queued"] == 0
    assert tasks == ["sync_sharepoint_delta"]
    assert dispatches.calls == [("sync_sharepoint_delta", personal)]


async def test_a_follow_up_queues_the_sync_its_markers_ask_for(
    db_container, redis_client, dispatches
):
    """What a lease holder does once its lease is released: read the markers,
    queue the sync they ask for on a session of its own, and hand it to the
    worker after that commits."""
    from eneo.integration.tasks import integration_task

    async with db_container() as container:
        personal = await _source(container)
    knowledge_id = str(personal)
    try:
        await integration_task._queue_follow_up(redis_client, personal)  # pyright: ignore[reportPrivateUsage]
        assert dispatches.calls == []

        await redis_client.set(sync_pending_full_key(knowledge_id), "1", ex=60)
        await integration_task._queue_follow_up(redis_client, personal)  # pyright: ignore[reportPrivateUsage]
        await dispatches.wait_for(1)
        async with db_container() as container:
            tasks = (
                await container.session().scalars(
                    sa.select(Jobs.task).where(Jobs.name == "Library")
                )
            ).all()
    finally:
        await redis_client.delete(
            sync_queued_key(knowledge_id), sync_pending_full_key(knowledge_id)
        )

    # The source has a delta token; the marker asked for a full sync.
    assert dispatches.calls == [("pull_sharepoint_content", personal)]
    assert tasks == ["pull_sharepoint_content"]


async def test_a_removed_subscription_is_recreated_and_its_sources_queued(
    db_container, redis_client, monkeypatch, dispatches
):
    from eneo.database.tables.sharepoint_subscription_table import (
        SharePointSubscription as SubscriptionDB,
    )
    from eneo.integration.infrastructure import sharepoint_subscription_worker
    from eneo.integration.infrastructure.sharepoint_subscription_service import (
        SharePointSubscriptionService,
    )
    from eneo.integration.infrastructure.sharepoint_webhook_service import (
        SubscriptionMaintenance,
    )

    async def token(*_args):
        return object()

    async def create_at_graph(self, **_kwargs):
        return "graph-new"

    async def delete_at_graph(self, **_kwargs):
        return True

    monkeypatch.setattr(
        sharepoint_subscription_worker, "get_token_for_subscription", token
    )
    monkeypatch.setattr(
        SharePointSubscriptionService, "_create_graph_subscription", create_at_graph
    )
    monkeypatch.setattr(
        SharePointSubscriptionService, "_delete_graph_subscription", delete_at_graph
    )
    async with db_container() as container:
        personal = await _source(container)
        session = container.session()
        connection_id = await session.scalar(
            sa.select(IntegrationKnowledgeDB.user_integration_id).where(
                IntegrationKnowledgeDB.id == personal
            )
        )
        subscription = SubscriptionDB(
            user_integration_id=connection_id,
            site_id="site-1",
            subscription_id="graph-removed",
            drive_id="drive-1",
            expires_at=datetime.now(timezone.utc) + timedelta(days=10),
        )
        session.add(subscription)
        await session.flush()
        subscription_id = subscription.id
        await session.execute(
            sa.update(IntegrationKnowledgeDB)
            .where(IntegrationKnowledgeDB.id == personal)
            .values(sharepoint_subscription_id=subscription_id)
        )
    try:
        await sharepoint_subscription_worker.maintain_subscriptions(
            [SubscriptionMaintenance(subscription_id, "subscriptionRemoved")]
        )
        await dispatches.wait_for(1)
    finally:
        await redis_client.delete(sync_queued_key(str(personal)))

    async with db_container() as container:
        graph_id = await container.session().scalar(
            sa.select(SubscriptionDB.subscription_id).where(
                SubscriptionDB.id == subscription_id
            )
        )
    assert graph_id == "graph-new"
    assert dispatches.calls == [("sync_sharepoint_delta", personal)]


@pytest.mark.parametrize(
    ("failed_hours_ago", "succeeded_hours_ago", "candidate"),
    [
        pytest.param(1, None, False, id="never-signed-in"),
        pytest.param(1, 2, False, id="failed-since"),
        pytest.param(2, 1, True, id="signed-in-since"),
        pytest.param(None, 1, True, id="healthy"),
    ],
)
async def test_sources_of_an_org_app_whose_sign_in_fails_are_skipped(
    db_container, failed_hours_ago, succeeded_hours_ago, candidate
):
    """A sync would fail the same way; the next successful sign-in elsewhere
    brings them back."""
    now = datetime.now(timezone.utc)
    async with db_container() as container:
        app_id = await _tenant_app(
            container,
            active=True,
            failed_at=now - timedelta(hours=failed_hours_ago)
            if failed_hours_ago
            else None,
            succeeded_at=now - timedelta(hours=succeeded_hours_ago)
            if succeeded_hours_ago
            else None,
        )
        organization = await _source(
            container, auth_type="tenant_app", tenant_app_id=app_id
        )

        candidates = await _candidate_ids(container)

    assert (organization in candidates) is candidate


async def _catch_up_now() -> dict[str, int]:
    async with sessionmanager.session() as session:
        container = Container(session=providers.Object(session))
        return await container.sharepoint_webhook_service().queue_catch_up_syncs(
            stale_before=datetime.now(timezone.utc) - timedelta(hours=6),
            limit=25,
            window_seconds=6 * 3600,
        )


async def _personal_sync_source(c, *, has_cursor: bool = False) -> tuple[UUID, UUID]:
    source_id = await _source(c)
    source = await c.session().get(IntegrationKnowledgeDB, source_id)
    if not has_cursor:
        source.delta_token = None
        source.last_synced_at = None
        source.last_sync_attempted_at = None
    token_id = await c.session().scalar(
        sa.select(OauthTokenDB.id).where(
            OauthTokenDB.user_integration_id == source.user_integration_id
        )
    )
    assert token_id is not None
    return source_id, token_id


@pytest.mark.parametrize(
    "expired", [False, True], ids=["first-import", "expired-delta"]
)
async def test_failed_baseline_recovers_without_a_notification(
    db_container, app, dispatches, monkeypatch, expired
):
    graph = mock_graph_client(MagicMock())
    graph.initialize_delta_token.side_effect = http_error(503, "unavailable")
    graph.get_delta_changes.side_effect = DeltaTokenExpiredException()
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    async with db_container() as c:
        source_id, token_id = await _personal_sync_source(c, has_cursor=expired)
    async with db_container() as c:
        service = c.sharepoint_content_service()
        run = service.process_delta_changes if expired else service.pull_content
        with pytest.raises(DeltaBaselineUnavailable):
            await run(
                token_id=token_id, integration_knowledge_id=source_id, site_id="site-1"
            )
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert source.delta_token is None
        assert source.last_sync_status == "error"
        assert bool(source.last_synced_at) == expired
    assert (await _catch_up_now())["queued"] == 0
    graph.initialize_delta_token.side_effect = None
    with freeze_time(
        datetime.now(timezone.utc) + timedelta(hours=2), real_asyncio=True
    ):
        assert (await _catch_up_now())["retries"] == 1
        await dispatches.wait_for(1)
        assert (await _catch_up_now())["queued"] == 0
    assert dispatches.calls == [("pull_sharepoint_content", source_id)]
    job_id, params = dispatches.deliveries[0]
    with freeze_time(
        datetime.now(timezone.utc) + timedelta(hours=2), real_asyncio=True
    ):
        assert await pull_sharepoint_content({"job_id": str(job_id)}, params)
    async with db_container() as c:
        recovered = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert recovered.delta_token == "delta-token"
        assert recovered.last_sync_status == "success"
        assert recovered.full_sync_retry_at is None
        assert recovered.full_sync_retry_count == 0


@pytest.mark.parametrize("path", ["notification", "missed-notifications", "follow-up"])
@pytest.mark.parametrize("phase", ["waiting", "due", "exhausted", "permanent"])
async def test_changes_cannot_start_a_full_sync_after_a_failure(
    db_container, redis_client, dispatches, path, phase
):
    """With catch-up enabled only the periodic run may claim a due retry."""
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.last_sync_status = "error"
        source.last_sync_attempted_at = STALE
        if phase in ("waiting", "due"):
            source.full_sync_retry_at = (
                datetime.now(timezone.utc) + timedelta(hours=5)
                if phase == "waiting"
                else STALE
            )
            source.full_sync_retry_count = 2
        if phase == "exhausted":
            source.full_sync_retry_count = 3
        await c.session().flush()
        assert await _queue_by_path(c, path, sid) == 0

    await redis_client.set(sync_pending_key(str(sid)), "1", ex=300)
    summary = await _catch_up_now()
    assert summary["markers"] == 0
    if phase == "due":
        assert summary["retries"] == 1
        await dispatches.wait_for(1)
        _, job = dispatches.deliveries[0]
        assert isinstance(job, SharePointSyncRetry)
        assert job.expected_retry_at == STALE
    else:
        assert summary["queued"] == 0
        assert not dispatches.calls


@pytest.mark.parametrize("path", ["notification", "missed-notifications"])
@pytest.mark.parametrize("phase", ["waiting", "due", "exhausted"])
async def test_notification_can_deliver_only_a_due_retry_when_catch_up_is_off(
    db_container, app, dispatches, retry_graph, monkeypatch, path, phase
):
    monkeypatch.setattr(get_settings(), "sharepoint_catch_up_after_hours", 0)
    due = (
        datetime.now(timezone.utc) + timedelta(hours=1) if phase == "waiting" else STALE
    )
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.last_sync_status = "error"
        source.full_sync_retry_at = None if phase == "exhausted" else due
        source.full_sync_retry_count = 3 if phase == "exhausted" else 1
        await c.session().flush()
        assert await _queue_by_path(c, path, sid) == int(phase == "due")
    if phase != "due":
        assert not dispatches.calls
        return
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    assert isinstance(params, SharePointSyncRetry)
    assert params.expected_retry_at == due
    assert await pull_sharepoint_content({"job_id": str(job_id)}, params)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.delta_token == "delta-token"
        assert source.full_sync_retry_at is None


@pytest.mark.parametrize("had_cursor", [False, True])
async def test_queued_change_rechecks_the_current_retry_under_the_lease(
    db_container, app, dispatches, retry_graph, had_cursor
):
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c, has_cursor=had_cursor)
        await c.session().flush()
        assert await _queue_by_path(c, "missed-notifications", sid) == 1
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    assert isinstance(params, SharepointContentTaskParam)
    scheduled = datetime.now(timezone.utc) + timedelta(hours=6)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.delta_token = None
        source.last_sync_status = "error"
        source.last_sync_attempted_at = STALE
        source.full_sync_retry_count = 2
        source.full_sync_retry_at = scheduled
    run = sync_sharepoint_delta if had_cursor else pull_sharepoint_content
    assert await run({"job_id": str(job_id)}, params)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.full_sync_retry_at == scheduled
        assert source.full_sync_retry_count == 2
        assert source.last_sync_attempted_at == STALE
    retry_graph.initialize_delta_token.assert_not_awaited()


async def test_busy_automatic_full_sync_only_leaves_a_change_marker(
    db_container,
    redis_client,
    app,
    dispatches,
):
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c)
        await c.session().flush()
        assert await _queue_by_path(c, "follow-up", sid) == 1
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    assert dispatches.calls == [("pull_sharepoint_content", sid)]
    await redis_client.set(sync_lock_key(str(sid)), "busy", ex=60)
    assert await pull_sharepoint_content({"job_id": str(job_id)}, params)
    assert await redis_client.exists(sync_pending_key(str(sid)))
    assert not await redis_client.exists(sync_pending_full_key(str(sid)))


async def test_manual_full_sync_after_exhaustion_and_ordinary_delta_after_failure(
    db_container, app, dispatches, redis_client, retry_graph
):
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.last_sync_status = "error"
        source.full_sync_retry_count = 3
    await redis_client.set(sync_pending_full_key(str(sid)), "1", ex=300)
    assert (await _catch_up_now())["markers"] == 1
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    assert await pull_sharepoint_content({"job_id": str(job_id)}, params)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.delta_token and source.full_sync_retry_count == 0
        source.last_sync_status = "error"
        await c.session().flush()
        assert await _queue_by_path(c, "follow-up", sid) == 1
    await dispatches.wait_for(2)
    assert dispatches.calls[-1] == ("sync_sharepoint_delta", sid)


@pytest.mark.parametrize("incoming", ["notification", "manual"])
async def test_failed_retry_only_hands_off_manual_full_sync(
    db_container,
    dispatches,
    due_retry,
    retry_graph,
    redis_client,
    incoming,
    monkeypatch,
):
    # The worker commits the failed outcome before releasing its lease.
    # Await its real post-commit callbacks before counting persisted jobs.
    callbacks: set[asyncio.Task[None]] = set()
    monkeypatch.setattr(
        "eneo.integration.tasks.integration_task.after_outer_transaction",
        partial(after_outer_transaction, tasks=callbacks),
    )
    ctx, params, _ = due_retry
    sid = params.integration_knowledge_id
    async with db_container() as c:
        sub = await _subscribe(c, sid)

    async def fail(*args, **kwargs):
        if incoming == "notification":
            async with db_container() as c:
                assert (
                    await c.sharepoint_webhook_service().queue_syncs_for_subscription(
                        sub
                    )
                    == 0
                )
            assert await redis_client.exists(sync_pending_key(str(sid)))
        else:
            await redis_client.set(sync_pending_full_key(str(sid)), "1", ex=300)
        raise http_error(503, "upstream")

    retry_graph.initialize_delta_token.side_effect = fail
    assert not await pull_sharepoint_content(ctx, params)
    async with asyncio.timeout(5):
        await asyncio.gather(*callbacks)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.full_sync_retry_count == 2
        assert source.full_sync_retry_at > datetime.now(timezone.utc) + timedelta(
            hours=5
        )
        queued = await c.session().scalar(
            sa.select(sa.func.count()).select_from(Jobs).where(Jobs.status == "queued")
        )
    if incoming == "manual":
        assert queued == 1
        await dispatches.wait_for(2)
        jid, follow_up = dispatches.deliveries[1]
        retry_graph.initialize_delta_token.side_effect = None
        assert await pull_sharepoint_content({"job_id": str(jid)}, follow_up)
        assert retry_graph.initialize_delta_token.await_count == 2
    else:
        assert queued == 0
        assert retry_graph.initialize_delta_token.await_count == 1


@pytest.fixture
async def due_retry(db_container, dispatches, app):
    async with db_container() as c:
        source_id, token_id = await _personal_sync_source(c)
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        source.last_sync_status = "error"
        source.last_sync_attempted_at = STALE
        source.full_sync_retry_count = 1
        source.full_sync_retry_at = STALE
    assert (await _catch_up_now())["retries"] == 1
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    assert isinstance(params, SharePointSyncRetry)
    return {"job_id": str(job_id)}, params, token_id


@pytest.fixture
def retry_graph(monkeypatch):
    graph = mock_graph_client(MagicMock())
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    return graph


@pytest.mark.parametrize(
    "event",
    ["inactive", "disconnected", "suspended", "recovered", "rescheduled", "rotated"],
)
async def test_retry_uses_the_current_binding_and_schedule(
    db_container, due_retry, retry_graph, event
):
    ctx, params, old_token_id = due_retry
    source_id = params.integration_knowledge_id
    async with db_container() as c:
        session = c.session()
        source = await session.get(IntegrationKnowledgeDB, source_id)
        if event == "inactive":
            (await session.get(Users, params.user_id)).state = "inactive"
        elif event == "suspended":
            (await session.get(Tenants, source.tenant_id)).state = "suspended"
        elif event == "disconnected":
            (await session.get(UserIntegrationDB, params.id)).authenticated = False
        elif event == "rescheduled":
            source.full_sync_retry_at = datetime.now(timezone.utc) + timedelta(hours=6)
            source.full_sync_retry_count = 2
        elif event == "rotated":
            await session.execute(
                sa.delete(OauthTokenDB).where(OauthTokenDB.id == old_token_id)
            )
            session.add(
                OauthTokenDB(
                    access_token="replacement",
                    token_type="sharepoint",
                    refresh_token="replacement",
                    resources={},
                    user_integration_id=params.id,
                )
            )
        else:
            await c.sharepoint_content_service().pull_content(
                token_id=old_token_id,
                integration_knowledge_id=source_id,
                site_id="site-1",
            )
            assert retry_graph.get_drive_root_children.await_count > 0
            retry_graph.reset_mock()

    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        before = (
            source.last_sync_attempted_at,
            source.last_sync_status,
            source.delta_token,
            source.full_sync_retry_at,
            source.full_sync_retry_count,
        )
    assert await pull_sharepoint_content(ctx, params)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        if event == "rotated":
            assert source.last_sync_status == "success"
            assert source.delta_token == "delta-token"
            assert source.full_sync_retry_at is None
            return
        retry_graph.get_drive_root_children.assert_not_awaited()
        retry_graph.initialize_delta_token.assert_not_awaited()
        assert (
            source.last_sync_attempted_at,
            source.last_sync_status,
            source.delta_token,
            source.full_sync_retry_at,
            source.full_sync_retry_count,
        ) == before


async def test_an_org_retry_is_skipped_when_the_app_is_disabled(
    db_container, app, dispatches, retry_graph
):
    async with db_container() as c:
        app_id = await _tenant_app(c, active=True)
        source_id = await _source(c, auth_type="tenant_app", tenant_app_id=app_id)
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        source.delta_token = None
        source.full_sync_retry_at = STALE
        source.full_sync_retry_count = 1
    assert (await _catch_up_now())["retries"] == 1
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    async with db_container() as c:
        (await c.session().get(TenantSharePointApp, app_id)).is_active = False
    assert await pull_sharepoint_content({"job_id": str(job_id)}, params)
    retry_graph.initialize_delta_token.assert_not_awaited()
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert source.full_sync_retry_at == STALE


async def test_obsolete_retry_hands_a_waiting_full_sync_to_the_next_worker(
    db_container, redis_client, due_retry, dispatches, retry_graph
):
    ctx, params, _ = due_retry
    source_id = params.integration_knowledge_id
    marker = sync_pending_full_key(str(source_id))
    # A newer pass supersedes this retry, then another full sync is requested.
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        source.full_sync_retry_at = None
        source.full_sync_retry_count = 0
        source.delta_token = "newer"
    await redis_client.set(marker, "1", ex=60)
    assert await pull_sharepoint_content(ctx, params)
    retry_graph.get_drive_root_children.assert_not_awaited()
    await dispatches.wait_for(2)
    assert dispatches.calls[-1] == ("pull_sharepoint_content", source_id)
    job_id, manual = dispatches.deliveries[1]
    assert isinstance(manual, SharepointContentTaskParam)
    assert await pull_sharepoint_content({"job_id": str(job_id)}, manual)
    assert retry_graph.get_drive_root_children.await_count > 0
    assert not await redis_client.exists(marker, sync_queued_key(str(source_id)))
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert source.last_sync_status == "success"
        assert source.delta_token == "newer"


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("change", ["inactive", "disconnected", "suspended"])
async def test_background_sync_cannot_use_an_invalidated_connection(
    db_container, app, dispatches, retry_graph, change, full
):
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c, has_cursor=True)
    async with db_container() as c:
        await c.sharepoint_webhook_service().queue_sync_for_knowledge(sid, full=full)
    await dispatches.wait_for(1)
    job_id, params = dispatches.deliveries[0]
    async with db_container() as c:
        if change == "inactive":
            (await c.session().get(Users, params.user_id)).state = "inactive"
        elif change == "suspended":
            (await c.session().get(Tenants, c.user().tenant_id)).state = "suspended"
        else:
            (await c.session().get(UserIntegrationDB, params.id)).authenticated = False
    work = pull_sharepoint_content if full else sync_sharepoint_delta
    assert not await work({"job_id": str(job_id)}, params)
    retry_graph.get_drive_root_children.assert_not_awaited()
    retry_graph.get_delta_changes.assert_not_awaited()
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.delta_token == "token"
        assert source.last_sync_attempted_at == STALE


@pytest.mark.parametrize(
    "change", ["personal", "rescheduled", "recovered", "disconnected", "replaced"]
)
async def test_retry_handoff_rechecks_the_source_after_releasing_the_lease(
    db_container, redis_client, dispatches, change
):
    async with db_container() as c:
        app_id = await _tenant_app(c, active=True)
        if change == "personal":
            sid, _ = await _personal_sync_source(c)
        else:
            sid = await _source(c, auth_type="tenant_app", tenant_app_id=app_id)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.delta_token = None
        source.last_sync_status = "error"
        source.full_sync_retry_at = STALE
        source.full_sync_retry_count = 1
        request = SharePointSyncRetry(
            id=source.user_integration_id,
            integration_knowledge_id=sid,
            user_id=uuid4(),
            expected_retry_at=STALE,
        )
        if change == "rescheduled":
            # Even a new deadline which is already due is a different attempt.
            source.full_sync_retry_at = STALE + timedelta(hours=1)
        elif change == "recovered":
            source.delta_token = "newer"
        elif change == "disconnected":
            (await c.session().get(UserIntegrationDB, request.id)).authenticated = False
        elif change == "replaced":
            other = await _source(c, auth_type="tenant_app", tenant_app_id=app_id)
            replacement = await c.session().get(IntegrationKnowledgeDB, other)
            source.user_integration_id = replacement.user_integration_id

    async with db_container() as c:
        assert await c.sharepoint_webhook_service().requeue_org_retry(request) is None
        assert (
            await c.session().scalar(sa.select(sa.func.count()).select_from(Jobs)) == 0
        )
    assert not await redis_client.exists(sync_queued_key(str(sid)))
    assert not dispatches.calls


async def test_refused_sign_in_cannot_requeue_a_deferred_retry(
    db_container, app, dispatches, redis_client, retry_graph, monkeypatch
):
    """A skipped retry must not turn its own pending notification into a loop."""
    monkeypatch.setattr(get_settings(), "sharepoint_catch_up_after_hours", 0)
    async with db_container() as c:
        app_id = await _tenant_app(c, active=True)
        sid = await _source(c, auth_type="tenant_app", tenant_app_id=app_id)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.delta_token = None
        source.full_sync_retry_at = STALE
        source.full_sync_retry_count = 1
        await c.session().flush()
        assert await _queue_by_path(c, "notification", sid) == 1
    await dispatches.wait_for(1)
    job_id, retry = dispatches.deliveries[0]
    assert isinstance(retry, SharePointSyncRetry)
    async with db_container() as c:
        tenant_app = await c.session().get(TenantSharePointApp, app_id)
        tenant_app.last_auth_error_at = datetime.now(timezone.utc)
    assert await pull_sharepoint_content({"job_id": str(job_id)}, retry)
    retry_graph.initialize_delta_token.assert_not_awaited()
    assert not await redis_client.exists(sync_pending_retry_key(sid, retry.id, STALE))
    assert await redis_client.exists(sync_pending_key(str(sid)))
    async with db_container() as c:
        assert await _queue_by_path(c, "follow-up", sid) == 0
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert (source.full_sync_retry_at, source.full_sync_retry_count) == (STALE, 1)
        assert (
            await c.session().scalar(sa.select(sa.func.count()).select_from(Jobs)) == 1
        )


async def _redeliver_after_busy_lease(
    db_container, redis_client, dispatches: _Dispatches, retry_graph
) -> UUID:
    """Run the latest retry under contention, then deliver the holder's follow-up."""
    count = len(dispatches.deliveries)
    job_id, retry = dispatches.deliveries[-1]
    assert isinstance(retry, SharePointSyncRetry)
    sid = retry.integration_knowledge_id
    await redis_client.set(sync_lock_key(str(sid)), "busy-again", ex=60)
    assert await pull_sharepoint_content({"job_id": str(job_id)}, retry)
    retry_graph.initialize_delta_token.assert_not_awaited()
    assert await redis_client.exists(sync_pending_key(str(sid)))
    await redis_client.delete(sync_lock_key(str(sid)))
    async with db_container() as c:
        assert await _queue_by_path(c, "follow-up", sid) == 1
    await dispatches.wait_for(count + 1)
    next_id, successor = dispatches.deliveries[count]
    assert successor == retry
    return next_id


@pytest.mark.parametrize(
    "event", ["duplicate", "early", "rescheduled", "reconnected", "manual", "rollback"]
)
async def test_deferred_notification_is_bound_to_the_due_attempt(
    db_container, app, redis_client, dispatches, retry_graph, monkeypatch, event
):
    """Only the same connection and deadline can use a deferred notification."""
    monkeypatch.setattr(get_settings(), "sharepoint_catch_up_after_hours", 0)
    due = datetime.now(timezone.utc) + timedelta(hours=1) if event == "early" else STALE
    async with db_container() as c:
        sid, _ = await _personal_sync_source(c)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        source.last_sync_status = "error"
        source.full_sync_retry_at = due
        source.full_sync_retry_count = 1
        subscription = await _subscribe(c, sid)

    await redis_client.set(sync_lock_key(str(sid)), "busy", ex=60)
    async with db_container() as c:
        service = c.sharepoint_webhook_service()
        assert await service.queue_syncs_for_subscription(subscription) == 0
        if event == "duplicate":
            assert await service.queue_syncs_for_subscription(subscription) == 0
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        if event == "rescheduled":
            source.full_sync_retry_at = STALE + timedelta(hours=1)
        elif event == "reconnected":
            other, _ = await _personal_sync_source(c)
            replacement = await c.session().get(IntegrationKnowledgeDB, other)
            source.user_integration_id = replacement.user_integration_id
    assert await redis_client.exists(sync_pending_key(str(sid)))
    assert not await redis_client.exists(sync_pending_full_key(str(sid)))
    await redis_client.delete(sync_lock_key(str(sid)))
    if event == "rollback":
        async with db_container() as c:
            assert await _queue_by_path(c, "follow-up", sid) == 1
            await c.session().rollback()
        async with asyncio.timeout(5):
            while await redis_client.exists(sync_queued_key(str(sid))):
                await asyncio.sleep(0.01)
        assert not dispatches.calls
    # Even the early notification's deadline has passed by release time.
    with freeze_time(
        datetime.now(timezone.utc) + timedelta(hours=2), real_asyncio=True
    ):
        async with db_container() as c:
            queued = await c.sharepoint_webhook_service().queue_sync_for_knowledge(
                sid, full=event == "manual"
            )
    if event not in ("duplicate", "manual", "rollback"):
        assert queued is None
        assert not dispatches.calls
        return
    assert queued is not None
    await dispatches.wait_for(1)
    assert len(dispatches.calls) == 1
    _, params = dispatches.deliveries[0]
    if event == "manual":
        assert isinstance(params, SharepointContentTaskParam)
        assert params.sync_trigger == "manual"
    else:
        assert isinstance(params, SharePointSyncRetry)
        assert params.expected_retry_at == due
        next_id = await _redeliver_after_busy_lease(
            db_container, redis_client, dispatches, retry_graph
        )
        assert await pull_sharepoint_content({"job_id": str(next_id)}, params)
        retry_graph.initialize_delta_token.assert_awaited_once()


async def _add_older_admin(c, admin_user) -> UUID:
    old_admin = uuid4()
    await c.session().execute(
        sa.insert(Users).values(
            id=old_admin,
            email="former@example.com",
            state="active",
            tenant_id=admin_user.tenant_id,
            created_at=STALE,
        )
    )
    await c.session().execute(
        sa.insert(users_roles_table),
        [{"user_id": old_admin, "role_id": role.id} for role in admin_user.roles],
    )
    return old_admin


def _owner(params) -> tuple[UUID | None, UUID | None]:
    return params.user_id, params.acting_space_id


async def _queued_for(db_container, job_id: UUID, params, person: UUID):
    """The same job in a person's name: an administrator's own full sync, or a
    job a release that synced as an administrator left in the queue."""
    async with db_container() as c:
        job = await c.session().get(Jobs, job_id)
        job.user_id, job.acting_space_id = person, None
    return params.model_copy(update={"user_id": person, "acting_space_id": None})


@pytest.mark.parametrize(
    "timing,state",
    [
        (timing, state)
        for timing in ("free", "leased", "queued")
        for state in ("due", "cursor", "future")
    ]
    + [("overtaken", "due")],
)
async def test_refused_full_sync_hands_a_notified_change_to_the_space(
    db_container,
    admin_user,
    app,
    dispatches,
    redis_client,
    retry_graph,
    monkeypatch,
    timing,
    state,
):
    """An administrator's full sync that is refused once they are no longer one
    must still pass a real change on, even with catch-up off."""
    monkeypatch.setattr(get_settings(), "sharepoint_catch_up_after_hours", 0)
    monkeypatch.setattr(
        TenantAppAuthService, "get_access_token", AsyncMock(return_value="access")
    )
    deadline = (
        STALE if state == "due" else datetime.now(timezone.utc) + timedelta(hours=1)
    )
    async with db_container() as c:
        configured = await _configure_app(c, "app-secret")
        sid = await _source(c, auth_type="tenant_app", tenant_app_id=configured.id)
        former_admin = await _add_older_admin(c, admin_user)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        space_id = source.space_id
        if state != "cursor":
            source.delta_token = None
            source.last_sync_status = "error"
            source.full_sync_retry_at = deadline
            source.full_sync_retry_count = 1
    async with db_container() as c:
        await c.sharepoint_webhook_service().queue_sync_for_knowledge(sid, full=True)
    await dispatches.wait_for(1)
    job_id, queued = dispatches.deliveries[0]
    assert _owner(queued) == (None, space_id)
    manual = await _queued_for(db_container, job_id, queued, former_admin)
    async with db_container() as c:
        await c.session().execute(
            sa.delete(users_roles_table).where(
                users_roles_table.c.user_id == former_admin
            )
        )

    async def notify():
        async with db_container() as c:
            assert bool(await redis_client.exists(sync_lock_key(str(sid)))) == (
                timing == "leased"
            )
            await _queue_by_path(c, "notification", sid)

    if timing == "queued":
        assert await redis_client.exists(sync_queued_key(str(sid)))
        await notify()
    elif timing == "overtaken":
        # A manual job submitted from the UI has no webhook queue reservation.
        # The notification gets a job, but the manual worker takes the lease first.
        await redis_client.delete(sync_queued_key(str(sid)))
        await notify()
        await dispatches.wait_for(2)

    # Deliver the notification or its queued job just before lease release.
    callbacks: set[asyncio.Task[None]] = set()

    def after_commit(session, *, on_commit, on_rollback):
        async def release():
            if timing == "leased":
                await notify()
            elif timing == "overtaken":
                retry_id, retry = dispatches.deliveries[1]
                assert isinstance(retry, SharePointSyncRetry)
                assert await redis_client.exists(sync_lock_key(str(sid)))
                assert await pull_sharepoint_content({"job_id": str(retry_id)}, retry)
            await on_commit()

        after_outer_transaction(
            session, on_commit=release, on_rollback=on_rollback, tasks=callbacks
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            "eneo.integration.tasks.integration_task.after_outer_transaction",
            after_commit,
        )
        assert not await pull_sharepoint_content({"job_id": str(job_id)}, manual)
        await asyncio.gather(*callbacks)
    if timing == "free":
        await notify()
    retry_graph.initialize_delta_token.assert_not_awaited()
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        if state != "cursor":
            assert (source.full_sync_retry_at, source.full_sync_retry_count) == (
                deadline,
                1,
            )
        queued = list(
            await c.session().scalars(
                sa.select(Jobs.task).where(
                    Jobs.status == "queued", Jobs.acting_space_id == space_id
                )
            )
        )
    if state == "future":
        assert not queued
        return
    assert queued == [
        "pull_sharepoint_content" if state == "due" else "sync_sharepoint_delta"
    ]
    await dispatches.wait_for(3 if timing == "overtaken" else 2)
    next_id, successor = dispatches.deliveries[-1]
    assert _owner(successor) == (None, space_id)
    if state == "due":
        assert isinstance(successor, SharePointSyncRetry)
        assert successor.expected_retry_at == deadline
        assert successor.id == manual.id
        marker = sync_pending_retry_key(sid, successor.id, deadline)
        assert await redis_client.exists(marker)
        assert await pull_sharepoint_content({"job_id": str(next_id)}, successor)
        retry_graph.initialize_delta_token.assert_awaited_once()
        assert not await redis_client.exists(marker, sync_pending_key(str(sid)))


@pytest.mark.parametrize(
    "path", ["manual-full", "pending-change", "notification", "first-change", "retry"]
)
@pytest.mark.parametrize(
    "change", ["inactive", "demoted", "no_admin", "deleted", "deleted_no_admin"]
)
async def test_an_org_sync_in_a_persons_name_is_handed_to_the_space(
    db_container,
    admin_user,
    app,
    dispatches,
    redis_client,
    retry_graph,
    monkeypatch,
    path,
    change,
):
    """The person loses access while a single change waits in the queue. The
    space takes it over, whether or not any administrator is left."""
    if path == "retry":
        monkeypatch.setattr(get_settings(), "sharepoint_catch_up_after_hours", 0)
    token = AsyncMock(return_value="access")
    monkeypatch.setattr(TenantAppAuthService, "get_access_token", token)
    retry_graph.get_delta_changes.return_value = ([], "delta-after-handoff")
    async with db_container() as c:
        configured = await _configure_app(c, "app-secret")
        sid = await _source(c, auth_type="tenant_app", tenant_app_id=configured.id)
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        space_id = source.space_id
        if path in ("first-change", "retry"):
            source.delta_token = None
            if path == "retry":
                source.last_sync_status = "error"
                source.full_sync_retry_at = STALE
                source.full_sync_retry_count = 1
        person = await _add_older_admin(c, admin_user)
    full = path == "manual-full"
    marker = (sync_pending_full_key if full else sync_pending_key)(str(sid))
    async with db_container() as c:
        if path in ("manual-full", "pending-change"):
            await redis_client.set(marker, "1", ex=60)
            await c.sharepoint_webhook_service().queue_sync_for_knowledge(
                sid, full=full
            )
        else:
            assert await _queue_by_path(c, "notification", sid) == 1
            # A due notification remains pending even with a free lease.
            # It must never request an unconditional manual sync.
            assert bool(await redis_client.exists(marker)) == (path == "retry")
            assert not await redis_client.exists(sync_pending_full_key(str(sid)))
    await dispatches.wait_for(1)
    job_id, queued = dispatches.deliveries[0]
    assert _owner(queued) == (None, space_id)
    first = await _queued_for(db_container, job_id, queued, person)
    async with db_container() as c:
        if change == "demoted":
            await c.session().execute(
                sa.delete(users_roles_table).where(
                    users_roles_table.c.user_id == person
                )
            )
        elif change.startswith("deleted"):
            await c.user_repo().soft_delete(person)
        else:
            (await c.session().get(Users, person)).state = "inactive"
        if change.endswith("no_admin"):
            (await c.session().get(Users, admin_user.id)).state = "inactive"

    run_full = path in ("manual-full", "first-change", "retry")
    run = pull_sharepoint_content if run_full else sync_sharepoint_delta
    assert not await run({"job_id": str(job_id)}, first)
    token.assert_not_awaited()
    assert await redis_client.exists(marker)
    async with db_container() as c:
        assert (await c.session().get(Jobs, job_id)).status == "failed"
        if path == "retry":
            source = await c.session().get(IntegrationKnowledgeDB, sid)
            assert source.full_sync_retry_at == STALE
            assert source.full_sync_retry_count == 1
            assert not await redis_client.exists(sync_pending_full_key(str(sid)))

    await dispatches.wait_for(2)
    job_id, next_job = dispatches.deliveries[1]
    assert _owner(next_job) == (None, space_id)
    if path == "retry":
        assert isinstance(next_job, SharePointSyncRetry)
        assert next_job.expected_retry_at == STALE
        assert next_job.id == first.id
    elif not full:
        assert isinstance(next_job, SharepointContentTaskParam)
        assert next_job.sync_trigger == "webhook"
    # An obsolete delivery may not clear the successor’s reservation.
    assert not await run({"job_id": str(dispatches.deliveries[0][0])}, first)
    assert await redis_client.exists(sync_queued_key(str(sid)))
    assert (
        dispatches.calls
        == [("pull_sharepoint_content" if run_full else "sync_sharepoint_delta", sid)]
        * 2
    )
    if path == "retry":
        # The handover need not be the last contention. A different worker can
        # still take the lease before the successor starts.
        job_id = await _redeliver_after_busy_lease(
            db_container, redis_client, dispatches, retry_graph
        )
    assert await run({"job_id": str(job_id)}, next_job)
    assert not await redis_client.exists(marker, sync_queued_key(str(sid)))
    if path == "retry":
        retry_graph.initialize_delta_token.assert_awaited_once()
        assert not await redis_client.exists(
            sync_pending_retry_key(sid, first.id, STALE)
        )
    if run_full:
        assert retry_graph.get_drive_root_children.await_count
    else:
        retry_graph.get_delta_changes.assert_awaited_once()
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.last_sync_status == "success"
        if run_full:
            assert source.delta_token == ("token" if full else "delta-token")
            assert source.full_sync_retry_at is None
            assert source.full_sync_retry_count == 0
        else:
            assert source.delta_token == "delta-after-handoff"
        assert (await c.session().get(Jobs, job_id)).status == "complete"


async def test_an_org_sync_cannot_run_as_another_space(
    db_container, app, dispatches, retry_graph, monkeypatch
):
    """A space syncs only the sources that are in it."""
    token = AsyncMock(return_value="access")
    monkeypatch.setattr(TenantAppAuthService, "get_access_token", token)
    async with db_container() as c:
        configured = await _configure_app(c, "app-secret")
        sid = await _source(c, auth_type="tenant_app", tenant_app_id=configured.id)
        tenant_id = c.user().tenant_id
        org_space_id = await c.session().scalar(
            sa.select(Spaces.id).where(
                Spaces.tenant_id == tenant_id,
                Spaces.user_id.is_(None),
                Spaces.tenant_space_id.is_(None),
            )
        )
        other = Spaces(
            name=f"catch-up-other-{uuid4()}",
            tenant_id=tenant_id,
            tenant_space_id=org_space_id,
        )
        c.session().add(other)
        await c.session().flush()
        other_id = other.id
        await c.sharepoint_webhook_service().queue_sync_for_knowledge(sid, full=True)
    await dispatches.wait_for(1)
    job_id, queued = dispatches.deliveries[0]
    async with db_container() as c:
        (await c.session().get(Jobs, job_id)).acting_space_id = other_id

    stray = queued.model_copy(update={"acting_space_id": other_id})
    assert not await pull_sharepoint_content({"job_id": str(job_id)}, stray)

    token.assert_not_awaited()
    retry_graph.get_drive_root_children.assert_not_awaited()
    async with db_container() as c:
        assert (await c.session().get(Jobs, job_id)).status == "failed"
        source = await c.session().get(IntegrationKnowledgeDB, sid)
        assert source.last_synced_at == STALE


@pytest.mark.parametrize("manual_request", [True, False])
async def test_busy_retry_does_not_change_a_manual_request(
    db_container, due_retry, manual_request, redis_client
):
    ctx, params, _ = due_retry
    source_id = str(params.integration_knowledge_id)
    redis = redis_client
    try:
        await redis.set(sync_lock_key(source_id), "busy", ex=60)
        if manual_request:
            await redis.set(sync_pending_full_key(source_id), "manual", ex=60)
        assert await pull_sharepoint_content(ctx, params)
        assert not await redis.exists(sync_queued_key(source_id))
        assert await redis.exists(sync_pending_full_key(source_id)) == int(
            manual_request
        )
        async with db_container() as c:
            source = await c.session().get(
                IntegrationKnowledgeDB, params.integration_knowledge_id
            )
            assert source.full_sync_retry_at == STALE
    finally:
        await redis.delete(sync_lock_key(source_id), sync_pending_full_key(source_id))


async def test_disabled_provider_stops_scheduled_attempts_until_manual_recovery(
    db_container,
    redis_client,
    due_retry,
    retry_graph,
    dispatches,
):
    ctx, params, _ = due_retry
    source_id = params.integration_knowledge_id
    async with db_container() as c:
        session = c.session()
        source = await session.get(IntegrationKnowledgeDB, source_id)
        provider = ModelProviders(
            tenant_id=source.tenant_id,
            name="offline",
            provider_type="openai",
            credentials={},
            is_active=False,
        )
        session.add(provider)
        await session.flush()
        provider_id = provider.id
        model = await session.get(EmbeddingModels, source.embedding_model_id)
        model.provider_id = provider_id
        model.tenant_id = source.tenant_id

    assert not await pull_sharepoint_content(ctx, params)
    retry_graph.initialize_delta_token.assert_not_awaited()
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert source.last_sync_status == "error"
        assert "provider" in source.last_sync_error
        assert source.last_sync_attempted_at > STALE
        assert source.full_sync_retry_at is None
        assert source.full_sync_retry_count == 0
        assert (await c.session().get(Jobs, ctx["job_id"])).status == "failed"

    # No new jobs even after Redis forgets the queue slot and cooldown.
    await redis_client.delete(
        sync_queued_key(str(source_id)), sync_catch_up_marker_key(str(source_id))
    )
    assert (await _catch_up_now())["queued"] == 0
    async with db_container() as c:
        (await c.session().get(ModelProviders, provider_id)).is_active = True
        await c.sharepoint_webhook_service().queue_sync_for_knowledge(
            source_id, full=True
        )
    await dispatches.wait_for(2)
    job_id, manual = dispatches.deliveries[1]
    assert await pull_sharepoint_content({"job_id": str(job_id)}, manual)
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert source.last_sync_status == "success"
        assert source.last_sync_error is None
        assert source.delta_token == "delta-token"


@pytest.mark.parametrize("failure_at", ["preparation", "sign-in", "graph"])
async def test_a_transient_failure_spends_one_retry_and_writes_one_log(
    db_container,
    due_retry,
    retry_graph,
    monkeypatch,
    failure_at,
):
    ctx, params, _ = due_retry
    if failure_at == "preparation":

        async def unavailable(*args):
            raise TimeoutError("provider temporarily unreachable")

        monkeypatch.setattr(
            "eneo.integration.tasks.integration_task._validate_embedding_provider",
            unavailable,
        )
    elif failure_at == "sign-in":

        async def disconnected(*args, **kwargs):
            raise httpx.ConnectError("Connection refused") from ConnectionRefusedError()

        monkeypatch.setattr(SharePointContentService, "_graph_access", disconnected)
    else:
        retry_graph.initialize_delta_token.side_effect = http_error(503, "unavailable")
    assert not await pull_sharepoint_content(ctx, params)
    async with db_container() as c:
        source = await c.session().get(
            IntegrationKnowledgeDB, params.integration_knowledge_id
        )
        log = (
            await c.session().scalars(
                sa.select(SyncLog).where(SyncLog.integration_knowledge_id == source.id)
            )
        ).one()
        assert log.status == "error"
        assert log.sync_metadata["trigger"] == "retry"
        assert log.started_at == source.last_sync_attempted_at
        assert source.last_sync_status == "error"
        assert source.full_sync_retry_count == 2
        assert source.full_sync_retry_at == log.completed_at + timedelta(hours=6)


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_a_permanent_refusal_stops_a_pending_retry_and_leaves_old_imports_alone(
    db_container, dispatches, monkeypatch, status
):
    graph = mock_graph_client(MagicMock())
    graph.initialize_delta_token.side_effect = http_error(status, "refused")
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    async with db_container() as c:
        await _personal_sync_source(c)  # A pre-existing, untouched 'never' row.
        source_id, token_id = await _personal_sync_source(c)
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        source.full_sync_retry_at = STALE
        source.full_sync_retry_count = 1
    async with db_container() as c:
        with pytest.raises(DeltaBaselineUnavailable):
            await c.sharepoint_content_service().pull_content(
                token_id=token_id, integration_knowledge_id=source_id, site_id="site-1"
            )
    async with db_container() as c:
        source = await c.session().get(IntegrationKnowledgeDB, source_id)
        assert source.last_sync_status == "error"
        assert source.full_sync_retry_at is None
        assert source.full_sync_retry_count == 0
    with freeze_time(datetime.now(timezone.utc) + timedelta(days=7), real_asyncio=True):
        assert (await _catch_up_now())["queued"] == 0
    assert not dispatches.calls


async def test_repeated_temporary_failures_back_off_then_stop(
    db_container, dispatches, monkeypatch
):
    graph = mock_graph_client(MagicMock())
    graph.get_drive_root_children.side_effect = http_error(429, "throttled")
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    async with db_container() as c:
        source_id, token_id = await _personal_sync_source(c)
    for count, hours in enumerate((1, 6, 24, None), start=1):
        before = datetime.now(timezone.utc)
        async with db_container() as c:
            with pytest.raises(ClientResponseError):
                await c.sharepoint_content_service().pull_content(
                    token_id=token_id,
                    integration_knowledge_id=source_id,
                    site_id="site-1",
                )
        async with db_container() as c:
            source = await c.session().get(IntegrationKnowledgeDB, source_id)
            assert source.last_sync_status == "error"
            assert source.delta_token is None
            assert source.full_sync_retry_count == min(count, 3)
            if hours is None:
                assert source.full_sync_retry_at is None
            else:
                scheduled_from = source.full_sync_retry_at - timedelta(hours=hours)
                assert before <= scheduled_from <= datetime.now(timezone.utc)
    with freeze_time(datetime.now(timezone.utc) + timedelta(days=7), real_asyncio=True):
        assert (await _catch_up_now())["queued"] == 0
    assert not dispatches.calls
