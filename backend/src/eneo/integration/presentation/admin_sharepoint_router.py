import logging
import secrets
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Optional, cast
from uuid import UUID

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, status

from eneo.authentication.endpoint_access import Authentication, endpoint_access
from eneo.integration.application.tenant_sharepoint_app_service import (
    TenantSharePointAppService,
)
from eneo.integration.domain.entities.sharepoint_subscription import (
    SharePointSubscription,
)
from eneo.integration.domain.entities.user_integration import UserIntegration
from eneo.integration.domain.repositories.tenant_sharepoint_app_repo import (
    SignInReplacedError,
)
from eneo.integration.infrastructure.auth_service.base_auth_service import (
    OAuthClientRejectedError,
    OAuthCodeRejectedError,
    token_exchange_rejection,
)
from eneo.integration.infrastructure.auth_service.service_account_auth_service import (
    ServiceAccountAuthService,
)
from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
    TenantAppAuthService,
)
from eneo.integration.infrastructure.content_service.types import (
    SharePointTokenProtocol,
)
from eneo.integration.infrastructure.oauth_state_store import OauthStateStore
from eneo.integration.presentation.admin_models import (
    ServiceAccountAuthCallback,
    ServiceAccountAuthStart,
    ServiceAccountAuthStartResponse,
    ServiceAccountReauthStart,
    SharePointSubscriptionPublic,
    SubscriptionRenewalResult,
    TenantAppTestResult,
    TenantSharePointAppCreate,
    TenantSharePointAppPublic,
)
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.main.logging import get_logger
from eneo.observability.error_log import log_error
from eneo.observability.error_text import user_visible_error
from eneo.roles.permissions import Permission
from eneo.server.dependencies.container import get_container
from eneo.settings.encryption_service import EncryptionService
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.integration.domain.entities.tenant_sharepoint_app import (
        TenantSharePointApp,
    )

logger = get_logger(__name__)
router = APIRouter()

OAUTH_STATE_PREFIX = "sharepoint:oauth_state:"


def _oauth_state_store(container: Container) -> OauthStateStore:
    # The blob may carry the Entra client secret for the first sign-in, so it
    # never sits in Redis as plaintext.
    return OauthStateStore(
        container.redis_client(),
        prefix=OAUTH_STATE_PREFIX,
        encryption_service=container.encryption_service(),
    )


def _require_sharepoint_webhook_client_state() -> str:
    """Require webhook clientState to be configured before enabling SharePoint."""
    settings = get_settings()
    client_state = settings.sharepoint_webhook_client_state
    if not client_state or not client_state.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "SHAREPOINT_WEBHOOK_CLIENT_STATE must be configured before enabling "
                "SharePoint integration."
            ),
        )
    return client_state.strip()


def _require_timestamp(value: datetime | None, field_name: str) -> datetime:
    if value is None:
        raise ValueError(f"{field_name} is missing")
    return value


def _to_app_public(
    app: "TenantSharePointApp", encryption_service: EncryptionService
) -> TenantSharePointAppPublic:
    return TenantSharePointAppPublic(
        id=app.id,
        tenant_id=app.tenant_id,
        client_id=app.client_id,
        client_secret_masked=encryption_service.mask_secret(app.client_secret),
        tenant_domain=app.tenant_domain,
        is_active=app.is_active,
        auth_method=app.auth_method,
        service_account_email=app.service_account_email,
        certificate_path=app.certificate_path,
        auth_status=app.auth_status,
        last_auth_error=app.last_auth_error,
        last_auth_error_at=app.last_auth_error_at,
        last_auth_success_at=app.last_auth_success_at,
        created_by=app.created_by,
        created_at=_require_timestamp(app.created_at, "app.created_at"),
        updated_at=_require_timestamp(app.updated_at, "app.updated_at"),
    )


def _to_subscription_public(
    subscription: "SharePointSubscription",
    *,
    owner_email: str | None,
    owner_type: str,
) -> SharePointSubscriptionPublic:
    """Build the public model for a subscription (owner is resolved by the caller)."""
    from datetime import timezone

    now = datetime.now(timezone.utc)
    expires_in_hours = max(
        0, int((subscription.expires_at - now).total_seconds() / 3600)
    )
    return SharePointSubscriptionPublic(
        id=subscription.id,
        user_integration_id=subscription.user_integration_id,
        site_id=subscription.site_id,
        subscription_id=subscription.subscription_id,
        drive_id=subscription.drive_id,
        expires_at=subscription.expires_at,
        created_at=_require_timestamp(
            subscription.created_at, "subscription.created_at"
        ),
        is_expired=subscription.is_expired(),
        expires_in_hours=expires_in_hours,
        consecutive_renewal_failures=subscription.consecutive_renewal_failures,
        last_renewal_failed_at=subscription.last_renewal_failed_at,
        last_renewal_error=subscription.last_renewal_error,
        last_webhook_received_at=subscription.last_webhook_received_at,
        owner_email=owner_email,
        owner_type=owner_type,
    )


