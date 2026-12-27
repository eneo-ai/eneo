import logging
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import TypedDict

from eneo.apps.app_runs.api.app_run_models import (
    AppRunPublic,
    AppRunSparse,
    RunAppRequest,
)
from eneo.apps.apps.api.app_models import AppPublic, AppUpdateRequest

# Audit logging - module level imports for consistency
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.authentication.api_key_notification_auto_follow import (
    auto_follow_on_publish,
)
from eneo.authentication.auth_models import ApiKeyNotificationTargetType
from eneo.authentication.endpoint_access import (
    Authentication,
    Authorization,
    endpoint_access,
)
from eneo.files.file_models import File
from eneo.main.container.container import Container
from eneo.main.models import NOT_PROVIDED, PaginatedResponse, is_provided
from eneo.prompts.api.prompt_models import PromptSparse
from eneo.server import protocol
from eneo.server.dependencies.container import get_container
from eneo.server.protocol import responses
from eneo.skills.presentation.skill_assembler import (
    skill_binding_audit_entries,
    skill_binding_references_from_input,
)

router = APIRouter()
logger = logging.getLogger(__name__)
WITH_USER_CONTAINER = get_container(with_user=True)
USER_CONTAINER = Depends(WITH_USER_CONTAINER)
API_KEY_REVOKING_CONTAINER = Depends(
    get_container(with_user=True, transaction_scope="function")
)
USER_UPLOAD_ADMISSION_CONTAINER = Depends(
    get_container(with_user=True, with_upload_admission=True)
)


class AttachmentChange(TypedDict):
    id: str
    name: str


