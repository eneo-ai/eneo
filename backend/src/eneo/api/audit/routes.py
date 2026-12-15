"""FastAPI routes for audit logging."""

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Optional, Sequence, cast
from uuid import UUID

import redis.exceptions
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.api.audit.access_session import (
    AuditAccess,
    audit_container,
    require_audit_access,
    session_expired,
    set_session_cookie,
)

# Import config routes
from eneo.api.audit.config_routes import router as config_router
from eneo.api.audit.retention_schemas import (
    RetentionPolicyResponse,
    RetentionPolicyUpdateRequest,
)
from eneo.api.audit.schemas import (
    AccessJustificationRequest,
    AccessJustificationResponse,
    AuditLogListResponse,
    AuditLogResponse,
    ExportJobRequest,
    ExportJobResponse,
    ExportJobStatusResponse,
)
from eneo.audit.application.audit_metadata import recorded_actor
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.actor_types import ActorType
from eneo.audit.domain.audit_log import AuditLog
from eneo.audit.domain.entity_types import EntityType
from eneo.audit.domain.export_job import ExportJob
from eneo.audit.domain.outcome import Outcome
from eneo.audit.infrastructure.audit_log_repo_impl import AuditLogRepositoryImpl
from eneo.authentication.auth_models import audit_actor_for
from eneo.authentication.endpoint_access import (
    Authentication,
    Authorization,
    authenticates,
    endpoint_access,
)
from eneo.authentication.signed_urls import (
    AUDIT_EXPORT_DOWNLOAD_MAXIMUM_EXPIRY_SECONDS,
    generate_audit_export_download_token,
    verify_audit_export_download_token,
)
from eneo.database.tables.users_table import Users
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.main.exceptions import AuthenticationException, UnauthorizedException
from eneo.redis.rate_limit import (
    RateLimitConfig,
    RateLimitExceededError,
    RateLimitServiceUnavailableError,
    build_rate_limit_key,
    enforce_rate_limit,
    raise_rate_limited,
)
from eneo.roles.permissions import Permission
from eneo.server.dependencies.container import get_container
from eneo.server.protocol import responses

_AUDIT_ADMIN_ACCESS_REASON = (
    "This operation requires Permission.ADMIN before accessing tenant resources."
)

logger = logging.getLogger(__name__)

_AUDIT_SESSION_RATE_LIMIT = RateLimitConfig(
    max_requests=5, window_seconds=3600, key_prefix="rate_limit:audit_session"
)

_AUDIT_LOG_VIEW_ON_GET = (
    "Audited read: records AUDIT_LOG_VIEWED with the session's justification and "
    "slides the audit session's idle expiry (Redis TTL and cookie). Recording the "
    "access is the purpose of the audit trail; the logs go only to the caller."
)
_AUDIT_USER_LOGS_ON_GET = (
    "Audited read: records AUDIT_LOG_VIEWED with the session's justification and "
    "slides the audit session's idle expiry. Recording the access is the purpose of "
    "the audit trail; the logs go only to the caller."
)
_AUDIT_EXPORT_ON_GET = (
    "Audited read: records AUDIT_LOG_EXPORTED (or the failed attempt) with the "
    "session's justification and slides the audit session's idle expiry. Recording "
    "the access is the purpose of the audit trail; the logs go only to the caller."
)
_AUDIT_EXPORT_STATUS_ON_GET = (
    "Slides the audit session's idle expiry, as every read under an access session "
    "does. Nothing else changes; the status goes only to the caller."
)
_DEFAULT_RETENTION_ON_GET = (
    "Creates the tenant's default 365-day retention policy on first read (INSERT "
    "... ON CONFLICT DO NOTHING); the result is the default the read reports either "
    "way."
)

router = APIRouter(prefix="/audit", tags=["audit"])


def parse_action_list(
    actions: Annotated[
        Optional[list[str]],
        Query(
            description="Filter by multiple action types (comma-separated or repeated)",
        ),
    ] = None,
) -> Optional[list[ActionType]]:
    """
    Parse query parameters that could be:
    1. Standard repeated: ?actions=user_created&actions=assistant_created
    2. Comma-separated: ?actions=user_created,assistant_created
    3. Mixed: ?actions=user_created,assistant_created&actions=other

    This handles the mismatch between frontend SDK serialization (comma-separated)
    and FastAPI's default list parsing (repeated params).
    """
    if not actions:
        return None

    parsed_actions: list[ActionType] = []

    for item in actions:
        # Split each item by comma in case it's comma-separated
        parts = [p.strip() for p in item.split(",")]
        for part in parts:
            if not part:
                continue
            try:
                parsed_actions.append(ActionType(part))
            except ValueError:
                raise HTTPException(
                    status_code=422,
                    detail=f"Invalid action type: '{part}'. See /api/v1/audit/config/actions for valid types.",
                )

    return parsed_actions if parsed_actions else None


# Include config routes
router.include_router(config_router)

_RECORDED_ACTOR_DESCRIPTION = (
    " `metadata.actor` is the attribution recorded when the event happened and is "
    "kept after that user or API key is deleted. Rows without it (older rows, and "
    "events whose caller passed only an actor id) show the user's current details "
    "from `actor_id`."
)
_EXPORT_ACTOR_DESCRIPTION = (
    " Exports return each row's stored metadata unchanged, with no live lookup:"
    " `metadata.actor` is the attribution recorded when the event happened and is"
    " kept after that user or API key is deleted."
)
_ACTOR_FILTER_DESCRIPTION = (
    " The `actor_id` filter also matches the API key and the recorded actor "
    "identity, so a deleted user's or key's events are still found."
)


