# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


import logging
from datetime import timedelta

from eneo.database.database import sessionmanager
from eneo.main.logging import get_logger
from eneo.observability.error_log import log_error
from eneo.widgets.application.widget_limits import WidgetBudget
from eneo.widgets.domain.widget import WidgetPrivacy
from eneo.widgets.domain.widget_policy import WidgetPolicy
from eneo.widgets.infrastructure.widget_usage_repo_impl import WidgetUsageRepoImpl

logger = get_logger(__name__)


async def purge_expired_widget_sessions() -> dict[str, int]:
    """Delete widget conversations older than each widget's retention.

    The only job that deletes widget conversations (the generic conversation
    retention leaves them alone). A widget's retention is held to its
    tenant's current policy window, capped by the number of days in force
    when the conversation started. One transaction per widget keeps a
    failure on one tenant's widget from rolling back another's deletions.
    """
    async with sessionmanager.session() as session, session.begin():
        repo = WidgetUsageRepoImpl(session)
        targets = await repo.retention_targets()

    widgets_processed = 0
    sessions_deleted = 0
    errors = 0
    for target in targets:
        try:
            privacy = WidgetPrivacy.model_validate(target.privacy)
            retention_days = WidgetPolicy.from_tenant(
                target.tenant_policy
            ).retention_days_for(privacy.retention_days)
            async with sessionmanager.session() as session, session.begin():
                repo = WidgetUsageRepoImpl(session)
                sessions_deleted += await repo.delete_expired_sessions(
                    target.widget_id, retention_days
                )
            widgets_processed += 1
        except Exception as error:
            errors += 1
            log_error(
                logger,
                logging.ERROR,
                "Widget retention purge failed",
                error=error,
                extra={"widget_id": str(target.widget_id)},
            )

    # Accounting maintenance must never prevent conversation retention.
    try:
        async with sessionmanager.session() as session, session.begin():
            await WidgetUsageRepoImpl(session).prune_budget_receipts(
                WidgetBudget().today() - timedelta(days=7)
            )
    except Exception as error:
        errors += 1
        log_error(
            logger, logging.ERROR, "Widget budget receipt cleanup failed", error=error
        )

    summary = {
        "widgets_processed": widgets_processed,
        "sessions_deleted": sessions_deleted,
        "errors": errors,
    }
    logger.info("Widget retention purge completed", extra=summary)
    return summary
