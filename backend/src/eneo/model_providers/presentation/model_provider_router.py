import re
from collections import defaultdict
from datetime import date
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from typing_extensions import TypedDict

from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.authentication.auth_dependencies import get_current_active_user
from eneo.authentication.endpoint_access import (
    Authentication,
    Authorization,
    endpoint_access,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    reasoning_effort_options_from_model_info,
)
from eneo.database.database import AsyncSession, get_session_with_transaction
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.main.exceptions import NotFoundException
from eneo.model_providers.domain.connection_check import (
    ConnectionCheckError,
    ConnectionCheckStatus,
)
from eneo.model_providers.domain.endpoints import normalize_destination
from eneo.model_providers.domain.model_defaults_lookup import resolve_model_defaults
from eneo.model_providers.domain.model_provider import ModelProvider
from eneo.model_providers.domain.model_provider_service import (
    LITELLM_MODE_TO_OUR_MODE,
    UNCHANGED,
    ConnectionCheckNotSupportedException,
    ModelProviderService,
    per_image_cost,
)
from eneo.model_providers.domain.outbound_header_destinations import (
    without_credentials,
)
from eneo.model_providers.domain.outbound_header_writes import (
    OutboundHeaderWrite,
    header_audit_changes,
)
from eneo.model_providers.domain.outbound_headers import (
    MAX_HEADERS,
    REGISTRY,
    SUPPORTED_PROVIDER_TYPES,
)
from eneo.model_providers.infrastructure.model_provider_repository import (
    ModelProviderRepository,
)
from eneo.model_providers.infrastructure.provider_type_support import (
    bucket_placements,
    is_supported_provider_type,
)
from eneo.model_providers.presentation.model_provider_models import (
    DynamicValuePublic,
    FavoriteProvidersUpdate,
    ModelProviderCreate,
    ModelProviderPublic,
    ModelProviderUpdate,
    OutboundHeaderInput,
    OutboundHeaderOptions,
    OutboundHeaderPreview,
    OutboundHeaderPreviewItem,
    OutboundHeaderPreviewRequest,
    ValidateModelRequest,
)
from eneo.roles.permissions import Permission
from eneo.server.dependencies.container import get_container
from eneo.server.protocol import responses
from eneo.settings.encryption_service import EncryptionService
from eneo.tenants.provider_field_config import (
    DEFAULT_FIELDS,
    PROVIDER_ALIASES,
    PROVIDER_FIELD_DEFINITIONS,
    FieldDefinition,
    get_canonical_provider_type,
    get_field_definitions,
)
from eneo.tenants.tenant_repo import TenantRepository
from eneo.users.user import UserInDB
from eneo.users.user_repo import UsersRepository

router = APIRouter()

CurrentUser = Annotated[UserInDB, Depends(get_current_active_user)]
SessionDep = Annotated[AsyncSession, Depends(get_session_with_transaction)]
SerializedField = TypedDict(
    "SerializedField",
    {"name": str, "required": bool, "secret": bool, "in": str},
)


class ModelCostInfo(TypedDict, total=False):
    litellm_provider: str
    mode: str
    deprecation_date: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    output_vector_size: int | None
    supports_vision: bool
    supports_function_calling: bool
    supports_reasoning: bool
    # Cost fields. Token-based for chat/completion/embedding; per-second for
    # most audio_transcription entries (Whisper et al.).
    input_cost_per_token: float | None
    output_cost_per_token: float | None
    input_cost_per_second: float | None
    output_cost_per_second: float | None
    # Per-image for image_generation entries (Imagen: output_, DALL-E: input_).
    input_cost_per_image: float | None
    output_cost_per_image: float | None


class ModelCapabilityBase(TypedDict):
    name: str


class ModelCapability(ModelCapabilityBase, total=False):
    max_input_tokens: int | None
    max_output_tokens: int | None
    output_vector_size: int | None
    supports_vision: bool
    supports_function_calling: bool
    supports_reasoning: bool
    # The levels the registry gives the model, least effort first; empty when
    # it lists none. Forms offer them to an administrator setting levels by hand.
    reasoning_effort_options: list[str]
    # Indicative pricing — surfaced so that picking a suggestion in the wizard
    # populates the cost fields without a second `/model-defaults/` round-trip.
    # Token-priced for completion + embedding; per-minute for transcription
    # (derived from LiteLLM's per-second value × 60); per-image for image.
    input_cost_per_token: float | None
    output_cost_per_token: float | None
    cost_per_minute: float | None
    cost_per_image: float | None