async def _enrich_logs_with_actor_info(
    logs: Sequence[AuditLog], session: AsyncSession
) -> list[dict[str, object]]:
    """
    Enrich audit logs with actor information (name/email).

    The actor recorded with the event is returned as stored. Only rows without
    one get the current user's details, for display; nothing is written back.
    """
    if not logs:
        return []

    actor_ids = list(
        set(
            log.actor_id
            for log in logs
            if log.actor_id and recorded_actor(log.metadata) is None
        )
    )

    # Fetch user information for all actors
    user_map: dict[UUID, dict[str, object]] = {}
    if actor_ids:
        query = sa.select(Users.id, Users.email, Users.username).where(
            Users.id.in_(actor_ids)
        )
        results = await session.execute(query)
        for user_id, email, username in results:
            # Handle NULL email safely - use username, email prefix, or "Unknown"
            if username:
                display_name = username
            elif email:
                display_name = email.split("@")[0]
            else:
                display_name = "Unknown"

            user_map[user_id] = {
                "id": str(user_id),
                "email": email,
                "name": display_name,
            }

    # Convert logs to response models and enrich with actor info
    enriched_logs: list[dict[str, object]] = []
    for log in logs:
        log_model = AuditLogResponse.model_validate(log)
        metadata = dict(log_model.metadata)

        actor_id = log.actor_id
        if (
            actor_id is not None
            and actor_id in user_map
            and recorded_actor(metadata) is None
        ):
            metadata["actor"] = user_map[actor_id]

        enriched_logs.append(
            log_model.model_copy(update={"metadata": metadata}).model_dump(
                mode="python"
            )
        )

    return enriched_logs


