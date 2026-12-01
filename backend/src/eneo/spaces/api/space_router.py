import logging
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from eneo.apps.apps.api.app_models import AppPublic
from eneo.assistants.api.assistant_models import AssistantPublic

# Audit logging - module level imports for consistency
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.authentication.auth_dependencies import (
    get_scope_filter,
    require_user_for_creation,
)
from eneo.authentication.endpoint_access import (
    Authentication,
    Authorization,
    endpoint_access,
)
from eneo.collections.presentation.collection_models import CollectionPublic
from eneo.group_chat.presentation.deprecation import deprecated_description
from eneo.group_chat.presentation.models import GroupChatCreate, GroupChatPublic
from eneo.info_blobs.info_blob_repo import IntegrationDocumentSort
from eneo.integration.application.integration_documents import (
    SortOrder,
    document_url_anchor,
)
from eneo.integration.presentation.assemblers.integration_documents_assembler import (
    document_items,
    ordered_by_relative_path,
    skipped_documents,
)
from eneo.integration.presentation.assemblers.integration_knowledge_assembler import (
    IntegrationKnowledgeAssembler,
)
from eneo.integration.presentation.models import (
    MAX_PAGE_OFFSET,
    IntegrationDocumentsPage,
    IntegrationKnowledgePublic,
    IntegrationSkippedDocuments,
    IntegrationSyncDetails,
    IntegrationSyncDetailsList,
    IntegrationSyncDetailsRequest,
    IntegrationSyncProgressList,
    PaginatedSyncLogList,
    SyncLog,
)
from eneo.jobs.job_models import JobPublic
from eneo.main.container.container import Container
from eneo.main.exceptions import ErrorCodes, NotFoundException
from eneo.main.models import (
    NOT_PROVIDED,
    GeneralError,
    ModelId,
    PaginatedResponse,
)
from eneo.roles.permissions import Permission
from eneo.server import protocol
from eneo.server.dependencies.container import get_container
from eneo.server.protocol import responses
from eneo.spaces.api.space_models import (
    AddSpaceGroupMemberRequest,
    AddSpaceMemberRequest,
    Applications,
    CreateSpaceAppRequest,
    CreateSpaceAssistantRequest,
    CreateSpaceGroupsRequest,
    CreateSpaceIntegrationKnowledge,
    CreateSpaceIntegrationKnowledgeBatchRequest,
    CreateSpaceIntegrationKnowledgeBatchResponse,
    CreateSpaceIntegrationKnowledgeBatchResult,
    CreateSpaceRequest,
    CreateSpaceServiceRequest,
    CreateSpaceServiceResponse,
    Knowledge,
    SpaceGroupMember,
    SpaceMember,
    SpacePublic,
    SpaceSparse,
    UpdateIntegrationKnowledgeRequest,
    UpdateIntegrationKnowledgeWrapperRequest,
    UpdateSpaceDryRunResponse,
    UpdateSpaceGroupMemberRequest,
    UpdateSpaceMemberRequest,
    UpdateSpaceRequest,
)
from eneo.websites.presentation.website_models import (
    CrawlRunPublic,
    WebsiteCrawlProgress,
    WebsiteCrawlProgressList,
    WebsiteCreate,
    WebsitePublic,
)

if TYPE_CHECKING:
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )
    from eneo.spaces.space import Space
    from eneo.spaces.space_repo import StoredSpaceToolSetting

logger = logging.getLogger(__name__)

_DEFAULT_ASSISTANT_ON_GET = (
    "Creates the space's missing default assistant once, under a row lock. The "
    "outcome follows from the space, not from the request."
)
_PERSONAL_SPACE_ON_GET = (
    "Creates the caller's own personal space, the tenant hub and their default "
    "assistants when missing, syncs the hub's admin members, and points the "
    "personal assistant at a usable model when its model is unusable. A repeat "
    "read changes nothing further, and the outcome follows from tenant state, not "
    "from the request."
)
_TENANT_HUB_ON_GET = (
    "Creates the tenant hub and its default assistant when missing and makes its "
    "members exactly the tenant's admins. Idempotent, and the outcome follows from "
    "tenant state, not from the request."
)

router = APIRouter()
_SPACE_OPERATION_ACCESS_REASON = (
    "SpaceService enforces membership and the requested space operation."
)
_INTEGRATION_KNOWLEDGE_ACCESS_REASON = "IntegrationKnowledgeService enforces the space actor's permission for this operation."
_WEBSITE_CRAWL_PROGRESS_ACCESS_REASON = (
    "WebsiteCrudService enforces the space actor's read permissions for this operation."
)
# A rename or delete answers at once while a sync holds the item.
_SYNCING_RESPONSE = {
    409: {
        "model": GeneralError,
        "description": "`code` is `integration_knowledge_syncing`: a sync holds "
        "the source; try again when it has finished.",
    }
}
# Imports and syncs through the organization's SharePoint app fetch its token first.
_ORGANIZATION_TOKEN_RESPONSES = {
    **responses.get_responses([400, 403, 404]),
    400: {
        "model": GeneralError,
        "description": "Bad request; `code` is `sharepoint_credentials_invalid` when "
        "Microsoft refuses the organization's SharePoint credentials, which an "
        "administrator must reconnect.",
    },
}
ApiKeyRevokingContainer = Annotated[
    Container,
    Depends(get_container(with_user=True, transaction_scope="function")),
]


def _mcp_tool_setting_changes(
    old_settings: "Mapping[UUID, StoredSpaceToolSetting]",
    new_settings: "Mapping[UUID, StoredSpaceToolSetting]",
    kept_server_ids: AbstractSet[UUID],
) -> dict[str, list[dict[str, object]]] | None:
    """The space's stored tool switches that changed, each before and after
    (null: no switch of its own); None when none did. Only the tools of a
    server the space keeps count: the tools of a server switched on or off
    come and go with it, and that is the server's change."""
    old_entries: list[dict[str, object]] = []
    new_entries: list[dict[str, object]] = []
    settings = {**old_settings, **new_settings}
    for tool_id, setting in sorted(
        settings.items(), key=lambda item: (item[1].tool_name, str(item[0]))
    ):
        before, after = old_settings.get(tool_id), new_settings.get(tool_id)
        if setting.mcp_server_id not in kept_server_ids:
            continue
        was_enabled = None if before is None else before.is_enabled
        is_enabled = None if after is None else after.is_enabled
        if was_enabled == is_enabled:
            continue
        entry = {"id": str(tool_id), "name": setting.tool_name}
        old_entries.append({**entry, "is_enabled": was_enabled})
        new_entries.append({**entry, "is_enabled": is_enabled})
    if not new_entries:
        return None
    return {"old": old_entries, "new": new_entries}