class _SimpleGraphToken:
    """Lightweight token wrapper compatible with subscription service."""

    def __init__(self, access_token: str) -> None:
        super().__init__()
        self.access_token = access_token
        self.base_url = "https://graph.microsoft.com"


async def _get_sharepoint_token_for_user_integration(
    user_integration: UserIntegration,
    container: Container,
) -> SharePointTokenProtocol:
    """Resolve token for both user_oauth and tenant_app integrations."""
    oauth_token_service = container.oauth_token_service()

    if user_integration.auth_type == "tenant_app":
        if not user_integration.tenant_app_id:
            raise ValueError("tenant_app integration is missing tenant_app_id")

        tenant_app_repo = container.tenant_sharepoint_app_repo()
        tenant_app = await tenant_app_repo.get_by_id(user_integration.tenant_app_id)
        if not tenant_app:
            raise ValueError(
                f"TenantSharePointApp {user_integration.tenant_app_id} not found"
            )

        access_token = await container.org_token_provider().get_access_token(tenant_app)
        return cast(SharePointTokenProtocol, _SimpleGraphToken(access_token))

    token = await oauth_token_service.get_oauth_token_by_user_integration(
        user_integration_id=user_integration.id
    )
    if not token:
        raise ValueError(
            f"No OAuth token found for user_integration {user_integration.id}"
        )
    if not token.token_type.is_sharepoint:
        raise ValueError(
            f"Token for user_integration {user_integration.id} is not a SharePoint token"
        )

    return cast(
        SharePointTokenProtocol,
        await oauth_token_service.refresh_and_update_token(token_id=token.id),
    )


