"""Tenant-model orchestration service.

Pulls the create/update/delete business logic out of the five tenant
routers (`/api/v1/admin/tenant-models/{completion,embedding,transcription,image,rerank}/`)
so the routers stay thin and the rules are tested in one place.

The classes share helpers via composition rather than inheritance
because the create payloads diverge enough (different field sets,
slightly different default-construction) that a single generic class
would be more cryptic than helpful. The shared parts — provider
validation, default-unsetting, classification resolution, audit
logging — live as private helpers on the module.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from uuid import UUID

import sqlalchemy as sa

from eneo.ai_models.completion_models.completion_model import (
    moves_completion_model_route,
    require_token_limits,
)
from eneo.ai_models.display_name_validation import (
    validate_unique_display_name as _validate_unique_display_name,
)
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.completion_models.domain.completion_model_repo import (
    CompletionModelRepository,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    ModelKwargCapability,
    SupportedModelKwargs,
    manual_reasoning_effort_options,
    persist_discovered_model_kwargs_capabilities,
    persist_explicit_model_kwargs_capabilities,
    reasoning_effort_options_from_model_info,
    snapshot_supported_model_kwargs,
    with_manual_reasoning_effort_options,
    with_reasoning_levels_from,
)
from eneo.database.tables.ai_models_table import (
    CompletionModels,
    EmbeddingModels,
    ImageModels,
    RerankModels,
    TranscriptionModels,
)
from eneo.embedding_models.domain.embedding_model_repo import EmbeddingModelRepository
from eneo.image_models.domain.image_model_repo import ImageModelRepository
from eneo.main.exceptions import (
    BadRequestException,
    ModelInUseException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.model_providers.domain.model_route import resolve_model_route
from eneo.model_providers.infrastructure.litellm_transport import (
    get_model_info,
    get_supported_openai_params,
)
from eneo.model_providers.infrastructure.model_provider_repository import (
    ModelProviderRepository,
)
from eneo.rerank_models.domain.rerank_model_repo import RerankModelRepository
from eneo.security_classifications.tenant_validation import (
    resolve_tenant_security_classification,
)
from eneo.transcription_models.domain.realtime import RealtimeEligibility
from eneo.transcription_models.domain.transcription_model_repo import (
    TranscriptionModelRepository,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from eneo.audit.application.audit_service import AuditService
    from eneo.completion_models.domain.completion_model import CompletionModel
    from eneo.completion_models.presentation.tenant_completion_models_router import (
        TenantCompletionModelCreate,
        TenantCompletionModelUpdate,
    )
    from eneo.database.database import AsyncSession
    from eneo.embedding_models.domain.embedding_model import EmbeddingModel
    from eneo.embedding_models.presentation.tenant_embedding_models_router import (
        TenantEmbeddingModelCreate,
        TenantEmbeddingModelUpdate,
    )
    from eneo.image_models.domain.image_model import ImageModel
    from eneo.image_models.presentation.tenant_image_models_router import (
        TenantImageModelCreate,
        TenantImageModelUpdate,
    )
    from eneo.rerank_models.domain.rerank_model import RerankModel
    from eneo.rerank_models.presentation.tenant_rerank_models_router import (
        TenantRerankModelCreate,
        TenantRerankModelUpdate,
    )
    from eneo.transcription_models.domain.transcription_model import (
        TranscriptionModel,
    )
    from eneo.transcription_models.presentation.tenant_transcription_models_router import (
        TenantTranscriptionModelCreate,
        TenantTranscriptionModelUpdate,
    )
    from eneo.users.user import UserInDB

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


async def _validate_active_provider(
    session: "AsyncSession", provider_id: UUID, tenant_id: UUID
) -> Any:
    """Confirm the provider exists in this tenant and is currently active.

    Raises `NotFoundException` (cross-tenant or unknown ID) or
    `BadRequestException` (provider exists but disabled).
    """
    repo = ModelProviderRepository(session=session, tenant_id=tenant_id)
    provider = await repo.get_by_id(provider_id)
    if not provider.is_active:
        raise BadRequestException("Model provider is not active")
    return provider


# What the administrator does when a model cannot be marked for live text.
_REALTIME_REFUSALS: dict[RealtimeEligibility, str] = {
    "endpoint_required": (
        "Live text needs the endpoint of a server that serves vLLM's realtime "
        "API. Enter the server's or gateway's address on the provider; OpenAI's "
        "own service does not serve that API."
    ),
    "unsupported_provider": (
        "Live text needs a provider of type vLLM, or of type OpenAI with the "
        "endpoint of a server that serves vLLM's realtime API. Choose such a "
        "provider."
    ),
    "outbound_headers_configured": (
        "Live text cannot send the provider's outbound headers. Use a provider "
        "without outbound headers."
    ),
    "provider_inactive": (
        "Live text needs an active provider. Switch the provider on, then turn "
        "on live text."
    ),
}


def _require_realtime_provider(eligibility: RealtimeEligibility) -> None:
    """Refuse turning live text on for a model whose provider cannot carry it.

    Only the change from off to on is checked: a mark that is already saved
    stays (callers resend it with every edit), and turning it off always works.
    Only ``eligible`` passes; a reason without a text fails rather than passes.
    """
    if eligibility != "eligible":
        raise BadRequestException(_REALTIME_REFUSALS[eligibility])


async def _unset_other_defaults(
    session: "AsyncSession", table: Any, tenant_id: UUID
) -> None:
    """Clear `is_default` on every row of `table` for this tenant.

    Called before creating or promoting a new default — the schema
    accepts multiple defaults but the UI assumes at most one. Doing the
    update through SQLAlchemy keeps it in the same transaction as the
    subsequent insert so we never publish a transient state with zero
    (or two) defaults.
    """
    stmt = sa.update(table).where(table.tenant_id == tenant_id).values(is_default=False)
    await session.execute(stmt)


_LEVELS_NEED_REASONING = "Reasoning levels need a model that is marked as reasoning"


def _snapshot_completion_capabilities(
    provider_type: str,
    model_name: str,
    *,
    manual_reasoning_effort_options: Sequence[str] | None = None,
) -> dict[str, object] | None:
    """The controls discovered for a route, with levels set by hand on top.

    None when nothing could be discovered and no level was set by hand.
    """
    snapshot = _discovered_completion_capabilities(provider_type, model_name)
    if manual_reasoning_effort_options is not None:
        snapshot = with_manual_reasoning_effort_options(
            snapshot or SupportedModelKwargs(), manual_reasoning_effort_options
        )
    if snapshot is None:
        return None
    return persist_discovered_model_kwargs_capabilities(snapshot)


def _discovered_completion_capabilities(
    provider_type: str, model_name: str
) -> SupportedModelKwargs | None:
    model_route = resolve_model_route(
        provider_type=provider_type,
        model_name=model_name,
    )
    try:
        supported_params = get_supported_openai_params(model_route)
    except Exception:
        logger.warning(
            "Could not discover model parameter capabilities; omitting controls",
            extra={"model_route": model_route},
            exc_info=True,
        )
        return None
    if supported_params is None:
        return None
    reasoning_effort_options: list[str] | None = None
    levels_unknown = False
    if "reasoning_effort" in supported_params:
        try:
            reasoning_effort_options = reasoning_effort_options_from_model_info(
                get_model_info(model_route)
            )
        except Exception:
            # LiteLLM forwards the parameter but does not know the model:
            # that proves nothing about the levels the endpoint accepts.
            logger.warning(
                "Could not discover model reasoning levels; recording them as unknown",
                extra={"model_route": model_route},
                exc_info=True,
            )
            reasoning_effort_options = []
            levels_unknown = True
    snapshot = snapshot_supported_model_kwargs(
        supported_params,
        reasoning=False,
        reasoning_effort_options=reasoning_effort_options,
    )
    if levels_unknown:
        snapshot = snapshot.model_copy(
            update={"reasoning_effort": ModelKwargCapability(unknown=True)}
        )
    return snapshot


def _manual_levels_after_update(
    *,
    reasoning: bool,
    provided: bool,
    payload_levels: Sequence[str] | None,
    stored_capabilities: object | None,
) -> Sequence[str] | None:
    """The reasoning levels set by hand that a model has once an update is applied.

    They outlive a refresh of the snapshot, unless the model stops reasoning or
    the payload replaces them (`null`: discover again). None when the levels
    are discovered.
    """
    if not reasoning:
        if provided and payload_levels is not None:
            raise BadRequestException(_LEVELS_NEED_REASONING)
        return None
    if provided:
        return payload_levels
    return manual_reasoning_effort_options(stored_capabilities)


def _ensure_tenant_owned(model: Any) -> None:
    """Block updates/deletes against rows that escaped the tenant_id filter
    (e.g. global models surfaced through a shared table). The router's
    SELECT already filters by tenant_id; this is the belt-and-braces
    guard for the rare case the row's `tenant_id` itself is NULL."""
    if model.tenant_id is None:
        raise UnauthorizedException("Cannot modify global models")


