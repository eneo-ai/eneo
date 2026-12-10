"""Operational messages.

Organisation admins manage every message under /admin; space admins manage
their space's messages under /spaces; every user reads the active ones.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.authentication.endpoint_access import (
    Authentication,
    Authorization,
    endpoint_access,
)
from eneo.main.container.container import Container
from eneo.main.models import PaginatedResponse
from eneo.operational_messages.operational_message_models import (
    OperationalMessage,
    OperationalMessageAdmin,
    OperationalMessageBanner,
    OperationalMessageWrite,
)
from eneo.operational_messages.operational_message_service import utc_now
from eneo.roles.permissions import Permission
from eneo.server.dependencies.container import get_container
from eneo.server.protocol import responses

router = APIRouter()
admin_router = APIRouter()
space_router = APIRouter()

_ContainerWithUser = Annotated[Container, Depends(get_container(with_user=True))]

_ADMIN_REASON = (
    "Managing the organisation's operational messages requires the admin permission."
)


def _snapshot(item: OperationalMessage) -> dict[str, object]:
    return {
        "message": item.message,
        "severity": item.severity.value,
        "starts_at": item.starts_at.isoformat(),
        "ends_at": item.ends_at.isoformat() if item.ends_at else None,
        "scope_type": item.scope_type.value,
        "scope_id": str(item.scope_id) if item.scope_id else None,
        "scope_name": item.scope_name,
        "show_in_public": item.show_in_public,
    }


def _changes(
    before: OperationalMessage, after: OperationalMessage
) -> dict[str, object]:
    old, new = _snapshot(before), _snapshot(after)
    return {
        key: {"old": old[key], "new": new[key]} for key in old if old[key] != new[key]
    }


def _describe(verb: str, item: OperationalMessage) -> str:
    target = item.scope_type.value
    if item.scope_name:
        target = f"{target} '{item.scope_name}'"
    return f"{verb} {item.severity.value} operational message for {target}"


async def _audit(
    container: Container,
    action: ActionType,
    item: OperationalMessage,
    description: str,
    changes: dict[str, object] | None = None,
) -> None:
    user = container.user()
    await container.audit_service().log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=action,
        entity_type=EntityType.OPERATIONAL_MESSAGE,
        entity_id=item.id,
        description=description,
        metadata=AuditMetadata.standard(
            actor=user, target=item, changes=changes, extra=_snapshot(item)
        ),
    )


@router.get(
    "/active/",
    response_model=PaginatedResponse[OperationalMessageBanner],
    description=(
        "List the operational messages that show to users now: warnings first,"
        " then the newest. Without assistant_id, the messages for the whole"
        " organisation. With it, only the messages that target that assistant,"
        " its space or its model."
    ),
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.SESSION,
    authorization=Authorization.AUTHENTICATED,
    reason="Every member of the organisation sees its operational messages in the app.",
)
async def list_active_operational_messages(
    container: _ContainerWithUser,
    assistant_id: Annotated[UUID | None, Query()] = None,
):
    service = container.operational_message_service()
    if assistant_id is None:
        items = await service.list_active()
    else:
        items = await service.list_active_for_assistant(assistant_id)
    return PaginatedResponse(
        items=[OperationalMessageBanner.from_domain(i) for i in items]
    )


@admin_router.get(
    "/",
    response_model=PaginatedResponse[OperationalMessageAdmin],
    description="List all operational messages of the organisation, newest start first.",
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_ADMIN_REASON,
)
async def list_operational_messages(container: _ContainerWithUser):
    items = await container.operational_message_service().list_all()
    now = utc_now()
    return PaginatedResponse(
        items=[OperationalMessageAdmin.from_domain(i, now) for i in items]
    )


@admin_router.post(
    "/",
    response_model=OperationalMessageAdmin,
    status_code=201,
    description="Create an operational message. Leave ends_at empty for a message with no end.",
    responses=responses.get_responses([400, 403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_ADMIN_REASON,
)
async def create_operational_message(
    payload: OperationalMessageWrite, container: _ContainerWithUser
):
    item = await container.operational_message_service().create(payload)
    await _audit(
        container,
        ActionType.OPERATIONAL_MESSAGE_CREATED,
        item,
        _describe("Created", item),
    )
    return OperationalMessageAdmin.from_domain(item, utc_now())


@admin_router.put(
    "/{id}/",
    response_model=OperationalMessageAdmin,
    description="Replace an operational message.",
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_ADMIN_REASON,
)
async def update_operational_message(
    id: UUID, payload: OperationalMessageWrite, container: _ContainerWithUser
):
    service = container.operational_message_service()
    before = await service.get(id)
    item = await service.replace(id, payload)
    changes = _changes(before, item)
    if changes:
        await _audit(
            container,
            ActionType.OPERATIONAL_MESSAGE_UPDATED,
            item,
            _describe("Updated", item),
            changes=changes,
        )
    return OperationalMessageAdmin.from_domain(item, utc_now())


@admin_router.delete(
    "/{id}/",
    status_code=204,
    description="Delete an operational message. It stops showing at once.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_ADMIN_REASON,
)
async def delete_operational_message(id: UUID, container: _ContainerWithUser):
    service = container.operational_message_service()
    item = await service.get(id)
    await service.delete(id)
    await _audit(
        container,
        ActionType.OPERATIONAL_MESSAGE_DELETED,
        item,
        _describe("Deleted", item),
    )


# Space admins: the messages for one space and its assistants.

_SPACE_REASON = (
    "A space admin manages the operational messages for the space from the app."
)


@space_router.get(
    "/{space_id}/operational-messages/",
    response_model=PaginatedResponse[OperationalMessageAdmin],
    description="List the operational messages for the space and its assistants.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.SESSION,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_REASON,
)
async def list_space_operational_messages(
    space_id: UUID, container: _ContainerWithUser
):
    items = await container.operational_message_service().list_for_space(space_id)
    now = utc_now()
    return PaginatedResponse(
        items=[OperationalMessageAdmin.from_domain(i, now) for i in items]
    )


@space_router.post(
    "/{space_id}/operational-messages/",
    response_model=OperationalMessageAdmin,
    status_code=201,
    description=(
        "Create an operational message for the space or one of its assistants."
    ),
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.SESSION,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_REASON,
)
async def create_space_operational_message(
    space_id: UUID, payload: OperationalMessageWrite, container: _ContainerWithUser
):
    service = container.operational_message_service()
    item = await service.create_in_space(space_id, payload)
    await _audit(
        container,
        ActionType.OPERATIONAL_MESSAGE_CREATED,
        item,
        _describe("Created", item),
    )
    return OperationalMessageAdmin.from_domain(item, utc_now())


@space_router.put(
    "/{space_id}/operational-messages/{id}/",
    response_model=OperationalMessageAdmin,
    description="Replace an operational message for the space or one of its assistants.",
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.SESSION,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_REASON,
)
async def update_space_operational_message(
    space_id: UUID,
    id: UUID,
    payload: OperationalMessageWrite,
    container: _ContainerWithUser,
):
    service = container.operational_message_service()
    before = await service.get_in_space(space_id, id)
    item = await service.replace_in_space(space_id, id, payload)
    changes = _changes(before, item)
    if changes:
        await _audit(
            container,
            ActionType.OPERATIONAL_MESSAGE_UPDATED,
            item,
            _describe("Updated", item),
            changes=changes,
        )
    return OperationalMessageAdmin.from_domain(item, utc_now())


@space_router.delete(
    "/{space_id}/operational-messages/{id}/",
    status_code=204,
    description="Delete an operational message for the space. It stops showing at once.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.SESSION,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_REASON,
)
async def delete_space_operational_message(
    space_id: UUID, id: UUID, container: _ContainerWithUser
):
    service = container.operational_message_service()
    item = await service.get_in_space(space_id, id)
    await service.delete_in_space(space_id, id)
    await _audit(
        container,
        ActionType.OPERATIONAL_MESSAGE_DELETED,
        item,
        _describe("Deleted", item),
    )