@router.get(
    "/{id}/",
    response_model=AppPublic,
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def get_app(
    id: UUID,
    container: Container = USER_UPLOAD_ADMISSION_CONTAINER,
):
    service = container.app_service()
    assembler = container.app_assembler()

    app, permissions = await service.get_app(id)

    return assembler.from_app_to_model(app, permissions=permissions)


@router.patch(
    "/{id}/",
    description="Update an app by id.",
    response_model=AppPublic,
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def update_app(
    id: UUID,
    update_service_req: AppUpdateRequest,
    request: Request,
    container: Container = USER_UPLOAD_ADMISSION_CONTAINER,
):
    if (
        update_service_req.skill_bindings is not None
        and getattr(request.state, "api_key", None) is not None
    ):
        raise HTTPException(
            status_code=403,
            detail="Skill binding changes require a session token.",
        )

    service = container.app_service()
    assembler = container.app_assembler()
    current_user = container.user()
    space_service = container.space_service()

    # Get old state
    before_skill_entries: list[dict[str, object]] | None = None
    if update_service_req.skill_bindings is not None:
        before_skill_entries = skill_binding_audit_entries(
            await container.skill_repo().list_app_bindings(app_id=id)
        )

    completion_model_id = (
        update_service_req.completion_model.id
        if update_service_req.completion_model is not None
        else None
    )
    transcription_model_id = (
        update_service_req.transcription_model.id
        if update_service_req.transcription_model is not None
        else None
    )
    prompt_text = (
        update_service_req.prompt.text
        if update_service_req.prompt is not None
        else None
    )
    prompt_description = (
        update_service_req.prompt.description
        if update_service_req.prompt is not None
        else None
    )

    # Handle icon_id: check if it was provided in the request
    request_dict = update_service_req.model_dump(exclude_unset=True)
    icon_id = NOT_PROVIDED
    if "icon_id" in request_dict:
        icon_id = update_service_req.icon_id

    skill_references = None
    if update_service_req.skill_bindings is not None:
        skill_references = skill_binding_references_from_input(
            update_service_req.skill_bindings
        )

    update = await service.update_app(
        app_id=id,
        name=update_service_req.name,
        description=update_service_req.description,
        completion_model_id=completion_model_id,
        completion_model_kwargs=update_service_req.completion_model_kwargs,
        input_fields=update_service_req.input_fields,
        attachment_ids=update_service_req.attachments,
        prompt_text=prompt_text,
        prompt_description=prompt_description,
        transcription_model_id=transcription_model_id,
        data_retention_days=update_service_req.data_retention_days,
        icon_id=icon_id,
        skill_references=skill_references,
    )
    app, old_app = update.app, update.previous

    # Get space for context (after app is updated)
    space = None
    if app.space_id:
        try:
            space = await space_service.get_space(app.space_id)
        except Exception:
            # If space retrieval fails, continue without it
            space = None

    # Helper function to track attachment changes
    def get_attachment_changes(
        old_attachments: list[File] | None,
        new_attachments: list[File] | None,
    ) -> tuple[list[AttachmentChange], list[AttachmentChange]]:
        """Compare attachment lists and return added/removed items."""
        old_items: dict[str, str] = {
            str(att.id): att.name for att in (old_attachments or [])
        }
        new_items: dict[str, str] = {
            str(att.id): att.name for att in (new_attachments or [])
        }

        added: list[AttachmentChange] = [
            {"id": k, "name": new_items[k]} for k in new_items if k not in old_items
        ]
        removed: list[AttachmentChange] = [
            {"id": k, "name": old_items[k]} for k in old_items if k not in new_items
        ]

        return added, removed

    # Track comprehensive changes
    changes: dict[str, object] = {}
    change_summary: list[str] = []

    # Name change
    if update_service_req.name and update_service_req.name != old_app.name:
        changes["name"] = {"old": old_app.name, "new": update_service_req.name}
        change_summary.append("name")

    # Description change (with preview for long text)
    if (
        update_service_req.description is not None
        and update_service_req.description != old_app.description
    ):
        old_desc = old_app.description or ""
        new_desc = update_service_req.description or ""

        # Create preview for long descriptions
        old_preview = old_desc[:50] + "..." if len(old_desc) > 50 else old_desc
        new_preview = new_desc[:50] + "..." if len(new_desc) > 50 else new_desc

        changes["description"] = {
            "old": old_preview if old_desc else None,
            "new": new_preview if new_desc else None,
        }
        change_summary.append("description")

    # Prompt change
    if update_service_req.prompt is not None:
        old_prompt_text = old_app.prompt.text if old_app.prompt else ""
        new_prompt_text = update_service_req.prompt.text or ""

        if new_prompt_text != old_prompt_text:
            # Create preview of prompt text
            prompt_preview = (
                new_prompt_text[:50] + "..."
                if len(new_prompt_text) > 50
                else new_prompt_text
            )
            changes["prompt"] = {
                "changed": True,
                "preview": prompt_preview if new_prompt_text else "Removed prompt",
            }
            change_summary.append("prompt")

    # Model changes
    old_completion_model = old_app.completion_model
    new_completion_model = app.completion_model
    if (
        completion_model_id
        and old_completion_model is not None
        and completion_model_id != old_completion_model.id
    ):
        changes["model"] = {
            "old": old_completion_model.nickname,
            "new": new_completion_model.nickname if new_completion_model else None,
            "old_id": str(old_completion_model.id),
            "new_id": str(completion_model_id),
        }
        change_summary.append("model")

    # Model behavior parameters (temperature, top_p)
    if update_service_req.completion_model_kwargs is not None:
        # Temperature
        old_temperature = (
            old_app.completion_model_kwargs.temperature
            if old_app.completion_model_kwargs
            else None
        )
        new_temperature = update_service_req.completion_model_kwargs.temperature

        if old_temperature != new_temperature and new_temperature is not None:
            changes["temperature"] = {"old": old_temperature, "new": new_temperature}
            if "parameters" not in change_summary:
                change_summary.append("parameters")

        # Top-p
        old_top_p = (
            old_app.completion_model_kwargs.top_p
            if old_app.completion_model_kwargs
            else None
        )
        new_top_p = update_service_req.completion_model_kwargs.top_p

        if old_top_p != new_top_p and new_top_p is not None:
            changes["top_p"] = {"old": old_top_p, "new": new_top_p}
            if "parameters" not in change_summary:
                change_summary.append("parameters")

    # Input fields changes
    if update_service_req.input_fields is not None:
        old_fields = old_app.input_fields or []
        new_fields = update_service_req.input_fields or []

        # Compare input fields
        old_field_dict = {
            i: {
                "type": f.type.value if hasattr(f.type, "value") else str(f.type),
                "description": f.description,
            }
            for i, f in enumerate(old_fields)
        }
        new_field_dict = {
            i: {
                "type": f.type.value if hasattr(f.type, "value") else str(f.type),
                "description": f.description,
            }
            for i, f in enumerate(new_fields)
        }

        if old_field_dict != new_field_dict:
            changes["input_fields"] = {
                "old_count": len(old_fields),
                "new_count": len(new_fields),
                "modified": True,
            }
            change_summary.append("input fields")

    # Attachments changes
    if update_service_req.attachments is not None:
        attachments_added, attachments_removed = get_attachment_changes(
            old_app.attachments, app.attachments
        )

        if attachments_added or attachments_removed:
            attachment_changes = {}
            if attachments_added:
                attachment_changes["added"] = attachments_added
            if attachments_removed:
                attachment_changes["removed"] = attachments_removed
            changes["attachments"] = attachment_changes
            change_summary.append("attachments")

    # Data retention changes
    if is_provided(update_service_req.data_retention_days):
        old_retention = old_app.data_retention_days
        new_retention = update_service_req.data_retention_days

        if old_retention != new_retention:
            changes["data_retention_days"] = {
                "old": old_retention,
                "new": new_retention,
            }
            change_summary.append("retention")

    # Transcription model changes, also when the update itself assigned one
    old_transcription_model = old_app.transcription_model
    new_transcription_model = app.transcription_model
    if new_transcription_model is not None and (
        old_transcription_model is None
        or new_transcription_model.id != old_transcription_model.id
    ):
        changes["transcription_model"] = {
            "old": old_transcription_model.nickname
            if old_transcription_model is not None
            else None,
            "new": new_transcription_model.nickname,
        }
        change_summary.append("transcription model")

    if before_skill_entries is not None:
        after_skill_entries = skill_binding_audit_entries(
            await container.skill_repo().list_app_bindings(app_id=id)
        )
        if before_skill_entries != after_skill_entries:
            changes["skills"] = {
                "old": before_skill_entries,
                "new": after_skill_entries,
            }
            change_summary.append("Skills")

    # Build extra context
    extra = {
        "summary": f"Modified {', '.join(change_summary)}"
        if change_summary
        else "No changes detected",
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.APP_UPDATED,
        entity_type=EntityType.APP,
        entity_id=id,
        description=f"Updated app '{app.name}'",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=app,
            space=space,
            changes=changes,
            extra=extra,
        ),
    )

    return assembler.from_app_to_model(app, permissions=update.permissions)


@router.delete(
    "/{id}/",
    description="Delete an app by id.",
    status_code=204,
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def delete_app(
    id: UUID,
    container: Container = API_KEY_REVOKING_CONTAINER,
):
    service = container.app_service()
    current_user = container.user()
    space_service = container.space_service()

    # Get app details BEFORE deletion (snapshot pattern)
    app, _ = await service.get_app(id)

    # Get space for context
    space = None
    if app.space_id:
        try:
            space = await space_service.get_space(app.space_id)
        except Exception:
            # If space retrieval fails, continue without it
            space = None

    # Build extra context capturing what was deleted
    extra = {
        "model": app.completion_model.nickname if app.completion_model else None,
        "created_at": app.created_at.isoformat()
        if hasattr(app, "created_at") and app.created_at
        else None,
    }

    # Delete app
    await service.delete_app(id)

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.APP_DELETED,
        entity_type=EntityType.APP,
        entity_id=id,
        description=f"Deleted app '{app.name}'",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=app,
            space=space,
            extra=extra,
        ),
    )