async def _audit(
    audit_service: "AuditService | None",
    *,
    user: "UserInDB",
    action: ActionType,
    entity_type: EntityType,
    target: Any,
    description: str,
    extra: dict[str, Any] | None = None,
    changes: dict[str, Any] | None = None,
) -> None:
    """Log a tenant-model write to the audit log. No-op when no audit
    service is wired (e.g. unit tests using a stub container).

    The actor is derived from ``user`` by the audit service: a service key
    carries a synthetic user whose id is no ``users`` row, and passing it as
    ``actor_id`` would violate the audit log's foreign key."""
    if audit_service is None:
        return
    await audit_service.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=action,
        entity_type=entity_type,
        entity_id=target.id,
        description=description,
        metadata=AuditMetadata.standard(
            actor=user, target=target, changes=changes, extra=extra
        ),
    )


class _DeletedSnapshot:
    """Tiny carrier for `id` + `name` of a row about to be deleted, kept
    around so audit metadata can reference it after the SQLAlchemy session
    has already detached the original."""

    __slots__ = ("id", "name")

    def __init__(self, id: UUID, name: str) -> None:
        self.id = id
        self.name = name


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------


class TenantCompletionModelService:
    def __init__(
        self,
        session: "AsyncSession",
        user: "UserInDB",
        audit_service: "AuditService | None" = None,
    ) -> None:
        self.session = session
        self.user = user
        self.audit_service = audit_service

    async def create(self, payload: "TenantCompletionModelCreate") -> "CompletionModel":
        if (
            payload.model_kwargs_capabilities is None
            and payload.reasoning_effort_options is not None
            and not payload.reasoning
        ):
            raise BadRequestException(_LEVELS_NEED_REASONING)
        provider = await _validate_active_provider(
            self.session, payload.provider_id, self.user.tenant_id
        )
        await _validate_unique_display_name(
            self.session,
            CompletionModels,
            tenant_id=self.user.tenant_id,
            provider_id=payload.provider_id,
            nickname=payload.display_name,
        )

        if payload.is_default:
            await _unset_other_defaults(
                self.session, CompletionModels, self.user.tenant_id
            )

        classification_id = await resolve_tenant_security_classification(
            self.session, payload.security_classification, self.user.tenant_id
        )

        # Attribute-by-attribute assignment because SQLAlchemy's legacy
        # `Column`-style ORM models don't expose a typed constructor — the
        # equivalent kwargs call would need a blanket type-ignore.
        new_model = CompletionModels()
        new_model.tenant_id = self.user.tenant_id
        new_model.provider_id = payload.provider_id
        new_model.name = payload.name
        new_model.nickname = payload.display_name
        # Built at runtime by TenantModelAdapter from provider_type + name.
        new_model.litellm_model_name = None
        new_model.max_input_tokens = payload.max_input_tokens
        new_model.max_output_tokens = payload.max_output_tokens
        new_model.vision = payload.vision
        new_model.reasoning = payload.reasoning
        new_model.supports_tool_calling = payload.supports_tool_calling
        new_model.supports_strict_tool_schema = payload.supports_strict_tool_schema
        new_model.family = payload.family
        new_model.hosting = payload.hosting
        new_model.org = None
        new_model.stability = "stable"
        new_model.open_source = False
        new_model.description = payload.description
        new_model.nr_billion_parameters = None
        new_model.hf_link = None
        new_model.is_deprecated = False
        new_model.deployment_name = None
        new_model.base_url = None
        new_model.model_kwargs_capabilities = (
            persist_explicit_model_kwargs_capabilities(
                payload.model_kwargs_capabilities
            )
            if payload.model_kwargs_capabilities is not None
            else _snapshot_completion_capabilities(
                provider.provider_type,
                payload.name,
                manual_reasoning_effort_options=payload.reasoning_effort_options,
            )
        )
        new_model.input_cost_per_token = payload.input_cost_per_token
        new_model.output_cost_per_token = payload.output_cost_per_token
        new_model.is_enabled = payload.is_active
        new_model.is_default = payload.is_default
        new_model.security_classification_id = classification_id
        self.session.add(new_model)
        await self.session.flush()

        repo = CompletionModelRepository(session=self.session, tenant=self.user.tenant)
        loaded = await repo.one(model_id=new_model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.COMPLETION_MODEL_CREATED,
            entity_type=EntityType.COMPLETION_MODEL,
            target=loaded,
            description=f"Created tenant completion model {loaded.name}",
            extra={"provider_id": str(payload.provider_id)},
        )
        return loaded

    async def update(
        self, model_id: UUID, payload: "TenantCompletionModelUpdate"
    ) -> "CompletionModel":
        stmt = sa.select(CompletionModels).where(
            CompletionModels.id == model_id,
            CompletionModels.tenant_id == self.user.tenant_id,
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        provided = payload.model_fields_set
        # Moving the route withdraws declarations made
        # against the previous one, unless the same update declares the new
        # route below. The edit dialog resends the unchanged name, so the shared
        # rule compares values rather than presence.
        renames_route = moves_completion_model_route(
            current={"name": model.name},
            provided={"name": payload.name} if payload.name is not None else {},
        )
        if payload.name is not None:
            model.name = payload.name
        if renames_route:
            # The strict tool-schema declaration was assessed against the old
            # route. The token limits stay: a model without them cannot serve
            # any request, so only an explicit new value replaces them.
            model.supports_strict_tool_schema = False
        if payload.display_name is not None:
            await _validate_unique_display_name(
                self.session,
                CompletionModels,
                tenant_id=self.user.tenant_id,
                provider_id=model.provider_id,
                nickname=payload.display_name,
                exclude_id=model.id,
            )
            model.nickname = payload.display_name
        if "description" in provided:
            model.description = payload.description
        if "max_input_tokens" in provided:
            model.max_input_tokens = payload.max_input_tokens
        if "max_output_tokens" in provided:
            model.max_output_tokens = payload.max_output_tokens
        require_token_limits(
            max_input_tokens=model.max_input_tokens,
            max_output_tokens=model.max_output_tokens,
        )
        if payload.vision is not None:
            model.vision = payload.vision
        if payload.reasoning is not None:
            model.reasoning = payload.reasoning
        if payload.supports_tool_calling is not None:
            model.supports_tool_calling = payload.supports_tool_calling
        if payload.supports_strict_tool_schema is not None:
            model.supports_strict_tool_schema = payload.supports_strict_tool_schema
        if payload.hosting is not None:
            model.hosting = payload.hosting
        if payload.open_source is not None:
            model.open_source = payload.open_source
        if payload.stability is not None:
            model.stability = payload.stability
        if "input_cost_per_token" in provided:
            model.input_cost_per_token = payload.input_cost_per_token
        if "output_cost_per_token" in provided:
            model.output_cost_per_token = payload.output_cost_per_token
        if "model_kwargs_capabilities" in provided:
            # A capability payload is the whole snapshot: it wins over
            # discovery and over reasoning levels sent with it.
            model.model_kwargs_capabilities = (
                persist_explicit_model_kwargs_capabilities(
                    payload.model_kwargs_capabilities
                )
                if payload.model_kwargs_capabilities is not None
                else None
            )
        else:
            levels_provided = "reasoning_effort_options" in provided
            manual_levels = _manual_levels_after_update(
                reasoning=model.reasoning,
                provided=levels_provided,
                payload_levels=payload.reasoning_effort_options,
                stored_capabilities=model.model_kwargs_capabilities,
            )
            # A new route or a reasoning change invalidates the stored
            # capability snapshot; re-discover with the fields settled. Levels
            # on their own replace only their member of it.
            invalidated = renames_route or payload.reasoning is not None
            if invalidated or levels_provided:
                if model.provider_id is None:
                    raise BadRequestException(
                        "Tenant completion model is missing its provider"
                    )
                provider_repo = ModelProviderRepository(
                    session=self.session,
                    tenant_id=self.user.tenant_id,
                )
                provider = await provider_repo.get_by_id(model.provider_id)
                refreshed = _snapshot_completion_capabilities(
                    provider.provider_type,
                    model.name,
                    manual_reasoning_effort_options=manual_levels,
                )
                model.model_kwargs_capabilities = (
                    refreshed
                    if invalidated
                    else with_reasoning_levels_from(
                        model.model_kwargs_capabilities, refreshed
                    )
                )
        if "is_default" in provided and payload.is_default is not None:
            if payload.is_default:
                await _unset_other_defaults(
                    self.session, CompletionModels, self.user.tenant_id
                )
            model.is_default = payload.is_default
        if "security_classification" in provided:
            model.security_classification_id = (
                await resolve_tenant_security_classification(
                    self.session,
                    payload.security_classification,
                    self.user.tenant_id,
                )
            )

        await self.session.flush()

        repo = CompletionModelRepository(session=self.session, tenant=self.user.tenant)
        loaded = await repo.one(model_id=model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.COMPLETION_MODEL_UPDATED,
            entity_type=EntityType.COMPLETION_MODEL,
            target=loaded,
            description=f"Updated tenant completion model {loaded.name}",
            extra={"fields": sorted(provided)},
        )
        return loaded

    async def delete(self, model_id: UUID) -> None:
        from eneo.ai_models.completion_models.completion_models_repo import (
            CompletionModelsRepository,
        )

        stmt = sa.select(CompletionModels).where(
            CompletionModels.id == model_id,
            CompletionModels.tenant_id == self.user.tenant_id,
            CompletionModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        repo = CompletionModelsRepository(session=self.session)
        if await repo.has_active_references(model_id, tenant_id=self.user.tenant_id):
            raise ModelInUseException()

        await repo.delete_model(model_id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.COMPLETION_MODEL_DELETED,
            entity_type=EntityType.COMPLETION_MODEL,
            target=model,
            description=f"Deleted tenant completion model {model.name}",
        )


# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------


class TenantEmbeddingModelService:
    def __init__(
        self,
        session: "AsyncSession",
        user: "UserInDB",
        audit_service: "AuditService | None" = None,
    ) -> None:
        self.session = session
        self.user = user
        self.audit_service = audit_service

    async def create(self, payload: "TenantEmbeddingModelCreate") -> "EmbeddingModel":
        await _validate_active_provider(
            self.session, payload.provider_id, self.user.tenant_id
        )
        await _validate_unique_display_name(
            self.session,
            EmbeddingModels,
            tenant_id=self.user.tenant_id,
            provider_id=payload.provider_id,
            nickname=payload.display_name,
        )

        if payload.is_default:
            await _unset_other_defaults(
                self.session, EmbeddingModels, self.user.tenant_id
            )

        classification_id = await resolve_tenant_security_classification(
            self.session, payload.security_classification, self.user.tenant_id
        )

        new_model = EmbeddingModels(
            **dict(  # type: ignore[call-arg]
                tenant_id=self.user.tenant_id,
                provider_id=payload.provider_id,
                name=payload.name,
                litellm_model_name=None,
                dimensions=payload.dimensions,
                max_input=payload.max_input,
                family=payload.family,
                hosting=payload.hosting,
                org=None,
                stability="stable",
                open_source=False,
                nickname=payload.display_name,
                description=payload.description,
                hf_link=None,
                is_deprecated=False,
                max_batch_size=None,
                input_cost_per_token=payload.input_cost_per_token,
                output_cost_per_token=payload.output_cost_per_token,
                is_enabled=payload.is_active,
                is_default=payload.is_default,
                security_classification_id=classification_id,
            )
        )
        self.session.add(new_model)
        await self.session.flush()

        repo = EmbeddingModelRepository(session=self.session, tenant=self.user.tenant)
        loaded = await repo.one(new_model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.EMBEDDING_MODEL_CREATED,
            entity_type=EntityType.EMBEDDING_MODEL,
            target=loaded,
            description=f"Created tenant embedding model {loaded.name}",
            extra={"provider_id": str(payload.provider_id)},
        )
        return loaded

    async def update(
        self, model_id: UUID, payload: "TenantEmbeddingModelUpdate"
    ) -> "EmbeddingModel":
        stmt = sa.select(EmbeddingModels).where(
            EmbeddingModels.id == model_id,
            EmbeddingModels.tenant_id == self.user.tenant_id,
            EmbeddingModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        from eneo.embedding_models.domain.embedding_model_repo import (
            guard_embedding_model_update,
        )

        changes = payload.model_dump(exclude_unset=True)
        if payload.family is None:
            changes.pop("family", None)
        await guard_embedding_model_update(self.session, model_id, changes)

        provided = payload.model_fields_set
        if payload.display_name is not None:
            await _validate_unique_display_name(
                self.session,
                EmbeddingModels,
                tenant_id=self.user.tenant_id,
                provider_id=model.provider_id,
                nickname=payload.display_name,
                exclude_id=model.id,
            )
            model.nickname = payload.display_name
        if "description" in provided:
            model.description = payload.description
        if payload.family is not None:
            model.family = payload.family
        if "dimensions" in provided:
            model.dimensions = payload.dimensions
        if "max_input" in provided:
            model.max_input = payload.max_input
        if payload.hosting is not None:
            model.hosting = payload.hosting
        if payload.open_source is not None:
            model.open_source = payload.open_source
        if payload.stability is not None:
            model.stability = payload.stability
        if "input_cost_per_token" in provided:
            model.input_cost_per_token = payload.input_cost_per_token
        if "output_cost_per_token" in provided:
            model.output_cost_per_token = payload.output_cost_per_token
        if "is_default" in provided and payload.is_default is not None:
            if payload.is_default:
                await _unset_other_defaults(
                    self.session, EmbeddingModels, self.user.tenant_id
                )
            model.is_default = payload.is_default
        if "security_classification" in provided:
            model.security_classification_id = (
                await resolve_tenant_security_classification(
                    self.session,
                    payload.security_classification,
                    self.user.tenant_id,
                )
            )

        await self.session.flush()

        repo = EmbeddingModelRepository(session=self.session, tenant=self.user.tenant)
        loaded = await repo.one(model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.EMBEDDING_MODEL_UPDATED,
            entity_type=EntityType.EMBEDDING_MODEL,
            target=loaded,
            description=f"Updated tenant embedding model {loaded.name}",
            extra={"fields": sorted(provided)},
        )
        return loaded

    async def delete(self, model_id: UUID) -> None:
        from eneo.database.tables.collections_table import CollectionsTable
        from eneo.database.tables.integration_table import IntegrationKnowledge
        from eneo.database.tables.spaces_table import SpacesEmbeddingModels
        from eneo.database.tables.websites_table import Websites

        stmt = sa.select(EmbeddingModels).where(
            EmbeddingModels.id == model_id,
            EmbeddingModels.tenant_id == self.user.tenant_id,
            EmbeddingModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        usage_counts = await self.session.execute(
            sa.select(
                sa.select(sa.func.count())
                .where(CollectionsTable.embedding_model_id == model_id)
                .correlate(None)
                .scalar_subquery()
                .label("collections"),
                sa.select(sa.func.count())
                .where(Websites.embedding_model_id == model_id)
                .correlate(None)
                .scalar_subquery()
                .label("websites"),
                sa.select(sa.func.count())
                .where(IntegrationKnowledge.embedding_model_id == model_id)
                .correlate(None)
                .scalar_subquery()
                .label("integrations"),
            )
        )
        row = usage_counts.one()
        if row.collections > 0 or row.websites > 0 or row.integrations > 0:
            raise ModelInUseException()

        # Spaces are containers (configuration, not usage): drop the link rows so
        # the soft-deleted model doesn't dangle in space-aware reads.
        await self.session.execute(
            sa.delete(SpacesEmbeddingModels).where(
                SpacesEmbeddingModels.embedding_model_id == model_id
            )
        )

        # Soft delete: keep the row as a tombstone so historical info_blob chunks
        # (FK ON DELETE SET NULL) keep resolving their embedding model. Read paths
        # filter deleted_at; the cleanup worker hard-deletes once nothing
        # references it.
        snapshot = _DeletedSnapshot(id=model.id, name=model.name)
        model.deleted_at = sa.func.now()
        await self.session.flush()

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.EMBEDDING_MODEL_DELETED,
            entity_type=EntityType.EMBEDDING_MODEL,
            target=snapshot,
            description=f"Deleted tenant embedding model {snapshot.name}",
        )


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------


class TenantTranscriptionModelService:
    def __init__(
        self,
        session: "AsyncSession",
        user: "UserInDB",
        audit_service: "AuditService | None" = None,
    ) -> None:
        self.session = session
        self.user = user
        self.audit_service = audit_service

    async def create(
        self, payload: "TenantTranscriptionModelCreate"
    ) -> "TranscriptionModel":
        provider = await _validate_active_provider(
            self.session, payload.provider_id, self.user.tenant_id
        )
        if payload.supports_realtime:
            _require_realtime_provider(provider.realtime_eligibility)
        await _validate_unique_display_name(
            self.session,
            TranscriptionModels,
            tenant_id=self.user.tenant_id,
            provider_id=payload.provider_id,
            nickname=payload.display_name,
        )

        if payload.is_default:
            await _unset_other_defaults(
                self.session, TranscriptionModels, self.user.tenant_id
            )

        classification_id = await resolve_tenant_security_classification(
            self.session, payload.security_classification, self.user.tenant_id
        )

        new_model = TranscriptionModels(
            **dict(  # type: ignore[call-arg]
                tenant_id=self.user.tenant_id,
                provider_id=payload.provider_id,
                name=payload.display_name,
                # Keep nickname in sync with the display name (which still lives
                # in `name` for transcription). Lets the read path source the
                # display from nickname uniformly with completion/embedding.
                nickname=payload.display_name,
                model_name=payload.name,
                family=payload.family,
                hosting=payload.hosting,
                org=None,
                stability="stable",
                open_source=False,
                description=payload.description,
                hf_link=None,
                is_deprecated=False,
                base_url="",
                cost_per_minute=payload.cost_per_minute,
                is_enabled=payload.is_active,
                is_default=payload.is_default,
                security_classification_id=classification_id,
                supports_realtime=payload.supports_realtime,
            )
        )
        self.session.add(new_model)
        await self.session.flush()

        repo = TranscriptionModelRepository(
            session=self.session, tenant=self.user.tenant
        )
        loaded = await repo.one(new_model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.TRANSCRIPTION_MODEL_CREATED,
            entity_type=EntityType.TRANSCRIPTION_MODEL,
            target=loaded,
            description=f"Created tenant transcription model {loaded.name}",
            extra={"provider_id": str(payload.provider_id)},
        )
        return loaded

    async def update(
        self, model_id: UUID, payload: "TenantTranscriptionModelUpdate"
    ) -> "TranscriptionModel":
        stmt = sa.select(TranscriptionModels).where(
            TranscriptionModels.id == model_id,
            TranscriptionModels.tenant_id == self.user.tenant_id,
            TranscriptionModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        provided = payload.model_fields_set
        if payload.display_name is not None:
            await _validate_unique_display_name(
                self.session,
                TranscriptionModels,
                tenant_id=self.user.tenant_id,
                provider_id=model.provider_id,
                nickname=payload.display_name,
                exclude_id=model.id,
            )
            model.name = payload.display_name
            model.nickname = payload.display_name
        if "description" in provided:
            model.description = payload.description
        if payload.hosting is not None:
            model.hosting = payload.hosting
        if payload.open_source is not None:
            model.open_source = payload.open_source
        if payload.stability is not None:
            model.stability = payload.stability
        if "cost_per_minute" in provided:
            model.cost_per_minute = payload.cost_per_minute
        if "is_default" in provided and payload.is_default is not None:
            if payload.is_default:
                await _unset_other_defaults(
                    self.session, TranscriptionModels, self.user.tenant_id
                )
            model.is_default = payload.is_default
        if "security_classification" in provided:
            model.security_classification_id = (
                await resolve_tenant_security_classification(
                    self.session,
                    payload.security_classification,
                    self.user.tenant_id,
                )
            )
        if payload.supports_realtime is not None:
            if payload.supports_realtime and not model.supports_realtime:
                eligibility: RealtimeEligibility = "unsupported_provider"
                if model.provider_id is not None:
                    provider = await ModelProviderRepository(
                        session=self.session, tenant_id=self.user.tenant_id
                    ).get_by_id(model.provider_id)
                    eligibility = provider.realtime_eligibility
                _require_realtime_provider(eligibility)
            model.supports_realtime = payload.supports_realtime

        await self.session.flush()

        repo = TranscriptionModelRepository(
            session=self.session, tenant=self.user.tenant
        )
        loaded = await repo.one(model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.TRANSCRIPTION_MODEL_UPDATED,
            entity_type=EntityType.TRANSCRIPTION_MODEL,
            target=loaded,
            description=f"Updated tenant transcription model {loaded.name}",
            extra={"fields": sorted(provided)},
        )
        return loaded

    async def delete(self, model_id: UUID) -> None:
        from eneo.database.tables.app_table import Apps
        from eneo.database.tables.spaces_table import SpacesTranscriptionModels

        stmt = sa.select(TranscriptionModels).where(
            TranscriptionModels.id == model_id,
            TranscriptionModels.tenant_id == self.user.tenant_id,
            TranscriptionModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        # Block while any app still transcribes with this model. The FK is
        # ON DELETE SET NULL, so a hard delete would silently null those apps'
        # transcription_model_id instead of failing — an explicit count is the
        # only thing standing between deletion and orphaned apps.
        app_refs = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(Apps)
            .where(Apps.transcription_model_id == model_id)
        )
        if app_refs:
            raise ModelInUseException()

        # Spaces are containers: a model "enabled" on a space without an app
        # using it is configuration, not usage. Drop those cross-reference rows
        # so the soft-deleted model doesn't dangle in space-aware reads (which
        # join on the link table rather than filter deleted_at).
        await self.session.execute(
            sa.delete(SpacesTranscriptionModels).where(
                SpacesTranscriptionModels.transcription_model_id == model_id
            )
        )

        # Soft delete: keep the row as a tombstone so migration history and any
        # lingering references still resolve. Read paths filter deleted_at; the
        # cleanup worker hard-deletes once nothing references it.
        snapshot = _DeletedSnapshot(id=model.id, name=model.name)
        model.deleted_at = sa.func.now()
        await self.session.flush()

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.TRANSCRIPTION_MODEL_DELETED,
            entity_type=EntityType.TRANSCRIPTION_MODEL,
            target=snapshot,
            description=f"Deleted tenant transcription model {snapshot.name}",
        )


# ---------------------------------------------------------------------------
# Image
# ---------------------------------------------------------------------------


class TenantImageModelService:
    def __init__(
        self,
        session: "AsyncSession",
        user: "UserInDB",
        audit_service: "AuditService | None" = None,
    ) -> None:
        self.session = session
        self.user = user
        self.audit_service = audit_service

    async def create(self, payload: "TenantImageModelCreate") -> "ImageModel":
        await _validate_active_provider(
            self.session, payload.provider_id, self.user.tenant_id
        )
        await _validate_unique_display_name(
            self.session,
            ImageModels,
            tenant_id=self.user.tenant_id,
            provider_id=payload.provider_id,
            nickname=payload.display_name,
        )

        if payload.is_default:
            await _unset_other_defaults(self.session, ImageModels, self.user.tenant_id)

        classification_id = await resolve_tenant_security_classification(
            self.session, payload.security_classification, self.user.tenant_id
        )

        new_model = ImageModels(
            **dict(  # type: ignore[call-arg]
                tenant_id=self.user.tenant_id,
                provider_id=payload.provider_id,
                name=payload.name,
                nickname=payload.display_name,
                family=payload.family,
                hosting=payload.hosting,
                org=None,
                stability="stable",
                open_source=False,
                description=payload.description,
                hf_link=None,
                is_deprecated=False,
                cost_per_image=payload.cost_per_image,
                default_size=payload.default_size,
                default_quality=payload.default_quality,
                is_enabled=payload.is_active,
                is_default=payload.is_default,
                security_classification_id=classification_id,
            )
        )
        self.session.add(new_model)
        await self.session.flush()

        repo = ImageModelRepository(session=self.session, tenant=self.user.tenant)
        loaded = await repo.one(new_model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.IMAGE_MODEL_CREATED,
            entity_type=EntityType.IMAGE_MODEL,
            target=loaded,
            description=f"Created tenant image model {loaded.name}",
            extra={"provider_id": str(payload.provider_id)},
        )
        return loaded

    async def update(
        self, model_id: UUID, payload: "TenantImageModelUpdate"
    ) -> "ImageModel":
        stmt = sa.select(ImageModels).where(
            ImageModels.id == model_id,
            ImageModels.tenant_id == self.user.tenant_id,
            ImageModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        provided = payload.model_fields_set
        if payload.display_name is not None:
            await _validate_unique_display_name(
                self.session,
                ImageModels,
                tenant_id=self.user.tenant_id,
                provider_id=model.provider_id,
                nickname=payload.display_name,
                exclude_id=model.id,
            )
            model.nickname = payload.display_name
        if "description" in provided:
            model.description = payload.description
        if payload.hosting is not None:
            model.hosting = payload.hosting
        if payload.open_source is not None:
            model.open_source = payload.open_source
        if payload.stability is not None:
            model.stability = payload.stability
        if "cost_per_image" in provided:
            model.cost_per_image = payload.cost_per_image
        if payload.default_size is not None:
            model.default_size = payload.default_size
        if payload.default_quality is not None:
            model.default_quality = payload.default_quality
        if "is_default" in provided and payload.is_default is not None:
            if payload.is_default:
                await _unset_other_defaults(
                    self.session, ImageModels, self.user.tenant_id
                )
            model.is_default = payload.is_default
        if "security_classification" in provided:
            model.security_classification_id = (
                await resolve_tenant_security_classification(
                    self.session,
                    payload.security_classification,
                    self.user.tenant_id,
                )
            )

        await self.session.flush()

        repo = ImageModelRepository(session=self.session, tenant=self.user.tenant)
        loaded = await repo.one(model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.IMAGE_MODEL_UPDATED,
            entity_type=EntityType.IMAGE_MODEL,
            target=loaded,
            description=f"Updated tenant image model {loaded.name}",
            extra={"fields": sorted(provided)},
        )
        return loaded

    async def delete(self, model_id: UUID) -> None:
        from eneo.database.tables.mcp_server_table import MCPServers

        stmt = sa.select(ImageModels).where(
            ImageModels.id == model_id,
            ImageModels.tenant_id == self.user.tenant_id,
            ImageModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        # Refuse while a built-in capability provider runs on this model. The
        # FK is ON DELETE RESTRICT, so the eventual hard delete could not
        # succeed anyway; refusing the soft delete keeps the provider row
        # from pointing at a tombstone in the meantime.
        provider_refs = await self.session.scalar(
            sa.select(sa.func.count())
            .select_from(MCPServers)
            .where(
                MCPServers.tenant_id == self.user.tenant_id,
                MCPServers.image_model_id == model_id,
            )
        )
        if provider_refs:
            raise ModelInUseException()

        # Soft delete: read paths filter deleted_at; the cleanup worker
        # hard-deletes once nothing references the tombstone.
        snapshot = _DeletedSnapshot(id=model.id, name=model.nickname)
        model.deleted_at = sa.func.now()
        await self.session.flush()

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.IMAGE_MODEL_DELETED,
            entity_type=EntityType.IMAGE_MODEL,
            target=snapshot,
            description=f"Deleted tenant image model {snapshot.name}",
        )


# ---------------------------------------------------------------------------
# Rerank
# ---------------------------------------------------------------------------


class TenantRerankModelService:
    def __init__(
        self,
        session: "AsyncSession",
        user: "UserInDB",
        audit_service: "AuditService | None" = None,
    ) -> None:
        self.session = session
        self.user = user
        self.audit_service = audit_service

    async def create(self, payload: "TenantRerankModelCreate") -> "RerankModel":
        provider = await _validate_active_provider(
            self.session, payload.provider_id, self.user.tenant_id
        )
        await _validate_unique_display_name(
            self.session,
            RerankModels,
            tenant_id=self.user.tenant_id,
            provider_id=payload.provider_id,
            nickname=payload.display_name,
        )

        if payload.is_default:
            await _unset_other_defaults(self.session, RerankModels, self.user.tenant_id)

        classification_id = await resolve_tenant_security_classification(
            self.session, payload.security_classification, self.user.tenant_id
        )

        new_model = RerankModels(
            **dict(  # type: ignore[call-arg]
                tenant_id=self.user.tenant_id,
                provider_id=payload.provider_id,
                name=payload.name,
                nickname=payload.display_name,
                family=payload.family or provider.provider_type,
                hosting=payload.hosting,
                org=None,
                stability="stable",
                open_source=False,
                description=payload.description,
                hf_link=None,
                is_deprecated=False,
                is_enabled=payload.is_active,
                is_default=payload.is_default,
                security_classification_id=classification_id,
                candidate_factor=payload.candidate_factor,
                max_candidates=payload.max_candidates,
            )
        )
        self.session.add(new_model)
        await self.session.flush()

        repo = RerankModelRepository(self.session, self.user)
        loaded = await repo.one(new_model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.RERANK_MODEL_CREATED,
            entity_type=EntityType.RERANK_MODEL,
            target=loaded,
            description=f"Created tenant rerank model {loaded.name}",
            extra={"provider_id": str(payload.provider_id)},
        )
        return loaded

    async def update(
        self, model_id: UUID, payload: "TenantRerankModelUpdate"
    ) -> "RerankModel":
        stmt = sa.select(RerankModels).where(
            RerankModels.id == model_id,
            RerankModels.tenant_id == self.user.tenant_id,
            RerankModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        provided = payload.model_fields_set
        if payload.display_name is not None:
            await _validate_unique_display_name(
                self.session,
                RerankModels,
                tenant_id=self.user.tenant_id,
                provider_id=model.provider_id,
                nickname=payload.display_name,
                exclude_id=model.id,
            )
            model.nickname = payload.display_name
        if "description" in provided:
            model.description = payload.description
        if payload.hosting is not None:
            model.hosting = payload.hosting
        if payload.open_source is not None:
            model.open_source = payload.open_source
        if payload.stability is not None:
            model.stability = payload.stability
        if payload.candidate_factor is not None:
            model.candidate_factor = payload.candidate_factor
        if payload.max_candidates is not None:
            model.max_candidates = payload.max_candidates
        if "is_default" in provided and payload.is_default is not None:
            if payload.is_default:
                await _unset_other_defaults(
                    self.session, RerankModels, self.user.tenant_id
                )
            model.is_default = payload.is_default
        if "security_classification" in provided:
            model.security_classification_id = (
                await resolve_tenant_security_classification(
                    self.session,
                    payload.security_classification,
                    self.user.tenant_id,
                )
            )

        await self.session.flush()

        repo = RerankModelRepository(self.session, self.user)
        loaded = await repo.one(model.id)

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.RERANK_MODEL_UPDATED,
            entity_type=EntityType.RERANK_MODEL,
            target=loaded,
            description=f"Updated tenant rerank model {loaded.name}",
            extra={"fields": sorted(provided)},
        )
        return loaded

    async def delete(self, model_id: UUID) -> None:
        stmt = sa.select(RerankModels).where(
            RerankModels.id == model_id,
            RerankModels.tenant_id == self.user.tenant_id,
            RerankModels.deleted_at.is_(None),
        )
        result = await self.session.execute(stmt)
        model = result.scalar_one_or_none()
        if not model:
            raise NotFoundException(
                "Model not found or does not belong to your organization"
            )
        _ensure_tenant_owned(model)

        # Soft delete: read paths filter deleted_at; the cleanup worker
        # hard-deletes the tombstone on its next run.
        snapshot = _DeletedSnapshot(id=model.id, name=model.nickname)
        model.deleted_at = sa.func.now()
        await self.session.flush()

        await _audit(
            self.audit_service,
            user=self.user,
            action=ActionType.RERANK_MODEL_DELETED,
            entity_type=EntityType.RERANK_MODEL,
            target=snapshot,
            description=f"Deleted tenant rerank model {snapshot.name}",
        )
