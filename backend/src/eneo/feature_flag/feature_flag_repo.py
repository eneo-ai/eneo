from contextlib import nullcontext
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, delete, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from eneo.database.tables.feature_flag_table import (
    GlobalFeatureFlag,
    TenantFeatureFlag,
)
from eneo.feature_flag.feature_flag import FeatureFlag
from eneo.feature_flag.feature_flag_factory import FeatureFlagFactory
from eneo.main.exceptions import NotFoundException


class FeatureFlagRepository:
    def __init__(self, db_session: AsyncSession) -> None:
        super().__init__()
        self.db_session = db_session

    async def _delete_tenant(self, feature_id: UUID, tenant_id: UUID) -> None:
        """Delete a tenant's feature flag preference."""
        stmt = delete(TenantFeatureFlag).where(
            TenantFeatureFlag.feature_id == feature_id,
            TenantFeatureFlag.tenant_id == tenant_id,
        )
        await self.db_session.execute(stmt)

    async def add(self, obj: FeatureFlag) -> FeatureFlag:
        stmt = (
            insert(GlobalFeatureFlag)
            .values(name=obj.name, description=obj.description)
            .returning(GlobalFeatureFlag)
        )
        feature = await self.db_session.execute(stmt)
        return feature.scalar_one()  # type: ignore[return-value]

    async def update(self, obj: FeatureFlag) -> FeatureFlag:
        """Update tenant preferences for a feature flag.

        Uses upsert pattern to handle enabled/disabled tenant preferences.
        Removes tenants that no longer have any preference.
        """
        # Get current state to know what to clean up
        current = await self.one(id=obj.feature_id)

        # Upsert all enabled tenant preferences
        for tenant_id in obj.tenant_ids:
            stmt = (
                pg_insert(TenantFeatureFlag)
                .values(
                    feature_id=obj.feature_id,
                    tenant_id=tenant_id,
                    enabled=True,
                    name=obj.name,
                )
                .on_conflict_do_update(
                    index_elements=["feature_id", "tenant_id"],
                    set_={"enabled": True, "updated_at": datetime.now(timezone.utc)},
                )
            )
            await self.db_session.execute(stmt)

        # Upsert all disabled tenant preferences
        for tenant_id in obj.disabled_tenant_ids:
            stmt = (
                pg_insert(TenantFeatureFlag)
                .values(
                    feature_id=obj.feature_id,
                    tenant_id=tenant_id,
                    enabled=False,
                    name=obj.name,
                )
                .on_conflict_do_update(
                    index_elements=["feature_id", "tenant_id"],
                    set_={"enabled": False, "updated_at": datetime.now(timezone.utc)},
                )
            )
            await self.db_session.execute(stmt)

        # Delete tenants that no longer have any preference
        all_current = current.tenant_ids | current.disabled_tenant_ids
        all_new = obj.tenant_ids | obj.disabled_tenant_ids
        removed_tenants = all_current - all_new

        if obj.feature_id is None:
            raise ValueError("Cannot update a FeatureFlag without a feature_id")
        for tenant_id in removed_tenants:
            await self._delete_tenant(obj.feature_id, tenant_id)

        return obj

    async def delete(self, id: UUID) -> None:
        pass

    async def one_or_none(
        self, id: UUID | None = None, **filters: object
    ) -> FeatureFlag | None:
        if not filters:
            if id is None:
                raise ValueError("No filter is specfied")
            filters = {"id": id}

        query = select(GlobalFeatureFlag).filter_by(**filters)
        global_feature_flag = await self.db_session.scalar(query)

        if not global_feature_flag:
            return

        tenant_feature_flags = await self._query_tenants(
            feature_id=global_feature_flag.id
        )

        feature_flag = FeatureFlagFactory.create_domain_feature_flag(
            global_feature_flag=global_feature_flag,
            tenant_feature_flags=tenant_feature_flags,
        )

        return feature_flag

    async def is_enabled_for_tenant(
        self, name: str, tenant_id: UUID | None
    ) -> bool | None:
        """Whether the named flag is on for ``tenant_id``; None if no such flag.

        One statement reads the global row and that tenant's preference, so a
        check costs the same however many tenants have preferences. It returns
        the effective value, not a partial aggregate that could reach ``update``.

        Read in a transaction of its own when none is open, as while an answer
        is streamed.
        """
        query = (
            select(GlobalFeatureFlag, TenantFeatureFlag)
            .outerjoin(
                TenantFeatureFlag,
                and_(
                    TenantFeatureFlag.feature_id == GlobalFeatureFlag.id,
                    TenantFeatureFlag.tenant_id == tenant_id,
                ),
            )
            .where(GlobalFeatureFlag.name == name)
        )
        session = self.db_session
        async with nullcontext() if session.in_transaction() else session.begin():
            row = (await session.execute(query)).one_or_none()
            if row is None:
                return None
            global_feature_flag, tenant_feature_flag = row
            return FeatureFlagFactory.create_domain_feature_flag(
                global_feature_flag=global_feature_flag,
                tenant_feature_flags=(
                    [tenant_feature_flag] if tenant_feature_flag else []
                ),
            ).is_enabled(tenant_id=tenant_id)

    async def one(self, id: UUID | None = None, **filters: object) -> FeatureFlag:
        feature_flag = await self.one_or_none(id=id, **filters)
        if not feature_flag:
            raise NotFoundException("FeatureFlag not found")
        return feature_flag

    async def _query_tenants(self, **filters: object) -> list[TenantFeatureFlag]:
        if not filters:
            return []

        query = select(TenantFeatureFlag).filter_by(**filters)
        result = await self.db_session.scalars(query)
        return result.all()  # type: ignore[return-value]
