from typing import TYPE_CHECKING, Optional
from uuid import UUID

import sqlalchemy as sa

from eneo.database.affected_rows import affected_row_count
from eneo.database.tables.model_providers_table import ModelProviders
from eneo.main.exceptions import NotFoundException
from eneo.model_providers.domain.connection_check import ConnectionCheck
from eneo.model_providers.domain.model_provider import ModelProvider

if TYPE_CHECKING:
    from eneo.database.database import AsyncSession


class ModelProviderRepository:
    """Repository for managing model providers."""

    def __init__(self, session: "AsyncSession", tenant_id: UUID):
        super().__init__()
        self.session = session
        self.tenant_id = tenant_id

    async def all(self, active_only: bool = False) -> list[ModelProvider]:
        """Get all providers for the tenant."""
        stmt = sa.select(ModelProviders).where(
            ModelProviders.tenant_id == self.tenant_id
        )

        if active_only:
            stmt = stmt.where(ModelProviders.is_active == True)  # noqa

        stmt = stmt.order_by(ModelProviders.name)

        result = await self.session.execute(stmt)
        providers_db = result.scalars().all()

        return [
            ModelProvider.create_from_db(provider_db) for provider_db in providers_db
        ]

    async def get_by_id(
        self, provider_id: UUID, *, for_update: bool = False
    ) -> ModelProvider:
        """Get a provider by ID."""
        stmt = sa.select(ModelProviders).where(
            ModelProviders.id == provider_id, ModelProviders.tenant_id == self.tenant_id
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)

        result = await self.session.execute(stmt)
        provider_db = result.scalar_one_or_none()

        if provider_db is None:
            raise NotFoundException(f"ModelProvider {provider_id} not found")

        return ModelProvider.create_from_db(provider_db)

    async def get_by_name(self, name: str) -> Optional[ModelProvider]:
        """Get a provider by name."""
        stmt = sa.select(ModelProviders).where(
            ModelProviders.name == name, ModelProviders.tenant_id == self.tenant_id
        )

        result = await self.session.execute(stmt)
        provider_db = result.scalar_one_or_none()

        if provider_db is None:
            return None

        return ModelProvider.create_from_db(provider_db)

    async def create(self, provider: ModelProvider) -> ModelProvider:
        """Create a new provider."""
        provider_db = ModelProviders(
            **dict(  # type: ignore[arg-type]
                tenant_id=provider.tenant_id,
                name=provider.name,
                provider_type=provider.provider_type,
                credentials=provider.credentials,
                config=provider.config,
                outbound_headers=provider.outbound_headers or None,
                is_active=provider.is_active,
                key_expires_on=provider.key_expires_on,
            )
        )

        self.session.add(provider_db)
        await self.session.flush()
        await self.session.refresh(provider_db)

        return ModelProvider.create_from_db(provider_db)

    async def update(
        self, provider: ModelProvider, *, clear_connection_check: bool = False
    ) -> ModelProvider:
        """Update an existing provider.

        The connection check is written only by ``record_connection_check``,
        or cleared here, so an edit never overwrites a newer result.
        """
        stmt = sa.select(ModelProviders).where(
            ModelProviders.id == provider.id, ModelProviders.tenant_id == self.tenant_id
        )

        result = await self.session.execute(stmt)
        provider_db = result.scalar_one_or_none()

        if provider_db is None:
            raise NotFoundException(f"ModelProvider {provider.id} not found")

        provider_db.name = provider.name
        provider_db.provider_type = provider.provider_type
        provider_db.credentials = provider.credentials
        provider_db.config = provider.config
        # A new list each time: the JSONB column has no mutation tracking.
        provider_db.outbound_headers = list(provider.outbound_headers) or None
        provider_db.is_active = provider.is_active
        provider_db.key_expires_on = provider.key_expires_on
        if clear_connection_check:
            provider_db.connection_status = None
            provider_db.connection_error = None
            provider_db.connection_checked_at = None

        await self.session.flush()
        await self.session.refresh(provider_db)

        return ModelProvider.create_from_db(provider_db)

    async def record_connection_check(
        self, tested: ModelProvider, check: ConnectionCheck
    ) -> ModelProvider:
        """Store ``check`` as the provider's latest result and return the provider.

        The check ran without a lock. If the credentials or endpoint changed
        meanwhile, the result describes settings the provider no longer has
        and is dropped; the row lock keeps an edit from slipping in between
        this comparison and the write.
        """
        stmt = (
            sa.select(ModelProviders)
            .where(
                ModelProviders.id == tested.id,
                ModelProviders.tenant_id == self.tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        provider_db = (await self.session.execute(stmt)).scalar_one_or_none()
        if provider_db is None:
            raise NotFoundException(f"ModelProvider {tested.id} not found")

        if (
            provider_db.credentials == tested.credentials
            and provider_db.config == tested.config
        ):
            provider_db.connection_status = check.status.value
            provider_db.connection_error = check.error.value if check.error else None
            provider_db.connection_checked_at = check.checked_at
            await self.session.flush()
            await self.session.refresh(provider_db)

        return ModelProvider.create_from_db(provider_db)

    async def delete(self, provider_id: UUID) -> None:
        """Delete a provider.

        Its deleted and migrated models stay, without a provider, for the
        history that still points at them.
        """
        from eneo.database.tables.ai_models_table import (
            CompletionModels,
            EmbeddingModels,
            ImageModels,
            RerankModels,
            TranscriptionModels,
        )

        await self.get_by_id(provider_id, for_update=True)
        for table, hidden in (
            (
                CompletionModels,
                sa.or_(
                    CompletionModels.deleted_at.is_not(None),
                    CompletionModels.migrated_to_model_id.is_not(None),
                ),
            ),
            (
                TranscriptionModels,
                sa.or_(
                    TranscriptionModels.deleted_at.is_not(None),
                    TranscriptionModels.migrated_to_model_id.is_not(None),
                ),
            ),
            (EmbeddingModels, EmbeddingModels.deleted_at.is_not(None)),
            (ImageModels, ImageModels.deleted_at.is_not(None)),
            (RerankModels, RerankModels.deleted_at.is_not(None)),
        ):
            await self.session.execute(
                sa.update(table)
                .where(table.provider_id == provider_id, hidden)
                .values(provider_id=None)
            )

        stmt = sa.delete(ModelProviders).where(
            ModelProviders.id == provider_id, ModelProviders.tenant_id == self.tenant_id
        )

        result = await self.session.execute(stmt)

        if affected_row_count(result) == 0:
            raise NotFoundException(f"ModelProvider {provider_id} not found")

    async def clear_route_declarations(self, provider_id: UUID) -> int:
        """Withdraw route declarations attached to this provider.

        A declaration is made against the route a model resolved to. When the
        provider's endpoint moves, that route is a different one, so the models
        return to permissive schemas until an admin declares them again. Token
        limits stay as stored: a model without them cannot serve any request.
        """
        from eneo.database.tables.ai_models_table import CompletionModels

        stmt = (
            sa.update(CompletionModels)
            .where(
                CompletionModels.provider_id == provider_id,
                CompletionModels.tenant_id == self.tenant_id,
                CompletionModels.supports_strict_tool_schema.is_(True),
            )
            .values(supports_strict_tool_schema=False)
        )
        result = await self.session.execute(stmt)
        return affected_row_count(result)

    async def count_models_for_provider(self, provider_id: UUID) -> int:
        """Count the models that hold this provider back: the ones an admin can still
        see and remove. Deleted models and models migrated away are hidden in the
        admin, so they cannot be removed and must not count."""
        from eneo.database.tables.ai_models_table import (
            CompletionModels,
            EmbeddingModels,
            ImageModels,
            RerankModels,
            TranscriptionModels,
        )

        # Count completion models
        completion_count = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(CompletionModels)
            .where(
                CompletionModels.provider_id == provider_id,
                CompletionModels.deleted_at.is_(None),
                CompletionModels.migrated_to_model_id.is_(None),
            )
        )

        # Count embedding models
        embedding_count = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(EmbeddingModels)
            .where(
                EmbeddingModels.provider_id == provider_id,
                EmbeddingModels.deleted_at.is_(None),
            )
        )

        # Count transcription models
        transcription_count = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(TranscriptionModels)
            .where(
                TranscriptionModels.provider_id == provider_id,
                TranscriptionModels.deleted_at.is_(None),
                TranscriptionModels.migrated_to_model_id.is_(None),
            )
        )

        image_count = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(ImageModels)
            .where(
                ImageModels.provider_id == provider_id, ImageModels.deleted_at.is_(None)
            )
        )

        rerank_count = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(RerankModels)
            .where(
                RerankModels.provider_id == provider_id,
                RerankModels.deleted_at.is_(None),
            )
        )

        return (
            (completion_count or 0)
            + (embedding_count or 0)
            + (transcription_count or 0)
            + (image_count or 0)
            + (rerank_count or 0)
        )
