"""Two queued SharePoint sources using the same service-account sign-in."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from eneo.database.tables.integration_table import IntegrationKnowledge, UserIntegration
from eneo.database.tables.job_table import Jobs
from eneo.integration.infrastructure.auth_service.service_account_auth_service import (
    ServiceAccountAuthService,
)
from eneo.integration.infrastructure.content_service.sharepoint_content_service import (
    SharePointContentService,
)
from eneo.integration.infrastructure.sharepoint_subscription_service import (
    SharePointSubscriptionService,
)
from eneo.integration.tasks.integration_task import pull_sharepoint_content
from eneo.jobs.job_manager import job_manager
from eneo.jobs.job_models import Task
from tests.integration.spaces import test_integration_knowledge_writes as writes
from tests.integration.test_sharepoint_auth_revision import _read_app, _sign_in
from tests.unittests.integration.infrastructure.content_service.helpers import (
    mock_graph_client,
)

import_spaces = writes.setup
pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("sharepoint_webhook_configured", "app"),
]


@pytest.mark.parametrize("rotate", [False, True])
async def test_two_imports_on_same_service_account_start_together(
    db_container, import_spaces, monkeypatch, rotate
):
    items = asyncio.Queue()

    async def record(task, job_id, params):
        if task == Task.PULL_SHAREPOINT_CONTENT:
            await items.put((job_id, params))

    monkeypatch.setattr(job_manager, "enqueue", record)
    monkeypatch.setattr(
        SharePointSubscriptionService,
        "ensure_subscription_for_site",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        ServiceAccountAuthService,
        "_refresh",
        AsyncMock(return_value={"access_token": "admission"}),
    )
    async with db_container() as c:
        configured = await _sign_in(c, "original")
        connection = await c.session().get(UserIntegration, import_spaces.connection)
        connection.auth_type = "tenant_app"
        connection.tenant_app_id = configured.id
        connection.user_id = None
    async with db_container() as c:
        service = c.integration_knowledge_service()
        results = await service.create_space_integration_knowledge_batch(
            user_integration_id=import_spaces.connection,
            embedding_model_id=import_spaces.embedding_model,
            space_id=import_spaces.organization_space,
            items=[
                {
                    "name": "Reports " + name,
                    "key": f"contoso.sharepoint.com,site,{name}",
                    "selected_item_type": "site_root",
                    "resource_type": "site",
                    "url": f"https://contoso.sharepoint.com/sites/{name}",
                }
                for name in ("A", "B")
            ],
        )
        assert all(item["integration_knowledge_id"] is not None for item in results)

    received = [await asyncio.wait_for(items.get(), 5) for _ in range(2)]
    graph = mock_graph_client(MagicMock())
    monkeypatch.setattr(
        SharePointContentService, "_graph_client", MagicMock(return_value=graph)
    )
    gate = asyncio.Event()
    revisions = []

    async def refresh(self, app):
        number = len(revisions)
        revisions.append((app.credential_revision, app.auth_version))
        if len(revisions) == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 5)
        response = {"access_token": f"access-{number}"}
        if rotate:
            response["refresh_token"] = f"new-refresh-{number}"
        return response

    monkeypatch.setattr(ServiceAccountAuthService, "_refresh", refresh)
    ran = await asyncio.gather(
        *(
            pull_sharepoint_content({"job_id": str(jid)}, params)
            for jid, params in received
        )
    )
    assert revisions[0] == revisions[1]
    async with db_container() as c:
        current = await _read_app(c)
        assert (
            current.credential_revision == configured.credential_revision
            and current.auth_status == "ok"
        )
        for job_id, p in received:
            row = await c.session().get(
                IntegrationKnowledge, p.integration_knowledge_id
            )
            job = await c.session().get(Jobs, job_id)
            assert job.status == "complete", row.last_sync_error
            assert row.last_sync_status == "success"
            assert row.full_sync_retry_count == 0
    assert all(ran)
