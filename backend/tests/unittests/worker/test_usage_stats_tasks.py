"""Outcomes of tenant sweeps and jobs, including partial work and rollback."""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.completion_models.application.completion_model_usage_service import (
    UsageRecalculation,
)
from eneo.jobs.task_models import UpdateUsageStatsTaskParams
from eneo.main.container.container import Container
from eneo.main.models import Status
from eneo.worker import usage_stats_tasks as tasks
from eneo.worker.task_manager import TaskManager
from tests.log_capture import chained_error, emitted, logged_errors


@pytest.mark.asyncio
async def test_sweep_continues_after_failure_and_reports_it(monkeypatch):
    first, inactive, last = uuid4(), uuid4(), uuid4()
    container = MagicMock()
    container.tenant_repo.return_value.get_all_tenant_ids = AsyncMock(
        return_value=[first, inactive, last]
    )
    monkeypatch.setattr(tasks.sessionmanager, "session", AsyncSession)
    run = AsyncMock(side_effect=[chained_error(), None, UsageRecalculation(1, 0)])
    monkeypatch.setattr(tasks, "recalculate_tenant_usage_stats", run)

    with emitted() as records:
        success = await tasks.recalculate_all_tenants_usage_stats(container)

    assert not success
    assert [call.args[1] for call in run.await_args_list] == [first, inactive, last]
    [error] = logged_errors(records)
    assert error.tenant_id == str(first)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "commit", "expected_status"),
    [
        (UsageRecalculation(2, 0), True, Status.COMPLETE),
        (UsageRecalculation(1, 1), True, Status.FAILED),
        (UsageRecalculation(2, 0), False, None),
    ],
)
async def test_queued_recalculation_only_announces_committed_results(
    monkeypatch,
    outcome,
    commit,
    expected_status,
):
    job_id = uuid4()
    params = UpdateUsageStatsTaskParams(
        user_id=uuid4(), tenant_id=uuid4(), full_recalc=True
    )
    manager = TaskManager(user=MagicMock(), job_id=job_id, job_service=AsyncMock())
    statuses = []

    async def publish_status(status):
        statuses.append(status)

    monkeypatch.setattr(manager, "publish_status", publish_status)
    publisher = AsyncMock()
    monkeypatch.setattr(tasks, "get_event_publisher", lambda: publisher)
    async with AsyncSession() as session:
        container = Container(session=session)
        container.task_manager.override(manager)
        service = AsyncMock()
        service.session = session
        service.recalculate_all_usage_stats.return_value = outcome
        container.completion_model_usage_service.override(service)
        async with session.begin():
            result = await tasks.update_model_usage_stats_task(
                container=container, params=params, job_id=job_id
            )
            assert result == outcome.success
            assert statuses == [Status.IN_PROGRESS]
            publisher.publish.assert_not_awaited()
            if not commit:
                await session.rollback()
        # The transaction callback schedules notifications on the event loop.
        await asyncio.sleep(0)
    assert statuses[1:] == ([expected_status] if expected_status else [])
    if expected_status == Status.COMPLETE:
        assert publisher.publish.await_args.args[0].tenant_id == params.tenant_id
    else:
        publisher.publish.assert_not_awaited()
