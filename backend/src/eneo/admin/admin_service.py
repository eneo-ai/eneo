from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from pydantic import EmailStr, TypeAdapter
from sqlalchemy.exc import IntegrityError

from eneo.admin.admin_models import (
    AccountIdentity,
    AdminUsersQueryParams,
    IdentityBindingPublic,
    IdentityMigrationWindowCreate,
    IdentityMigrationWindowPublic,
    PaginatedUsersResponse,
    PaginationMetadata,
    PrivacyPolicy,
    UserDeletedListItem,
    UserStateListItem,
)
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.authentication.api_key_scope_revoker import ApiKeyScopeRevoker
from eneo.authentication.auth_models import ApiKeyStateReasonCode
from eneo.database.tables.users_table import Users
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UniqueUserException,
)
from eneo.main.logging import get_logger
from eneo.roles.permissions import Permission, validate_permissions
from eneo.tenants.tenant_service import TenantService
from eneo.users.identity_binding_repo import (
    IdentityBindingRepository,
    IdentityMigrationWindow,
)
from eneo.users.user import (
    PaginationParams,
    SearchFilters,
    SortOptions,
    UserAddAdmin,
    UserAddSuperAdmin,
    UserAdminView,
    UserInDB,
    UserState,
    UserUpdate,
    UserUpdatePublic,
)
from eneo.users.user_repo import UsersRepository
from eneo.users.user_service import UserService

logger = get_logger(__name__)

# The users table's unique index on the address of live accounts.
_ACTIVE_EMAIL_INDEX = "idx_unique_active_user_email"

_EMAIL: TypeAdapter[str] = TypeAdapter(EmailStr)


