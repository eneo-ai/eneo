import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from eneo.integration.domain.entities.tenant_sharepoint_app import TenantSharePointApp
from eneo.integration.infrastructure.auth_service.org_token_provider import (
    loggable_token_reason,
    summarize_token_endpoint_error,
)
from eneo.observability.error_log import log_error
from eneo.observability.error_text import user_visible_error

logger = logging.getLogger(__name__)

DEFAULT_AUTH_TIMEOUT = 30.0


def credentials_fingerprint(app: TenantSharePointApp) -> str:
    """Identifies the credential set a token was minted with, never the secret."""
    material = "\x00".join(
        (
            app.tenant_domain,
            app.client_id,
            app.client_secret,
            str(app.credential_revision),
            str(app.auth_version),
        )
    )
    return hashlib.sha256(material.encode()).hexdigest()


class TenantAppToken:
    """Token obtained via client credentials flow (application permissions)."""

    def __init__(
        self,
        access_token: str,
        expires_at: datetime,
        credentials_fingerprint: str = "",
    ) -> None:
        super().__init__()
        self.access_token = access_token
        self.expires_at = expires_at
        self.credentials_fingerprint = credentials_fingerprint

    def is_expired(self) -> bool:
        """Check if token has expired."""
        return datetime.now(timezone.utc) >= self.expires_at

    def is_expiring_soon(self, minutes: int = 5) -> bool:
        """Check if token will expire within the specified minutes."""
        threshold = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        return self.expires_at <= threshold


class TenantAppAuthService:
    """Service for authenticating with tenant SharePoint app using client credentials flow.

    This implements application permissions (not delegated), allowing access
    without user context and eliminating person-dependency.
    """

    def __init__(self) -> None:
        super().__init__()
        self._token_cache: dict[str, TenantAppToken] = {}

    async def get_access_token(
        self, app: TenantSharePointApp, force_refresh: bool = False
    ) -> str:
        """Get an access token for the tenant app.

        Implements token caching to avoid unnecessary token requests.

        Args:
            app: The tenant SharePoint app credentials
            force_refresh: Force a new token even if cached token is valid

        Returns:
            Access token string

        Raises:
            httpx.HTTPStatusError: If token acquisition fails
        """
        cache_key = str(app.id)
        fingerprint = credentials_fingerprint(app)

        # The cache is per process, so a reconfigured secret cannot be cleared
        # from every API and worker process; a token minted with other
        # credentials is simply never a hit.
        if not force_refresh and cache_key in self._token_cache:
            cached_token = self._token_cache[cache_key]
            if (
                cached_token.credentials_fingerprint == fingerprint
                and not cached_token.is_expiring_soon()
            ):
                logger.debug(f"Using cached token for app {app.id}")
                return cached_token.access_token

        logger.info(f"Acquiring new token for tenant app {app.id}")
        token = await self._acquire_token(app)
        assert token is not None

        self._token_cache[cache_key] = token

        return token.access_token

    async def _acquire_token(self, app: TenantSharePointApp) -> TenantAppToken | None:
        """Acquire a new access token using client credentials flow.

        This uses the OAuth 2.0 client credentials grant type, which is designed
        for server-to-server authentication without user interaction.

        Scopes are application-level (e.g., "Sites.Read.All" not "Sites.Read").
        """
        token_endpoint = (
            f"https://login.microsoftonline.com/{app.tenant_domain}/oauth2/v2.0/token"
        )

        data = {
            "client_id": app.client_id,
            "client_secret": app.client_secret,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        }

        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        async with httpx.AsyncClient() as client:
            try:
                response = await client.post(
                    token_endpoint,
                    headers=headers,
                    data=data,
                    timeout=DEFAULT_AUTH_TIMEOUT,
                )

                if response.status_code == 200:
                    token_data = response.json()
                    access_token = token_data["access_token"]
                    expires_in = token_data["expires_in"]

                    expires_at = datetime.now(timezone.utc) + timedelta(
                        seconds=expires_in
                    )

                    logger.info(
                        f"Successfully acquired token for app {app.id}, expires at {expires_at}"
                    )

                    return TenantAppToken(
                        access_token=access_token,
                        expires_at=expires_at,
                        credentials_fingerprint=credentials_fingerprint(app),
                    )
                else:
                    response.raise_for_status()

            except httpx.HTTPStatusError as e:
                # The body carries Microsoft's trace and correlation ids and
                # can echo request parameters; the summary names the reason.
                logger.error(
                    "Failed to acquire token for app %s: %s",
                    app.id,
                    loggable_token_reason(e),
                )
                raise
            except httpx.HTTPError as e:
                log_error(
                    logger,
                    logging.ERROR,
                    "HTTP error acquiring token for app %s",
                    app.id,
                    error=e,
                )
                raise

    async def test_credentials(
        self, app: TenantSharePointApp
    ) -> tuple[bool, Optional[str]]:
        """Test if the app credentials are valid by attempting to acquire a token.

        Args:
            app: The tenant SharePoint app to test

        Returns:
            Tuple of (success: bool, error_message: Optional[str])
        """
        try:
            await self._acquire_token(app)
            logger.info(f"Credentials test successful for app {app.id}")
            return (True, None)
        except httpx.HTTPStatusError as e:
            logger.error(
                "Credentials test failed for app %s: %s",
                app.id,
                loggable_token_reason(e),
            )
            return (False, summarize_token_endpoint_error(e))
        except Exception as e:
            log_error(
                logger,
                logging.ERROR,
                "Credentials test failed for app %s",
                app.id,
                error=e,
            )
            return (False, user_visible_error(e))

    def clear_cache(self, app_id: str) -> None:
        """Clear cached token for an app."""
        self._token_cache.pop(app_id, None)
