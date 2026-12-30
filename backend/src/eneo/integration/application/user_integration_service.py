import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, cast

from eneo.actors.actors.space_actor import SpaceAccessFacts
from eneo.integration.domain.entities.integration_knowledge import (
    SharePointSyncUserUnavailable,
)
from eneo.integration.domain.entities.user_integration import (
    UserIntegration,
)
from eneo.integration.infrastructure.connection_owner import SIGN_IN_STATES
from eneo.integration.infrastructure.content_service.types import (
    SharePointTokenProtocol,
)
from eneo.jobs.task_models import task_actor
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.observability.error_log import log_error
from eneo.roles.permissions import Permission
from eneo.tenants.tenant import TenantState

logger = get_logger(__name__)

if TYPE_CHECKING:
    from uuid import UUID

    from eneo.actors import ActorManager
    from eneo.actors.actors.space_actor import SpaceActor
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )
    from eneo.integration.domain.entities.tenant_sharepoint_app import (
        TenantSharePointApp,
    )
    from eneo.integration.domain.repositories.oauth_token_repo import (
        OauthTokenRepository,
    )
    from eneo.integration.domain.repositories.tenant_integration_repo import (
        TenantIntegrationRepository,
    )
    from eneo.integration.domain.repositories.tenant_sharepoint_app_repo import (
        TenantSharePointAppRepository,
    )
    from eneo.integration.domain.repositories.user_integration_repo import (
        UserIntegrationRepository,
    )
    from eneo.integration.domain.task_params import SharepointContentTaskParam
    from eneo.integration.infrastructure.sharepoint_subscription_service import (
        SharePointSubscriptionService,
    )
    from eneo.jobs.task_models import TaskParams
    from eneo.spaces.space import Space
    from eneo.users.user import UserInDB


@dataclass(frozen=True)
class AuthorizedIntegration:
    """An interactive caller's approved connection, with its exact app if any."""

    integration: UserIntegration
    tenant_app: "TenantSharePointApp | None" = None


