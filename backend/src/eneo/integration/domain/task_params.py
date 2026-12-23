"""What a queued integration sync job carries to the worker."""

from datetime import datetime
from typing import TYPE_CHECKING, Literal, Optional, Self
from uuid import UUID

from eneo.jobs.task_models import ResourceTaskParams, TaskActor

if TYPE_CHECKING:
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )


class ConfluenceContentTaskParam(ResourceTaskParams):
    token_id: UUID
    space_key: str
    integration_knowledge_id: UUID


class SharePointSyncRetry(ResourceTaskParams):
    """The specific scheduled attempt, resolved only under the source lease."""

    integration_knowledge_id: UUID
    expected_retry_at: datetime


class SharepointContentTaskParam(ResourceTaskParams):
    sync_trigger: Literal["manual", "webhook"] = "manual"
    token_id: Optional[UUID] = None  # For user_oauth integrations
    tenant_app_id: Optional[UUID] = None  # For tenant_app integrations
    integration_knowledge_id: UUID
    site_id: Optional[str] = None  # Required for SharePoint, None for OneDrive
    drive_id: Optional[str] = None  # Required for OneDrive, optional for SharePoint
    folder_id: Optional[str] = None
    folder_path: Optional[str] = None
    resource_type: str = "site"  # "site" for SharePoint, "onedrive" for OneDrive

    @classmethod
    def for_knowledge(
        cls,
        knowledge: "IntegrationKnowledge",
        *,
        actor: TaskActor,
        token_id: UUID | None,
        tenant_app_id: UUID | None,
    ) -> Self:
        """The sync of one source, run as ``actor`` (see ``task_actor``)."""
        return cls(
            **actor,
            id=knowledge.user_integration.id,
            token_id=token_id,
            tenant_app_id=tenant_app_id,
            integration_knowledge_id=knowledge.id,
            site_id=knowledge.site_id,
            drive_id=knowledge.drive_id,
            folder_id=knowledge.folder_id,
            folder_path=knowledge.folder_path,
            resource_type=knowledge.resource_type or "site",
        )
