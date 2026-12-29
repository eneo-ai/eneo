import asyncio
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from arq.worker import create_worker

from eneo.completion_models.application.completion_model_usage_service import (
    CompletionModelUsageService,
)
from eneo.database.database import sessionmanager
from eneo.database.tables.ai_models_table import CompletionModelUsageStats
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.job_table import Jobs
from eneo.database.tables.users_table import Users
from eneo.jobs.job_manager import JobManager
from eneo.jobs.job_models import Job, Task
from eneo.jobs.task_models import UpdateUsageStatsTaskParams
from eneo.main.container.container import Container
from eneo.main.models import Status
from eneo.worker.arq import WorkerSettings
from eneo.worker.usage_stats_tasks import recalculate_all_tenants_usage_stats
from tests.integration.fixtures.locks import settle, waits_for


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_nightly_job_counts_a_tenant_whose_oldest_account_is_the_system_account(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4", provider="openai")
        model_id = model.id
        space = await space_factory(session, "Space")
        await assistant_factory(session, "Assistant", model_id, space_id=space.id)
        system_user_id = (
            await container.user_repo().get_or_create_system_user_id_for_tenant(
                admin_user.tenant_id
            )
        )
        for year, user_id in ((2021, system_user_id), (2022, admin_user.id)):
            await session.execute(
                sa.update(Users)
                .where(Users.id == user_id)
                .values(created_at=datetime(year, 1, 1, tzinfo=timezone.utc))
            )

    await recalculate_all_tenants_usage_stats(Container())

    async with sessionmanager.session() as session, session.begin():
        stats = await session.scalar(
            sa.select(CompletionModelUsageStats).where(
                CompletionModelUsageStats.tenant_id == admin_user.tenant_id,
                CompletionModelUsageStats.model_id == model_id,
            )
        )
        assert stats is not None
        assert stats.assistants_count == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_active_tenant_with_only_the_system_account_can_recalculate(
    db_container, tenant_factory, completion_model_factory, client, super_admin_token
):
    async with db_container() as container:
        session = container.session()
        tenant = await tenant_factory(session)
        tenant_id = tenant.id
        await container.user_repo().get_or_create_system_user_id_for_tenant(tenant_id)
        model = await completion_model_factory(session, "gpt-4", tenant_id=tenant_id)
        model_id = model.id

    response = await client.post(
        f"/api/v1/sysadmin/tenants/{tenant_id}/usage-stats/recalculate",
        headers={"X-API-Key": super_admin_token},
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] is True
    async with sessionmanager.session() as session, session.begin():
        stats = await session.scalar(
            sa.select(CompletionModelUsageStats).where(
                CompletionModelUsageStats.tenant_id == tenant_id,
                CompletionModelUsageStats.model_id == model_id,
            )
        )
        assert stats is not None
        assert stats.total_usage == 0


async def _run_partial_usage_job(db_container, user_id, tenant_id):
    """Run the registered ARQ wrapper and observe the committed job from a new session."""
    async with db_container() as container:
        job = await container.job_repo().add_job(
            Job(
                user_id=user_id,
                task=Task.UPDATE_MODEL_USAGE_STATS,
                status=Status.QUEUED,
            )
        )
    manager = JobManager()
    await manager.init()
    try:
        worker = create_worker(
            WorkerSettings,
            redis_pool=manager._redis,
            handle_signals=False,
            max_jobs=1,
        )
        params = UpdateUsageStatsTaskParams(
            tenant_id=tenant_id, user_id=user_id, full_recalc=True
        )
        await manager.enqueue(job.task, job.id, params)
        await worker.start_jobs([str(job.id).encode()])
        await worker.tasks[str(job.id)]
        assert worker.jobs_failed == 1
        assert worker.jobs_complete == 0
    finally:
        await manager.close()
    async with db_container() as observer:
        stored = await observer.session().get(Jobs, job.id)
        assert stored is not None and stored.status == Status.FAILED


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["tenant", "sweep", "worker"])
async def test_failed_model_preserves_old_counts_and_next_model_commits(
    db_container,
    completion_model_factory,
    assistant_factory,
    space_factory,
    client,
    super_admin_token,
    admin_user,
    monkeypatch,
    entrypoint,
):
    tenant_id = admin_user.tenant_id
    async with db_container() as container:
        session = container.session()
        models = [
            await completion_model_factory(session, name)
            for name in ("gpt-4", "gpt-4o")
        ]
        first, second = sorted(model.id for model in models)
        space = await space_factory(session, "Counted assistants")
        await assistant_factory(session, "First", first, space_id=space.id)
        await assistant_factory(session, "Second", second, space_id=space.id)
        await container.completion_model_usage_service().update_usage_stats_incremental(
            tenant_id, first
        )

    count = CompletionModelUsageService._update_stats_counts

    async def fail_after_reset(self, stats, model_id, tenant_id):
        if model_id == first:
            # A real database failure poisons the transaction until rollback.
            await self.session.execute(sa.text("SELECT 1 / 0"))
        await count(self, stats, model_id, tenant_id)

    monkeypatch.setattr(
        CompletionModelUsageService, "_update_stats_counts", fail_after_reset
    )
    if entrypoint == "worker":
        await _run_partial_usage_job(db_container, admin_user.id, tenant_id)
    else:
        path = (
            "system/usage-stats/recalculate-all"
            if entrypoint == "sweep"
            else f"tenants/{tenant_id}/usage-stats/recalculate"
        )
        response = await client.post(
            f"/api/v1/sysadmin/{path}", headers={"X-API-Key": super_admin_token}
        )
        assert response.status_code == 200, response.text
        assert response.json()["success"] is False
    async with sessionmanager.session() as session, session.begin():
        result = await session.execute(
            sa.select(
                CompletionModelUsageStats.model_id,
                CompletionModelUsageStats.assistants_count,
            ).where(CompletionModelUsageStats.model_id.in_([first, second]))
        )
        assert dict(result.all()) == {first: 1, second: 1}