class AdminService:
    def __init__(
        self,
        user: UserInDB,
        user_repo: UsersRepository,
        tenant_service: TenantService,
        user_service: UserService,
        identity_binding_repo: IdentityBindingRepository,
        audit_service: AuditService,
        api_key_scope_revoker: ApiKeyScopeRevoker | None = None,
    ):
        super().__init__()
        self.user = user
        self.user_repo = user_repo
        self.tenant_service = tenant_service
        self.user_service = user_service
        self.identity_binding_repo = identity_binding_repo
        self.audit_service = audit_service
        self.api_key_scope_revoker = api_key_scope_revoker

    @validate_permissions(Permission.ADMIN)
    async def list_users_paginated(
        self, query_params: AdminUsersQueryParams
    ) -> PaginatedUsersResponse[UserAdminView]:
        """
        List tenant users with pagination, search, and sorting.

        Implements efficient large-dataset browsing with sub-second performance.
        Uses pg_trgm GIN indexes for fuzzy search and composite B-tree indexes for sorting.

        Args:
            query_params: Pagination, search, and sort parameters from API request

        Returns:
            PaginatedUsersResponse with users and metadata for frontend navigation

        Raises:
            ValueError: If pagination parameters are invalid (caught by router and converted to BadRequestException)
        """
        logger.info(
            f"Admin user {self.user.username} listing paginated users in tenant {self.user.tenant_id}: "
            f"page={query_params.page}, page_size={query_params.page_size}, "
            f"search_email={query_params.search_email}, search_name={query_params.search_name}"
        )

        # Convert API query params to domain objects
        pagination = PaginationParams(
            page=query_params.page,
            page_size=query_params.page_size,
        )
        search = SearchFilters(
            email=query_params.search_email,
            name=query_params.search_name,
            role_id=query_params.role_id,
            state_filter=query_params.state_filter.value
            if query_params.state_filter
            else None,
        )
        sort = SortOptions(
            field=query_params.sort_by,
            order=query_params.sort_order,
        )

        # Call repository with domain objects
        result = await self.user_repo.get_paginated(
            tenant_id=self.user.tenant_id,
            pagination=pagination,
            search=search,
            sort=sort,
        )

        # Convert domain entities to API response models
        users_admin_view = [UserAdminView(**user.model_dump()) for user in result.items]

        metadata = PaginationMetadata(
            page=result.page,
            page_size=result.page_size,
            total_count=result.total_count,
            total_pages=result.total_pages,
            has_next=result.has_next,
            has_previous=result.has_previous,
            counts=result.counts,  # Pass state counts for tab display
        )

        logger.info(
            f"Successfully retrieved {len(users_admin_view)} users (page {result.page} of {result.total_pages}, "
            f"total={result.total_count}) for tenant {self.user.tenant_id}"
        )

        return PaginatedUsersResponse(items=users_admin_view, metadata=metadata)

    @validate_permissions(Permission.ADMIN)
    async def register_tenant_user(self, user: UserAddAdmin):
        user_identifier = user.username or str(user.email)
        logger.info(
            f"Admin user {self.user.username} creating user {user_identifier} in tenant {self.user.tenant_id}"
        )

        # Check for duplicate username in tenant (including soft-deleted users)
        if user.username is not None:
            existing_user_by_username = await self.user_repo.get_user_by_username(
                user.username
            )
            if (
                existing_user_by_username
                and existing_user_by_username.tenant_id == self.user.tenant_id
            ):
                logger.warning(
                    f"Username {user.username} already exists in tenant {self.user.tenant_id}"
                )
                raise UniqueUserException(
                    f"Username '{user.username}' is already taken"
                )

        # Check for duplicate email in tenant (including soft-deleted users)
        existing_user_by_email = await self.user_repo.get_user_by_email(user.email)
        if (
            existing_user_by_email
            and existing_user_by_email.tenant_id == self.user.tenant_id
        ):
            logger.warning(
                f"Email {user.email} already exists in tenant {self.user.tenant_id}"
            )
            raise UniqueUserException(f"Email '{user.email}' is already registered")

        user_with_tenant = UserAddSuperAdmin(
            **user.model_dump(), tenant_id=self.user.tenant_id
        )

        result = await self.user_service.register(user_with_tenant)
        logger.info(
            f"Successfully created user {user_identifier} in tenant {self.user.tenant_id}"
        )
        return result

    @validate_permissions(Permission.ADMIN)
    async def update_tenant_user(
        self, username: str, user: UserUpdatePublic
    ) -> UserInDB:
        logger.info(
            f"Admin user {self.user.username} updating user {username} in tenant {self.user.tenant_id}"
        )

        user_in_db = await self.user_repo.get_user_by_username(username)

        if user_in_db is None:
            logger.warning(f"User {username} not found")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        if user_in_db.tenant_id != self.user.tenant_id:
            logger.warning(
                f"Cross-tenant access attempt: admin {self.user.username} tried to access user {username} in tenant {user_in_db.tenant_id}"
            )
            raise BadRequestException(
                "You do not have access to remove or add users on another tenant"
            )

        # Check if user is soft-deleted
        if user_in_db.deleted_at is not None:
            logger.warning(f"Attempt to update soft-deleted user {username}")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        # Check for duplicate email if email is being updated
        if user.email is not None and user.email != user_in_db.email:
            existing_user_by_email = await self.user_repo.get_user_by_email(user.email)
            if (
                existing_user_by_email
                and existing_user_by_email.tenant_id == self.user.tenant_id
                and existing_user_by_email.id != user_in_db.id
            ):
                logger.warning(
                    f"Email {user.email} already exists in tenant {self.user.tenant_id}"
                )
                raise UniqueUserException(f"Email '{user.email}' is already registered")

        result = await self.user_service.update_user(
            user_in_db.id, user, actor_id=self.user.id
        )
        logger.info(
            f"Successfully updated user {username} in tenant {self.user.tenant_id}"
        )
        return result

    @validate_permissions(Permission.ADMIN)
    async def delete_tenant_user(self, username: str) -> bool:
        logger.info(
            f"Admin user {self.user.username} attempting to delete user {username} in tenant {self.user.tenant_id}"
        )

        user_in_db = await self.user_repo.get_user_by_username(username)

        if user_in_db is None:
            logger.warning(f"User {username} not found")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        if user_in_db.tenant_id != self.user.tenant_id:
            logger.warning(
                f"Cross-tenant deletion attempt: admin {self.user.username} tried to delete user {username} in tenant {user_in_db.tenant_id}"
            )
            raise BadRequestException(
                "You do not have access to remove or add users on another tenant"
            )

        if user_in_db.id == self.user.id:
            logger.warning(
                f"Self-deletion attempt: admin {self.user.username} tried to delete themselves"
            )
            raise BadRequestException("Cannot delete your own user account")

        # Check if user is already soft-deleted
        if user_in_db.deleted_at is not None:
            logger.warning(f"Attempt to delete already soft-deleted user {username}")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        # Revoke all API keys before deletion
        if self.api_key_scope_revoker is not None:
            revoked = await self.api_key_scope_revoker.revoke_by_owner(
                tenant_id=self.user.tenant_id,
                owner_user_id=user_in_db.id,
                reason_code=ApiKeyStateReasonCode.USER_OFFBOARDING,
                reason_text=f"User {username} deleted",
            )
            if revoked:
                logger.info(f"Revoked {revoked} API keys for deleted user {username}")

        result = await self.user_service.delete_user(user_in_db.id)
        logger.info(
            f"Successfully soft-deleted user {username} in tenant {self.user.tenant_id}"
        )
        return result

    @validate_permissions(Permission.ADMIN)
    async def update_privacy_policy(self, privacy_policy: PrivacyPolicy):
        return await self.tenant_service.set_privacy_policy(
            tenant_id=self.user.tenant_id,
            privacy_policy_url=privacy_policy.url,
        )

    @validate_permissions(Permission.ADMIN)
    async def deactivate_tenant_user(self, username: str) -> UserInDB:
        """Deactivate user for temporary leave (sick, vacation, parental leave)"""
        logger.info(
            f"Admin user {self.user.username} deactivating user {username} in tenant {self.user.tenant_id}"
        )

        user_in_db = await self.user_repo.get_user_by_username(username)

        if user_in_db is None:
            logger.warning(f"User {username} not found for deactivation")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        if user_in_db.tenant_id != self.user.tenant_id:
            logger.warning(
                f"Cross-tenant deactivation attempt: admin {self.user.username} tried to deactivate user {username} in tenant {user_in_db.tenant_id}"
            )
            raise BadRequestException(
                "You do not have access to manage users on another tenant"
            )

        if user_in_db.id == self.user.id:
            logger.warning(
                f"Self-deactivation attempt: admin {self.user.username} tried to deactivate themselves"
            )
            raise BadRequestException("Cannot deactivate your own admin account")

        # Update user state to INACTIVE
        result = await self.user_service.update_user(
            user_in_db.id, UserUpdatePublic(state=UserState.INACTIVE)
        )

        # Revoke all API keys owned by the deactivated user
        if self.api_key_scope_revoker is not None:
            revoked = await self.api_key_scope_revoker.revoke_by_owner(
                tenant_id=self.user.tenant_id,
                owner_user_id=user_in_db.id,
                reason_code=ApiKeyStateReasonCode.USER_OFFBOARDING,
                reason_text=f"User {username} deactivated",
            )
            if revoked:
                logger.info(
                    f"Revoked {revoked} API keys for deactivated user {username}"
                )

        logger.info(
            f"Successfully deactivated user {username} in tenant {self.user.tenant_id}"
        )
        return result

    @validate_permissions(Permission.ADMIN)
    async def reactivate_tenant_user(self, username: str) -> tuple[UserState, UserInDB]:
        """Reactivate a user from any state (INACTIVE or DELETED).

        Returns the state the user had and the reactivated user. A removed
        account's deletion timestamp is cleared in the same update: sign-in
        skips removed accounts, so a reactivated one must not stay one.
        """
        logger.info(
            f"Admin user {self.user.username} reactivating user {username} in tenant {self.user.tenant_id}"
        )

        # Use with_deleted=True to find users in any state
        user_in_db = await self.user_repo.get_user_by_username(
            username, with_deleted=True
        )
        if user_in_db is None:
            # The user lists name an account without a username by its email.
            user_in_db = await self.user_repo.get_user_without_username_by_email(
                username, self.user.tenant_id
            )

        if user_in_db is None:
            logger.warning(f"User {username} not found for reactivation")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        if user_in_db.tenant_id != self.user.tenant_id:
            logger.warning(
                f"Cross-tenant reactivation attempt: admin {self.user.username} tried to reactivate user {username} in tenant {user_in_db.tenant_id}"
            )
            raise BadRequestException(
                "You do not have access to manage users on another tenant"
            )

        # Reactivate user: set to ACTIVE and clear deleted_at if present
        if user_in_db.deleted_at is not None:
            # One live account per address, in any organisation; another may
            # have taken a removed account's address since. This check ignores
            # case, as account creation does; the unique index below does not.
            if await self.user_repo.get_users_by_email(user_in_db.email, limit=1):
                raise UniqueUserException("That email is already taken.")
            # Clear deletion timestamp when reactivating from DELETED state
            logger.info(
                f"Clearing deletion timestamp for user {username} during reactivation"
            )

        try:
            result = await self.user_repo.update(
                UserUpdate(id=user_in_db.id, state=UserState.ACTIVE, deleted_at=None)
            )
        except IntegrityError as exc:
            # Another account took the address after the check; the request's
            # transaction rolls back.
            if _ACTIVE_EMAIL_INDEX not in str(exc.orig):
                raise
            raise UniqueUserException("That email is already taken.") from exc
        if result is None:
            raise NotFoundException(f"User '{username}' not found in your tenant")

        logger.info(
            f"Successfully reactivated user {username} in tenant {self.user.tenant_id}"
        )
        return user_in_db.state, result

    @validate_permissions(Permission.ADMIN)
    async def get_inactive_tenant_users(self) -> list[UserStateListItem]:
        """Get all users in INACTIVE state within tenant"""
        logger.info(
            f"Admin user {self.user.username} listing inactive users in tenant {self.user.tenant_id}"
        )

        # Only the listed columns of the inactive rows, in the email order of
        # the full user list this used to filter. Emails are validated as
        # UserInDB did, which normalises the domain.
        query = (
            sa.select(Users.username, Users.email, Users.updated_at)
            .where(Users.tenant_id == self.user.tenant_id)
            .where(Users.deleted_at.is_(None))
            .where(Users.is_system_user.is_(False))
            .where(Users.state == UserState.INACTIVE.value)
            .order_by(sa.func.lower(Users.email).asc())
        )
        inactive_list: list[UserStateListItem] = []
        for row in await self.user_repo.session.execute(query):
            email = _EMAIL.validate_python(row.email)
            inactive_list.append(
                UserStateListItem(
                    username=row.username or email,
                    email=email,
                    state=UserState.INACTIVE,
                    state_changed_at=row.updated_at,
                )
            )

        logger.info(
            f"Successfully retrieved {len(inactive_list)} inactive users for tenant {self.user.tenant_id}"
        )
        return inactive_list

    @validate_permissions(Permission.ADMIN)
    async def get_deleted_tenant_users(self) -> list[UserDeletedListItem]:
        """Get all users in DELETED state within tenant"""
        logger.info(
            f"Admin user {self.user.username} listing deleted users in tenant {self.user.tenant_id}"
        )

        # Query for deleted users directly (deleted_at IS NOT NULL).
        # System users cannot be deleted (see SystemUserProtected), but the
        # exclusion keeps `is_system_user` the single authoritative marker.
        query = (
            sa.select(Users)
            .where(Users.tenant_id == self.user.tenant_id)
            .where(Users.deleted_at.is_not(None))
            .where(Users.is_system_user.is_(False))
            .order_by(Users.deleted_at.desc())
        )

        # Execute query using the repository's session and delegate
        deleted_users_records = await self.user_repo.session.scalars(query)
        deleted_users_list = deleted_users_records.all()

        # Convert to lightweight response format
        deleted_list = [
            UserDeletedListItem(
                username=user.username or str(user.email),
                email=user.email,
                state=user.state,
                deleted_at=user.deleted_at,
            )
            for user in deleted_users_list
        ]

        logger.info(
            f"Successfully retrieved {len(deleted_list)} deleted users for tenant {self.user.tenant_id}"
        )
        return deleted_list

    @validate_permissions(Permission.ADMIN)
    async def get_tenant_user(self, username: str) -> UserInDB:
        """Retrieve single user details by username within tenant"""
        logger.info(
            f"Admin user {self.user.username} retrieving user {username} in tenant {self.user.tenant_id}"
        )

        user_in_db = await self.user_repo.get_user_by_username(username)

        if user_in_db is None:
            logger.warning(f"User {username} not found")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        if user_in_db.tenant_id != self.user.tenant_id:
            logger.warning(
                f"Cross-tenant access attempt: admin {self.user.username} tried to access user {username} in tenant {user_in_db.tenant_id}"
            )
            raise BadRequestException(
                "You do not have access to remove or add users on another tenant"
            )

        if user_in_db.deleted_at is not None:
            logger.warning(f"Attempt to access soft-deleted user {username}")
            raise NotFoundException(f"User '{username}' not found in your tenant")

        logger.info(
            f"Successfully retrieved user {username} in tenant {self.user.tenant_id}"
        )
        return user_in_db

    @validate_permissions(Permission.ADMIN)
    async def validate_admin_permission(self):
        """
        Validate that the current user has admin permissions.
        This method is used by endpoints that need permission checking
        but handle their own business logic.
        """
        logger.info(
            f"Admin permission validated for user {self.user.username} in tenant {self.user.tenant_id}"
        )
        # The decorator handles the actual validation
        # This method just serves as a permission gate
        return True

    # Sign-in identities. An account bound to a provider identity no longer
    # takes another one by email; these let an admin re-open that on purpose,
    # for one account or for every account bound under one provider pair.

    async def _account_identity(self, account: UserInDB) -> AccountIdentity:
        until = await self.identity_binding_repo.rebinding_until(account.id)
        return AccountIdentity(
            bindings=[
                IdentityBindingPublic.model_validate(binding, from_attributes=True)
                for binding in await self.identity_binding_repo.of_user(account.id)
            ],
            rebinding_allowed_until=(
                until if until and until > datetime.now(timezone.utc) else None
            ),
        )

    async def _tenant_account(self, user_id: UUID) -> UserInDB:
        """The caller's tenant's account with this id, unless it is deleted.

        By id, not by username: usernames are not unique, so a username can
        name more than one account. Another tenant's account is not found.
        """
        account = await self.user_repo.get_user_by_id_and_tenant_id(
            user_id, self.user.tenant_id
        )
        if account is None:
            raise NotFoundException("User not found in your tenant")
        return account

    @validate_permissions(Permission.ADMIN)
    async def get_account_identity(self, user_id: UUID) -> AccountIdentity:
        return await self._account_identity(await self._tenant_account(user_id))

    @validate_permissions(Permission.ADMIN)
    async def set_identity_rebinding(
        self, user_id: UUID, allowed_until: datetime | None
    ) -> AccountIdentity:
        """Open the account's single-use allowance to bind a new identity by
        email until ``allowed_until``, or withdraw it with None."""
        account = await self._tenant_account(user_id)
        before = await self.identity_binding_repo.rebinding_until(account.id)
        await self.identity_binding_repo.set_rebinding(account.id, allowed_until)
        await self.audit_service.log(
            tenant_id=self.user.tenant_id,
            user=self.user,
            action=ActionType.IDENTITY_REBINDING_UPDATED,
            entity_type=EntityType.USER,
            entity_id=account.id,
            description=(
                f"Admin allowed '{account.username}' to bind a new sign-in "
                f"identity until {allowed_until.isoformat()}"
                if allowed_until
                else f"Admin withdrew the sign-in re-binding of '{account.username}'"
            ),
            metadata=AuditMetadata.standard(
                actor=self.user,
                target=account,
                changes={
                    "rebinding_allowed_until": {
                        "old": before.isoformat() if before else None,
                        "new": allowed_until.isoformat() if allowed_until else None,
                    }
                },
            ),
        )
        return await self._account_identity(account)

    @validate_permissions(Permission.ADMIN)
    async def list_identity_migration_windows(
        self,
    ) -> list[IdentityMigrationWindowPublic]:
        windows = await self.identity_binding_repo.list_open_windows(
            self.user.tenant_id
        )
        return [_window_public(window) for window in windows]

    @validate_permissions(Permission.ADMIN)
    async def open_identity_migration_window(
        self, window: IdentityMigrationWindowCreate
    ) -> IdentityMigrationWindowPublic:
        opened = await self.identity_binding_repo.add_window(
            tenant_id=self.user.tenant_id,
            from_issuer=window.from_issuer,
            from_audience=window.from_audience,
            to_issuer=window.to_issuer,
            to_audience=window.to_audience,
            closes_at=window.closes_at,
            created_by=self.user.id,
        )
        await self._audit_window(opened, "opened")
        return _window_public(opened)

    @validate_permissions(Permission.ADMIN)
    async def close_identity_migration_window(
        self, window_id: UUID
    ) -> IdentityMigrationWindowPublic:
        closed = await self.identity_binding_repo.close_window(
            tenant_id=self.user.tenant_id, window_id=window_id
        )
        if closed is None:
            raise NotFoundException("No open identity migration window with this id")
        await self._audit_window(closed, "closed")
        return _window_public(closed)

    async def _audit_window(
        self, window: IdentityMigrationWindow, change: Literal["opened", "closed"]
    ) -> None:
        await self.audit_service.log(
            tenant_id=self.user.tenant_id,
            user=self.user,
            action=ActionType.IDENTITY_MIGRATION_WINDOW_UPDATED,
            entity_type=EntityType.FEDERATION_CONFIG,
            entity_id=self.user.tenant_id,
            description=(
                f"Admin {change} an identity migration window from "
                f"{window.from_issuer} ({window.from_audience}) to "
                f"{window.to_issuer} ({window.to_audience})"
            ),
            metadata=AuditMetadata.standard(
                actor=self.user,
                target=window,
                extra={
                    "change": change,
                    "window_id": str(window.id),
                    "from_issuer": window.from_issuer,
                    "from_audience": window.from_audience,
                    "to_issuer": window.to_issuer,
                    "to_audience": window.to_audience,
                    "closes_at": window.closes_at.isoformat(),
                },
            ),
        )


def _window_public(window: IdentityMigrationWindow) -> IdentityMigrationWindowPublic:
    return IdentityMigrationWindowPublic.model_validate(window, from_attributes=True)