@router.post(
    "/{id}/runs/",
    description="Queue a run for an app by id.",
    status_code=203,
    response_model=AppRunPublic,
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def run_app(
    id: UUID,
    run_app_req: RunAppRequest,
    container: Container = USER_CONTAINER,
):
    service = container.app_run_service()
    assembler = container.app_run_assembler()
    current_user = container.user()

    file_ids = [file.id for file in run_app_req.files]
    app_run = await service.queue_app_run(id, file_ids=file_ids, text=run_app_req.text)

    # Get app for context
    app_info = None
    space = None
    try:
        app_service = container.app_service()
        app_info, _ = await app_service.get_app(id)
        if app_info.space_id:
            space_service = container.space_service()
            space = await space_service.get_space(app_info.space_id)
    except Exception:
        pass

    # Build extra context for app execution
    extra = {
        "run_id": str(app_run.id),
        "file_count": len(file_ids),
        "has_text_input": bool(run_app_req.text),
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.APP_EXECUTED,
        entity_type=EntityType.APP,
        entity_id=id,
        description=f"Executed app '{app_info.name if app_info else 'unknown'}' (run_id: {app_run.id})",
        metadata=AuditMetadata.standard(
            actor=current_user,
            target=app_info
            if app_info
            else type("FallbackTarget", (), {"id": id, "name": None})(),
            space=space,
            extra=extra,
        ),
    )

    return assembler.from_app_run_to_model(app_run)


@router.get(
    "/{id}/runs/",
    response_model=PaginatedResponse[AppRunSparse],
    responses=responses.get_responses([400, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def get_app_runs(
    id: UUID,
    container: Container = USER_CONTAINER,
):
    service = container.app_run_service()
    assembler = container.app_run_assembler()

    app_runs = await service.get_app_runs(app_id=id)
    app_runs_public = [
        assembler.from_app_run_to_sparse_model(app_run) for app_run in app_runs
    ]

    return protocol.to_paginated_response(app_runs_public)


@router.get(
    "/{id}/prompts/",
    response_model=PaginatedResponse[PromptSparse],
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def get_prompts(
    id: UUID,
    container: Container = USER_CONTAINER,
):
    service = container.app_service()
    assembler = container.prompt_assembler()

    prompts = await service.get_prompts_by_app(id)
    prompts = [assembler.from_prompt_to_model(prompt) for prompt in prompts]

    return protocol.to_paginated_response(prompts)


@router.post(
    "/{id}/publish/",
    description="Publish or unpublish an app by id.",
    response_model=AppPublic,
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="AppService enforces app permissions and space membership.",
)
async def publish_app(
    id: UUID,
    published: bool,
    container: Container = USER_UPLOAD_ADMISSION_CONTAINER,
):
    service = container.app_service()
    assembler = container.app_assembler()
    user = container.user()
    space_service = container.space_service()

    # Publish/unpublish app
    app, permissions = await service.publish_app(app_id=id, publish=published)

    # Get space for context (after app is retrieved)
    space = None
    if app.space_id:
        try:
            space = await space_service.get_space(app.space_id)
        except Exception:
            # If space retrieval fails, continue without it
            space = None

    # Build extra context
    extra = {
        "published": published,
        "action": "published" if published else "unpublished",
    }

    audit_service = container.audit_service()
    await audit_service.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=ActionType.APP_PUBLISHED,
        entity_type=EntityType.APP,
        entity_id=id,
        description=f"{'Published' if published else 'Unpublished'} app '{app.name}'",
        metadata=AuditMetadata.standard(
            actor=user,
            target=app,
            space=space,
            extra=extra,
        ),
    )

    if published:
        try:
            session = cast(AsyncSession, container.session())
            await auto_follow_on_publish(
                session=session,
                user=user,
                target_type=ApiKeyNotificationTargetType.APP,
                target_id=id,
            )
        except Exception:
            logger.exception(
                "Failed to auto-follow API key expiry notifications for published app %s",
                id,
            )

    return assembler.from_app_to_model(app=app, permissions=permissions)