@router.delete(
    "/access-session/rate-limit",
    status_code=204,
    description="Reset the audit session rate limit for the current user (testing only).",
    responses=responses.get_responses([403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def reset_rate_limit(
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """
    Admin utility: Reset audit session rate limit for current user.

    This endpoint is only available in development/testing environments.
    Use when you get rate limited during testing.

    Requires: Authentication (JWT token or API key)
    Requires: Development/testing environment

    Note: Permission check intentionally removed to allow clearing rate limit
    even when locked out. User is still authenticated via JWT.
    """
    from eneo.worker.redis import get_redis

    current_user = container.user()

    # Permission check removed - endpoint needs to work even if rate limited
    # User is already authenticated via get_container(with_user=True)

    # Safety: Only allow in development/testing environments
    settings = get_settings()
    if not settings.testing:
        raise HTTPException(status_code=404, detail="Not found")

    redis_client = get_redis()
    rate_limit_key = build_rate_limit_key(
        current_user.id, current_user.tenant_id, _AUDIT_SESSION_RATE_LIMIT.key_prefix
    )

    try:
        deleted = await redis_client.delete(rate_limit_key)
        if deleted:
            logger.info(f"Rate limit reset for user {current_user.id}")
        else:
            logger.info(f"No rate limit found for user {current_user.id}")
    except redis.exceptions.RedisError as e:
        logger.error(f"Failed to reset rate limit: {e}", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="Rate limiting service temporarily unavailable. Please try again.",
        )

    return Response(status_code=204)


@router.post(
    "/access-session",
    response_model=AccessJustificationResponse,
    description="Create an audit access session with justification, stored server-side.",
    responses=responses.get_responses([400, 403, 429, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
)
async def create_access_session(
    request: AccessJustificationRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """
    Create an audit access session with justification.

    Stores the access justification securely in Redis (server-side) instead of
    exposing it in URL parameters. Returns an HTTP-only cookie with session ID.

    Security Features:
    - Justification never appears in URLs or browser history
    - Session ID stored in HTTP-only cookie (prevents XSS)
    - Automatic expiration after 1 hour
    - Tenant isolation validation
    - Instant revocation capability

    Requires: Authentication (JWT token or API key)
    Requires: Admin permissions

    Returns: Session creation confirmation with HTTP-only cookie set
    """
    from eneo.worker.redis import get_redis

    current_user = container.user()

    # Input validation for security and resource protection
    if len(request.category) > 64:
        raise HTTPException(
            status_code=400, detail="Category too long (maximum 64 characters)"
        )
    if len(request.description) > 2048:
        raise HTTPException(
            status_code=400, detail="Description too long (maximum 2048 characters)"
        )
    if len(request.description.strip()) < 10:
        raise HTTPException(
            status_code=400, detail="Description too short (minimum 10 characters)"
        )

    # Rate limiting: 5 sessions per hour per user (atomic operation to prevent race conditions)
    redis_client = get_redis()

    try:
        rate_limit_result = await enforce_rate_limit(
            redis_client=redis_client,
            user_id=current_user.id,
            tenant_id=current_user.tenant_id,
            config=_AUDIT_SESSION_RATE_LIMIT,
        )
        count = rate_limit_result.current_count
    except RateLimitExceededError as exc:
        message = (
            "Rate limit exceeded. Maximum 5 audit session creations per hour allowed."
        )
        # This route answered the bare string before the envelope.
        raise_rate_limited(exc.result, message, legacy_detail=message)
    except RateLimitServiceUnavailableError:
        raise HTTPException(
            status_code=503,
            detail="Rate limiting service temporarily unavailable. Please try again.",
        )

    # Create session in Redis (using injected service)
    session_service = container.audit_session_service()
    session_id = await session_service.create_session(
        user_id=current_user.id,
        tenant_id=current_user.tenant_id,
        category=request.category,
        description=request.description,
    )

    # Sanitize inputs for audit logging (prevent log injection)
    safe_category = request.category.replace("\n", " ").replace("\r", " ")
    safe_description = request.description.replace("\n", " ").replace("\r", " ")

    # Audit log session creation for compliance (with error handling to prevent orphaned sessions)
    audit_service = container.audit_service()
    try:
        await audit_service.log(
            tenant_id=current_user.tenant_id,
            user=current_user,
            action=ActionType.AUDIT_SESSION_CREATED,
            entity_type=EntityType.AUDIT_LOG,
            entity_id=current_user.tenant_id,
            description=f"Created audit access session: {safe_category}",
            metadata={
                "session_id": session_id,
                "justification": {
                    "category": safe_category,
                    "description": safe_description,
                },
                "rate_limit": {
                    "count": count,
                    "max": 5,
                    "period_seconds": 3600,
                },
            },
        )
    except Exception as e:
        # If audit logging fails, revoke the session to prevent orphaned sessions
        logger.error(f"Audit logging failed, revoking session: {e}", exc_info=True)
        await session_service.revoke_session(session_id)
        raise HTTPException(
            status_code=503,
            detail="Audit logging service temporarily unavailable. Please try again.",
        )

    # Create response with session cookie
    response = JSONResponse(
        content={
            "status": "session_created",
            "message": "Access session created successfully",
        }
    )

    set_session_cookie(response, session_id)

    return response


@router.get(
    "/logs",
    response_model=AuditLogListResponse,
    description=(
        "List audit logs for the authenticated user's tenant."
        + _RECORDED_ACTOR_DESCRIPTION
        + _ACTOR_FILTER_DESCRIPTION
    ),
    responses=responses.get_responses([401, 403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
    effect_on_get=_AUDIT_LOG_VIEW_ON_GET,
)
async def list_audit_logs(
    actions: Annotated[Optional[list[ActionType]], Depends(parse_action_list)],
    container: Annotated[Container, Depends(audit_container)],
    access: Annotated[AuditAccess, Depends(require_audit_access)],
    actor_id: Annotated[Optional[UUID], Query(description="Filter by actor")] = None,
    action: Annotated[
        Optional[ActionType],
        Query(description="Filter by single action type (deprecated, use actions)"),
    ] = None,
    from_date: Annotated[
        Optional[datetime], Query(description="Filter from date")
    ] = None,
    to_date: Annotated[Optional[datetime], Query(description="Filter to date")] = None,
    search: Annotated[
        Optional[str],
        Query(
            min_length=3,
            max_length=100,
            description="Search entity names in log descriptions (min 3 chars)",
        ),
    ] = None,
    page: Annotated[int, Query(ge=1, description="Page number")] = 1,
    page_size: Annotated[int, Query(ge=1, le=1000, description="Page size")] = 100,
):
    """
    List audit logs for the authenticated user's tenant.

    Security:
    - Requires active audit access session (via HTTP-only cookie)
    - Session must contain valid justification
    - Justification stored server-side (Redis) - never in URLs

    Access Control:
    - Admins only: View all actions in their tenant

    Requires: Authentication (JWT token or API key)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    """

    current_user = container.user()
    session = cast(AsyncSession, container.session())

    audit_service = container.audit_service()

    # Get the logs first to know how many records were actually returned
    logs, total_count = await audit_service.get_logs(
        tenant_id=current_user.tenant_id,
        actor_id=actor_id,
        action=action,
        actions=actions,
        from_date=from_date,
        to_date=to_date,
        search=search,
        page=page,
        page_size=page_size,
    )

    total_pages = (total_count + page_size - 1) // page_size
    records_returned = len(logs)

    # Build comprehensive metadata for compliance tracking
    metadata: dict[str, object] = {
        # Core access information
        "records_returned": records_returned,
        "total_matching_records": total_count,
        "viewing_page": page,
        "total_pages": total_pages,
        "has_more_pages": page < total_pages,
    }

    # Add applied filters (only non-default values to show intent)
    filters_applied: dict[str, object] = {}
    if actor_id:
        filters_applied["actor_id"] = str(actor_id)
    if actions:
        filters_applied["action_types"] = [a.value for a in actions]
    elif action:
        filters_applied["action_type"] = action.value
    if from_date:
        filters_applied["from_date"] = from_date.isoformat()
    if to_date:
        filters_applied["to_date"] = to_date.isoformat()
    if search:
        filters_applied["search"] = search

    if filters_applied:
        metadata["filters_applied"] = filters_applied
        metadata["filtered_view"] = True
    else:
        metadata["filtered_view"] = False
        metadata["access_type"] = "full_audit_review"

    # Add context about what period of logs they're seeing
    if logs and logs[-1].created_at and logs[0].created_at:
        oldest_log_date = logs[-1].created_at
        newest_log_date = logs[0].created_at
        metadata["date_range_viewed"] = {
            "oldest": oldest_log_date.isoformat(),
            "newest": newest_log_date.isoformat(),
        }

    metadata["access_justification"] = access.justification()

    # Build concise, human-readable description
    description_parts = ["Viewed audit logs"]
    if filters_applied:
        description_parts.append("(filtered")
        if page > 1:
            description_parts.append(f", page {page}")
        description_parts.append(")")
    elif page > 1:
        description_parts.append(f"(page {page})")
    description = " ".join(description_parts)

    # Log the audit access with comprehensive metadata
    await audit_service.log(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.AUDIT_LOG_VIEWED,
        entity_type=EntityType.AUDIT_LOG,
        entity_id=current_user.tenant_id,  # Use tenant_id as entity_id for audit logs
        description=description,
        metadata=metadata,
    )

    # Enrich logs with actor information for UI display
    enriched_logs = await _enrich_logs_with_actor_info(logs, session)

    # Create response object
    response_data = AuditLogListResponse.model_validate(
        {
            "logs": enriched_logs,
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }
    )

    # Convert to JSON response so we can set cookie
    response = JSONResponse(
        content=response_data.model_dump(mode="json"), status_code=200
    )

    # The server-side session was just extended; give the browser's cookie the
    # same fresh hour so an active reader is not asked for a reason again.
    set_session_cookie(response, access.session_id)

    return response


@router.get(
    "/logs/user/{user_id}",
    response_model=AuditLogListResponse,
    description=(
        "Get all audit logs where the user is actor or target (GDPR Article 15 "
        "export). The user counts as actor also through the recorded actor "
        "identity, so their events are found after the account is deleted."
        + _RECORDED_ACTOR_DESCRIPTION
    ),
    responses=responses.get_responses([401, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
    effect_on_get=_AUDIT_USER_LOGS_ON_GET,
)
async def get_user_logs(
    user_id: Annotated[UUID, Path(..., description="User ID for GDPR export")],
    container: Annotated[Container, Depends(audit_container)],
    access: Annotated[AuditAccess, Depends(require_audit_access)],
    from_date: Annotated[
        Optional[datetime], Query(description="Filter from date")
    ] = None,
    to_date: Annotated[Optional[datetime], Query(description="Filter to date")] = None,
    page: Annotated[int, Query(ge=1, description="Page number")] = 1,
    page_size: Annotated[int, Query(ge=1, le=1000, description="Page size")] = 100,
):
    """
    Get all logs where user is actor OR target (GDPR Article 15 export).

    Returns audit logs involving the user in any capacity.

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    Security: Only returns logs for the authenticated user's tenant
    """

    current_user = container.user()
    session = cast(AsyncSession, container.session())

    audit_service = container.audit_service()

    # Get the logs first to know actual results
    logs, total_count = await audit_service.get_user_logs(
        tenant_id=current_user.tenant_id,
        user_id=user_id,
        from_date=from_date,
        to_date=to_date,
        page=page,
        page_size=page_size,
    )

    total_pages = (total_count + page_size - 1) // page_size
    records_returned = len(logs)

    # Build comprehensive metadata for compliance tracking
    metadata: dict[str, object] = {
        "target_user_id": str(user_id),
        "purpose": "GDPR Article 15 data subject access request",
        "access_justification": access.justification(),
        "records_returned": records_returned,
        "total_matching_records": total_count,
        "viewing_page": page,
        "total_pages": total_pages,
        "has_more_pages": page < total_pages,
    }

    if from_date:
        metadata["from_date"] = from_date.isoformat()
    if to_date:
        metadata["to_date"] = to_date.isoformat()

    # Add context about what period of logs they're seeing
    if logs and logs[-1].created_at and logs[0].created_at:
        oldest_log_date = logs[-1].created_at
        newest_log_date = logs[0].created_at
        metadata["date_range_viewed"] = {
            "oldest": oldest_log_date.isoformat(),
            "newest": newest_log_date.isoformat(),
        }

    # Build concise description for GDPR access
    description = "GDPR export: Viewed user audit logs"
    if page > 1:
        description += f" (page {page})"

    # Log the GDPR export access
    await audit_service.log(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.AUDIT_LOG_VIEWED,
        entity_type=EntityType.USER,
        entity_id=user_id,
        description=description,
        metadata=metadata,
    )

    # Enrich logs with actor information for UI display
    enriched_logs = await _enrich_logs_with_actor_info(logs, session)

    return AuditLogListResponse.model_validate(
        {
            "logs": enriched_logs,
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }
    )


@router.get(
    "/logs/export",
    response_model=None,
    description=(
        "Export audit logs to CSV or JSON Lines format. Default limit is 50,000 "
        "records (configurable via max_records, max 100,000); the response includes "
        "an X-Records-Truncated header when the limit is hit. CSV rows take Actor ID "
        "from the recorded actor when `actor_id` is empty and end with an Actor Name "
        "column from it." + _EXPORT_ACTOR_DESCRIPTION + _ACTOR_FILTER_DESCRIPTION
    ),
    responses=responses.get_responses([401, 403, 413]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
    effect_on_get=_AUDIT_EXPORT_ON_GET,
)
async def export_audit_logs(
    container: Annotated[Container, Depends(audit_container)],
    access: Annotated[AuditAccess, Depends(require_audit_access)],
    user_id: Annotated[
        Optional[UUID], Query(description="User ID for GDPR export")
    ] = None,
    actor_id: Annotated[Optional[UUID], Query(description="Filter by actor")] = None,
    action: Annotated[
        Optional[ActionType], Query(description="Filter by action type")
    ] = None,
    from_date: Annotated[
        Optional[datetime], Query(description="Filter from date")
    ] = None,
    to_date: Annotated[Optional[datetime], Query(description="Filter to date")] = None,
    format: Annotated[str, Query(description="Export format: csv or json")] = "csv",
    max_records: Annotated[
        Optional[int],
        Query(
            ge=1,
            le=100000,
            description="Maximum records to export (default: 50000, max: 100000)",
        ),
    ] = None,
):
    """
    Export audit logs to CSV or JSON Lines format.

    Supported formats:
    - csv: Comma-separated values (default, Excel-compatible)
    - json: JSON Lines format (one JSON object per line, for large exports)

    Use user_id for GDPR Article 15 data subject access requests.

    Memory Protection:
    - Default limit: 50,000 records (configurable via max_records parameter)
    - Response includes X-Records-Truncated header if limit was hit
    - Response includes X-Total-Records header with total matching count

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    Security: Only exports logs for the authenticated user's tenant
    """
    from eneo.audit.application.audit_export_service import ExportTooLargeError
    from eneo.audit.domain.constants import MAX_EXPORT_RECORDS_DEFAULT

    current_user = container.user()

    audit_service = container.audit_service()
    audit_export_service = container.audit_export_service()

    # Normalize format
    export_format = format.lower().strip()
    if export_format not in ["csv", "json"]:
        export_format = "csv"  # Default to CSV for invalid formats

    # Apply default export limit if not specified
    effective_max_records = (
        max_records if max_records is not None else MAX_EXPORT_RECORDS_DEFAULT
    )

    # Build comprehensive metadata for compliance tracking
    metadata: dict[str, object] = {
        "export_format": export_format.upper(),
        "export_type": "GDPR_EXPORT" if user_id else "AUDIT_EXPORT",
        "access_justification": access.justification(),
    }

    # Add applied filters to show what was exported
    filters_applied: dict[str, object] = {}
    if user_id:
        filters_applied["user_id"] = str(user_id)
        metadata["purpose"] = "GDPR Article 15 data portability"
    if actor_id:
        filters_applied["actor_id"] = str(actor_id)
    if action:
        filters_applied["action_type"] = action.value
    if from_date:
        filters_applied["from_date"] = from_date.isoformat()
    if to_date:
        filters_applied["to_date"] = to_date.isoformat()

    if filters_applied:
        metadata["filters_applied"] = filters_applied
        metadata["filtered_export"] = True
    else:
        metadata["filtered_export"] = False
        metadata["export_scope"] = "full_audit_trail"

    # Count records that will be exported (for compliance tracking)
    if user_id:
        _export_logs, export_count = await audit_service.get_user_logs(
            tenant_id=current_user.tenant_id,
            user_id=user_id,
            from_date=from_date,
            to_date=to_date,
            page=1,
            page_size=1,  # Just get count
        )
    else:
        _export_logs, export_count = await audit_service.get_logs(
            tenant_id=current_user.tenant_id,
            actor_id=actor_id,
            action=action,
            from_date=from_date,
            to_date=to_date,
            page=1,
            page_size=1,  # Just get count
        )

    # Determine if truncation will occur
    is_truncated = export_count > effective_max_records
    records_exported = min(export_count, effective_max_records)

    metadata["total_records_exported"] = records_exported
    metadata["total_records_matching"] = export_count
    metadata["was_truncated"] = is_truncated
    metadata["max_records_limit"] = effective_max_records

    # Build concise description for export
    if user_id:
        description = f"GDPR export: User audit logs ({export_format.upper()})"
    else:
        description = f"Exported audit logs ({export_format.upper()}"
        if filters_applied:
            description += ", filtered"
        description += ")"

    if is_truncated:
        description += f" [truncated to {effective_max_records} of {export_count}]"

    # Generate timestamp for filename
    timestamp = datetime.now().isoformat().split("T")[0]

    # Build response headers for truncation info
    response_headers = {
        "X-Total-Records": str(export_count),
        "X-Records-Truncated": "true" if is_truncated else "false",
        "X-Max-Records-Limit": str(effective_max_records),
    }

    try:
        if export_format == "json":
            content = await audit_export_service.export_jsonl(
                tenant_id=current_user.tenant_id,
                user_id=user_id,
                actor_id=actor_id,
                action=action,
                from_date=from_date,
                to_date=to_date,
                max_records=effective_max_records,
            )
            response_headers["Content-Disposition"] = (
                f"attachment; filename=audit_logs_{timestamp}.jsonl"
            )
            response = Response(
                content=content,
                media_type="application/x-ndjson",
                headers=response_headers,
            )
        else:
            content = await audit_export_service.export_csv(
                tenant_id=current_user.tenant_id,
                user_id=user_id,
                actor_id=actor_id,
                action=action,
                from_date=from_date,
                to_date=to_date,
                max_records=effective_max_records,
            )
            response_headers["Content-Disposition"] = (
                f"attachment; filename=audit_logs_{timestamp}.csv"
            )
            response = Response(
                content=content,
                media_type="text/csv",
                headers=response_headers,
            )
    except ExportTooLargeError as exc:
        await audit_service.log(
            tenant_id=current_user.tenant_id,
            user=current_user,
            action=ActionType.AUDIT_LOG_EXPORTED,
            entity_type=EntityType.AUDIT_LOG,
            entity_id=current_user.tenant_id,
            description=f"{description} (failed)",
            metadata=metadata,
            outcome=Outcome.FAILURE,
            error_message=str(exc),
        )
        raise HTTPException(status_code=413, detail=str(exc))
    except Exception as exc:
        await audit_service.log(
            tenant_id=current_user.tenant_id,
            user=current_user,
            action=ActionType.AUDIT_LOG_EXPORTED,
            entity_type=EntityType.AUDIT_LOG,
            entity_id=current_user.tenant_id,
            description=f"{description} (failed)",
            metadata=metadata,
            outcome=Outcome.FAILURE,
            error_message=str(exc),
        )
        raise

    # Log the export after successful generation
    await audit_service.log(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.AUDIT_LOG_EXPORTED,
        entity_type=EntityType.AUDIT_LOG,
        entity_id=current_user.tenant_id,
        description=description,
        metadata=metadata,
    )

    return response


# ============================================================================
# Async Export Endpoints (Background Job with Progress Tracking)
# ============================================================================


@router.post(
    "/logs/export/async",
    response_model=ExportJobResponse,
    description=(
        "Request an async background export of audit logs and receive a job ID. "
        "Limited to 2 concurrent exports per tenant; generated files are "
        "auto-deleted after 24 hours."
        + _EXPORT_ACTOR_DESCRIPTION
        + _ACTOR_FILTER_DESCRIPTION
    ),
    responses=responses.get_responses([401, 403, 429]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
)
async def request_async_export(
    request: ExportJobRequest,
    container: Annotated[Container, Depends(audit_container)],
    access: Annotated[AuditAccess, Depends(require_audit_access)],
):
    """
    Request async export of audit logs.

    Returns immediately with a job_id. Poll /logs/export/{job_id}/status for progress.
    Download via /logs/export/{job_id}/download when complete.

    Advantages over sync export:
    - Handles 1M-10M+ records without timeout
    - Progress tracking for long exports
    - Cancellation support
    - Constant memory usage (~50MB)

    Limitations:
    - Max 2 concurrent exports per tenant
    - Files auto-deleted after 24 hours

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    """
    from uuid import uuid4

    from eneo.audit.application.audit_task_params import (
        AuditExportTaskParams,
        ExportFormat,
    )
    from eneo.audit.infrastructure.export_job_manager import ExportJobManager
    from eneo.jobs.job_manager import job_manager
    from eneo.jobs.job_models import Task
    from eneo.jobs.task_models import TaskParams

    current_user = container.user()
    settings = get_settings()

    # Get Redis client and create job manager
    redis = container.redis_client()
    export_job_manager = ExportJobManager(redis)

    # Check concurrent export limit
    active_jobs = await export_job_manager.count_active_jobs(current_user.tenant_id)
    if active_jobs >= settings.export_max_concurrent_per_tenant:
        raise HTTPException(
            status_code=429,
            detail=f"Maximum {settings.export_max_concurrent_per_tenant} concurrent exports allowed. "
            f"Please wait for existing exports to complete or cancel them.",
        )

    # Validate and normalize format
    export_format = "jsonl" if request.format == "json" else request.format

    # Generate job ID
    job_id = uuid4()

    # Create job in Redis
    await export_job_manager.create_job(
        job_id=job_id,
        tenant_id=current_user.tenant_id,
        format=export_format,
    )

    # Build task params
    task_params = AuditExportTaskParams(
        tenant_id=current_user.tenant_id,
        user_id=request.user_id,
        actor_id=request.actor_id,
        action=request.action,
        from_date=request.from_date,
        to_date=request.to_date,
        format=ExportFormat(export_format),
        max_records=request.max_records,
    )

    # Enqueue to ARQ
    await job_manager.enqueue(
        Task.EXPORT_AUDIT_LOGS,
        job_id=job_id,
        params=cast(TaskParams, task_params.to_dict()),
    )

    # Log the export request
    audit_service = container.audit_service()

    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.AUDIT_LOG_EXPORTED,
        entity_type=EntityType.AUDIT_LOG,
        entity_id=job_id,
        description=f"Async export requested ({export_format.upper()})",
        metadata={
            "export_format": export_format.upper(),
            "export_type": "GDPR_EXPORT" if request.user_id else "AUDIT_EXPORT",
            "job_id": str(job_id),
            "async": True,
            "access_justification": access.justification(),
        },
    )

    return ExportJobResponse(
        job_id=job_id,
        status="pending",
        message="Export job created. Poll /logs/export/{job_id}/status for progress.",
    )


@router.get(
    "/logs/export/{job_id}/status",
    response_model=ExportJobStatusResponse,
    description="Get the status and progress of an async export job.",
    responses=responses.get_responses([401, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
    effect_on_get=_AUDIT_EXPORT_STATUS_ON_GET,
)
async def get_export_status(
    job_id: Annotated[UUID, Path(..., description="Export job ID")],
    container: Annotated[Container, Depends(audit_container)],
    access: Annotated[AuditAccess, Depends(require_audit_access)],
):
    """
    Get export job status with progress.

    Poll this endpoint to track export progress.
    When status is 'completed', use the download_url to get the file, or in a
    browser the short-lived signed_download_url.

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    """
    from eneo.audit.infrastructure.export_job_manager import ExportJobManager

    current_user = container.user()

    # Get job status from Redis
    redis = container.redis_client()
    export_job_manager = ExportJobManager(redis)

    job = await export_job_manager.get_job(current_user.tenant_id, job_id)

    if not job:
        raise HTTPException(
            status_code=404,
            detail="Export job not found or expired",
        )

    # Build download URLs if completed
    download_url = None
    signed_download_url = None
    if job.status.value == "completed" and job.file_path:
        download_url = f"/api/v1/audit/logs/export/{job_id}/download"
        issued_at = int(time.time())
        actor_id, _actor_type = audit_actor_for(current_user)
        token = generate_audit_export_download_token(
            job_id,
            issued_at + AUDIT_EXPORT_DOWNLOAD_MAXIMUM_EXPIRY_SECONDS,
            current_user.tenant_id,
            access_session_id=access.session_id,
            actor_id=actor_id,
            issued_at=issued_at,
        )
        signed_download_url = (
            f"/api/v1/audit/logs/export/{job_id}/signed-download?token={token}"
        )

    return ExportJobStatusResponse(
        job_id=job.job_id,
        status=job.status.value,
        progress=job.progress,
        total_records=job.total_records,
        processed_records=job.processed_records,
        format=job.format,
        file_size_bytes=job.file_size_bytes,
        error_message=job.error_message,
        download_url=download_url,
        signed_download_url=signed_download_url,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        expires_at=job.expires_at,
    )


@router.get(
    "/logs/export/{job_id}/download",
    response_model=None,
    description=(
        "Download the completed export file for an async export job. "
        "Files are auto-deleted after 24 hours."
    ),
    responses=responses.get_responses([400, 401, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
    effect_on_get=_AUDIT_EXPORT_ON_GET,
)
async def download_export(
    job_id: Annotated[UUID, Path(..., description="Export job ID")],
    container: Annotated[Container, Depends(audit_container)],
    access: Annotated[AuditAccess, Depends(require_audit_access)],
):
    """
    Download completed export file.

    Only available when job status is 'completed'.
    Files are auto-deleted after 24 hours.

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    """
    from eneo.audit.infrastructure.export_job_manager import ExportJobManager

    current_user = container.user()

    # Get job from Redis
    redis = container.redis_client()
    export_job_manager = ExportJobManager(redis)

    job = await export_job_manager.get_job(current_user.tenant_id, job_id)

    response = _export_file_response(job)
    actor_id, actor_type = audit_actor_for(current_user)
    await _record_export_download(
        container.audit_service(),
        job=cast(ExportJob, job),
        access=access,
        actor_id=actor_id,
        actor_type=actor_type,
        signed_link=False,
    )
    return response


@dataclass(frozen=True)
class ExportDownloadGrant:
    """What a valid export download token says."""

    tenant_id: UUID
    access_session_id: str
    actor_id: UUID | None


@authenticates(Authentication.SIGNED_URL)
def authorize_export_token(
    job_id: UUID,
    token: Annotated[str, Query(description="Short-lived audit export token")],
) -> ExportDownloadGrant:
    payload = verify_audit_export_download_token(token)
    if payload is None:
        raise AuthenticationException("Invalid or expired token")
    if payload["job_id"] != str(job_id):
        raise UnauthorizedException("Token not valid for this export")
    actor_id = payload.get("actor_id")
    return ExportDownloadGrant(
        tenant_id=UUID(payload["tenant_id"]),
        access_session_id=payload["access_session_id"],
        actor_id=UUID(actor_id) if actor_id else None,
    )


@router.get(
    "/logs/export/{job_id}/signed-download",
    response_class=Response,
    response_model=None,
    description="Stream a completed export using the short-lived URL returned by its status.",
    responses={
        200: {
            "description": "The completed export file",
            "content": {
                "text/csv": {"schema": {"type": "string", "format": "binary"}},
                "application/x-ndjson": {
                    "schema": {"type": "string", "format": "binary"}
                },
            },
        },
        **responses.get_responses([400, 401, 403, 404]),
    },
)
@endpoint_access(
    authentication=Authentication.SIGNED_URL,
    authorization=Authorization.SIGNED_URL,
    reason=(
        "An admin-issued token grants access only to one export and tenant for 60 "
        "seconds, and only while the audit access session it was issued under lasts."
    ),
)
async def download_export_signed(
    job_id: UUID,
    grant: Annotated[ExportDownloadGrant, Depends(authorize_export_token)],
    container: Annotated[Container, Depends(get_container())],
):
    from eneo.audit.infrastructure.export_job_manager import ExportJobManager

    # The link carries no cookie, so the session it was issued under is looked
    # up by the id in the token: ended or of another tenant, the link is dead.
    session = await container.audit_session_service().get_session(
        grant.access_session_id
    )
    if session is None or session["tenant_id"] != str(grant.tenant_id):
        raise session_expired()

    job = await ExportJobManager(container.redis_client()).get_job(
        grant.tenant_id, job_id
    )
    response = _export_file_response(job)
    await _record_export_download(
        container.audit_service(),
        job=cast(ExportJob, job),
        access=AuditAccess.of(grant.access_session_id, session),
        actor_id=grant.actor_id,
        actor_type=ActorType.USER if grant.actor_id else ActorType.SYSTEM,
        signed_link=True,
    )
    return response


async def _record_export_download(
    audit_service: AuditService,
    *,
    job: ExportJob,
    access: AuditAccess,
    actor_id: UUID | None,
    actor_type: ActorType,
    signed_link: bool,
) -> None:
    """Record that a finished export file left the server, and why."""
    await audit_service.log(
        tenant_id=job.tenant_id,
        actor_id=actor_id,
        actor_type=actor_type,
        action=ActionType.AUDIT_LOG_EXPORTED,
        entity_type=EntityType.AUDIT_LOG,
        entity_id=job.job_id,
        description=f"Downloaded audit log export ({job.format.upper()})",
        metadata={
            "export_format": job.format.upper(),
            "job_id": str(job.job_id),
            "async": True,
            "download": "signed_link" if signed_link else "session",
            "total_records_exported": job.total_records,
            "access_justification": access.justification(),
        },
        outcome=Outcome.SUCCESS,
    )


def _export_file_response(job: ExportJob | None):
    import os

    from fastapi.responses import FileResponse

    if not job:
        raise HTTPException(
            status_code=404,
            detail="Export job not found or expired",
        )

    if job.status.value != "completed":
        raise HTTPException(
            status_code=400,
            detail=f"Export job is not completed. Current status: {job.status.value}",
        )

    if not job.file_path or not os.path.exists(job.file_path):
        raise HTTPException(
            status_code=404,
            detail="Export file not found. It may have been cleaned up.",
        )

    # Generate filename
    timestamp = job.created_at.strftime("%Y-%m-%d")
    extension = "csv" if job.format == "csv" else "jsonl"
    filename = f"audit_logs_{timestamp}.{extension}"

    # Determine media type
    media_type = "text/csv" if job.format == "csv" else "application/x-ndjson"

    return FileResponse(
        path=job.file_path,
        filename=filename,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "X-Total-Records": str(job.total_records),
            "Referrer-Policy": "no-referrer",
        },
    )


@router.post(
    "/logs/export/{job_id}/cancel",
    response_model=None,
    description="Cancel an in-progress async export job.",
    responses=responses.get_responses([400, 401, 403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
)
async def cancel_export(
    job_id: Annotated[UUID, Path(..., description="Export job ID")],
    container: Annotated[Container, Depends(audit_container)],
    _access: Annotated[AuditAccess, Depends(require_audit_access)],
):
    """
    Cancel an in-progress export.

    Only works for jobs in 'pending' or 'processing' state.
    The worker will stop processing and clean up the partial file.

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    Requires: Active audit access session with justification
    """
    from eneo.audit.infrastructure.export_job_manager import ExportJobManager

    current_user = container.user()

    # Get job manager
    redis = container.redis_client()
    export_job_manager = ExportJobManager(redis)

    # Try to cancel
    success = await export_job_manager.set_cancelled(current_user.tenant_id, job_id)

    if not success:
        # Check if job exists
        job = await export_job_manager.get_job(current_user.tenant_id, job_id)
        if not job:
            raise HTTPException(
                status_code=404,
                detail="Export job not found or expired",
            )
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Job in '{job.status.value}' state cannot be cancelled. "
                f"Only 'pending' or 'processing' jobs can be cancelled.",
            )

    return {
        "status": "cancellation_requested",
        "message": "Export job cancellation requested",
    }


@router.get(
    "/retention-policy",
    response_model=RetentionPolicyResponse,
    description="Get the current audit log retention policy for the tenant.",
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
    effect_on_get=_DEFAULT_RETENTION_ON_GET,
)
async def get_retention_policy(
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """
    Get the current retention policy for your tenant.

    Returns audit log retention policy configuration.

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    """
    from eneo.audit.application.retention_service import RetentionService

    current_user = container.user()
    session = cast(AsyncSession, container.session())

    retention_service = RetentionService(session)
    policy = await retention_service.get_policy(current_user.tenant_id)

    # Map to response model (convert from RetentionPolicyModel to RetentionPolicyResponse)
    return RetentionPolicyResponse.model_validate(policy.model_dump())


@router.put(
    "/retention-policy",
    response_model=RetentionPolicyResponse,
    description="Update the audit log retention policy for the tenant.",
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason=_AUDIT_ADMIN_ACCESS_REASON,
)
async def update_retention_policy(
    request: RetentionPolicyUpdateRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """
    Update the audit log retention policy for your tenant.

    Configure audit log retention for compliance and security tracking.

    Audit Log Retention:
    - Minimum: 1 day (Recommended: 90+ days for compliance)
    - Maximum: 2555 days (~7 years, Swedish statute of limitations)
    - Default: 365 days (Swedish Arkivlagen)

    Note: Conversation retention is configured at the Assistant, App, or Space level.
    Tenant-level conversation retention has been removed to prevent accidental data loss.

    The system automatically runs a daily job to delete audit logs older than
    the retention period.

    Requires: Authentication (JWT token or API key via X-API-Key header)
    Requires: Admin permissions
    """
    from eneo.audit.application.retention_service import RetentionService
    from eneo.audit.domain.action_types import ActionType
    from eneo.audit.domain.entity_types import EntityType

    current_user = container.user()
    session = cast(AsyncSession, container.session())

    retention_service = RetentionService(session)

    # Get old policy for change tracking
    old_policy = await retention_service.get_policy(current_user.tenant_id)

    # Update policy
    policy = await retention_service.update_policy(
        tenant_id=current_user.tenant_id,
        retention_days=request.retention_days,
        # Conversation retention removed from API - only settable at Assistant/App/Space level
    )

    # Audit logging for retention policy change
    audit_repo = AuditLogRepositoryImpl(session)
    audit_service = AuditService(audit_repo)

    await audit_service.log_async(
        tenant_id=current_user.tenant_id,
        user=current_user,
        action=ActionType.TENANT_SETTINGS_UPDATED,
        entity_type=EntityType.TENANT_SETTINGS,
        entity_id=current_user.tenant_id,
        description=f"Updated audit log retention policy from {old_policy.retention_days} to {policy.retention_days} days",
        metadata={
            "actor": {
                "id": str(current_user.id),
                "name": current_user.username,
                "email": current_user.email,
            },
            "target": {
                "tenant_id": str(current_user.tenant_id),
                "policy_type": "audit_log_retention",
            },
            "changes": {
                "retention_days": {
                    "old": old_policy.retention_days,
                    "new": policy.retention_days,
                }
            },
        },
    )

    # Map to response model (convert from RetentionPolicyModel to RetentionPolicyResponse)
    return RetentionPolicyResponse.model_validate(policy.model_dump())
