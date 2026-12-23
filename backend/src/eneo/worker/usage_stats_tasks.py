"""Recalculation of an organisation's completion model usage statistics.

Run nightly for every active organisation, and by the operator for one. The
statistics are the organisation's own, so nothing here runs as a person."""

import logging
from uuid import UUID

from eneo.completion_models.application.completion_model_usage_service import (
    UsageRecalculation,
)
from eneo.database.database import sessionmanager
from eneo.main.container.container import Container
from eneo.observability.error_log import log_error
from eneo.tenants.tenant import TenantState

logger = logging.getLogger(__name__)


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
