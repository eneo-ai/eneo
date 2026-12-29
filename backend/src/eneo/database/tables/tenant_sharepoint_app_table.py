from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eneo.database.tables.base_class import BasePublic

if TYPE_CHECKING:
    from eneo.database.tables.tenant_table import Tenants
    from eneo.database.tables.users_table import Users


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TenantSharePointApp(BasePublic):
    """
    Stores Azure AD application credentials for SharePoint access.
    One app registration per tenant for organization-wide SharePoint access
    without person-dependency.

    Supports two authentication methods:
    - tenant_app: Application permissions (client credentials flow)
    - service_account: Delegated permissions via service account OAuth
    """

    __tablename__ = "tenant_sharepoint_apps"  # type: ignore[assignment]

    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        unique=True,
    )
    client_id: Mapped[str] = mapped_column(String(255), nullable=False)
    client_secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    certificate_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    tenant_domain: Mapped[str] = mapped_column(
        String(255), nullable=False
    )  # e.g., "contoso.onmicrosoft.com"
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Auth method: 'tenant_app' (default) or 'service_account'
    auth_method: Mapped[str] = mapped_column(
        String(50), nullable=False, default="tenant_app", server_default="tenant_app"
    )

    # Service account fields (only used when auth_method='service_account')
    service_account_refresh_token_encrypted: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    service_account_email: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )

    # A new grant invalidates cached tokens. Within a grant, a token
    # rotation or refusal invalidates older in-flight outcomes.
    credential_revision: Mapped[UUID] = mapped_column(
        server_default=text("gen_random_uuid()")
    )
    auth_version: Mapped[int] = mapped_column(server_default="0")

    # Credential health, written by the token/refresh paths so an expired
    # secret or revoked refresh token is visible to administrators.
    last_auth_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_auth_error_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_auth_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_by: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    tenant: Mapped["Tenants"] = relationship("Tenants", back_populates="sharepoint_app")
    created_by_user: Mapped["Users"] = relationship("Users", foreign_keys=[created_by])
