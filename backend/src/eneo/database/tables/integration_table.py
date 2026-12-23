from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, Optional
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eneo.database.tables.ai_models_table import EmbeddingModels
from eneo.database.tables.base_class import BasePublic
from eneo.database.tables.sharepoint_subscription_table import SharePointSubscription
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.tenant_table import Tenants
from eneo.database.tables.users_table import Users

if TYPE_CHECKING:
    from eneo.database.tables.tenant_sharepoint_app_table import TenantSharePointApp


class Integration(BasePublic):
    __tablename__ = "integrations"  # type: ignore[assignment]

    name: Mapped[str] = mapped_column(Text, index=True, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    integration_type: Mapped[str] = mapped_column(
        Text, index=True, server_default="default_type"
    )


class TenantIntegration(BasePublic):
    __tablename__ = "tenant_integrations"  # type: ignore[assignment]

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenants.id, ondelete="CASCADE"))
    integration_id: Mapped[UUID] = mapped_column(
        ForeignKey(Integration.id, ondelete="CASCADE")
    )

    integration: Mapped[Integration] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "integration_id",
            name="tenant_integration_tenant_id_integration_id_unique",
        ),
    )


class UserIntegration(BasePublic):
    __tablename__ = "user_integrations"  # type: ignore[assignment]

    user_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(Users.id, ondelete="CASCADE"), nullable=True
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenants.id, ondelete="CASCADE"))
    tenant_integration_id: Mapped[UUID] = mapped_column(
        ForeignKey(TenantIntegration.id, ondelete="CASCADE")
    )
    authenticated: Mapped[bool] = mapped_column(server_default="False", nullable=False)

    auth_type: Mapped[str] = mapped_column(
        Enum("user_oauth", "tenant_app", name="auth_type"),
        nullable=False,
        server_default="user_oauth",
    )

    tenant_app_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey("tenant_sharepoint_apps.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    tenant_integration: Mapped[TenantIntegration] = relationship()
    tenant_app: Mapped[Optional["TenantSharePointApp"]] = relationship(
        "TenantSharePointApp", foreign_keys=[tenant_app_id]
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tenant_integration_id",
            name="user_integration_user_id_tenant_integration_id_unique",
        ),
    )


class OauthToken(BasePublic):
    __tablename__ = "oauth_tokens"  # type: ignore[assignment]

    access_token: Mapped[str] = mapped_column(Text)
    token_type: Mapped[str] = mapped_column(Text)
    refresh_token: Mapped[str] = mapped_column(Text)
    resources: Mapped[JSON] = mapped_column(JSONB)
    user_integration_id: Mapped[UUID] = mapped_column(
        ForeignKey(UserIntegration.id, ondelete="CASCADE")
    )

    user_integration: Mapped[UserIntegration] = relationship()


class IntegrationKnowledge(BasePublic):
    __tablename__ = "integration_knowledge"  # type: ignore[assignment]

    name: Mapped[Optional[str]] = mapped_column(Text)
    original_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    url: Mapped[Optional[str]] = mapped_column(Text)
    space_id: Mapped[UUID] = mapped_column(ForeignKey(Spaces.id, ondelete="CASCADE"))
    embedding_model_id: Mapped[UUID] = mapped_column(
        ForeignKey(EmbeddingModels.id, ondelete="CASCADE")
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenants.id, ondelete="CASCADE"))
    user_integration_id: Mapped[UUID] = mapped_column(
        ForeignKey(UserIntegration.id, ondelete="CASCADE")
    )
    size: Mapped[int] = mapped_column(BigInteger, nullable=True)
    last_synced_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_sync_summary: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSONB, nullable=True
    )
    # Items syncs could not finish and retry by id; sharepoint_sync_ledger.
    sync_failed_items: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSONB, nullable=True
    )
    # Outcome of the most recent sync attempt: 'never' | 'success' | 'error'.
    # last_synced_at is the last *successful* completion; last_sync_attempted_at
    # moves on every attempt so a failing integration is distinguishable from
    # one that simply had nothing to do.
    last_sync_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="never"
    )
    last_sync_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_sync_attempted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    site_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sharepoint_subscription_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey("sharepoint_subscriptions.id", ondelete="SET NULL"), nullable=True
    )
    delta_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    full_sync_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    full_sync_retry_count: Mapped[int] = mapped_column(server_default="0")
    folder_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True, index=True)
    folder_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    selected_item_type: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, server_default="site_root"
    )
    resource_type: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, server_default="site"
    )
    drive_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    wrapper_id: Mapped[Optional[UUID]] = mapped_column(nullable=True, index=True)
    wrapper_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    user_integration: Mapped[UserIntegration] = relationship()
    embedding_model: Mapped[EmbeddingModels] = relationship()
    sharepoint_subscription: Mapped[Optional[SharePointSubscription]] = relationship()
