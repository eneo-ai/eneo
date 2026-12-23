"""Outcomes of the nightly sweep and of one organisation's recalculation."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.completion_models.application.completion_model_usage_service import (
    UsageRecalculation,
)
from eneo.tenants.tenant import TenantState
from eneo.worker import routes
from eneo.worker import usage_stats_tasks as tasks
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
async def test_arq_does_not_count_a_partial_sweep_as_completed(monkeypatch):
    monkeypatch.setattr(tasks.sessionmanager, "session", AsyncSession)
    monkeypatch.setattr(
        routes,
        "recalculate_all_tenants_usage_stats",
        AsyncMock(side_effect=[False, True]),
    )
    with pytest.raises(RuntimeError, match="usage"):
        await routes.recalculate_usage_stats({})
    assert await routes.recalculate_usage_stats({}) is True


async def test_a_suspended_organisation_is_skipped_without_reading_its_statistics(
    monkeypatch,
):
    monkeypatch.setattr(tasks.sessionmanager, "session", AsyncSession)
    container = MagicMock()
    container.tenant_repo.return_value.get = AsyncMock(
        return_value=MagicMock(state=TenantState.SUSPENDED)
    )

    assert await tasks.recalculate_tenant_usage_stats(container, uuid4()) is None
    container.completion_model_usage_service.assert_not_called()
