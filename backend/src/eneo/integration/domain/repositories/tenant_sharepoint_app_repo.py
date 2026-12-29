from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional
from uuid import UUID

if TYPE_CHECKING:
    from eneo.integration.domain.entities.tenant_sharepoint_app import (
        TenantSharePointApp,
    )


class SignInReplacedError(Exception):
    """The configuration changed while the administrator was signing in."""


class TenantSharePointAppRepository(ABC):
    """Repository for managing tenant SharePoint application credentials."""

    @abstractmethod
    async def one(
        self, id: UUID | None = None, **filters: object
    ) -> "TenantSharePointApp":
        """Get a single SharePoint app configuration or raise if missing."""
        ...

    @abstractmethod
    async def get_by_tenant(
        self, tenant_id: UUID, *, for_update: bool = False
    ) -> "Optional[TenantSharePointApp]":
        """Get the SharePoint app configuration for a tenant.

        Returns None if no app is configured for this tenant.
        """
        ...

    @abstractmethod
    async def get_by_id(self, app_id: UUID) -> "Optional[TenantSharePointApp]":
        """Get SharePoint app by ID."""
        ...

    @abstractmethod
    async def create(self, app: "TenantSharePointApp") -> "TenantSharePointApp":
        """Create a new tenant SharePoint app configuration.

        Raises:
            SignInReplacedError: Another configuration was saved first.
        """
        ...

    @abstractmethod
    async def update(self, obj: "TenantSharePointApp") -> "TenantSharePointApp":
        """Update an existing tenant SharePoint app configuration."""
        ...

    @abstractmethod
    async def is_current(self, app: "TenantSharePointApp") -> bool:
        """Whether the sign-in used for a token is still active."""
        ...

    @abstractmethod
    async def record_auth_outcome(
        self, app: "TenantSharePointApp", *, rotated: bool
    ) -> bool:
        """Return False if this request's sign-in or refresh token was replaced."""
        ...

    @abstractmethod
    async def delete(self, id: UUID) -> bool:
        """Delete a tenant SharePoint app configuration.

        Returns:
            True if deleted, False if not found
        """
        ...

    @abstractmethod
    async def deactivate(self, tenant_id: UUID) -> bool:
        """Deactivate the SharePoint app for a tenant (emergency shutoff).

        Returns:
            True if deactivated, False if not found
        """
        ...
