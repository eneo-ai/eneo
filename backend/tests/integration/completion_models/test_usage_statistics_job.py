from datetime import datetime, timezone

import pytest
import sqlalchemy as sa

from eneo.database.database import sessionmanager
from eneo.database.tables.ai_models_table import CompletionModelUsageStats
from eneo.database.tables.users_table import Users
from eneo.main.container.container import Container
from eneo.worker.usage_stats_tasks import recalculate_all_tenants_usage_stats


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
        # The admin's row is written last: an account taken without an order is
        # the system account too, as after an upgrade that rewrote every row.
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