async def _assistant_counts(*model_ids) -> dict:
    """The committed count per model, read in a session of its own."""
    async with sessionmanager.session() as session, session.begin():
        result = await session.execute(
            sa.select(
                CompletionModelUsageStats.model_id,
                CompletionModelUsageStats.assistants_count,
            ).where(CompletionModelUsageStats.model_id.in_(model_ids))
        )
        return dict(result.all())


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("small", [True, False], ids=["small", "above-threshold"])
async def test_migration_survives_statistics_failure_and_requests_manual_recalculation(
    db_container,
    completion_model_factory,
    assistant_factory,
    space_factory,
    admin_user,
    monkeypatch,
    small,
):
    async with db_container() as container:
        session = container.session()
        source = (await completion_model_factory(session, "gpt-3.5-turbo")).id
        target = (await completion_model_factory(session, "gpt-4")).id
        space = await space_factory(session, "Space")
        assistant = await assistant_factory(
            session, "Assistant", source, space_id=space.id
        )
        assistant_id = assistant.id
        await container.completion_model_usage_service().recalculate_all_usage_stats(
            admin_user.tenant_id
        )

    # A small migration counts every model, a large one only its source.
    failing = target if small else source
    async with db_container() as container:
        service = container.completion_model_migration_service()
        monkeypatch.setattr(
            service.settings, "migration_auto_recalc_threshold", 30 if small else 0
        )
        count = service.usage_service._update_stats_counts
        failed = []

        async def fail_one_model(stats, model_id, tenant_id):
            if model_id == failing:
                failed.append(model_id)
                await container.session().execute(sa.text("SELECT 1 / 0"))
            await count(stats, model_id, tenant_id)

        monkeypatch.setattr(
            service.usage_service, "_update_stats_counts", fail_one_model
        )
        result = await service.migrate_model_usage(
            from_model_id=source,
            to_model_id=target,
            user=admin_user,
            confirm_migration=True,
        )

    assert failed == [failing]
    assert result.success
    assert result.requires_manual_recalculation
    assert not result.auto_recalculated
    # The assistant has moved; the model that failed keeps its last count.
    async with db_container() as container:
        assert target == await container.session().scalar(
            sa.select(Assistants.completion_model_id).where(
                Assistants.id == assistant_id
            )
        )
    assert await _assistant_counts(source, target) == {
        source: 0 if small else 1,
        target: 0,
    }


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("small", [True, False], ids=["small", "above-threshold"])
async def test_a_migration_and_a_recount_at_the_same_time_both_succeed(
    db_container,
    completion_model_factory,
    assistant_factory,
    space_factory,
    admin_user,
    monkeypatch,
    small,
):
    async with db_container() as container:
        session = container.session()
        models = [
            await completion_model_factory(session, name)
            for name in ("gpt-4", "gpt-4o")
        ]
        # The recount takes the source last. A migration that counts it first
        # holds the row the recount needs next, and needs the one it holds.
        target, source = sorted(model.id for model in models)
        await container.completion_model_usage_service().recalculate_all_usage_stats(
            admin_user.tenant_id
        )
        space = await space_factory(session, "Space")
        await assistant_factory(session, "Assistant", source, space_id=space.id)

    # A large migration counts only its source. The number stored before is 0,
    # as after the move, but the recount has just written a 1.
    let_in_after = target if small else source
    migration_pid = asyncio.get_running_loop().create_future()

    async def migrate():
        async with db_container() as container:
            migration_pid.set_result(
                await container.session().scalar(sa.text("SELECT pg_backend_pid()"))
            )
            service = container.completion_model_migration_service()
            monkeypatch.setattr(
                service.settings, "migration_auto_recalc_threshold", 30 if small else 0
            )
            return await service.migrate_model_usage(
                from_model_id=source,
                to_model_id=target,
                user=admin_user,
                confirm_migration=True,
            )

    migrations: list[asyncio.Task] = []
    waited: list[bool] = []
    try:
        async with db_container() as container:
            usage = container.completion_model_usage_service()
            count = usage._update_stats_counts

            async def let_the_migration_in(stats, model_id, tenant_id):
                await count(stats, model_id, tenant_id)
                if model_id == let_in_after:
                    migrations.append(asyncio.create_task(migrate()))
                    waited.append(
                        await waits_for(
                            container.session(), migrations[0], migration_pid
                        )
                    )

            monkeypatch.setattr(usage, "_update_stats_counts", let_the_migration_in)
            recount = await usage.recalculate_all_usage_stats(admin_user.tenant_id)
        moved = await migrations[0]
    finally:
        await settle(*migrations)

    assert recount.success
    assert (moved.auto_recalculated, moved.requires_manual_recalculation) == (
        small,
        not small,
    )
    assert await _assistant_counts(source, target) == {
        source: 0,
        target: 1 if small else 0,
    }
    assert waited == [True]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("small", [True, False], ids=["small", "above-threshold"])