async def _space_response(container: Container, space: "Space") -> SpacePublic:
    """Single serialization path for a full space response.

    Resolves and attaches the personal default assistant's governance
    effective_config (None for non-personal spaces or non-default assistants),
    so the chat UI keeps governance filtering. Use this for any endpoint that
    returns a full SpacePublic for a space that may be personal.
    """
    assembler = container.space_assembler()
    effective_config = None
    if (
        space.default_assistant is not None
        and space.default_assistant.is_default
        and space.is_personal()
    ):
        effective_config_service = container.effective_config_service()
        effective_config = await effective_config_service.resolve_for(
            space.default_assistant, space_is_personal=space.is_personal()
        )
    return assembler.from_space_to_model(
        space, default_assistant_effective_config=effective_config
    )


async def forbid_org_space(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    logger.debug(f"forbid_org_space called with space_id={id}")
    try:
        space = await container.space_service().get_space(id)
        logger.debug(
            f"forbid_org_space check: space_id={id}, user_id={space.user_id}, "
            f"tenant_space_id={space.tenant_space_id}, is_org={space.user_id is None and space.tenant_space_id is None}"
        )
        if space.user_id is None and space.tenant_space_id is None:
            logger.debug(f"Blocking org space access: space_id={id}")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return True
    except Exception as e:
        logger.error(f"forbid_org_space error: {type(e).__name__}: {e}")
        raise


@router.post(
    "/",
    response_model=SpacePublic,
    status_code=201,
    description="Create a new shared space.",
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.SHARED_SPACES,
    reason="This operation requires Permission.SHARED_SPACES before accessing tenant resources.",
)
async def create_space(
    create_space_req: CreateSpaceRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    space_creation_service = container.space_init_service()
    space_assembler = container.space_assembler()
    current_user = container.user()

    # Create space
    space = await space_creation_service.create_space(name=create_space_req.name)

    # Audit logging
    space_id = space.id
    assert space_id is not None

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.SPACE_CREATED,
        entity_type=EntityType.SPACE,
        entity_id=space_id,
        description=f"Created space '{space.name}'",
        metadata=AuditMetadata.standard(actor=current_user, target=space),
    )

    return space_assembler.from_space_to_model(space)


@router.get(
    "/{id}/",
    response_model=SpacePublic,
    status_code=200,
    responses=responses.get_responses([404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
    effect_on_get=_DEFAULT_ASSISTANT_ON_GET,
)
async def get_space(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.space_init_service()

    space = await service.get_space(id)

    return await _space_response(container, space)


@router.patch(
    "/{id}/",
    response_model=SpacePublic,
    status_code=200,
    description=(
        "Update a space's settings (name, description, models, MCP servers, "
        "security classification, data retention). The space's time is also the "
        "cap on its Flows' run history: in a shared space, changing it needs the "
        "`retention_manage` permission and a signed-in person (an API key gets "
        "403 `retention_person_required`), and it waits for an open Flow history "
        "deletion (409 `flow_retention_lock_busy` when that takes too long). "
        "Sending the stored value is no change. A change sent with "
        "`expected_data_retention_days` is refused when the stored time is "
        "another (409 `retention_time_changed`), and nothing in the request "
        "is saved."
    ),
    responses={
        **responses.get_responses([400, 403, 404]),
        409: {
            "model": GeneralError,
            "description": (
                "The retention lock was busy too long, or the space's time is no "
                "longer the one the request names. Nothing changed."
            ),
            "content": {
                "application/json": {
                    "examples": {
                        "flow_retention_lock_busy": {
                            "summary": "Another retention change held the lock",
                            "value": {
                                "message": "Flow history retention is busy with "
                                "another change or deletion.",
                                "eneo_error_code": int(ErrorCodes.CONFLICT),
                                "code": "flow_retention_lock_busy",
                            },
                        },
                        "retention_time_changed": {
                            "summary": "The time was changed by someone else",
                            "value": {
                                "message": "The retention time was changed by "
                                "someone else. Check it and save again.",
                                "eneo_error_code": int(
                                    ErrorCodes.RETENTION_TIME_CHANGED
                                ),
                                "code": "retention_time_changed",
                                "context": {"current_days": 30},
                            },
                        },
                    }
                }
            },
        },
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def update_space(
    id: UUID,
    update_space_req: UpdateSpaceRequest,
    # A change of the space's time writes a required audit row; it must
    # commit before the 200 is sent, not after.
    container: Annotated[
        Container,
        Depends(get_container(with_user=True, transaction_scope="function")),
    ],
):
    service = container.space_service()
    current_user = container.user()

    old_space = await service.get_space(id)
    space_repo = container.space_repo()
    old_tool_settings = await space_repo.get_stored_tool_settings(id)

    def _get_model_ids_or_none(models: list[ModelId] | None):
        if models is None:
            return None

        return [model.id for model in models]

    # Get original request dict to check if fields were actually provided
    # (partial_model may have turned NOT_PROVIDED into None)
    original_request = update_space_req.model_dump(exclude_unset=True)

    if "security_classification" not in original_request:
        security_classification = NOT_PROVIDED
    else:
        security_classification = update_space_req.security_classification

    if "data_retention_days" not in original_request:
        data_retention_days = NOT_PROVIDED
    else:
        data_retention_days = update_space_req.data_retention_days

    expected_data_retention_days = (
        update_space_req.expected_data_retention_days
        if "expected_data_retention_days" in original_request
        else NOT_PROVIDED
    )

    # Handle icon_id: check if it was provided in the request
    icon_id = NOT_PROVIDED
    if "icon_id" in original_request:
        icon_id = update_space_req.icon_id

    space, retention_change = await service.update_space(
        id=id,
        name=update_space_req.name,
        description=update_space_req.description,
        embedding_model_ids=_get_model_ids_or_none(update_space_req.embedding_models),
        completion_model_ids=_get_model_ids_or_none(update_space_req.completion_models),
        transcription_model_ids=_get_model_ids_or_none(
            update_space_req.transcription_models
        ),
        transcription_service_ids=_get_model_ids_or_none(
            update_space_req.transcription_services
        ),
        mcp_server_ids=_get_model_ids_or_none(update_space_req.mcp_servers),
        enabled_capabilities=update_space_req.enabled_capabilities,
        mcp_tools=update_space_req.mcp_tools,
        security_classification=security_classification,
        data_retention_days=data_retention_days,
        icon_id=icon_id,
        expected_data_retention_days=expected_data_retention_days,
    )

    # Track changes
    changes: dict[str, object] = {}
    if update_space_req.name != old_space.name:
        changes["name"] = {"old": old_space.name, "new": update_space_req.name}
    if (
        "description" in original_request
        and update_space_req.description != old_space.description
    ):
        changes["description"] = {
            "old": old_space.description,
            "new": update_space_req.description,
        }
    # The time's change as decided under the lock, not from the read above:
    # another change may have committed in between.
    if retention_change is not None:
        changes["data_retention_days"] = retention_change

    # Track model-link changes as SET comparisons (avoids false positives from
    # ordering) over every linked model, whether a model list or a
    # classification change removed it, so each removal is audited.
    for field, old_links, new_links in (
        (
            "completion_models",
            old_space.linked_completion_models,
            space.linked_completion_models,
        ),
        (
            "embedding_models",
            old_space.linked_embedding_models,
            space.linked_embedding_models,
        ),
        (
            "transcription_models",
            old_space.linked_transcription_models,
            space.linked_transcription_models,
        ),
        (
            "transcription_services",
            old_space.linked_transcription_services,
            space.linked_transcription_services,
        ),
        ("mcp_servers", old_space.mcp_servers, space.mcp_servers),
    ):
        old_entries = [{"id": str(m.id), "name": m.name} for m in old_links]
        new_entries = [{"id": str(m.id), "name": m.name} for m in new_links]
        if {tuple(e.values()) for e in old_entries} != {
            tuple(e.values()) for e in new_entries
        }:
            changes[field] = {"old": old_entries, "new": new_entries}

    tool_settings = _mcp_tool_setting_changes(
        old_tool_settings,
        await space_repo.get_stored_tool_settings(id),
        {server.id for server in old_space.mcp_servers}
        & {server.id for server in space.mcp_servers},
    )
    if tool_settings is not None:
        changes["mcp_tools"] = tool_settings

    if old_space.enabled_capabilities != space.enabled_capabilities:
        changes["enabled_capabilities"] = {
            "old": old_space.enabled_capabilities,
            "new": space.enabled_capabilities,
        }

    # Track security classification changes
    if security_classification is not NOT_PROVIDED:
        old_sc = getattr(old_space.security_classification, "name", None)
        new_sc = getattr(space.security_classification, "name", None)
        if old_sc != new_sc:
            changes["security_classification"] = {"old": old_sc, "new": new_sc}

    # Audit logging
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.SPACE_UPDATED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Updated space '{space.name}'",
        metadata=AuditMetadata.standard(
            actor=current_user, target=space, changes=changes
        ),
    )

    # Serialize through the shared path so a patched personal space keeps the
    # default assistant's governance effective_config — frontend SpacesManager
    # overwrites currentSpace with this response, and a None effective_config
    # makes the chat UI drop policy filtering until the next full GET.
    return await _space_response(container, space)


@router.get(
    "/{id}/security_classification/{security_classification_id}/impact-analysis/",
    response_model=UpdateSpaceDryRunResponse,
    status_code=200,
    description="Get a preview of the impact of changing the security classification of a space.",
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def get_security_classification_impact_analysis(
    id: UUID,
    security_classification_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.space_service()
    assembler = container.space_assembler()

    result = await service.security_classification_impact_analysis(
        id=id,
        security_classification_id=security_classification_id,
    )

    return assembler.from_security_classification_impact_analysis_to_model(result)


@router.delete(
    "/{id}/",
    status_code=204,
    description="Delete a space. Organization spaces cannot be deleted.",
    responses=responses.get_responses([403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def delete_space(
    id: UUID,
    container: ApiKeyRevokingContainer,
):
    service = container.space_service()
    user = container.user()

    space = await service.get_space(id)

    # Delete space
    await service.delete_space(id=id)

    # Audit logging
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=ActionType.SPACE_DELETED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Deleted space '{space.name}'",
        metadata=AuditMetadata.standard(actor=user, target=space),
    )


@router.get(
    "/",
    response_model=PaginatedResponse[SpaceSparse],
    status_code=200,
    description="List spaces the current user can access.",
    responses=responses.get_responses([]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def get_spaces(
    request: Request,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    include_applications: Annotated[
        bool, Query(description="Includes published applications on each space")
    ] = False,
    include_personal: Annotated[
        bool, Query(description="Includes your personal space")
    ] = False,
):
    service = container.space_service()
    assembler = container.space_assembler()

    spaces = await service.get_spaces(
        include_personal=include_personal,
        include_applications=include_applications,
    )

    # Scope filtering: space-scoped key sees only its scoped space
    scope_filter = get_scope_filter(request)
    if scope_filter.space_id is not None:
        spaces = [s for s in spaces if s.id == scope_filter.space_id]

    spaces = [
        assembler.from_space_to_sparse_model(
            space, include_applications=include_applications
        )
        for space in spaces
    ]

    return protocol.to_paginated_response(spaces)


@router.get(
    "/{id}/applications/",
    response_model=Applications,
    responses=responses.get_responses([404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def get_space_applications(
    id: UUID, container: Annotated[Container, Depends(get_container(with_user=True))]
):
    service = container.space_service()
    assembler = container.space_assembler()

    projection = await service.get_applications_projection(id)
    return assembler.from_applications_projection(projection)


@router.post(
    "/{id}/applications/assistants/",
    response_model=AssistantPublic,
    status_code=201,
    description="Create an assistant in a space, optionally from a template.",
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def create_space_assistant(
    id: UUID,
    assistant_in: CreateSpaceAssistantRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service = container.assistant_service()
    assembler = container.assistant_assembler()
    current_user = container.user()

    # Create assistant
    assistant, permissions = await service.create_assistant(
        name=assistant_in.name,
        space_id=id,
        template_data=assistant_in.from_template,
        hidden=assistant_in.hidden,
        enabled_capabilities=assistant_in.enabled_capabilities,
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space_service = container.space_service()
        space = await space_service.get_space(id)
    except Exception:
        pass

    # Audit logging
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.ASSISTANT_CREATED,
        entity_type=EntityType.ASSISTANT,
        entity_id=assistant.id,
        description=f"Created assistant '{assistant.name}' in space '{space.name if space else 'unknown'}'",
        metadata=AuditMetadata.standard(
            actor=current_user, target=assistant, space=space
        ),
    )

    return assembler.from_assistant_to_model(assistant, permissions=permissions)


@router.post(
    "/{id}/applications/group-chats/",
    response_model=GroupChatPublic,
    description=deprecated_description("Creates a group chat."),
    response_description="Successful Response.",
    status_code=201,
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
    deprecated=True,
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def create_group_chat(
    id: UUID,
    group_chat_in: GroupChatCreate,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service = container.group_chat_service()
    assembler = container.group_chat_assembler()
    user = container.user()

    # Create group chat
    group_chat = await service.create_group_chat(space_id=id, name=group_chat_in.name)

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space_service = container.space_service()
        space = await space_service.get_space(id)
    except Exception:
        pass

    # Audit logging
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=ActionType.GROUP_CHAT_CREATED,
        entity_type=EntityType.GROUP_CHAT,
        entity_id=group_chat.id,
        description=f"Created group chat '{group_chat.name}' in space '{space.name if space else 'unknown'}'",
        metadata=AuditMetadata.standard(actor=user, target=group_chat, space=space),
    )

    return assembler.from_domain_to_model(group_chat=group_chat)


@router.post(
    "/{id}/applications/apps/",
    response_model=AppPublic,
    status_code=201,
    description="Create an app in a space, optionally from a template.",
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def create_app(
    id: UUID,
    create_service_req: CreateSpaceAppRequest,
    container: Annotated[
        Container,
        Depends(get_container(with_user=True, with_upload_admission=True)),
    ],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    space_service = container.space_service()
    app_service = container.app_service()
    assembler = container.app_assembler()
    current_user = container.user()

    space = await space_service.get_space(id)
    app, permissions = await app_service.create_app(
        name=create_service_req.name,
        space=space,
        template_data=create_service_req.from_template,
    )

    # Audit logging
    assert app.id is not None
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.APP_CREATED,
        entity_type=EntityType.APP,
        entity_id=app.id,
        description=f"Created app '{app.name}' in space '{space.name}'",
        metadata=AuditMetadata.standard(actor=current_user, target=app, space=space),
    )

    return assembler.from_app_to_model(app, permissions=permissions)


@router.post(
    "/{id}/applications/services/",
    response_model=CreateSpaceServiceResponse,
    status_code=201,
    description="Create a service in a space.",
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def create_space_services(
    id: UUID,
    service_in: CreateSpaceServiceRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service_service = container.service_service()
    assembler = container.space_assembler()

    result = await service_service.create_space_service(
        name=service_in.name, space_id=id
    )
    service, permissions = result[0], list(result[1])
    assert service is not None

    return assembler.from_service_to_model(service=service, permissions=permissions)


@router.get(
    "/{id}/knowledge/",
    response_model=Knowledge,
    responses=responses.get_responses([404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def get_space_knowledge(
    id: UUID, container: Annotated[Container, Depends(get_container(with_user=True))]
):
    space_service = container.space_service()
    assembler = container.space_assembler()

    space = await space_service.get_space(id)
    groups, websites, integrations = await space_service.get_knowledge_for_space(id)

    space.collections = groups
    space.websites = websites
    space.integration_knowledge_list = integrations

    return assembler.from_space_to_model(space).knowledge


@router.post(
    "/{id}/knowledge/groups/",
    response_model=CollectionPublic,
    status_code=201,
    description="Create a knowledge collection in a space.",
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def create_space_groups(
    id: UUID,
    group: CreateSpaceGroupsRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    svc = container.collection_crud_service()
    user = container.user()
    embedding_model_id = group.embedding_model.id if group.embedding_model else None

    # Create collection
    created_collection = await svc.create_collection(
        name=group.name,
        space_id=id,
        embedding_model_id=embedding_model_id,
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space_service = container.space_service()
        space = await space_service.get_space(id)
    except Exception:
        pass

    # Build extra context for embedding model if provided
    extra = None
    if group.embedding_model:
        extra = {
            "embedding_model": {
                "id": str(group.embedding_model.id),
                "name": getattr(group.embedding_model, "name", None),
            }
        }

    # Audit logging
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=ActionType.COLLECTION_CREATED,
        entity_type=EntityType.COLLECTION,
        entity_id=created_collection.id,
        description=f"Created collection '{created_collection.name}' in space '{space.name if space else 'unknown'}'",
        metadata=AuditMetadata.standard(
            actor=user, target=created_collection, space=space, extra=extra
        ),
    )

    return CollectionPublic.from_domain(created_collection)


@router.get(
    "/{id}/knowledge/websites/crawl-progress/",
    response_model=WebsiteCrawlProgressList,
    description="The running crawls of the websites a space shows, with each "
    "website's latest crawl run. Websites that are not crawling are absent. "
    "Cheap enough to poll while a crawl runs; the space itself is not loaded.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_WEBSITE_CRAWL_PROGRESS_ACCESS_REASON,
)
async def get_website_crawl_progress(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    runs = await container.website_crud_service().get_crawl_progress(space_id=id)
    return WebsiteCrawlProgressList(
        items=[
            WebsiteCrawlProgress(
                website_id=run.website_id, latest_crawl=CrawlRunPublic.from_domain(run)
            )
            for run in runs
        ]
    )


@router.post(
    "/{id}/knowledge/websites/",
    response_model=WebsitePublic,
    status_code=201,
    responses=responses.get_responses([400, 403, 404]),
    summary="Create a website crawler",
    description="""
    Create a new website crawler that will extract content and make it available to assistants in this space.

    **Update Intervals:**
    - `never` (default): Manual crawls only
    - `daily`: Automatic recrawl every day at 3 AM Swedish time
    - `every_other_day`: Recrawl every 2 days
    - `weekly`: Recrawl every Friday

    **Example Request Body:**
    ```json
    {
      "name": "Company Documentation",
      "url": "https://docs.example.com",
      "crawl_type": "crawl",
      "download_files": true,
      "update_interval": "daily"
    }
    ```

    The crawl will start immediately upon creation.
    """,
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def create_space_websites(
    id: UUID,
    website: WebsiteCreate,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service = container.website_crud_service()
    user = container.user()

    # Create website
    created_website = await service.create_website(
        space_id=id,
        name=website.name,
        url=website.url,
        download_files=website.download_files,
        crawl_type=website.crawl_type,
        update_interval=website.update_interval,
        embedding_model_id=(
            website.embedding_model.id if website.embedding_model else None
        ),
        http_auth_username=website.http_auth_username,
        http_auth_password=website.http_auth_password,
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space_service = container.space_service()
        space = await space_service.get_space(id)
    except Exception:
        pass

    # Build extra context with URL, crawl settings, and optional embedding model
    extra: dict[str, object] = {
        "url": created_website.url,
        "crawl_type": str(website.crawl_type) if website.crawl_type else None,
        "update_interval": str(website.update_interval)
        if website.update_interval
        else None,
    }
    if website.embedding_model:
        extra["embedding_model"] = {
            "id": str(website.embedding_model.id),
            "name": getattr(website.embedding_model, "name", None),
        }

    # Audit logging
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=ActionType.WEBSITE_CREATED,
        entity_type=EntityType.WEBSITE,
        entity_id=created_website.id,
        description=f"Created website crawler '{created_website.name}' ({created_website.url}) in space '{space.name if space else 'unknown'}'",
        metadata=AuditMetadata.standard(
            actor=user, target=created_website, space=space, extra=extra
        ),
    )

    return WebsitePublic.from_domain(created_website)


async def _audit_integration_knowledge(
    container: Container,
    *,
    action: ActionType,
    knowledge: "IntegrationKnowledge",
    space: "Space | None",
    description: str,
    extra: Mapping[str, object] | None = None,
) -> None:
    user = container.user()
    await container.audit_service().log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=action,
        entity_type=EntityType.INTEGRATION_KNOWLEDGE,
        entity_id=knowledge.id,
        description=description,
        metadata=AuditMetadata.standard(
            actor=user, target=knowledge, space=space, extra=extra
        ),
    )


async def _attach_item_permissions(
    container: Container, space_id: UUID, items: "list[IntegrationKnowledge]"
) -> None:
    """The permissions the space response gives these items, for a response
    that serves them on their own."""
    actor = container.actor_manager().get_space_actor(
        await container.space_repo().get_space_access_facts(space_id)
    )
    assembler = container.space_assembler()
    for item in items:
        item.permissions = assembler.integration_item_permissions(
            item, space_id=space_id, actor=actor
        )


@router.post(
    "/{id}/knowledge/integrations/add/{user_integration_id}/",
    response_model=JobPublic,
    status_code=202,  # Changed to 202 Accepted since job is queued
    description="Add integration knowledge to a space. Returns a job to track import progress.",
    responses=_ORGANIZATION_TOKEN_RESPONSES,
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def create_space_integration_knowledge(
    id: UUID,
    user_integration_id: UUID,
    data: CreateSpaceIntegrationKnowledge,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service = container.integration_knowledge_service()

    knowledge, job = await service.create_space_integration_knowledge(
        user_integration_id=user_integration_id,
        name=data.name,
        space_id=id,
        embedding_model_id=data.embedding_model.id,
        url=data.url,
        key=data.key,
        folder_id=data.folder_id,
        folder_path=data.folder_path,
        selected_item_type=data.selected_item_type,
        resource_type=data.resource_type or "site",
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space_service = container.space_service()
        space = await space_service.get_space(id)
    except Exception:
        pass

    # Build extra context with integration-specific information
    extra = {
        "integration_type": knowledge.integration_type,
        "url": knowledge.url,
        "embedding_model": {
            "id": str(data.embedding_model.id),
            "name": getattr(data.embedding_model, "name", None),
        },
    }

    await _audit_integration_knowledge(
        container,
        action=ActionType.INTEGRATION_KNOWLEDGE_CREATED,
        knowledge=knowledge,
        space=space,
        description=f"Added {knowledge.integration_type} knowledge '{knowledge.name}' to space '{space.name if space else 'unknown'}'",
        extra=extra,
    )

    # Return job for frontend to track progress (like file upload does)
    # FastAPI automatically converts JobInDb -> JobPublic via response_model
    return job


@router.post(
    "/{id}/knowledge/integrations/add/{user_integration_id}/batch/",
    response_model=CreateSpaceIntegrationKnowledgeBatchResponse,
    status_code=202,
    description="Add multiple integration knowledge items to a space in a single "
    "batch. Access, the connection and its token are checked first: when they "
    "fail, the request fails and nothing is written. Otherwise each item is "
    "created or reported failed on its own.",
    responses=_ORGANIZATION_TOKEN_RESPONSES,
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def create_space_integration_knowledge_batch(
    id: UUID,
    user_integration_id: UUID,
    data: CreateSpaceIntegrationKnowledgeBatchRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service = container.integration_knowledge_service()

    batch_results = await service.create_space_integration_knowledge_batch(
        user_integration_id=user_integration_id,
        embedding_model_id=data.embedding_model.id,
        space_id=id,
        wrapper_name=data.wrapper_name,
        items=[
            {
                "name": item.name,
                "key": item.key,
                "url": item.url,
                "folder_id": item.folder_id,
                "folder_path": item.folder_path,
                "selected_item_type": item.selected_item_type,
                "resource_type": item.resource_type or "site",
            }
            for item in data.items
        ],
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space_service = container.space_service()
        space = await space_service.get_space(id)
    except Exception:
        pass

    response_items: list[CreateSpaceIntegrationKnowledgeBatchResult] = []
    created_count = 0
    failed_count = 0

    for result in batch_results:
        if (
            result["status"] == "created"
            and result["knowledge"] is not None
            and result["job"] is not None
        ):
            created_count += 1
            knowledge = result["knowledge"]

            response_items.append(
                CreateSpaceIntegrationKnowledgeBatchResult(
                    index=result["index"],
                    name=result["name"],
                    status="created",
                    integration_knowledge_id=result["integration_knowledge_id"],
                    job=JobPublic.model_validate(result["job"]),
                    error=None,
                )
            )

            extra = {
                "integration_type": knowledge.integration_type,
                "url": knowledge.url,
                "embedding_model": {
                    "id": str(data.embedding_model.id),
                    "name": getattr(data.embedding_model, "name", None),
                },
                "batch": {"total_items": len(data.items)},
            }

            await _audit_integration_knowledge(
                container,
                action=ActionType.INTEGRATION_KNOWLEDGE_CREATED,
                knowledge=knowledge,
                space=space,
                description=f"Added {knowledge.integration_type} knowledge '{knowledge.name}' to space '{space.name if space else 'unknown'}' (batch)",
                extra=extra,
            )
            continue

        failed_count += 1
        response_items.append(
            CreateSpaceIntegrationKnowledgeBatchResult(
                index=result["index"],
                name=result["name"],
                status="failed",
                integration_knowledge_id=None,
                job=None,
                error=result["error"],
            )
        )

    return CreateSpaceIntegrationKnowledgeBatchResponse(
        items=response_items,
        created_count=created_count,
        failed_count=failed_count,
    )


@router.delete(
    "/{id}/knowledge/integrations/remove/{integration_knowledge_id}/",
    status_code=204,
    description="Remove integration knowledge from a space.",
    responses={**responses.get_responses([403, 404]), **_SYNCING_RESPONSE},
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def delete_space_integration_knowledge(
    id: UUID,
    integration_knowledge_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.integration_knowledge_service()

    space, knowledge = await service.remove_knowledge(
        space_id=id, integration_knowledge_id=integration_knowledge_id
    )

    await _audit_integration_knowledge(
        container,
        action=ActionType.INTEGRATION_KNOWLEDGE_DELETED,
        knowledge=knowledge,
        space=space,
        description=f"Removed {knowledge.integration_type} knowledge '{knowledge.name}' from space '{space.name}'",
        extra={"integration_type": knowledge.integration_type},
    )


@router.patch(
    "/{id}/knowledge/integrations/wrappers/{wrapper_id}/",
    response_model=list[IntegrationKnowledgePublic],
    description="Rename an integration knowledge wrapper in a space.",
    responses={**responses.get_responses([400, 403, 404]), **_SYNCING_RESPONSE},
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def update_integration_knowledge_wrapper(
    id: UUID,
    wrapper_id: UUID,
    data: UpdateIntegrationKnowledgeWrapperRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.integration_knowledge_service()
    updated_items = await service.update_wrapper_name(
        space_id=id,
        wrapper_id=wrapper_id,
        name=data.name,
    )
    await _attach_item_permissions(container, id, updated_items)
    return [
        IntegrationKnowledgeAssembler.to_space_knowledge_model(item)
        for item in updated_items
    ]


@router.delete(
    "/{id}/knowledge/integrations/wrappers/{wrapper_id}/",
    status_code=204,
    description="Remove an integration knowledge wrapper and its items from a space.",
    responses={**responses.get_responses([403, 404]), **_SYNCING_RESPONSE},
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def delete_integration_knowledge_wrapper(
    id: UUID,
    wrapper_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.integration_knowledge_service()
    await service.remove_wrapper_knowledge(
        space_id=id,
        wrapper_id=wrapper_id,
    )


# Declared before the {integration_knowledge_id} routes so "sync-progress" is
# not read as an item id.
@router.get(
    "/{id}/knowledge/integrations/sync-progress/",
    response_model=IntegrationSyncProgressList,
    description="Live progress of the integration knowledge syncs running in a "
    "space. Items that are not syncing are absent.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def get_integration_knowledge_sync_progress(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.integration_knowledge_service()
    knowledge_ids = await service.list_readable_knowledge_ids(space_id=id)
    items = await container.sharepoint_sync_progress_store().get_many(knowledge_ids)
    return IntegrationSyncProgressList(items=items)


@router.post(
    "/{id}/knowledge/integrations/sync-details/",
    response_model=IntegrationSyncDetailsList,
    description="Read bounded sync history windows and latest skipped files for several imports.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def get_integration_sync_details(
    id: UUID,
    data: IntegrationSyncDetailsRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    # Check membership once before looking up any requested item. Reject the
    # whole batch if one id is not visible; never return another tenant's data.
    readable = set(
        await container.integration_knowledge_service().list_readable_knowledge_ids(id)
    )
    offsets = {item.integration_knowledge_id: item.offset for item in data.items}
    if not offsets.keys() <= readable:
        raise NotFoundException()
    pages = await container.sync_log_repo().get_windows(
        offsets, tenant_id=container.user().tenant_id, limit=data.limit
    )
    return IntegrationSyncDetailsList(
        items=[
            IntegrationSyncDetails(
                integration_knowledge_id=knowledge_id,
                history=PaginatedSyncLogList(
                    items=[SyncLog.from_domain(log) for log in page.logs],
                    total_count=page.total,
                    page_size=data.limit,
                    offset=offsets[knowledge_id],
                ),
                skipped=(
                    skipped_documents(page.logs[0] if page.logs else None)
                    if offsets[knowledge_id] == 0
                    else None
                ),
            )
            for knowledge_id, page in pages.items()
        ]
    )


@router.patch(
    "/{id}/knowledge/integrations/{integration_knowledge_id}/",
    response_model=IntegrationKnowledgePublic,
    description="Rename integration knowledge in a space.",
    responses={**responses.get_responses([400, 403, 404]), **_SYNCING_RESPONSE},
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def update_integration_knowledge(
    id: UUID,
    integration_knowledge_id: UUID,
    data: UpdateIntegrationKnowledgeRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.integration_knowledge_service()
    knowledge = await service.update_knowledge_name(
        space_id=id,
        integration_knowledge_id=integration_knowledge_id,
        name=data.name,
    )
    await _attach_item_permissions(container, id, [knowledge])
    return IntegrationKnowledgeAssembler.to_space_knowledge_model(knowledge)


@router.get(
    "/{id}/knowledge/integrations/{integration_knowledge_id}/documents/",
    response_model=IntegrationDocumentsPage,
    description="List the indexed documents of an integration knowledge item, "
    "with their folder relative to the imported item. `q` matches the title, "
    "the path or a property value.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def get_integration_knowledge_documents(
    id: UUID,
    integration_knowledge_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    q: Annotated[
        str | None,
        Query(
            max_length=200,
            description="Matches the title, the path or a property value",
        ),
    ] = None,
    sort: Annotated[IntegrationDocumentSort, Query()] = "path",
    order: Annotated[SortOrder, Query()] = "asc",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_PAGE_OFFSET)] = 0,
):
    service = container.integration_knowledge_service()
    knowledge = await service.get_readable_knowledge(
        space_id=id, integration_knowledge_id=integration_knowledge_id
    )
    descending = order == "desc"
    page = await container.info_blob_repo().get_integration_knowledge_page(
        knowledge.id,
        q=q,
        url_anchor=document_url_anchor(knowledge),
        sort=sort,
        descending=descending,
        limit=limit,
        offset=offset,
    )
    items = document_items(page.items, knowledge)
    if sort == "path":
        items = ordered_by_relative_path(items, descending=descending)
    return IntegrationDocumentsPage(
        items=items,
        total_count=page.total_count,
        limit=limit,
        offset=offset,
        total_size=page.total_size,
    )


@router.get(
    "/{id}/knowledge/integrations/{integration_knowledge_id}/documents/skipped/",
    response_model=IntegrationSkippedDocuments,
    description="Files the latest sync of an integration knowledge item skipped, "
    "with the reason for each.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def get_integration_knowledge_skipped_documents(
    id: UUID,
    integration_knowledge_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.integration_knowledge_service()
    await service.require_readable_knowledge(
        space_id=id, integration_knowledge_id=integration_knowledge_id
    )
    sync_logs = await container.sync_log_repo().get_by_integration_knowledge(
        integration_knowledge_id, tenant_id=container.user().tenant_id, limit=1
    )
    return skipped_documents(sync_logs[0] if sync_logs else None)


@router.post(
    "/{id}/knowledge/integrations/{integration_knowledge_id}/sync/",
    response_model=JobPublic,
    status_code=202,
    description="Trigger a full re-sync of integration knowledge. Returns a job to track progress.",
    responses=_ORGANIZATION_TOKEN_RESPONSES,
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_INTEGRATION_KNOWLEDGE_ACCESS_REASON,
)
async def trigger_integration_full_sync(
    id: UUID,
    integration_knowledge_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    _user_for_creation: None = Depends(require_user_for_creation),
):
    service = container.integration_knowledge_service()

    job, (space, knowledge) = await service.trigger_full_sync(
        space_id=id,
        integration_knowledge_id=integration_knowledge_id,
    )

    await _audit_integration_knowledge(
        container,
        action=ActionType.INTEGRATION_KNOWLEDGE_SYNCED,
        knowledge=knowledge,
        space=space,
        description=f"Triggered full sync for {knowledge.integration_type} knowledge '{knowledge.name}' in space '{space.name}'",
    )

    return job


@router.post(
    "/{id}/members/",
    response_model=SpaceMember,
    description="Add a user as a member of a space with a given role.",
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def add_space_member(
    id: UUID,
    add_space_member_req: AddSpaceMemberRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.space_service()
    current_user = container.user()

    # Add member
    member = await service.add_member(
        id, member_id=add_space_member_req.id, role=add_space_member_req.role
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space = await service.get_space(id)
    except Exception:
        pass

    # Get member info for context (graceful degradation if member fetch fails)
    member_user = None
    try:
        user_service = container.user_service()
        member_user = await user_service.get_user(add_space_member_req.id)
    except Exception:
        pass

    # Build extra context with member-specific information
    extra = {
        "member": {
            "id": str(add_space_member_req.id),
            "name": member_user.username if member_user else None,
            "email": member_user.email if member_user else None,
        },
        "role": add_space_member_req.role,
    }

    # Audit logging
    member_display = (
        member_user.username or member_user.email if member_user else "member"
    )
    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.SPACE_MEMBER_ADDED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Added {member_display} to space '{space.name if space else 'unknown'}' with role '{add_space_member_req.role}'",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=space if space else member,
            space=space,
            extra=extra,
        ),
    )

    return member


@router.patch(
    "/{id}/members/{user_id}/",
    response_model=SpaceMember,
    description="Change a space member's role.",
    responses=responses.get_responses([403, 404, 400]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def change_role_of_member(
    id: UUID,
    user_id: UUID,
    update_space_member_req: UpdateSpaceMemberRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.space_service()
    current_user = container.user()

    # Snapshot context for audit log (graceful degradation pattern)
    space = None
    member_user = None

    try:
        space = await service.get_space(id)
    except Exception as e:
        logger.warning(f"Failed to fetch space context for audit log: {e}")

    try:
        user_service = container.user_service()
        member_user = await user_service.get_user(user_id)
    except Exception as e:
        logger.warning(f"Failed to fetch member context for audit log: {e}")

    # Get current member to track old role
    current_member = await service.get_space_member(id, user_id)
    old_role = current_member.role

    # Change role
    updated_member = await service.change_role_of_member(
        id, user_id, update_space_member_req.role
    )

    # Build extra context with member-specific information
    extra = {
        "member": {
            "id": str(user_id),
            "name": member_user.username if member_user else None,
            "email": member_user.email if member_user else None,
        },
    }

    # Build changes dict for role change
    changes = {
        "role": {
            "old": old_role,
            "new": update_space_member_req.role,
        },
    }

    # Audit logging with full context
    member_display = member_user.username if member_user else "member"
    space_display = space.name if space else "space"

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.ROLE_MODIFIED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Changed role of {member_display} in {space_display} from {old_role} to {update_space_member_req.role}",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=space if space else updated_member,
            space=space,
            changes=changes,
            extra=extra,
        ),
    )

    return updated_member


@router.delete(
    "/{id}/members/{user_id}/",
    status_code=204,
    description="Remove a member from a space.",
    responses=responses.get_responses([403, 404, 400]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def remove_space_member(
    id: UUID,
    user_id: UUID,
    container: ApiKeyRevokingContainer,
):
    service = container.space_service()
    current_user = container.user()

    # 1. Snapshot data BEFORE deletion (graceful degradation pattern)
    member_snapshot = {"id": str(user_id), "name": None, "email": None}
    space = None

    try:
        space = await service.get_space(id)
    except Exception as e:
        logger.warning(f"Failed to fetch space context for audit log: {e}")

    try:
        user_service = container.user_service()
        member_user = await user_service.get_user(user_id)
        if member_user:
            member_snapshot = {
                "id": str(member_user.id),
                "name": member_user.username,
                "email": member_user.email,
            }
    except Exception as e:
        logger.warning(f"Failed to fetch member context for audit log: {e}")

    # 2. Perform the actual deletion
    await service.remove_member(id, user_id)

    # 3. Audit logging with full context (snapshot pattern)
    space_name = space.name if space else "space"
    member_name = member_snapshot["name"] or "member"

    # Build extra context for member being removed
    extra = {
        "member": member_snapshot,
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.SPACE_MEMBER_REMOVED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Removed {member_name} from {space_name}",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=space
            if space
            else type("FallbackTarget", (), {"id": id, "name": None})(),
            space=space,
            extra=extra,
        ),
    )


# Group Member Endpoints


@router.get(
    "/{id}/group-members/",
    response_model=PaginatedResponse[SpaceGroupMember],
    responses=responses.get_responses([403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def get_space_group_members(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """List all user groups that are members of this space."""
    service = container.space_service()

    space = await service.get_space(id)
    group_members = list(space.group_members.values())

    return protocol.to_paginated_response(group_members)


@router.post(
    "/{id}/group-members/",
    response_model=SpaceGroupMember,
    status_code=201,
    description="Attach a user group to a space. Groups cannot be attached to personal spaces.",
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def add_space_group_member(
    id: UUID,
    request: AddSpaceGroupMemberRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """Attach a user group to a space. Groups cannot be attached to personal spaces."""
    service = container.space_service()
    current_user = container.user()

    member = await service.add_group_member(
        space_id=id,
        group_id=request.id,
        role=request.role,
    )

    space = None
    try:
        space = await service.get_space(id)
    except Exception as e:
        logger.warning(f"Failed to fetch space context for audit log: {e}")

    extra = {
        "group": {
            "id": str(request.id),
            "name": member.name,
            "user_count": member.user_count,
        },
        "role": request.role,
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.SPACE_MEMBER_ADDED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Added group '{member.name}' to space '{space.name if space else 'unknown'}' with role '{request.role}'",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=space if space else member,
            space=space,
            extra=extra,
        ),
    )

    return member


@router.patch(
    "/{id}/group-members/{group_id}/",
    response_model=SpaceGroupMember,
    description="Change the role of a user group in a space.",
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def change_group_member_role(
    id: UUID,
    group_id: UUID,
    request: UpdateSpaceGroupMemberRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """Change the role of a user group in a space."""
    service = container.space_service()
    current_user = container.user()

    current_group_member = await service.get_group_member(id, group_id)
    old_role = current_group_member.role

    updated_group_member = await service.change_group_member_role(
        space_id=id,
        group_id=group_id,
        new_role=request.role,
    )

    # Get space for context (graceful degradation if space fetch fails)
    space = None
    try:
        space = await service.get_space(id)
    except Exception as e:
        logger.warning(f"Failed to fetch space context for audit log: {e}")

    extra = {
        "group": {
            "id": str(group_id),
            "name": updated_group_member.name,
            "user_count": updated_group_member.user_count,
        },
    }

    changes = {
        "role": {
            "old": old_role,
            "new": request.role,
        },
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.ROLE_MODIFIED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Changed role of group '{updated_group_member.name}' in space '{space.name if space else 'unknown'}' from {old_role} to {request.role}",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=space if space else updated_group_member,
            space=space,
            changes=changes,
            extra=extra,
        ),
    )

    return updated_group_member


@router.delete(
    "/{id}/group-members/{group_id}/",
    status_code=204,
    description=(
        "Remove a user group from a space. Members lose access granted via this "
        "group, but may still have access through direct membership or other groups."
    ),
    responses=responses.get_responses([400, 403, 404]),
    dependencies=[Depends(forbid_org_space)],
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason=_SPACE_OPERATION_ACCESS_REASON,
)
async def remove_space_group_member(
    id: UUID,
    group_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """Remove a user group from a space.

    All members of the group will lose access through this group membership.
    Note: Users may still have access through direct membership or other groups.
    """
    service = container.space_service()
    current_user = container.user()

    # Snapshot data BEFORE deletion
    group_snapshot = {"id": str(group_id), "name": None, "user_count": 0}
    space = None

    try:
        space = await service.get_space(id)
        group_member = space.group_members.get(group_id)
        if group_member:
            group_snapshot = {
                "id": str(group_id),
                "name": group_member.name,
                "user_count": group_member.user_count,
            }
    except Exception as e:
        logger.warning(f"Failed to fetch context for audit log: {e}")

    # Perform the actual deletion
    await service.remove_group_member(space_id=id, group_id=group_id)

    extra = {
        "group": group_snapshot,
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.SPACE_MEMBER_REMOVED,
        entity_type=EntityType.SPACE,
        entity_id=id,
        description=f"Removed group '{group_snapshot['name'] or 'group'}' from space '{space.name if space else 'unknown'}'",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=space
            if space
            else type("FallbackTarget", (), {"id": id, "name": None})(),
            space=space,
            extra=extra,
        ),
    )


@router.get(
    "/type/personal/",
    response_model=SpacePublic,
    description="Get the current user's personal space.",
    responses=responses.get_responses([]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="Personal space lookup and creation are scoped to the authenticated user.",
    effect_on_get=_PERSONAL_SPACE_ON_GET,
)
async def get_personal_space(
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.space_init_service()

    space = await service.get_personal_space()

    return await _space_response(container, space)


@router.get(
    "/type/organization/",
    response_model=SpacePublic,
    description="Get the organization (tenant) space. Requires admin permission.",
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Only tenant administrators may manage the organization space.",
    effect_on_get=_TENANT_HUB_ON_GET,
)
async def get_organization_space(
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service = container.space_init_service()

    space = await service.get_or_create_tenant_space()

    return await _space_response(container, space)
