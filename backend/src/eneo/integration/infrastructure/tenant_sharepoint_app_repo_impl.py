import logging
from typing import TYPE_CHECKING, Optional
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from typing_extensions import override

from eneo.database.affected_rows import affected_row_count
from eneo.database.database import sessionmanager
from eneo.database.tables.tenant_sharepoint_app_table import (
    TenantSharePointApp as TenantSharePointAppDBModel,
)
from eneo.integration.domain.entities.tenant_sharepoint_app import TenantSharePointApp
from eneo.integration.domain.repositories.tenant_sharepoint_app_repo import (
    SignInReplacedError,
    TenantSharePointAppRepository,
)
from eneo.integration.infrastructure.mappers.tenant_sharepoint_app_mapper import (
    TenantSharePointAppMapper,
)
from eneo.integration.infrastructure.repo_impl.base_repo_impl import BaseRepoImpl

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


logger = logging.getLogger(__name__)


class TenantSharePointAppRepositoryImpl(
    BaseRepoImpl[
        TenantSharePointApp, TenantSharePointAppDBModel, TenantSharePointAppMapper
    ],
    TenantSharePointAppRepository,
):
    """SQLAlchemy implementation of TenantSharePointAppRepository."""

    def __init__(self, session: "AsyncSession", mapper: TenantSharePointAppMapper):
        super().__init__(
            session=session, model=TenantSharePointAppDBModel, mapper=mapper
        )

    @override
    async def get_by_tenant(
        self, tenant_id: UUID, *, for_update: bool = False
    ) -> Optional[TenantSharePointApp]:
        """Get the SharePoint app configuration for a tenant."""
        stmt = sa.select(TenantSharePointAppDBModel).where(
            TenantSharePointAppDBModel.tenant_id == tenant_id
        )
        if for_update:
            # Merge a secret change with the latest committed grant. The
            # configuration service does its network verification before this.
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(stmt)
        db_obj = result.scalar_one_or_none()

        if db_obj is None:
            return None

        return self.mapper.to_entity(db_obj)

    @override
    async def get_by_id(self, app_id: UUID) -> Optional[TenantSharePointApp]:
        """Get SharePoint app by ID."""
        stmt = (
            sa.select(TenantSharePointAppDBModel)
            .where(TenantSharePointAppDBModel.id == app_id)
            .execution_options(populate_existing=True)
        )
        result = await self.session.execute(stmt)
        db_obj = result.scalar_one_or_none()

        if db_obj is None:
            return None

        return self.mapper.to_entity(db_obj)

    @override
    async def create(self, app: TenantSharePointApp) -> TenantSharePointApp:
        """Create a new tenant SharePoint app configuration."""
        # A first sign-in has no row to lock. The unique tenant key decides
        # between overlapping first saves without aborting the transaction.
        row = TenantSharePointAppDBModel
        result = await self.session.scalar(
            insert(row)
            .values(**self.mapper.to_db_dict(app))
            .on_conflict_do_nothing(index_elements=[row.tenant_id])
            .returning(row)
        )
        if result is None:
            raise SignInReplacedError()
        return self.mapper.to_entity(result)

    @override
    async def update(self, obj: TenantSharePointApp) -> TenantSharePointApp:
        """Update an existing tenant SharePoint app configuration."""
        return await super().update(obj)

    @staticmethod
    def _current(app: TenantSharePointApp) -> sa.ColumnElement[bool]:
        row = TenantSharePointAppDBModel
        return sa.and_(
            row.id == app.id,
            row.is_active.is_(True),
            row.credential_revision == app.credential_revision,
            row.auth_version == app.auth_version,
        )

    @override
    async def is_current(self, app: TenantSharePointApp) -> bool:
        return bool(
            await self.session.scalar(sa.select(sa.exists().where(self._current(app))))
        )

    @override
    async def record_auth_outcome(
        self, app: TenantSharePointApp, *, rotated: bool
    ) -> bool:
        """Save only this grant's outcome, even when the caller rolls back.

        A separate transaction keeps a refused sign-in visible after a failed
        request. If the caller itself holds the row, use the same conditional
        update in its transaction. Never save a detached app as a fallback.
        """
        row = TenantSharePointAppDBModel
        stmt = (
            sa.update(row)
            .where(self._current(app))
            .values(
                last_auth_error=app.last_auth_error,
                last_auth_error_at=app.last_auth_error_at,
            )
            .execution_options(synchronize_session=False)
        )
        if app.last_auth_error_at is None:
            stmt = stmt.values(last_auth_success_at=app.last_auth_success_at)
        # A refusal also invalidates successful snapshots held by other
        # processes. A cache hit there must not clear the new error.
        if rotated or app.last_auth_error_at is not None:
            stmt = stmt.values(auth_version=row.auth_version + 1)
        if rotated:
            token = app.service_account_refresh_token
            if not token:
                raise ValueError("Missing rotated SharePoint refresh token")
            stmt = stmt.values(
                service_account_refresh_token_encrypted=self.mapper.encryption_service.encrypt(
                    token
                ),
            )

        try:
            async with sessionmanager.session() as session, session.begin():
                await session.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
                result = await session.execute(stmt)
        except Exception as exc:
            # SQL parameters can include the encrypted token.
            logger.warning(
                "Could not record SharePoint health for app %s independently (%s)",
                app.id,
                type(exc).__name__,
            )
            async with self.session.begin_nested():
                previous = await self.session.scalar(sa.text("SHOW lock_timeout"))
                await self.session.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
                result = await self.session.execute(stmt)
                await self.session.execute(
                    sa.text("SELECT set_config('lock_timeout', :previous, true)"),
                    {"previous": previous},
                )
        return affected_row_count(result) == 1

    @override
    async def delete(self, id: UUID) -> bool:
        """Delete a tenant SharePoint app configuration."""
        return await super().delete(id=id)

    @override
    async def deactivate(self, tenant_id: UUID) -> bool:
        """Deactivate the SharePoint app for a tenant (emergency shutoff)."""
        stmt = (
            sa.update(TenantSharePointAppDBModel)
            .where(TenantSharePointAppDBModel.tenant_id == tenant_id)
            .values(
                is_active=False,
                credential_revision=sa.func.gen_random_uuid(),
                auth_version=0,
            )
        )
        result = await self.session.execute(stmt)
        return affected_row_count(result) > 0