async def test_a_disabled_source_is_counted_after_a_migration(
    db_container,
    completion_model_factory,
    assistant_factory,
    space_factory,
    admin_user,
    monkeypatch,
    small,
):
    async with db_container() as container:
        session = container.session()
        source = (
            await completion_model_factory(session, "gpt-3.5-turbo", is_enabled=False)
        ).id
        target = (await completion_model_factory(session, "gpt-4")).id
        space = await space_factory(session, "Space")
        await assistant_factory(session, "Assistant", source, space_id=space.id)
        # Every model, the disabled one too.
        await container.completion_model_usage_service().update_usage_stats_incremental(
            admin_user.tenant_id
        )
    assert await _assistant_counts(source, target) == {source: 1, target: 0}

    async with db_container() as container:
        service = container.completion_model_migration_service()
        monkeypatch.setattr(
            service.settings, "migration_auto_recalc_threshold", 30 if small else 0
        )
        moved = await service.migrate_model_usage(
            from_model_id=source,
            to_model_id=target,
            user=admin_user,
            confirm_migration=True,
        )

    assert moved.requires_manual_recalculation is not small
    # A large migration leaves the target for the recount it asks for.
    assert await _assistant_counts(source, target) == {
        source: 0,
        target: 1 if small else 0,
    }
