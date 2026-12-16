import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from eneo.integration.domain.entities.tenant_sharepoint_app import (
    AUTH_METHOD_SERVICE_ACCOUNT,
    TenantSharePointApp,
)
from eneo.integration.domain.repositories.tenant_sharepoint_app_repo import (
    SignInReplacedError,
    TenantSharePointAppRepository,
)

if TYPE_CHECKING:
    from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
        TenantAppAuthService,
    )

logger = logging.getLogger(__name__)


class TenantSharePointAppService:
    """Service for managing tenant SharePoint application credentials."""

    def __init__(
        self,
        tenant_app_repo: TenantSharePointAppRepository,
        tenant_app_auth_service: Optional["TenantAppAuthService"] = None,
    ) -> None:
        super().__init__()
        self.tenant_app_repo = tenant_app_repo
        self.tenant_app_auth_service = tenant_app_auth_service

    def _forget_cached_token(self, app: Optional[TenantSharePointApp]) -> None:
        # A token minted with the previous secret must not outlive the change.
        if app is not None and self.tenant_app_auth_service:
            self.tenant_app_auth_service.clear_cache(str(app.id))

    async def get_active_app_for_tenant(
        self, tenant_id: UUID
    ) -> Optional[TenantSharePointApp]:
        """Get the active SharePoint app configuration for a tenant.

        Returns None if no app is configured or if the app is deactivated.
        """
        app = await self.tenant_app_repo.get_by_tenant(tenant_id)

        if app and not app.is_active:
            logger.warning(f"SharePoint app for tenant {tenant_id} is deactivated")
            return None

        return app

    async def configuration_revision(self, tenant_id: UUID) -> UUID | None:
        """Capture the configuration before leaving Eneo to verify a sign-in."""
        app = await self.tenant_app_repo.get_by_tenant(tenant_id)
        return app.credential_revision if app else None

    async def _configuration_for_update(
        self, tenant_id: UUID, expected_revision: UUID | None
    ) -> TenantSharePointApp | None:
        """None means we started with no app. It never allows an overwrite."""
        current = await self.tenant_app_repo.get_by_tenant(tenant_id, for_update=True)
        if (current.credential_revision if current else None) != expected_revision:
            raise SignInReplacedError()
        return current

    async def configure_tenant_app(
        self,
        tenant_id: UUID,
        client_id: str,
        client_secret: str,
        tenant_domain: str,
        created_by: UUID,
        expected_revision: UUID | None,
        certificate_path: Optional[str] = None,
    ) -> TenantSharePointApp:
        """Configure or update the SharePoint app for a tenant.

        If an app already exists, updates it. Otherwise, creates a new one.

        Args:
            tenant_id: The tenant ID
            client_id: Microsoft Entra ID application (client) ID
            client_secret: Microsoft Entra ID application client secret
            tenant_domain: Microsoft Entra ID tenant domain (e.g., "contoso.onmicrosoft.com")
            created_by: User ID of the admin configuring the app
            expected_revision: Configuration seen before verifying credentials
            certificate_path: Optional path to certificate for cert-based auth

        Returns:
            The configured tenant SharePoint app
        """
        existing_app = await self._configuration_for_update(
            tenant_id, expected_revision
        )

        if existing_app:
            logger.info(f"Updating existing SharePoint app for tenant {tenant_id}")
            existing_app.update_credentials(
                client_id=client_id,
                client_secret=client_secret,
                tenant_domain=tenant_domain,
            )
            if certificate_path:
                existing_app.certificate_path = certificate_path

            # The configuration endpoint verified client credentials. A secret
            # change alone cannot verify the existing delegated sign-in.
            existing_app.begin_credential_revision(
                verified_at=None
                if existing_app.is_service_account()
                else datetime.now(timezone.utc)
            )
            existing_app.activate()
            self._forget_cached_token(existing_app)
            return await self.tenant_app_repo.update(existing_app)
        else:
            logger.info(f"Creating new SharePoint app for tenant {tenant_id}")
            new_app = TenantSharePointApp(
                tenant_id=tenant_id,
                client_id=client_id,
                client_secret=client_secret,
                tenant_domain=tenant_domain,
                certificate_path=certificate_path,
                created_by=created_by,
                last_auth_success_at=datetime.now(timezone.utc),
                is_active=True,
            )
            return await self.tenant_app_repo.create(new_app)

    async def deactivate_app(self, tenant_id: UUID) -> bool:
        """Deactivate the SharePoint app for a tenant (emergency shutoff).

        This prevents the app from being used for authentication without deleting
        the credentials, allowing for quick reactivation if needed.

        Returns:
            True if deactivated, False if not found
        """
        logger.warning(f"Deactivating SharePoint app for tenant {tenant_id}")
        self._forget_cached_token(await self.tenant_app_repo.get_by_tenant(tenant_id))
        return await self.tenant_app_repo.deactivate(tenant_id)

    async def delete_app(self, tenant_id: UUID) -> bool:
        """Delete the SharePoint app configuration for a tenant.

        WARNING: This will break all integrations using this app for authentication.
        Use deactivate_app() for a safer emergency shutoff.

        Returns:
            True if deleted, False if not found
        """
        app = await self.tenant_app_repo.get_by_tenant(tenant_id)
        if not app:
            return False

        logger.warning(f"Deleting SharePoint app for tenant {tenant_id}")
        self._forget_cached_token(app)
        return await self.tenant_app_repo.delete(app.id)

    async def configure_service_account(
        self,
        tenant_id: UUID,
        client_id: str,
        client_secret: str,
        tenant_domain: str,
        refresh_token: str,
        service_account_email: str,
        created_by: UUID,
        expected_revision: UUID | None,
        certificate_path: Optional[str] = None,
    ) -> TenantSharePointApp:
        """Configure a service account for a tenant's SharePoint access.

        Service accounts use delegated permissions with a dedicated account,
        providing granular access control without person-dependency.

        If an app already exists, updates it to use service account auth.
        Otherwise, creates a new one.

        Args:
            tenant_id: The tenant ID
            client_id: Microsoft Entra ID application (client) ID
            client_secret: Microsoft Entra ID application client secret
            tenant_domain: Microsoft Entra ID tenant domain (e.g., "contoso.onmicrosoft.com")
            refresh_token: OAuth refresh token from service account login
            service_account_email: Email of the service account
            created_by: User ID of the admin configuring the app
            expected_revision: Configuration seen before verifying credentials
            certificate_path: Optional path to certificate for cert-based auth

        Returns:
            The configured tenant SharePoint app
        """
        existing_app = await self._configuration_for_update(
            tenant_id, expected_revision
        )

        if existing_app:
            logger.info(
                f"Updating existing SharePoint app for tenant {tenant_id} "
                f"to use service account ({service_account_email})"
            )
            existing_app.update_credentials(
                client_id=client_id,
                client_secret=client_secret,
                tenant_domain=tenant_domain,
            )
            existing_app.update_service_account(
                refresh_token=refresh_token, email=service_account_email
            )
            if certificate_path:
                existing_app.certificate_path = certificate_path

            existing_app.begin_credential_revision(
                verified_at=datetime.now(timezone.utc)
            )
            existing_app.activate()
            self._forget_cached_token(existing_app)
            return await self.tenant_app_repo.update(existing_app)
        else:
            logger.info(
                f"Creating new SharePoint service account for tenant {tenant_id} "
                f"({service_account_email})"
            )
            new_app = TenantSharePointApp(
                tenant_id=tenant_id,
                client_id=client_id,
                client_secret=client_secret,
                tenant_domain=tenant_domain,
                certificate_path=certificate_path,
                created_by=created_by,
                last_auth_success_at=datetime.now(timezone.utc),
                is_active=True,
                auth_method=AUTH_METHOD_SERVICE_ACCOUNT,
                service_account_refresh_token=refresh_token,
                service_account_email=service_account_email,
            )
            return await self.tenant_app_repo.create(new_app)