class ProviderCapabilities(TypedDict):
    modes: list[str]
    models: dict[str, list[ModelCapability]]
    fields: list[SerializedField]


def serialize_fields(fields: list[FieldDefinition]) -> list[SerializedField]:
    return [
        {
            "name": field["name"],
            "required": field["required"],
            "secret": field["secret"],
            "in": field["in_"],
        }
        for field in fields
    ]


def get_model_provider_service(
    user: CurrentUser,
    session: SessionDep,
) -> ModelProviderService:
    """Dependency for getting the model provider service."""
    settings = get_settings()
    encryption = EncryptionService(settings)
    repository = ModelProviderRepository(session, user.tenant_id)
    return ModelProviderService(repository, encryption)


ServiceDep = Annotated[ModelProviderService, Depends(get_model_provider_service)]


def _public(
    provider: ModelProvider, service: ModelProviderService
) -> ModelProviderPublic:
    return ModelProviderPublic(
        **provider.to_dict(), masked_api_key=service.masked_api_key(provider)
    )


def get_audit_service(
    container: Annotated[Container, Depends(get_container(with_user=True))],
) -> AuditService:
    # The container's service honours the tenant's audit configuration.
    return container.audit_service()


AuditDep = Annotated[AuditService, Depends(get_audit_service)]


def _header_writes(items: list[OutboundHeaderInput]) -> list[OutboundHeaderWrite]:
    # `value`/`fallback` presence, not their truthiness, is what distinguishes
    # "keep the stored value" from "replace" or "clear".
    return [
        OutboundHeaderWrite(
            id=item.id,
            name=item.name,
            encoding=item.encoding,
            secret=item.secret,
            on_missing=item.on_missing,
            value=item.value,
            value_supplied="value" in item.model_fields_set,
            fallback=item.fallback,
            fallback_supplied="fallback" in item.model_fields_set,
        )
        for item in items
    ]


async def _audit_header_changes(
    audit: AuditService,
    user: UserInDB,
    service: ModelProviderService,
    before: ModelProvider | None,
    after: ModelProvider,
) -> None:
    """Record header configuration changes, and any destination change on a
    provider that carries headers: repointing the endpoint re-aims every header
    without touching the header configuration."""
    changes = header_audit_changes(
        before.outbound_headers if before else [],
        after.outbound_headers,
        decrypt=service.read_header_secret,
    )
    if changes is not None:
        await audit.log_async(
            tenant_id=user.tenant_id,
            user=user,
            action=ActionType.MODEL_PROVIDER_HEADERS_UPDATED,
            entity_type=EntityType.MODEL_PROVIDER,
            entity_id=after.id,
            description=f"Updated outbound headers of model provider '{after.name}'",
            metadata=AuditMetadata.standard(actor=user, target=after, changes=changes),
        )
    if before is None or not (before.outbound_headers or after.outbound_headers):
        return
    # Credentials are only refused while headers exist, so an endpoint on the
    # other side of the edit that added or cleared them may still carry some.
    old_endpoint = without_credentials(service.request_endpoint(before))
    new_endpoint = without_credentials(service.request_endpoint(after))
    # Compared as the secret re-entry rule compares them: another spelling of
    # the same destination is not a move.
    if normalize_destination(old_endpoint) != normalize_destination(new_endpoint):
        await audit.log_async(
            tenant_id=user.tenant_id,
            user=user,
            action=ActionType.MODEL_PROVIDER_DESTINATION_CHANGED,
            entity_type=EntityType.MODEL_PROVIDER,
            entity_id=after.id,
            description=(
                f"Changed the endpoint of model provider '{after.name}', "
                "which sends outbound headers"
            ),
            metadata=AuditMetadata.standard(
                actor=user,
                target=after,
                changes={"endpoint": {"old": old_endpoint, "new": new_endpoint}},
            ),
        )


