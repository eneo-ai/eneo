"""Usage statistics for operator requests, scheduled runs and queued work."""

import logging
from uuid import UUID

from eneo.completion_models.application.completion_model_usage_service import (
    UsageRecalculation,
)
from eneo.database.database import sessionmanager
from eneo.database.transaction_callbacks import after_outer_transaction
from eneo.events import ModelUsageStatsUpdated, get_event_publisher
from eneo.jobs.task_models import UpdateUsageStatsTaskParams
from eneo.main.container.container import Container
from eneo.main.models import Status
from eneo.observability.error_log import log_error
from eneo.tenants.tenant import TenantState

logger = logging.getLogger(__name__)


async def update_model_usage_stats_task(
    *,
    job_id: UUID,
    params: UpdateUsageStatsTaskParams,
    container: Container,
) -> bool:
    """Finish an existing user-owned job within the worker's transaction."""
    task = container.task_manager(job_id=job_id)
    service = container.completion_model_usage_service()
    session = service.session
    tenant_id = params.tenant_id
    async with task.set_status_on_exception(transactional=True):
        # A query error must leave the outer transaction able to record failure.
        async with session.begin_nested():
            if params.full_recalc:
                result = await service.recalculate_all_usage_stats(tenant_id)
            else:
                await service.update_usage_stats_incremental(tenant_id, params.model_id)
                result = None

        # Report failure after releasing the savepoint so successful models
        # and the job's final status can commit together.
        if result is not None and not result.success:
            raise RuntimeError("Not all usage statistics could be recalculated")
        task.result_location = (
            f"/api/v1/admin/models/usage-summary?tenant_id={tenant_id}"
        )

    succeeded = task.successful() is True

    async def notify() -> None:
        await task.publish_status(Status.COMPLETE if succeeded else Status.FAILED)
        if succeeded:
            await get_event_publisher().publish(
                ModelUsageStatsUpdated(
                    model_id=params.model_id,
                    tenant_id=tenant_id,
                    update_type="full" if params.full_recalc else "incremental",
                )
            )

    after_outer_transaction(session.sync_session, on_commit=notify)
    return succeeded


async def recalculate_tenant_usage_stats(
    container: Container, tenant_id: UUID
) -> UsageRecalculation | None:
    """None means the tenant is absent or inactive. Each call commits independently."""
    async with sessionmanager.session() as session, session.begin():
        tenant = await container.tenant_repo(session=session).get(tenant_id)
        if tenant is None or tenant.state != TenantState.ACTIVE:
            return None
        service = container.completion_model_usage_service(session=session)
        return await service.recalculate_all_usage_stats(tenant_id)


async def recalculate_all_tenants_usage_stats(container: Container) -> bool:
    """One failed tenant must not stop the rest or turn into overall success."""
    async with sessionmanager.session() as session, session.begin():
        tenant_ids = await container.tenant_repo(session=session).get_all_tenant_ids()

    failed = 0
    completed = 0
    for tenant_id in tenant_ids:
        try:
            result = await recalculate_tenant_usage_stats(container, tenant_id)
        except Exception as error:
            failed += 1
            log_error(
                logger,
                logging.ERROR,
                "Usage recalculation failed for tenant %s",
                tenant_id,
                error=error,
                extra={"tenant_id": str(tenant_id)},
            )
            continue
        if result is None:
            continue
        if result.success:
            completed += 1
        else:
            failed += 1

    logger.info(
        "Usage recalculation finished for %d tenants, %d failed",
        completed,
        failed,
        extra={"completed": completed, "failed": failed},
    )
    return failed == 0
