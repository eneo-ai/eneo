# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


from typing import TYPE_CHECKING, Any, TypedDict
from uuid import UUID

from eneo.audit.application.audit_config_service import AuditConfigService
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.audit.infrastructure.audit_config_repository import AuditConfigRepositoryImpl
from eneo.audit.infrastructure.audit_log_repo_impl import AuditLogRepositoryImpl
from eneo.feature_flag.feature_flag_repo import FeatureFlagRepository
from eneo.feature_flag.feature_flag_service import FeatureFlagService
from eneo.widgets.domain.widget import LIFECYCLE_FIELDS, Widget
from eneo.widgets.domain.widget_access import WidgetAccessReview
from eneo.widgets.infrastructure.widget_repo_impl import WidgetRepoImpl

if TYPE_CHECKING:
    from eneo.database.database import AsyncSession
    from eneo.users.user import UserInDB


class _AuditedTool(TypedDict):
    id: str
    name: str


class _AuditedServer(TypedDict):
    id: str
    name: str
    tools: list[_AuditedTool]


def audit_external_tools(review: WidgetAccessReview) -> list[_AuditedServer]:
    """Record each callable tool once even when several assistants share it."""
    servers: dict[UUID, _AuditedServer] = {}
    seen: set[tuple[UUID, UUID]] = set()
    for assistant in review.assistants:
        for resource in assistant.resources:
            grant = resource.grant
            if (
                resource.kind != "tool"
                or resource.state != "allowed"
                or grant is None
                or grant.server_id is None
                or resource.server_name is None
            ):
                continue
            key = (grant.server_id, grant.resource_id)
            if key in seen:
                continue
            seen.add(key)
            server = servers.setdefault(
                grant.server_id,
                {
                    "id": str(grant.server_id),
                    "name": resource.server_name,
                    "tools": [],
                },
            )
            server["tools"].append(
                {"id": str(grant.resource_id), "name": resource.name}
            )
    for server in servers.values():
        server["tools"].sort(key=lambda tool: tool["name"].casefold())
    return sorted(servers.values(), key=lambda server: server["name"].casefold())


def audit_snapshot(widget: Widget) -> dict[str, Any]:
    """The settings every widget audit entry records: what governs where the
    widget runs and what visitors are told and shown. Texts other than the
    AI disclosure, the theme and the persona are presentation and stay out."""
    return {
        "name": widget.name,
        "status": widget.status.value,
        "token_generation": widget.token_generation,
        "language": widget.language.value,
        "allowed_origins": list(widget.allowed_origins),
        "limits": widget.limits.model_dump(mode="json"),
        "privacy": widget.privacy.model_dump(mode="json"),
        "bot_protection": widget.bot_protection.value,
        "subtitle": widget.texts.subtitle,
        "show_sources": widget.show_sources,
        "show_tool_activity": widget.show_tool_activity,
        "show_specialist_answers": widget.show_specialist_answers,
        "template_id": str(widget.template_id) if widget.template_id else None,
    }


def _audit_service(session: "AsyncSession") -> AuditService:
    return AuditService(
        repository=AuditLogRepositoryImpl(session),
        audit_config_service=AuditConfigService(AuditConfigRepositoryImpl(session)),
        feature_flag_service=FeatureFlagService(FeatureFlagRepository(session)),
    )


async def archive_widgets_of_deleted_assistant(
    session: "AsyncSession", *, assistant_id: UUID, user: "UserInDB"
) -> list[Widget]:
    """Archive the widgets serving an assistant that is being deleted.

    Widgets reference their assistant without a foreign key. Run in the
    deletion's transaction, so the widgets go with it or not at all; archived,
    they stop serving and no longer hold their template.
    """
    repo = WidgetRepoImpl(session)
    return await _archive(
        session,
        await repo.list_by_target(assistant_id),
        user=user,
        reason="assistant_deleted",
        because="its assistant was deleted",
    )


async def archive_drafts_of_moved_assistant(
    session: "AsyncSession", *, drafts: list[Widget], user: "UserInDB"
) -> list[Widget]:
    """Archive the draft widgets of an assistant moving to another space.

    A draft never served anyone, and in its old space it could never serve
    the moved assistant. Run in the move's transaction.
    """
    return await _archive(
        session,
        drafts,
        user=user,
        reason="assistant_moved",
        because="its assistant moved to another space",
    )


async def _archive(
    session: "AsyncSession",
    widgets: list[Widget],
    *,
    user: "UserInDB",
    reason: str,
    because: str,
) -> list[Widget]:
    repo = WidgetRepoImpl(session)
    archived: list[Widget] = []
    for widget in widgets:
        widget.archive()
        archived.append(
            await repo.update(widget, check_revision=False, only=LIFECYCLE_FIELDS)
        )
    if not archived:
        return archived
    audit = _audit_service(session)
    for widget in archived:
        assert widget.id is not None
        await audit.log_async(
            tenant_id=widget.tenant_id,
            user=user,
            action=ActionType.WIDGET_ARCHIVED,
            entity_type=EntityType.WIDGET,
            entity_id=widget.id,
            description=f"Archived widget '{widget.name}': {because}",
            metadata=AuditMetadata.standard(
                actor=user,
                target=widget,
                changes={"new": audit_snapshot(widget)},
                extra={
                    "public_id": widget.public_id,
                    "space_id": str(widget.space_id),
                    "reason": reason,
                },
            ),
        )
    return archived