@router.post(
    "/sharepoint/app",
    response_model=TenantSharePointAppPublic,
    status_code=201,
    summary="Configure tenant SharePoint app",
    description=(
        "Configure Microsoft Entra ID application credentials for organization-wide SharePoint access. "
        "This eliminates person-dependency for shared and organization spaces by using "
        "application permissions instead of delegated user permissions. "
        "Requires admin role."
    ),
    responses={
        201: {"description": "SharePoint app successfully configured"},
        400: {"description": "Invalid credentials or configuration"},
        409: {
            "description": "Another administrator changed the SharePoint configuration."
        },
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def configure_sharepoint_app(
    app_config: TenantSharePointAppCreate,
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> TenantSharePointAppPublic:
    """Configure or update the tenant's SharePoint application credentials."""
    try:
        user = container.user()
        _require_sharepoint_webhook_client_state()

        tenant_app_service: TenantSharePointAppService = (
            container.tenant_sharepoint_app_service()
        )
        tenant_app_auth_service: TenantAppAuthService = (
            container.tenant_app_auth_service()
        )
        encryption_service: EncryptionService = container.encryption_service()

        tenant_id = user.tenant_id

        from eneo.integration.domain.entities.tenant_sharepoint_app import (
            TenantSharePointApp,
        )

        temp_app = TenantSharePointApp(
            tenant_id=tenant_id,
            client_id=app_config.client_id,
            client_secret=app_config.client_secret,
            tenant_domain=app_config.tenant_domain,
            certificate_path=app_config.certificate_path,
        )

        expected_revision = await tenant_app_service.configuration_revision(tenant_id)
        success, error_msg = await tenant_app_auth_service.test_credentials(temp_app)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid credentials: {error_msg}",
            )

        app = await tenant_app_service.configure_tenant_app(
            tenant_id=tenant_id,
            expected_revision=expected_revision,
            client_id=app_config.client_id,
            client_secret=app_config.client_secret,
            tenant_domain=app_config.tenant_domain,
            certificate_path=app_config.certificate_path,
            created_by=user.id,
        )

        logger.info(
            f"Configured SharePoint app for tenant {tenant_id} by user {user.id}"
        )

        user_integration_repo = container.user_integration_repo()
        tenant_integration_repo = container.tenant_integration_repo()
        integration_repo = container.integration_repo()

        sharepoint_integrations = await tenant_integration_repo.query(
            tenant_id=tenant_id
        )
        sharepoint_integration = next(
            (
                ti
                for ti in sharepoint_integrations
                if ti.integration.integration_type == "sharepoint"
            ),
            None,
        )

        if not sharepoint_integration:
            logger.info(
                f"SharePoint TenantIntegration not found for tenant {tenant_id}, creating it"
            )

            sharepoint_system_integration = await integration_repo.one_or_none(
                integration_type="sharepoint"
            )

            if not sharepoint_system_integration:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="SharePoint integration not found in system",
                )

            from eneo.integration.domain.entities.tenant_integration import (
                TenantIntegration,
            )

            sharepoint_integration = TenantIntegration(
                tenant_id=tenant_id,
                integration=sharepoint_system_integration,
            )
            sharepoint_integration = await tenant_integration_repo.add(
                sharepoint_integration
            )
            logger.info(
                f"Created SharePoint TenantIntegration {sharepoint_integration.id} for tenant {tenant_id}"
            )

        if sharepoint_integration:
            # Tenant app integrations are person-independent (user_id=None)
            existing_integration = await user_integration_repo.one_or_none(
                tenant_integration_id=sharepoint_integration.id,
                auth_type="tenant_app",
                tenant_app_id=app.id,
            )

            if existing_integration:
                logger.info(
                    f"Found existing tenant_app integration {existing_integration.id}, updating"
                )
                try:
                    existing_integration.authenticated = True
                    await user_integration_repo.update(existing_integration)
                    logger.info(
                        f"Updated tenant_app integration {existing_integration.id}"
                    )
                except Exception as update_error:
                    log_error(
                        logger,
                        logging.ERROR,
                        "Failed to update tenant_app integration",
                        error=update_error,
                    )
                    raise
            else:
                # Create new person-independent tenant_app integration
                from eneo.integration.domain.entities.user_integration import (
                    UserIntegration,
                )

                new_user_integration = UserIntegration(
                    tenant_integration=sharepoint_integration,
                    user_id=None,  # Person-independent! Not tied to any specific user
                    authenticated=True,
                    auth_type="tenant_app",
                    tenant_app_id=app.id,
                )
                await user_integration_repo.add(new_user_integration)
                logger.info(
                    f"Created new person-independent tenant_app integration for tenant {tenant_id}"
                )

        return _to_app_public(app, encryption_service)

    except SignInReplacedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The SharePoint configuration changed. Reload it before saving.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log_error(
            logger, logging.ERROR, "Failed to configure SharePoint app", error=exc
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to configure SharePoint app",
        )


@router.get(
    "/sharepoint/app",
    response_model=Optional[TenantSharePointAppPublic],
    summary="Get tenant SharePoint app configuration",
    description=(
        "Retrieve the current SharePoint app configuration for the tenant. "
        "Client secret is masked in the response. "
        "Requires admin role."
    ),
    responses={
        200: {
            "description": "SharePoint app configuration retrieved (may be null if not configured)"
        },
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def get_sharepoint_app(
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> Optional[TenantSharePointAppPublic]:
    """Get the tenant's SharePoint app configuration."""
    try:
        user = container.user()

        tenant_app_service: TenantSharePointAppService = (
            container.tenant_sharepoint_app_service()
        )
        encryption_service: EncryptionService = container.encryption_service()

        tenant_id = user.tenant_id

        app = await tenant_app_service.get_active_app_for_tenant(tenant_id)

        if not app:
            return None

        return _to_app_public(app, encryption_service)

    except Exception as exc:
        log_error(logger, logging.ERROR, "Failed to get SharePoint app", error=exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get SharePoint app",
        )


@router.post(
    "/sharepoint/app/test",
    response_model=TenantAppTestResult,
    summary="Test SharePoint app credentials",
    description=(
        "With a body: test the given tenant-app credentials by acquiring an access "
        "token, without saving them. Without a body: do a full token round trip "
        "with the stored app (client credentials for tenant apps, the refresh "
        "token for service accounts) and record the outcome as the app's "
        "credential health. Requires admin role."
    ),
    responses={
        200: {"description": "Test completed (check success field in response)"},
        400: {"description": "No SharePoint app is configured to test"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def test_sharepoint_app_credentials(
    container: Annotated[Container, Depends(get_container(with_user=True))],
    app_config: Annotated[Optional[TenantSharePointAppCreate], Body()] = None,
) -> TenantAppTestResult:
    """Test SharePoint app credentials without saving them."""
    if app_config is None:
        return await _test_stored_sharepoint_app(container)
    try:
        user = container.user()
        logger.info(
            "Received SharePoint app test request for tenant %s by user %s "
            "(client_id_prefix=%s, tenant_domain=%s)",
            user.tenant_id,
            user.id,
            app_config.client_id[:6],
            app_config.tenant_domain,
        )

        tenant_app_auth_service: TenantAppAuthService = (
            container.tenant_app_auth_service()
        )
        tenant_id = user.tenant_id

        from eneo.integration.domain.entities.tenant_sharepoint_app import (
            TenantSharePointApp,
        )

        temp_app = TenantSharePointApp(
            tenant_id=tenant_id,
            client_id=app_config.client_id,
            client_secret=app_config.client_secret,
            tenant_domain=app_config.tenant_domain,
            certificate_path=app_config.certificate_path,
        )

        success, error_msg = await tenant_app_auth_service.test_credentials(temp_app)

        return TenantAppTestResult(
            success=success,
            error_message=error_msg,
            details="Token acquired successfully" if success else None,
        )

    except Exception as e:
        log_error(
            logger, logging.ERROR, "Failed to test SharePoint app credentials", error=e
        )
        return TenantAppTestResult(
            success=False,
            error_message=user_visible_error(e),
            details=None,
        )


async def _test_stored_sharepoint_app(container: Container) -> TenantAppTestResult:
    user = container.user()
    tenant_app_service: TenantSharePointAppService = (
        container.tenant_sharepoint_app_service()
    )
    app = await tenant_app_service.get_active_app_for_tenant(user.tenant_id)
    if app is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active SharePoint app is configured for this organization.",
        )
    success, error_msg = await container.org_token_provider().test_connection(app)
    logger.info(
        "Tested stored SharePoint app %s for tenant %s: %s",
        app.id,
        user.tenant_id,
        "ok" if success else "failed",
    )
    return TenantAppTestResult(
        success=success,
        error_message=error_msg,
        details="Token acquired successfully" if success else None,
    )


@router.delete(
    "/sharepoint/app",
    status_code=200,
    response_model=dict[str, str],
    summary="Permanently delete SharePoint app",
    description=(
        "Permanently delete the tenant's SharePoint app configuration and the "
        "organization-wide SharePoint connection that uses it (app or service "
        "account). WARNING: This action CANNOT be undone. In one request it "
        "deletes:\n"
        "- the organization-wide connections of this app\n"
        "- the SharePoint knowledge imported through them, with its documents, "
        "embeddings and sync history\n"
        "- Eneo's records of their change-notification subscriptions\n\n"
        "Personal SharePoint connections and their imports are kept, but they "
        "sign in through this app and stop syncing until an app is configured "
        "again. Subscriptions registered at Microsoft are not removed there; "
        "they expire on their own. Assistants lose the deleted knowledge. "
        "Requires admin role."
    ),
    responses={
        200: {"description": "SharePoint app permanently deleted"},
        404: {"description": "No SharePoint app configured"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def delete_sharepoint_app(
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> dict[str, str]:
    """Permanently delete the tenant's SharePoint app and all associated data."""
    try:
        user = container.user()

        tenant_app_service: TenantSharePointAppService = (
            container.tenant_sharepoint_app_service()
        )
        user_integration_repo = container.user_integration_repo()

        tenant_id = user.tenant_id

        app = await tenant_app_service.tenant_app_repo.get_by_tenant(tenant_id)
        if not app:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No SharePoint app configured for this tenant",
            )

        # CRITICAL: Delete all user_integrations that use this tenant app first
        # This triggers database CASCADE DELETE for:
        # - oauth_tokens (via user_integration_id FK)
        # - integration_knowledge (via user_integration_id FK)
        # - sharepoint_subscriptions (via user_integration_id FK)
        # - info_blobs (via integration_knowledge_id FK from integration_knowledge)
        # - info_blob_chunks (via info_blob_id FK from info_blobs)
        user_integrations = await user_integration_repo.query(tenant_app_id=app.id)

        logger.warning(
            f"Deleting {len(user_integrations)} user_integrations for SharePoint app {app.id} "
            f"(tenant {tenant_id}) - this will cascade delete all related knowledge and tokens"
        )

        for user_integration in user_integrations:
            await user_integration_repo.remove(id=user_integration.id)
            logger.info(f"Deleted user_integration {user_integration.id}")

        # Now delete the app itself
        success = await tenant_app_service.delete_app(tenant_id)

        if not success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to delete SharePoint app after cleaning up integrations",
            )

        logger.warning(
            f"Permanently deleted SharePoint app for tenant {tenant_id} by user {user.id}. "
            f"Deleted {len(user_integrations)} user_integrations and all associated data."
        )

        return {"message": "SharePoint app and all associated data permanently deleted"}

    except HTTPException:
        raise
    except Exception as exc:
        log_error(logger, logging.ERROR, "Failed to delete SharePoint app", error=exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete SharePoint app",
        )


@router.get(
    "/sharepoint/subscriptions",
    response_model=list[SharePointSubscriptionPublic],
    summary="List all SharePoint webhook subscriptions",
    description=(
        "Get all SharePoint webhook subscriptions for the tenant. "
        "Shows status, expiration time, and related integration information. "
        "Requires admin role."
    ),
    responses={
        200: {"description": "List of subscriptions retrieved"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def list_sharepoint_subscriptions(
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """List all SharePoint subscriptions for the tenant."""
    try:
        user = container.user()

        subscription_repo = container.sharepoint_subscription_repo()
        user_integration_repo = container.user_integration_repo()
        user_repo = container.user_repo()

        # Tenant-scoped lookup to avoid cross-tenant disclosure
        all_subscriptions = await subscription_repo.list_by_tenant(user.tenant_id)

        # Build a cache of user_integrations and users for efficiency
        user_integration_ids: list[UUID] = [
            sub.user_integration_id for sub in all_subscriptions
        ]
        user_integrations_map: dict[UUID, UserIntegration] = {}
        users_map: dict[UUID, UserInDB] = {}

        # Fetch all user_integrations
        for ui_id in user_integration_ids:
            try:
                ui = await user_integration_repo.one_or_none(id=ui_id)
                if ui:
                    user_integrations_map[ui_id] = ui
                    # Fetch user if user_id exists
                    if ui.user_id and ui.user_id not in users_map:
                        user_obj = await user_repo.get_user_by_id(ui.user_id)
                        if user_obj:
                            users_map[ui.user_id] = user_obj
            except Exception as e:
                log_error(
                    logger,
                    logging.WARNING,
                    "Could not fetch user_integration %s",
                    ui_id,
                    error=e,
                )

        # Convert to public models with computed fields
        result: list[SharePointSubscriptionPublic] = []
        for sub in all_subscriptions:
            # Determine owner info from the prefetched maps
            owner_email: str | None = None
            owner_type = "organization"
            ui = user_integrations_map.get(sub.user_integration_id)
            if ui and ui.user_id:
                owner_type = "user"
                user_obj = users_map.get(ui.user_id)
                if user_obj:
                    owner_email = user_obj.email

            result.append(
                _to_subscription_public(
                    sub, owner_email=owner_email, owner_type=owner_type
                )
            )

        return result

    except Exception as exc:
        log_error(
            logger, logging.ERROR, "Failed to list SharePoint subscriptions", error=exc
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list SharePoint subscriptions",
        )


@router.post(
    "/sharepoint/subscriptions/renew-expired",
    response_model=SubscriptionRenewalResult,
    summary="Renew all expired SharePoint subscriptions",
    description=(
        "Recreate all expired SharePoint webhook subscriptions for the tenant. "
        "This is useful after server downtime > 24h when subscriptions have expired. "
        "Preserves all integration relationships - assistants continue to work. "
        "Requires admin role."
    ),
    responses={
        200: {"description": "Renewal operation completed (check result for details)"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def renew_expired_subscriptions(
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """Renew all expired SharePoint subscriptions for the tenant."""
    try:
        user = container.user()

        subscription_repo = container.sharepoint_subscription_repo()
        subscription_service = container.sharepoint_subscription_service()
        user_integration_repo = container.user_integration_repo()

        # Tenant-scoped lookup to avoid cross-tenant operations
        all_subscriptions = await subscription_repo.list_by_tenant(user.tenant_id)

        # Filter expired ones
        expired_subscriptions = [sub for sub in all_subscriptions if sub.is_expired()]

        logger.info(
            f"Admin {user.id} initiated bulk renewal for {len(expired_subscriptions)} "
            f"expired subscriptions (total subscriptions: {len(all_subscriptions)})"
        )

        recreated = 0
        failed = 0
        errors: list[str] = []

        for sub in expired_subscriptions:
            try:
                user_integration = await user_integration_repo.one_or_none(
                    id=sub.user_integration_id
                )
                if not user_integration:
                    error_msg = f"User integration {sub.user_integration_id} not found for subscription {sub.id}"
                    logger.warning(error_msg)
                    errors.append(error_msg)
                    failed += 1
                    continue
                if user_integration.tenant_integration.tenant_id != user.tenant_id:
                    error_msg = f"User integration {sub.user_integration_id} does not belong to tenant {user.tenant_id}"
                    logger.warning(error_msg)
                    errors.append(error_msg)
                    failed += 1
                    continue

                try:
                    token = await _get_sharepoint_token_for_user_integration(
                        user_integration=user_integration,
                        container=container,
                    )
                except Exception as token_error:
                    log_error(
                        logger,
                        logging.ERROR,
                        "Failed to resolve token for subscription %s",
                        sub.id,
                        error=token_error,
                    )
                    errors.append(
                        f"Failed to resolve token for subscription {sub.id}: "
                        f"{user_visible_error(token_error)}"
                    )
                    failed += 1
                    continue

                # Recreate subscription
                success = await subscription_service.recreate_expired_subscription(
                    subscription=sub,
                    token=token,
                    is_onedrive=sub.is_onedrive,
                )

                if success:
                    recreated += 1
                else:
                    failed += 1
                    errors.append(f"Failed to recreate subscription {sub.id}")

            except Exception as exc:
                log_error(
                    logger,
                    logging.ERROR,
                    "Error recreating subscription %s",
                    sub.id,
                    error=exc,
                )
                failed += 1
                errors.append(f"Subscription {sub.id}: {user_visible_error(exc)}")

        result = SubscriptionRenewalResult(
            total_subscriptions=len(all_subscriptions),
            expired_count=len(expired_subscriptions),
            recreated=recreated,
            failed=failed,
            errors=errors,
        )

        logger.info(
            f"Bulk renewal complete: {recreated} recreated, {failed} failed "
            f"(out of {len(expired_subscriptions)} expired)"
        )

        return result

    except Exception as exc:
        log_error(
            logger, logging.ERROR, "Failed to renew expired subscriptions", error=exc
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to renew expired subscriptions",
        )


@router.post(
    "/sharepoint/subscriptions/recreate-all",
    response_model=SubscriptionRenewalResult,
    summary="Recreate every SharePoint subscription of the tenant",
    description=(
        "Recreate all of the tenant's SharePoint webhook subscriptions in place, "
        "whether expired or not, so Graph posts to the currently configured "
        "notification URL. Use it after the public origin changed. Preserves "
        "all integration relationships. Requires admin role."
    ),
    responses={
        200: {"description": "Recreation completed (check result for details)"},
        400: {"description": "SharePoint webhooks are not configured"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def recreate_all_subscriptions(
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> SubscriptionRenewalResult:
    user = container.user()
    subscription_repo = container.sharepoint_subscription_repo()
    subscription_service = container.sharepoint_subscription_service()
    user_integration_repo = container.user_integration_repo()

    try:
        subscription_service.require_webhook_configuration()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    subscriptions = await subscription_repo.list_by_tenant(user.tenant_id)
    logger.info(
        f"Admin {user.id} initiated recreation of {len(subscriptions)} subscriptions "
        f"for tenant {user.tenant_id}"
    )

    recreated = 0
    failed = 0
    errors: list[str] = []
    for sub in subscriptions:
        try:
            user_integration = await user_integration_repo.one_or_none(
                id=sub.user_integration_id
            )
            if (
                user_integration is None
                or user_integration.tenant_integration.tenant_id != user.tenant_id
            ):
                raise ValueError(
                    f"User integration {sub.user_integration_id} not found"
                )
            token = await _get_sharepoint_token_for_user_integration(
                user_integration=user_integration, container=container
            )
            if await subscription_service.recreate_expired_subscription(
                subscription=sub,
                token=token,
                is_onedrive=sub.is_onedrive,
            ):
                recreated += 1
            else:
                raise RuntimeError("Graph did not accept the new subscription")
        except Exception as exc:
            log_error(
                logger,
                logging.ERROR,
                "Error recreating subscription %s",
                sub.id,
                error=exc,
            )
            failed += 1
            errors.append(f"Subscription {sub.id}: {user_visible_error(exc)}")

    return SubscriptionRenewalResult(
        total_subscriptions=len(subscriptions),
        expired_count=sum(1 for sub in subscriptions if sub.is_expired()),
        recreated=recreated,
        failed=failed,
        errors=errors,
    )


@router.post(
    "/sharepoint/subscriptions/{subscription_id}/recreate",
    response_model=SharePointSubscriptionPublic,
    summary="Recreate a specific SharePoint subscription",
    description=(
        "Recreate a specific SharePoint webhook subscription. "
        "Useful for targeted fixes of expired or problematic subscriptions. "
        "Preserves all integration relationships. "
        "Requires admin role."
    ),
    responses={
        200: {"description": "Subscription successfully recreated"},
        400: {"description": "Subscription cannot be recreated"},
        404: {"description": "Subscription not found"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def recreate_subscription(
    subscription_id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """Recreate a specific SharePoint subscription."""
    try:
        user = container.user()

        subscription_repo = container.sharepoint_subscription_repo()
        subscription_service = container.sharepoint_subscription_service()
        user_integration_repo = container.user_integration_repo()

        # Tenant-scoped lookup to avoid cross-tenant access
        subscription = await subscription_repo.one_by_tenant(
            subscription_id=subscription_id,
            tenant_id=user.tenant_id,
        )

        if not subscription:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Subscription {subscription_id} not found",
            )

        # Get user_integration to check auth type
        user_integration = await user_integration_repo.one_or_none(
            id=subscription.user_integration_id
        )

        if not user_integration:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"User integration {subscription.user_integration_id} not found",
            )
        if user_integration.tenant_integration.tenant_id != user.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Subscription {subscription_id} not found",
            )

        try:
            token = await _get_sharepoint_token_for_user_integration(
                user_integration=user_integration,
                container=container,
            )
        except Exception as token_error:
            log_error(
                logger,
                logging.ERROR,
                "Failed to resolve token for subscription %s",
                subscription_id,
                error=token_error,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to get access token: {user_visible_error(token_error)}",
            )

        # Recreate subscription
        success = await subscription_service.recreate_expired_subscription(
            subscription=subscription,
            token=token,
            is_onedrive=subscription.is_onedrive,
        )

        if not success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to recreate subscription {subscription_id}",
            )

        logger.info(
            f"Admin {user.id} manually recreated subscription {subscription_id}"
        )

        # Determine owner info (user_integration already fetched above)
        owner_email = None
        owner_type = "organization"
        if user_integration.user_id:
            owner_type = "user"
            user_repo = container.user_repo()
            owner_user = await user_repo.get_user_by_id(user_integration.user_id)
            if owner_user:
                owner_email = owner_user.email

        return _to_subscription_public(
            subscription, owner_email=owner_email, owner_type=owner_type
        )

    except HTTPException:
        raise
    except Exception as exc:
        log_error(
            logger,
            logging.ERROR,
            "Failed to recreate subscription %s",
            subscription_id,
            error=exc,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to recreate subscription",
        )


# Service Account OAuth Endpoints


@router.post(
    "/sharepoint/service-account/auth/start",
    response_model=ServiceAccountAuthStartResponse,
    summary="Start service account OAuth flow",
    description=(
        "Start the OAuth flow for configuring a service account. "
        "Returns an authorization URL that the admin should be redirected to. "
        "The admin will log in with the service account credentials at Microsoft. "
        "Requires admin role."
    ),
    responses={
        200: {"description": "OAuth authorization URL generated"},
        400: {"description": "OAuth configuration is invalid"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def start_service_account_auth(
    app_config: ServiceAccountAuthStart,
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> ServiceAccountAuthStartResponse:
    """Start OAuth flow for service account configuration."""
    try:
        user = container.user()
        _require_sharepoint_webhook_client_state()

        try:
            redirect_uri = get_settings().integration_callback_uri(
                app_config.redirect_uri
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        # Generate a secure state token
        state = secrets.token_urlsafe(32)

        # A new configuration flow may also replace a previous sign-in.
        revision = (
            await container.tenant_sharepoint_app_service().configuration_revision(
                user.tenant_id
            )
        )
        await _oauth_state_store(container).store(
            state,
            {
                "credential_revision": str(revision) if revision else "",
                "client_id": app_config.client_id,
                "client_secret": app_config.client_secret,
                "tenant_domain": app_config.tenant_domain,
                "tenant_id": str(user.tenant_id),
                "user_id": str(user.id),
                "redirect_uri": redirect_uri,
            },
        )

        # Generate OAuth URL
        service_account_auth_service = ServiceAccountAuthService()
        auth_result = service_account_auth_service.gen_auth_url(
            state=state,
            client_id=app_config.client_id,
            client_secret=app_config.client_secret,
            tenant_domain=app_config.tenant_domain,
            redirect_uri=redirect_uri,
        )

        logger.info(
            f"Started service account OAuth flow for tenant {user.tenant_id} "
            f"by user {user.id}"
        )

        return ServiceAccountAuthStartResponse(
            auth_url=auth_result["auth_url"],
            state=state,
        )

    except HTTPException:
        raise
    except Exception as exc:
        log_error(
            logger, logging.ERROR, "Failed to start service account OAuth", error=exc
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to start service account OAuth",
        )


@router.post(
    "/sharepoint/service-account/auth/reauth",
    response_model=ServiceAccountAuthStartResponse,
    summary="Restart the service account sign-in with the stored app credentials",
    description=(
        "Start a new Microsoft sign-in for the already configured service "
        "account, reusing the stored client ID, secret and tenant domain. Use it "
        "when the refresh token has expired or been revoked, or when the service "
        "account password changed. Imported knowledge is kept. Requires admin role."
    ),
    responses={
        200: {"description": "OAuth authorization URL generated"},
        400: {"description": "No service account is configured"},
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def restart_service_account_auth(
    container: Annotated[Container, Depends(get_container(with_user=True))],
    body: Annotated[Optional[ServiceAccountReauthStart], Body()] = None,
) -> ServiceAccountAuthStartResponse:
    user = container.user()
    _require_sharepoint_webhook_client_state()
    try:
        redirect_uri = get_settings().integration_callback_uri(
            body.redirect_uri if body else None
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    tenant_app_service: TenantSharePointAppService = (
        container.tenant_sharepoint_app_service()
    )
    app = await tenant_app_service.get_active_app_for_tenant(user.tenant_id)
    if app is None or not app.is_service_account():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active service account is configured for this organization.",
        )

    state = secrets.token_urlsafe(32)
    # The callback reloads the stored app, so the secret never leaves the database.
    await _oauth_state_store(container).store(
        state,
        {
            "reauth": "1",
            "credential_revision": str(app.credential_revision),
            "tenant_id": str(user.tenant_id),
            "user_id": str(user.id),
            "redirect_uri": redirect_uri,
        },
    )
    auth_result = ServiceAccountAuthService().gen_auth_url(
        state=state,
        client_id=app.client_id,
        client_secret=app.client_secret,
        tenant_domain=app.tenant_domain,
        redirect_uri=redirect_uri,
    )
    logger.info(
        f"Restarted service account OAuth flow for tenant {user.tenant_id} "
        f"by user {user.id}"
    )
    return ServiceAccountAuthStartResponse(
        auth_url=auth_result["auth_url"], state=state
    )


@router.post(
    "/sharepoint/service-account/auth/callback",
    response_model=TenantSharePointAppPublic,
    status_code=201,
    summary="Complete service account OAuth flow",
    description=(
        "Complete the OAuth flow by exchanging the authorization code for tokens. "
        "This will configure the service account for the tenant's SharePoint access. "
        "Requires admin role."
    ),
    responses={
        201: {"description": "Service account successfully configured"},
        409: {"description": "The SharePoint configuration changed during sign-in."},
        400: {
            "description": "Invalid state or auth code; `code` is "
            "`oauth_code_rejected` when Microsoft refuses the code (start the "
            "sign-in again) and `oauth_client_rejected` when it refuses the "
            "app's client ID or secret"
        },
        401: {"description": "Authentication required"},
        403: {"description": "Admin permissions required"},
    },
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization administration requires the admin permission.",
)
async def service_account_auth_callback(
    callback: ServiceAccountAuthCallback,
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> TenantSharePointAppPublic:
    """Complete OAuth flow and configure service account."""
    try:
        user = container.user()
        _require_sharepoint_webhook_client_state()

        encryption_service: EncryptionService = container.encryption_service()
        state_store = _oauth_state_store(container)
        expired = HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OAuth state. Please restart the authentication flow.",
        )
        # The binding is checked before the state is spent, so another admin
        # cannot burn it.
        stored_state = await state_store.peek(callback.state)
        if stored_state is None:
            await state_store.pop(callback.state)
            raise expired

        if stored_state.get("tenant_id") != str(user.tenant_id) or stored_state.get(
            "user_id"
        ) != str(user.id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="OAuth state was initiated by a different user or tenant",
            )
        stored_state = await state_store.pop(callback.state)
        if stored_state is None:
            raise expired

        tenant_app_service: TenantSharePointAppService = (
            container.tenant_sharepoint_app_service()
        )

        revision = stored_state.get("credential_revision")
        try:
            expected_revision = UUID(revision) if revision else None
        except ValueError as exc:
            raise expired from exc
        if stored_state.get("reauth"):
            stored_app = await tenant_app_service.get_active_app_for_tenant(
                user.tenant_id
            )
            if stored_app is None or not stored_app.is_service_account():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No active service account is configured for this organization.",
                )
            if expected_revision != stored_app.credential_revision:
                raise SignInReplacedError()
            client_id = stored_app.client_id
            client_secret = stored_app.client_secret
            tenant_domain = stored_app.tenant_domain
        else:
            client_id = stored_state["client_id"]
            client_secret = stored_state["client_secret"]
            tenant_domain = stored_state["tenant_domain"]

        service_account_auth_service = ServiceAccountAuthService()
        try:
            token_result = await service_account_auth_service.exchange_token(
                auth_code=callback.auth_code,
                client_id=client_id,
                client_secret=client_secret,
                tenant_domain=tenant_domain,
                redirect_uri=stored_state.get("redirect_uri"),
            )
        except httpx.HTTPStatusError as exc:
            rejection = token_exchange_rejection(exc)
            if rejection is None:
                raise
            raise rejection from exc

        app = await tenant_app_service.configure_service_account(
            tenant_id=user.tenant_id,
            client_id=client_id,
            client_secret=client_secret,
            tenant_domain=tenant_domain,
            refresh_token=token_result.refresh_token,
            service_account_email=token_result.email or "unknown",
            expected_revision=expected_revision,
            created_by=user.id,
        )

        # Create or update the person-independent UserIntegration
        user_integration_repo = container.user_integration_repo()
        tenant_integration_repo = container.tenant_integration_repo()
        integration_repo = container.integration_repo()

        sharepoint_integrations = await tenant_integration_repo.query(
            tenant_id=user.tenant_id
        )
        sharepoint_integration = next(
            (
                ti
                for ti in sharepoint_integrations
                if ti.integration.integration_type == "sharepoint"
            ),
            None,
        )

        if not sharepoint_integration:
            logger.info(
                f"SharePoint TenantIntegration not found for tenant {user.tenant_id}, creating it"
            )

            sharepoint_system_integration = await integration_repo.one_or_none(
                integration_type="sharepoint"
            )

            if not sharepoint_system_integration:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="SharePoint integration not found in system",
                )

            from eneo.integration.domain.entities.tenant_integration import (
                TenantIntegration,
            )

            sharepoint_integration = TenantIntegration(
                tenant_id=user.tenant_id,
                integration=sharepoint_system_integration,
            )
            sharepoint_integration = await tenant_integration_repo.add(
                sharepoint_integration
            )
            logger.info(
                f"Created SharePoint TenantIntegration {sharepoint_integration.id}"
            )

        if sharepoint_integration:
            existing_integration = await user_integration_repo.one_or_none(
                tenant_integration_id=sharepoint_integration.id,
                auth_type="tenant_app",
                tenant_app_id=app.id,
            )

            if existing_integration:
                existing_integration.authenticated = True
                await user_integration_repo.update(existing_integration)
                logger.info(
                    f"Updated service account integration {existing_integration.id}"
                )
            else:
                from eneo.integration.domain.entities.user_integration import (
                    UserIntegration,
                )

                new_user_integration = UserIntegration(
                    tenant_integration=sharepoint_integration,
                    user_id=None,
                    authenticated=True,
                    auth_type="tenant_app",
                    tenant_app_id=app.id,
                )
                await user_integration_repo.add(new_user_integration)
                logger.info(
                    f"Created new person-independent service account integration for tenant {user.tenant_id}"
                )

        logger.info(
            f"Configured service account for tenant {user.tenant_id} "
            f"({token_result.email}) by user {user.id}"
        )

        return _to_app_public(app, encryption_service)

    except SignInReplacedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The SharePoint configuration changed. Please start sign-in again.",
        ) from exc
    except (HTTPException, OAuthCodeRejectedError, OAuthClientRejectedError):
        raise
    except Exception as exc:
        log_error(
            logger, logging.ERROR, "Failed to complete service account OAuth", error=exc
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to complete service account OAuth",
        )