@router.get(
    "/",
    response_model=list[ModelProviderPublic],
    description="List all model providers for the tenant.",
    responses=responses.get_responses([403, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def list_providers(
    user: CurrentUser,
    service: ServiceDep,
) -> list[ModelProviderPublic]:
    """List all model providers for the tenant."""
    providers = await service.get_all()
    return [_public(provider, service) for provider in providers]


@router.get(
    "/capabilities/",
    response_model=dict[str, object],
    description=(
        "Get supported model types and top models per provider type from LiteLLM."
    ),
    responses=responses.get_responses([]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="Tenant members may read provider catalogue metadata without using provider credentials.",
)
async def get_provider_capabilities(
    _user: CurrentUser,
) -> dict[str, object]:
    """Get supported model types and top models per provider type from LiteLLM.

    Returns a structured response with:
    - providers: dict of canonical provider types, each with modes, models, and fields
    - default_fields: fallback field definitions for providers without custom fields
    """
    import litellm

    # Mode mapping: LiteLLM mode -> our model type
    mode_map = LITELLM_MODE_TO_OUR_MODE

    # Date extraction for sorting by release date (newest first).
    # LiteLLM has no release_date field, so we extract from model names.
    # Supports: YYYY-MM-DD (OpenAI), YYYYMMDD (Anthropic), @YYYYMMDD (Vertex)
    _date_dashed = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
    _date_compact = re.compile(r"(?:@|-)(\d{8})(?:\D|$)|(\d{8})$")
    # LiteLLM prices image generation per "[<quality>/]<W>-x-<H>/<model>" key
    # (default_image_cost_calculator); the model id is the last segment.
    _image_size_segment = re.compile(r"(?:^|/)\d+-x-\d+/")

    def _extract_model_date(name: str) -> str:
        """Extract date from model name, normalized to YYYYMMDD for sorting."""
        # YYYY-MM-DD (e.g. gpt-4o-2024-08-06)
        m = _date_dashed.search(name)
        if m:
            return f"{m.group(1)}{m.group(2)}{m.group(3)}"
        # YYYYMMDD (e.g. claude-opus-4-6-20260205, vertex @20241022)
        m = _date_compact.search(name)
        if m:
            return m.group(1) or m.group(2)
        return "00000000"

    # Collect all models per provider per mode with metadata
    model_cost = cast(dict[str, ModelCostInfo], getattr(litellm, "model_cost"))
    placements = bucket_placements(
        cast(dict[str, list[str]], getattr(litellm, "models_by_provider"))
    )
    raw: dict[str, dict[str, dict[str, ModelCapability]]] = defaultdict(
        lambda: defaultdict(dict)
    )

    today = date.today().isoformat()

    for model_key, info in model_cost.items():
        raw_provider = info.get("litellm_provider", "")
        litellm_mode = info.get("mode", "")
        mode = mode_map.get(litellm_mode)

        # Skip fine-tuned model templates
        if model_key.startswith("ft:"):
            continue

        # Skip deprecated models
        dep = info.get("deprecation_date")
        if dep and dep <= today:
            continue

        # Skip *-latest aliases (the concrete dated versions are more useful)
        if model_key.endswith("-latest"):
            continue

        # Skip LiteLLM's pricing-only keys: a wildcard is never a model id,
        # "month-commitment" marks Bedrock provisioned-throughput prices
        # (litellm.is_bedrock_pricing_only_model), and a size-prefixed key
        # prices one image format, not a model.
        if "*" in model_key or "month-commitment" in model_key:
            continue
        if _image_size_segment.search(model_key):
            continue

        # Skip non-standard model types that aren't useful for text chat/embedding
        model_lower = model_key.lower()
        if model_lower.endswith("/container"):
            continue
        if any(
            kw in model_lower
            for kw in (
                "realtime",
                "-audio-",
                "gpt-audio",
                "search-preview",
                "search-api",
                "-diarize",
            )
        ):
            continue

        # Map to canonical provider type (e.g. "vllm" -> "hosted_vllm")
        provider = get_canonical_provider_type(raw_provider) if raw_provider else ""
        if provider and not is_supported_provider_type(provider):
            # A pricing bucket such as "bedrock_converse": offer the row under
            # the provider that routes it, or not at all.
            provider = placements.get(model_key, "")

        # The route is built as "<provider_type>/<name>" (resolve_model_route),
        # so a name that keeps the provider's own prefix would be sent as
        # "azure_ai/azure_ai/...". Offer the name without it. LiteLLM keys
        # carry the raw provider ("vllm/..."), so that prefix goes too, but
        # exactly one prefix is removed either way.
        name = model_key.removeprefix(f"{provider}/")
        if name == model_key and raw_provider != provider:
            name = model_key.removeprefix(f"{raw_provider}/")
        is_qualified = name != model_key

        # LiteLLM can list a model both bare and as "<provider>/<name>". Keep
        # the qualified row: /model-defaults/ resolves that one for the provider.
        if provider and mode and (is_qualified or name not in raw[provider][mode]):
            model_info: ModelCapability = {"name": name}
            if mode == "completion":
                model_info["max_input_tokens"] = info.get("max_input_tokens")
                model_info["max_output_tokens"] = info.get("max_output_tokens")
                model_info["supports_vision"] = info.get("supports_vision", False)
                model_info["supports_function_calling"] = info.get(
                    "supports_function_calling", False
                )
                model_info["supports_reasoning"] = info.get("supports_reasoning", False)
                model_info["reasoning_effort_options"] = (
                    reasoning_effort_options_from_model_info(info)
                )
                model_info["input_cost_per_token"] = info.get("input_cost_per_token")
                model_info["output_cost_per_token"] = info.get("output_cost_per_token")
            elif mode == "embedding":
                model_info["max_input_tokens"] = info.get("max_input_tokens")
                model_info["output_vector_size"] = info.get("output_vector_size")
                model_info["input_cost_per_token"] = info.get("input_cost_per_token")
                model_info["output_cost_per_token"] = info.get("output_cost_per_token")
            elif mode == "transcription":
                # LiteLLM stores transcription rates per-second on most entries
                # (Whisper, Deepgram). Expose per-minute so the form shows a
                # human-readable number directly.
                input_per_second = info.get("input_cost_per_second")
                if isinstance(input_per_second, (int, float)):
                    model_info["cost_per_minute"] = input_per_second * 60
            elif mode == "image":
                model_info["cost_per_image"] = per_image_cost(
                    cast(dict[str, Any], info)
                )
            raw[provider][mode][name] = model_info

    # Build response sorted by release date (newest first)
    providers: dict[str, ProviderCapabilities] = {}
    for provider, modes in raw.items():
        provider_data: ProviderCapabilities = {
            "modes": sorted(modes.keys()),
            "models": {},
            "fields": serialize_fields(get_field_definitions(provider)),
        }
        for mode, models_dict in modes.items():
            provider_data["models"][mode] = sorted(
                models_dict.values(),
                key=lambda m: _extract_model_date(m["name"]),
                reverse=True,
            )
        providers[provider] = provider_data

    # Ensure providers with custom field definitions are always present
    # (e.g. hosted_vllm, which is self-hosted and has no static models in LiteLLM)
    for provider_type in PROVIDER_FIELD_DEFINITIONS:
        if provider_type not in providers and is_supported_provider_type(provider_type):
            providers[provider_type] = {
                # Self-hosted providers can host any model type
                "modes": sorted(set(mode_map.values())),
                "models": {},
                "fields": serialize_fields(get_field_definitions(provider_type)),
            }

    return {
        "providers": providers,
        "default_fields": serialize_fields(DEFAULT_FIELDS),
    }


@router.get(
    "/favorites/",
    response_model=dict[str, list[str]],
    description="Get the tenant's favorite provider types.",
    responses=responses.get_responses([]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="Tenant members may read provider catalogue metadata without using provider credentials.",
)
async def get_favorite_providers(
    user: CurrentUser,
    session: SessionDep,
) -> dict[str, list[str]]:
    """Get the tenant's favorite provider types."""
    repo = TenantRepository(session)
    tenant = await repo.get(user.tenant_id)
    assert tenant is not None
    return {"providers": tenant.favorite_providers}


@router.put(
    "/favorites/",
    response_model=dict[str, list[str]],
    description="Set the tenant's favorite provider types.",
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def set_favorite_providers(
    body: FavoriteProvidersUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> dict[str, list[str]]:
    """Set the tenant's favorite provider types."""
    repo = TenantRepository(session)
    await repo.update_favorite_providers(user.tenant_id, body.providers)
    return {"providers": body.providers}


@router.get(
    "/model-defaults/",
    response_model=dict[str, object],
    description=(
        "Look up recommended default values for a model from LiteLLM's "
        "model_cost database."
    ),
    responses=responses.get_responses([]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="Tenant members may read provider catalogue metadata without using provider credentials.",
)
async def get_model_defaults(
    model_name: str,
    _user: CurrentUser,
    provider_type: str | None = Query(
        default=None,
        description=(
            "Canonical provider type the model belongs to (e.g. 'openai', "
            "'azure'). When provided, '{provider_type}/{model_name}' is "
            "preferred over the bare entry so Azure-served gpt-4o picks up "
            "azure/gpt-4o prices instead of openai/gpt-4o."
        ),
    ),
) -> dict[str, object]:
    """Look up recommended default values for a model from LiteLLM's model_cost database."""
    import litellm

    model_cost = cast(dict[str, ModelCostInfo], getattr(litellm, "model_cost"))
    info = resolve_model_defaults(
        cast(dict[str, dict[str, Any]], model_cost), model_name, provider_type
    )

    if info is None:
        return {"found": False}

    # Cost fields differ by mode. Frontend asks for both shapes; we surface
    # whichever the model actually has so the wizard/edit dialog can write the
    # right column. cost_per_minute is derived from per-second when present;
    # cost_per_image from the flat per-image price image models carry.
    input_cost_per_token = info.get("input_cost_per_token")
    output_cost_per_token = info.get("output_cost_per_token")
    input_per_second = info.get("input_cost_per_second")
    cost_per_minute = (
        input_per_second * 60 if isinstance(input_per_second, (int, float)) else None
    )

    return {
        "found": True,
        "max_input_tokens": info.get("max_input_tokens"),
        "max_output_tokens": info.get("max_output_tokens"),
        "supports_vision": info.get("supports_vision", False),
        "supports_function_calling": info.get("supports_function_calling", False),
        "supports_reasoning": info.get("supports_reasoning", False),
        "reasoning_effort_options": reasoning_effort_options_from_model_info(info),
        "input_cost_per_token": input_cost_per_token,
        "output_cost_per_token": output_cost_per_token,
        "cost_per_minute": cost_per_minute,
        "cost_per_image": per_image_cost(info),
    }


@router.get(
    "/outbound-headers/options/",
    response_model=OutboundHeaderOptions,
    description=(
        "Metadata for the outbound header editor: the dynamic values a header "
        "value may use, and the provider types that support outbound headers."
    ),
    responses=responses.get_responses([403]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="The outbound header editor is part of organization provider configuration, which requires admin permission.",
)
async def get_outbound_header_options(user: CurrentUser) -> OutboundHeaderOptions:
    return OutboundHeaderOptions(
        dynamic_values=[
            DynamicValuePublic(
                token=value.token,
                source=value.source,
                attribute=value.attribute,
                classification=value.classification,
            )
            for value in REGISTRY.values()
        ],
        # Aliases included (e.g. "vllm"), so a client can check a stored
        # provider_type without knowing the alias table.
        supported_provider_types=sorted(
            {
                *SUPPORTED_PROVIDER_TYPES,
                *(
                    alias
                    for alias, canonical in PROVIDER_ALIASES.items()
                    if canonical in SUPPORTED_PROVIDER_TYPES
                ),
            }
        ),
        max_headers=MAX_HEADERS,
    )


@router.get(
    "/{provider_id}/",
    response_model=ModelProviderPublic,
    responses=responses.get_responses([403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def get_provider(
    provider_id: UUID,
    user: CurrentUser,
    service: ServiceDep,
) -> ModelProviderPublic:
    """Get a specific model provider."""
    provider = await service.get_by_id(provider_id)
    return _public(provider, service)


@router.post(
    "/",
    response_model=ModelProviderPublic,
    description="Create a new model provider.",
    responses=responses.get_responses([400, 403, 409, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def create_provider(
    data: ModelProviderCreate,
    user: CurrentUser,
    service: ServiceDep,
    audit: AuditDep,
) -> ModelProviderPublic:
    """Create a new model provider."""
    provider = await service.create(
        tenant_id=user.tenant_id,
        name=data.name,
        provider_type=data.provider_type,
        credentials=data.credentials,
        config=data.config,
        is_active=data.is_active,
        key_expires_on=data.key_expires_on,
        outbound_headers=_header_writes(data.outbound_headers),
    )
    await _audit_header_changes(audit, user, service, None, provider)
    return _public(provider, service)


@router.put(
    "/{provider_id}/",
    response_model=ModelProviderPublic,
    description="Update an existing model provider.",
    responses=responses.get_responses([400, 403, 404, 409, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def update_provider(
    provider_id: UUID,
    data: ModelProviderUpdate,
    user: CurrentUser,
    service: ServiceDep,
    audit: AuditDep,
) -> ModelProviderPublic:
    """Update an existing model provider."""
    # Locked before the snapshot, as the update itself locks: the audit then
    # compares against the state this edit replaces, not one a concurrent edit
    # has since committed over.
    before = await service.get_by_id(provider_id, for_update=True)
    provider = await service.update(
        provider_id=provider_id,
        name=data.name,
        credentials=data.credentials,
        config=data.config,
        is_active=data.is_active,
        key_expires_on=(
            data.key_expires_on
            if "key_expires_on" in data.model_fields_set
            else UNCHANGED
        ),
        outbound_headers=(
            _header_writes(data.outbound_headers)
            if data.outbound_headers is not None
            else None
        ),
    )
    await _audit_header_changes(audit, user, service, before, provider)
    return _public(provider, service)


@router.post(
    "/{provider_id}/outbound-headers/preview/",
    response_model=OutboundHeaderPreview,
    description=(
        "Resolve the provider's outbound headers for a user in this tenant, "
        "without sending anything. A secret header returns its state only."
    ),
    responses=responses.get_responses([403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Previewing resolves another user's provisioned attributes, which requires admin permission.",
)
async def preview_outbound_headers(
    provider_id: UUID,
    body: OutboundHeaderPreviewRequest,
    user: CurrentUser,
    service: ServiceDep,
    session: SessionDep,
    audit: AuditDep,
) -> OutboundHeaderPreview:
    target = await UsersRepository(session).get_user_by_id_and_tenant_id(
        body.user_id, user.tenant_id
    )
    if target is None:
        raise NotFoundException("User not found")
    provider = await service.get_by_id(provider_id)
    outcomes, problem, blocked, blocked_reason = await service.preview_outbound_headers(
        provider, target
    )
    # The first surface through which a tenant admin reads another user's
    # provisioned attributes, hence audited: actor, target user, provider —
    # never the values.
    await audit.log_async(
        tenant_id=user.tenant_id,
        user=user,
        action=ActionType.MODEL_PROVIDER_HEADERS_PREVIEWED,
        entity_type=EntityType.MODEL_PROVIDER,
        entity_id=provider.id,
        description=f"Previewed outbound headers of model provider '{provider.name}'",
        metadata=AuditMetadata.standard(
            actor=user,
            target=provider,
            extra={"previewed_user_id": str(target.id)},
        ),
    )
    return OutboundHeaderPreview(
        user_id=target.id,
        destination_problem=problem,
        blocked=blocked,
        blocked_reason=blocked_reason,
        headers=[
            # A secret header is status only: no value, no fallback, no partial.
            OutboundHeaderPreviewItem(
                name=outcome.name, secret=True, state=outcome.state
            )
            if outcome.secret
            else OutboundHeaderPreviewItem(
                name=outcome.name,
                secret=False,
                state=outcome.state,
                value=outcome.wire_value,
                policy=outcome.policy,
                reason=outcome.reason,
                missing_dynamic_values=list(outcome.missing_tokens),
            )
            for outcome in outcomes
        ],
    )


@router.get(
    "/{provider_id}/models/",
    response_model=list[dict[str, Any]],
    description=(
        "List available models from the provider's API using its credentials."
    ),
    responses=responses.get_responses([403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def list_provider_models(
    provider_id: UUID,
    user: CurrentUser,
    service: ServiceDep,
    mode: Annotated[
        Literal["completion", "embedding", "transcription", "image", "rerank"] | None,
        Query(description="Filter response to a single mode."),
    ] = None,
) -> list[dict[str, Any]]:
    """List available models from the provider's API using its credentials.

    Each entry has at least ``name`` and ``mode``. Completion entries also
    include ``max_input_tokens``, ``max_output_tokens`` and ``supports_*``
    flags; embedding entries include ``max_input_tokens`` and
    ``output_vector_size``. When ``mode`` is supplied the server returns
    only matching entries — consumers don't need to filter client-side.
    """
    return await service.list_available_models(provider_id, mode=mode)


@router.post(
    "/{provider_id}/connection-check/",
    response_model=ModelProviderPublic,
    summary="Check a model provider's connection",
    description=(
        "Call the provider with its stored credentials the cheap way (its "
        "model list, 10 second timeout) and store the result on the provider "
        "as `connection_check`. The response never contains the key, the "
        "provider's headers or its response body. Returns 400 when "
        "`connection_check_supported` is false. Requires admin."
    ),
    responses=responses.get_responses([400, 403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def check_provider_connection(
    provider_id: UUID,
    user: CurrentUser,
    service: ServiceDep,
) -> ModelProviderPublic:
    provider, _check = await service.check_connection(provider_id)
    return _public(provider, service)


# What the deprecated /test/ endpoint said before it ran the connection check.
_LEGACY_TEST_ERRORS: dict[ConnectionCheckError, str] = {
    ConnectionCheckError.AUTHENTICATION_FAILED: "Invalid API key",
    ConnectionCheckError.TIMEOUT: "Could not connect to the API",
    ConnectionCheckError.UNREACHABLE: "Could not connect to the API",
}


@router.post(
    "/{provider_id}/test/",
    response_model=dict[str, Any],
    deprecated=True,
    description=(
        "Deprecated: use POST /{provider_id}/connection-check/. Runs the same "
        "check, stores its result, and answers in the older "
        "`{success, message | error}` shape. Requires admin."
    ),
    responses=responses.get_responses([403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def test_provider(
    provider_id: UUID,
    user: CurrentUser,
    service: ServiceDep,
) -> dict[str, Any]:
    """Test connectivity to a model provider."""
    try:
        _provider, check = await service.check_connection(provider_id)
    except ConnectionCheckNotSupportedException as exc:
        return {"success": False, "error": str(exc)}
    if check.status is ConnectionCheckStatus.OK:
        return {"success": True, "message": "Connection successful"}
    error = check.error or ConnectionCheckError.PROVIDER_ERROR
    return {
        "success": False,
        "error": _LEGACY_TEST_ERRORS.get(
            error, f"Connection test failed: {error.value}"
        ),
    }


@router.post(
    "/{provider_id}/validate-model/",
    response_model=dict[str, Any],
    description=(
        "Validate that a model works with this provider by making a minimal API call."
    ),
    responses=responses.get_responses([403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def validate_model(
    provider_id: UUID,
    body: ValidateModelRequest,
    user: CurrentUser,
    service: ServiceDep,
) -> dict[str, Any]:
    """Validate that a model works with this provider by making a minimal API call."""
    return await service.validate_model(provider_id, body.model_name, body.model_type)


@router.delete(
    "/{provider_id}/",
    response_model=dict[str, str],
    description="Delete a model provider.",
    responses=responses.get_responses([400, 403, 404, 503]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Organization configuration and provider credential use require admin permission.",
)
async def delete_provider(
    provider_id: UUID,
    user: CurrentUser,
    service: ServiceDep,
) -> dict[str, str]:
    """Delete a model provider.

    Will fail if the provider has models attached to it.
    """
    await service.delete(provider_id)
    return {"message": "Provider deleted successfully"}