class UserIntegrationService:
    def __init__(
        self,
        user_integration_repo: "UserIntegrationRepository",
        tenant_integration_repo: "TenantIntegrationRepository",
        user: "UserInDB",
        actor_manager: "ActorManager",
        tenant_sharepoint_app_repo: Optional["TenantSharePointAppRepository"] = None,
        oauth_token_repo: Optional["OauthTokenRepository"] = None,
        sharepoint_subscription_service: Optional[
            "SharePointSubscriptionService"
        ] = None,
    ) -> None:
        super().__init__()
        self.user_integration_repo = user_integration_repo
        self.tenant_integration_repo = tenant_integration_repo
        self.user = user
        self.actor_manager = actor_manager
        self.tenant_sharepoint_app_repo = tenant_sharepoint_app_repo
        self.oauth_token_repo = oauth_token_repo
        self.sharepoint_subscription_service = sharepoint_subscription_service

    def _get_readable_space_actor(
        self, space: "Space | SpaceAccessFacts"
    ) -> "SpaceActor":
        if space.tenant_id != self.user.tenant_id:
            raise NotFoundException("Space not found")
        actor = (
            self.actor_manager.get_space_actor(space)
            if isinstance(space, SpaceAccessFacts)
            else self.actor_manager.get_space_actor_from_space(space)
        )
        if not actor.can_read_space():
            raise NotFoundException("Space not found")
        return actor

    def require_space_import_access(self, space: "Space | SpaceAccessFacts") -> None:
        """Browsing remote content requires import rights, not knowledge read rights."""
        actor = self._get_readable_space_actor(space)
        if not actor.can_create_integrations():
            raise UnauthorizedException(
                "You cannot import integrations into this space"
            )

    def require_active_sync_user(self, request: "TaskParams") -> None:
        """The worker is signed in as exactly whoever the job names (a person,
        a service key or a space doing its own work), in an active tenant."""
        actor = task_actor(self.user)
        if (
            request.acting_space_id != actor["acting_space_id"]
            or not request.same_actor(actor["user_id"], actor["service_principal_id"])
            or self.user.tenant.state != TenantState.ACTIVE
        ):
            raise UnauthorizedException(
                "SharePoint sync requires an active user in an active tenant"
            )
        if self.user.deleted_at is not None or self.user.state not in SIGN_IN_STATES:
            raise SharePointSyncUserUnavailable("The sync user can no longer sign in")

    def require_sharepoint_sync_access(
        self, knowledge: "IntegrationKnowledge", request: "SharepointContentTaskParam"
    ) -> None:
        """Check the worker identity against the source loaded under its lease.

        A background job runs as the personal owner, as the space an
        organisation's source is in, or as a current tenant admin.
        Space import rights belong to the initial interactive request.
        """
        connection = knowledge.user_integration
        if (
            knowledge.tenant_id != self.user.tenant_id
            or connection.tenant_integration.tenant_id != self.user.tenant_id
            or connection.id != request.id
            or connection.integration_type != "sharepoint"
            or not connection.authenticated
        ):
            raise UnauthorizedException(
                "Check that the SharePoint source still uses the signed-in connection"
            )
        if connection.auth_type == "user_oauth":
            if (
                connection.user_id != self.user.id
                or request.tenant_app_id is not None
                or request.token_id is None
            ):
                raise UnauthorizedException(
                    "Personal SharePoint sync requires the connection owner's sign-in"
                )
        elif (
            connection.auth_type != "tenant_app"
            or connection.tenant_app_id is None
            or connection.tenant_app_id != request.tenant_app_id
            or request.token_id is not None
        ):
            raise UnauthorizedException(
                "Organization SharePoint sync requires the organization's current app"
            )
        self.require_active_sync_user(request)
        if connection.auth_type != "tenant_app":
            return
        # An organisation's source syncs as the space it is in. A job that a
        # person queued (a manual sync, or one from an earlier release) still
        # needs that person to be an administrator.
        acting_space_id = request.acting_space_id
        if acting_space_id is not None:
            if acting_space_id != knowledge.space_id:
                raise SharePointSyncUserUnavailable(
                    "The organization sync belongs to the space its source is in"
                )
        elif Permission.ADMIN not in self.user.permissions:
            raise SharePointSyncUserUnavailable(
                "The organization sync user is no longer an administrator"
            )

    async def get_authorized_integration(
        self, id: "UUID", *, space: "Space | SpaceAccessFacts | None" = None
    ) -> AuthorizedIntegration:
        """Authorize a connection before preview, browsing or creating an import.

        Background synchronization of existing knowledge has a separate lifecycle;
        it does not borrow the interactive caller's connection authorization.
        """
        if space is not None:
            self.require_space_import_access(space)

        integration = await self.user_integration_repo.one(
            id=id, tenant_id=self.user.tenant_id
        )
        if integration.tenant_integration.tenant_id != self.user.tenant_id:
            raise NotFoundException("Integration not found")

        tenant_app = None
        if integration.auth_type == "user_oauth":
            if integration.user_id != self.user.id:
                raise NotFoundException("Integration not found")
            if space is not None and not space.is_personal():
                raise BadRequestException(
                    "Personal connections can only be used in your personal space"
                )
        elif integration.auth_type == "tenant_app":
            if Permission.ADMIN not in self.user.permissions:
                raise UnauthorizedException(
                    "Admin permission is required to use organization-wide integrations"
                )
            if space is not None and space.is_personal():
                raise BadRequestException(
                    "Organization-wide integrations require a shared or organization space"
                )
            if (
                integration.integration_type != "sharepoint"
                or integration.tenant_app_id is None
                or self.tenant_sharepoint_app_repo is None
            ):
                raise BadRequestException(
                    "Invalid organization integration configuration"
                )
            tenant_app = await self.tenant_sharepoint_app_repo.one(
                id=integration.tenant_app_id, tenant_id=self.user.tenant_id
            )
            if not tenant_app.is_active:
                raise BadRequestException("Organization integration is inactive")
        else:
            raise BadRequestException("Unsupported integration authentication method")

        if not integration.authenticated:
            raise BadRequestException("Integration is not authenticated")
        return AuthorizedIntegration(integration=integration, tenant_app=tenant_app)

    async def get_my_integrations(
        self,
        user_id: "UUID",
        tenant_id: "UUID",
    ) -> list["UserIntegration"]:
        user_oauth_list = await self.user_integration_repo.query(user_id=user_id)

        import sqlalchemy as sa
        from sqlalchemy.orm import selectinload

        from eneo.database.tables.integration_table import (
            TenantIntegration as TenantIntegrationDB,
        )
        from eneo.database.tables.integration_table import (
            UserIntegration as UserIntegrationDB,
        )
        from eneo.integration.domain.factories.user_integration_factory import (
            UserIntegrationFactory,
        )

        tenant_app_stmt = (
            sa.select(UserIntegrationDB)
            .options(
                selectinload(UserIntegrationDB.tenant_integration).selectinload(
                    TenantIntegrationDB.integration
                )
            )
            .where(
                sa.and_(
                    UserIntegrationDB.user_id.is_(None),  # Person-independent
                    UserIntegrationDB.auth_type == "tenant_app",
                    UserIntegrationDB.tenant_integration.has(tenant_id=tenant_id),
                )
            )
        )
        tenant_app_result = await self.user_integration_repo.session.execute(  # type: ignore[attr-defined]
            tenant_app_stmt
        )
        tenant_app_db_models: list[Any] = [row[0] for row in tenant_app_result.all()]  # type: ignore[union-attr]
        tenant_app_list = UserIntegrationFactory.create_entities(
            records=tenant_app_db_models
        )

        user_oauth_map = {item.tenant_integration.id: item for item in user_oauth_list}
        tenant_app_map = {item.tenant_integration.id: item for item in tenant_app_list}

        available = await self.tenant_integration_repo.query(tenant_id=tenant_id)

        results: list[UserIntegration] = []
        for a in available:
            if a.id in tenant_app_map:
                results.append(tenant_app_map[a.id])

            if a.id in user_oauth_map:
                results.append(user_oauth_map[a.id])
            else:
                user_integration = UserIntegration(
                    tenant_integration=a, user_id=user_id
                )
                results.append(user_integration)

        return results

    async def disconnect_integration(
        self, user_integration_id: "UUID"
    ) -> UserIntegration:
        """Disconnect the caller's own connection and return its snapshot for auditing."""
        integration = await self.user_integration_repo.one(
            id=user_integration_id, tenant_id=self.user.tenant_id
        )

        if integration.auth_type == "user_oauth":
            if integration.user_id != self.user.id:
                raise NotFoundException("Integration not found")
        elif integration.auth_type == "tenant_app":
            raise UnauthorizedException(
                "Tenant app integrations cannot be disconnected here. "
                "Please use the admin panel to deactivate the SharePoint app."
            )

        # Clean up related resources before deleting the user integration
        await self._cleanup_user_integration(integration)

        await self.user_integration_repo.remove(id=integration.id)
        return integration

    async def _cleanup_user_integration(self, integration: UserIntegration) -> None:
        """Clean up Microsoft Graph webhook subscriptions before DB cascade delete.

        DB foreign keys with CASCADE will handle integration_knowledge,
        oauth_token, and sharepoint_subscription rows. But we need to
        delete the subscriptions from Microsoft Graph API first.
        """
        if not self.sharepoint_subscription_service or not self.oauth_token_repo:
            return

        # Collect Graph subscription IDs before DB cascade deletes them
        import sqlalchemy as sa

        from eneo.database.tables.sharepoint_subscription_table import (
            SharePointSubscription as SharePointSubscriptionDB,
        )

        stmt = sa.select(SharePointSubscriptionDB.subscription_id).where(
            SharePointSubscriptionDB.user_integration_id == integration.id
        )
        result = await self.user_integration_repo.session.execute(stmt)  # type: ignore[attr-defined]
        graph_subscription_ids: list[str] = [row[0] for row in result.all()]  # type: ignore[union-attr]

        if not graph_subscription_ids:
            return

        # Get token for Graph API calls
        try:
            token = await self.oauth_token_repo.one(user_integration_id=integration.id)
        except Exception:
            logger.warning(
                "Could not get token for webhook cleanup of user_integration %s; "
                "subscriptions will expire naturally at Microsoft",
                integration.id,
            )
            return

        # Graph cleanup after the cascade delete commits; it needs no database
        # session, only the token already in hand.
        from eneo.integration.infrastructure.detached_tasks import run_after_commit

        sp_token = cast(SharePointTokenProtocol, token)
        for graph_sub_id in graph_subscription_ids:
            run_after_commit(
                self.user_integration_repo.session,  # type: ignore[attr-defined]
                lambda graph_sub_id=graph_sub_id: self._delete_graph_subscription(
                    graph_sub_id, sp_token
                ),
            )

    async def _delete_graph_subscription(
        self,
        graph_subscription_id: str,
        token: SharePointTokenProtocol,
    ) -> None:
        """Fire-and-forget: delete a single subscription from Microsoft Graph."""
        try:
            assert self.sharepoint_subscription_service is not None
            await cast(
                Any, self.sharepoint_subscription_service
            )._delete_graph_subscription(
                subscription_id=graph_subscription_id,
                token=token,
            )
            logger.info("Deleted Graph subscription %s", graph_subscription_id)
        except Exception as exc:
            log_error(
                logger,
                logging.WARNING,
                "Failed to delete Graph subscription %s (subscription will expire naturally at Microsoft)",
                graph_subscription_id,
                error=exc,
            )

    async def get_available_integrations_for_space(
        self,
        space: "Space",
    ) -> list["UserIntegration"]:
        """Get available integrations filtered by space type and tenant configuration.

        - Personal spaces: Only user_oauth integrations IF tenant has SharePoint app configured
        - Shared/Organization spaces: Only authenticated tenant_app integrations (admin-only).
          This allows admins to import organization-wide knowledge into both org and shared spaces.
        """
        actor = self._get_readable_space_actor(space)
        if not actor.can_create_integrations():
            return []
        all_integrations = await self.get_my_integrations(
            user_id=self.user.id,
            tenant_id=self.user.tenant_id,
        )

        tenant_app: Optional["TenantSharePointApp"] = None
        if self.tenant_sharepoint_app_repo:
            try:
                _raw_app = await self.tenant_sharepoint_app_repo.one_or_none(  # type: ignore[attr-defined]
                    tenant_id=self.user.tenant_id
                )
                tenant_app = (
                    cast("TenantSharePointApp", _raw_app)
                    if _raw_app is not None
                    else None
                )
            except Exception as e:
                log_error(
                    logger,
                    logging.WARNING,
                    "Failed to fetch tenant SharePoint app",
                    error=e,
                    extra={"tenant_id": str(self.user.tenant_id)},
                )

        is_admin = Permission.ADMIN in self.user.permissions

        if space.is_personal():
            available: list[UserIntegration] = []
            for integration in all_integrations:
                if integration.auth_type != "user_oauth" and integration.authenticated:
                    continue

                if (
                    integration.tenant_integration.integration.integration_type
                    == "sharepoint"
                ):
                    if not tenant_app or not tenant_app.is_active:
                        continue

                available.append(integration)

            return available
        else:
            # SECURITY: tenant_app integrations (Sites.Read.All) are admin-only
            if not is_admin:
                return []

            return [
                integration
                for integration in all_integrations
                if integration.authenticated and integration.auth_type == "tenant_app"
            ]
