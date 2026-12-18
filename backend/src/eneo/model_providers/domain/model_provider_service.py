from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Optional, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from typing_extensions import NotRequired, Required, TypedDict

from eneo.completion_models.domain.model_kwargs_capabilities import (
    reasoning_effort_options_from_model_info,
)
from eneo.embedding_models.domain.embedding_model_repo import (
    guard_embedding_provider_update,
)
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    APIKeyNotConfiguredException,
    BadRequestException,
    EncryptionNotConfiguredException,
    NameCollisionException,
    ProviderRejectedRequestException,
)
from eneo.main.logging import get_logger
from eneo.model_providers.domain.connection_check import (
    ConnectionCheck,
    ConnectionCheckError,
)
from eneo.model_providers.domain.model_defaults_lookup import (
    LITELLM_MODE_TO_OUR_MODE,
    ModelCostInfo,
    is_model_candidate,
    lookup_model_defaults,
)
from eneo.model_providers.domain.model_provider import ModelProvider
from eneo.model_providers.domain.model_route import resolve_model_route
from eneo.model_providers.domain.outbound_header_destinations import (
    DestinationProblem,
    destination_problem,
    parse_allow_list,
)
from eneo.model_providers.domain.outbound_header_writes import (
    OutboundHeaderWrite,
    StoredSecretUnreadable,
    apply_header_writes,
    retained_secret_headers,
)
from eneo.model_providers.domain.outbound_headers import (
    HeaderOutcome,
    OutboundHeaderConfigError,
    OutboundHeadersBlocked,
    evaluate_headers,
    request_headers,
)
from eneo.model_providers.domain.provider_api import (
    DEFAULT_ENDPOINTS,
    ProviderRequest,
    configured_endpoint,
    connection_check_request,
    models_list_request,
)
from eneo.model_providers.infrastructure import litellm_transport
from eneo.model_providers.infrastructure.litellm_provider import (
    build_litellm_provider_kwargs,
    embedding_provider_configuration,
)
from eneo.model_providers.infrastructure.model_provider_repository import (
    ModelProviderRepository,
)
from eneo.model_providers.infrastructure.outbound_headers_runtime import (
    ProviderOutboundHeaders,
    apply_outbound_headers,
    decrypt_stored_headers,
)
from eneo.model_providers.infrastructure.provider_connection_probe import (
    classify_status,
    probe_connection,
)
from eneo.model_providers.infrastructure.provider_type_support import (
    ProviderTypeProblem,
    provider_type_problem,
)
from eneo.model_providers.infrastructure.tenant_model_credential_resolver import (
    TenantModelCredentialResolver,
)
from eneo.settings.encryption_service import EncryptionService
from eneo.tenants.masking import looks_masked
from eneo.tenants.provider_field_config import (
    get_canonical_provider_type,
    is_field_required,
)

if TYPE_CHECKING:
    from eneo.users.user import UserInDB

logger = get_logger(__name__)

_PROVIDER_TYPE_MESSAGES: dict[ProviderTypeProblem, str] = {
    ProviderTypeProblem.UNKNOWN_ROUTE: (
        "Provider type '{provider_type}' is not supported: LiteLLM cannot "
        "route requests to it"
    ),
    ProviderTypeProblem.INTERACTIVE_SIGN_IN: (
        "Provider type '{provider_type}' is not supported: it requires an "
        "interactive sign-in, which Eneo cannot complete"
    ),
}

_DESTINATION_MESSAGES: dict[DestinationProblem, str] = {
    "no_endpoint": (
        "Outbound headers need an explicitly configured endpoint; without one, "
        "requests go to the vendor's public default"
    ),
    "invalid_endpoint": "The provider endpoint is not a valid http(s) URL",
    "credentials_in_url": "The provider endpoint must not contain credentials",
    "not_allowed": (
        "The provider endpoint is not in this deployment's allowed destinations "
        "for outbound headers"
    ),
}


class Unchanged(Enum):
    """An update argument the caller did not send, where None means "clear"."""

    UNCHANGED = "unchanged"


UNCHANGED = Unchanged.UNCHANGED


class ConnectionCheckNotSupportedException(BadRequestException):
    """No cheap authenticated call is known for this provider."""


def effective_endpoint(provider_type: str, config: dict[str, Any]) -> str | None:
    """The destination a provider's credentials are sent to.

    A configured ``endpoint`` wins; otherwise the provider type's default,
    when it has one. ``None`` means the transport picks the destination
    itself (LiteLLM's built-in base for that provider).
    """
    raw = config.get("endpoint")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return DEFAULT_ENDPOINTS.get(provider_type)


def normalize_destination(endpoint: str | None) -> str | None:
    """Canonical ``scheme://host[:port]/path`` for comparing destinations.

    Scheme and host are case-insensitive, a default port is the same as no
    port, and trailing slashes do not change where a request goes. A
    different scheme, host, port, base path or query does.
    """
    if endpoint is None:
        return None
    value = endpoint.strip()
    if not value:
        return None
    parts = urlsplit(value if "://" in value else f"//{value}")
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port: int | None = parts.port
    except ValueError:
        port = None
        host = parts.netloc.lower()
    if (scheme, port) in (("http", 80), ("https", 443)):
        port = None
    netloc = f"{host}:{port}" if port is not None else host
    path = parts.path.rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def _has_stored_api_key(credentials: dict[str, Any]) -> bool:
    value = credentials.get("api_key")
    return isinstance(value, str) and bool(value.strip())


def _coerce_to_epoch(value: object) -> float:
    """Best-effort parse of a created/release timestamp into epoch seconds.
    Accepts an int/float (already epoch), an ISO 8601 string, or returns 0.0
    for anything else so models without a timestamp sort last."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


def _extract_mode_hint(m: Mapping[str, object]) -> str | None:
    """Read mode classification from provider-supplied response metadata.

    Some providers expose richer fields than just ``id`` — read them
    opportunistically. When present, these are far more reliable than
    name-based heuristics (``intfloat/multilingual-e5-large`` is an
    embedding model whose name doesn't say so). Sources, in priority order:

    1. ``model_type`` — coarse category. Values seen in the wild:
       ``"embedding"``, ``"text"``, ``"audio"``/``"transcription"``.
    2. ``capabilities.embeddings: true`` — fallback for providers that
       use ``model_type: "text"`` for everything and rely on the flag.

    Returns one of ``"completion"``, ``"embedding"``, ``"transcription"``,
    ``"image"``, ``"rerank"``, or ``None`` when the response carries neither
    field and the caller should fall back to name-based inference.
    """
    match m.get("capabilities"):
        case {"embeddings": True}:
            embeddings_flag = True
        case _:
            embeddings_flag = False

    model_type = m.get("model_type")
    if model_type == "embedding":
        return "embedding"
    if model_type in ("audio", "transcription"):
        return "transcription"
    if model_type in ("image", "image_generation"):
        return "image"
    if model_type == "rerank":
        return "rerank"
    if model_type == "text":
        # Could still be an embedding flagged via capabilities.
        return "embedding" if embeddings_flag else "completion"

    if embeddings_flag:
        return "embedding"

    return None


class DiscoveredModel(TypedDict):
    id: str
    display_name: str
    created_at: float
    mode_hint: str | None


def _normalize_live_model(item: object) -> DiscoveredModel | None:
    """Normalize a single ``/v1/models`` entry across providers.

    Pull each field with a fallback chain so any provider that follows the
    same rough shape works without a code change. Field variants seen in
    the wild: ``display_name``/``name`` for the friendly label;
    ``created_at`` (ISO) / ``created`` (epoch) / ``release_date`` for
    the timestamp; richer providers also include ``capabilities`` and
    ``model_type`` which we read via ``_extract_mode_hint``.
    """
    if not isinstance(item, dict):
        return None
    # JSON object keys are strings. Check the values before exposing them.
    m = cast(Mapping[str, object], item)
    name = m.get("id")
    if not isinstance(name, str) or not name.strip():
        return None
    display = m.get("display_name") or m.get("name")
    return {
        "id": name,
        "display_name": display if isinstance(display, str) else "",
        "created_at": _coerce_to_epoch(
            m.get("created_at") or m.get("created") or m.get("release_date")
        ),
        "mode_hint": _extract_mode_hint(m),
    }


# Name fragments that mark an image generation model when the name is not in
# litellm.model_cost (self-hosted or brand-new models). Heuristic only: the
# admin can always type a name the picker did not suggest.
_IMAGE_NAME_KEYWORDS: tuple[str, ...] = (
    "dall-e",
    "gpt-image",
    "imagen",
    "stable-diffusion",
    "sdxl",
    "flux",
    "-image",
)


class ModelValidationResult(TypedDict, total=False):
    success: Required[bool]
    message: str
    error: str
    code: str


class ModelCapabilityFields(TypedDict, total=False):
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


class ModelCapability(ModelCapabilityFields):
    name: str


class ModelListError(TypedDict):
    error: str
    code: str


def _model_list_error(exc: Exception, request: ProviderRequest) -> ModelListError:
    # A missing collection is an endpoint problem, not an unknown model.
    status = litellm_transport.provider_status_code(exc)
    reason = classify_status(status, request) if status is not None else None
    if reason == ConnectionCheckError.AUTHENTICATION_FAILED or isinstance(
        exc, UnicodeEncodeError
    ):
        return {
            "code": "provider_authentication_failed",
            "error": "Access to the model list was denied. Check the API key and permissions.",
        }
    if reason == ConnectionCheckError.NOT_FOUND:
        return {
            "code": "provider_model_list_not_found",
            "error": "The model list was not found. Check the provider endpoint.",
        }
    failure = litellm_transport.classify_provider_failure(exc)
    if failure is not litellm_transport.PROVIDER_ERROR:
        return {"code": failure.code, "error": failure.message}
    return {
        "code": "provider_model_list_failed",
        "error": "Could not load the provider's model list.",
    }


def _log_provider_failure(
    event: str, provider_id: UUID, code: str, exc: Exception
) -> None:
    # Provider text, request paths and tracebacks can contain credentials.
    logger.warning(
        event,
        extra={
            "provider_id": str(provider_id),
            "error_code": code,
            "provider_status": litellm_transport.provider_status_code(exc),
            "error_type": type(exc).__name__,
        },
    )


class LiveModel(ModelCapability):
    mode: str
    display_name: NotRequired[str]


class ModelDefaultsResponse(ModelCapabilityFields, total=False):
    found: Required[bool]
    mode: str


def per_minute_cost(info: ModelCostInfo) -> float | None:
    # LiteLLM quotes transcription per second. The wizard uses minutes.
    rate = info.get("input_cost_per_second")
    return rate * 60 if isinstance(rate, (int, float)) else None


def per_image_cost(info: Mapping[str, object]) -> float | None:
    """Flat USD price per generated image from a litellm.model_cost entry.

    Providers that price per image put it under ``output_cost_per_image``
    (Imagen) or ``input_cost_per_image`` (DALL-E). Token-priced image models
    (gpt-image-1) have neither and return None: the admin fills in a figure.
    """
    for key in ("output_cost_per_image", "input_cost_per_image"):
        value = info.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


# Name substrings to drop — same set the static capabilities endpoint filters.
# These run on every name regardless of whether it appears in litellm.model_cost,
# i.e. they catch known-but-unwanted models (preview snapshots, audio variants).
# This is intentionally kept separate from the keyword list inside
# `_infer_mode_from_name`, which only runs on cache misses to *classify* an
# unknown name's mode (e.g. "whisper-2" → transcription, "dall-e-99" → drop).
_NAME_FILTER_SUBSTRINGS: tuple[str, ...] = (
    "realtime",
    "-audio-",
    "gpt-audio",
    "search-preview",
    "search-api",
    "-diarize",
)


def is_hidden_model_name(name: str, *, hide_latest: bool = True) -> bool:
    lower = name.lower()
    return (hide_latest and name.endswith("-latest")) or any(
        kw in lower for kw in _NAME_FILTER_SUBSTRINGS
    )


def _infer_mode_from_name(name: str) -> str | None:
    """Best-effort mode inference for names not in litellm.model_cost.

    This is only invoked for names that arrived via a live ``/v1/models``
    response — i.e. the provider has already asserted they serve this
    model. Speech and moderation names are still dropped from the picker;
    everything else defaults to ``"completion"`` since the alternative
    (returning None and dropping the entry) silently hides real models
    from any provider whose names don't match a hardcoded prefix.
    """
    lower = name.lower()
    if any(kw in lower for kw in ("tts-", "moderation")):
        return None
    if any(kw in lower for kw in _IMAGE_NAME_KEYWORDS):
        return "image"
    if "rerank" in lower:
        return "rerank"
    if "whisper" in lower:
        return "transcription"
    if "embedding" in lower:
        return "embedding"
    return "completion"


def model_capability(name: str, mode: str, info: ModelCostInfo) -> ModelCapability:
    return {"name": name, **model_capability_fields(mode, info)}


def model_capability_fields(mode: str, info: ModelCostInfo) -> ModelCapabilityFields:
    """One projection for the catalog, live provider listings and manual lookup."""
    model: ModelCapabilityFields = {}
    if mode in ("completion", "embedding"):
        model["max_input_tokens"] = info.get("max_input_tokens")
        model["input_cost_per_token"] = info.get("input_cost_per_token")
        model["output_cost_per_token"] = info.get("output_cost_per_token")

    if mode == "completion":
        model["max_output_tokens"] = info.get("max_output_tokens")
        model["supports_vision"] = info.get("supports_vision", False)
        model["supports_function_calling"] = info.get(
            "supports_function_calling", False
        )
        model["supports_reasoning"] = info.get("supports_reasoning", False)
        model["reasoning_effort_options"] = reasoning_effort_options_from_model_info(
            info
        )
    elif mode == "embedding":
        model["output_vector_size"] = info.get("output_vector_size")
    elif mode == "transcription":
        price = per_minute_cost(info)
        if price is not None:
            model["cost_per_minute"] = price
    elif mode == "image":
        model["cost_per_image"] = per_image_cost(info)
    return model


def _enrich_with_litellm_metadata(
    name: str, provider_type: str, mode_hint: str | None = None
) -> LiveModel | None:
    """Look up `name` in litellm.model_cost and return an enriched capability
    dict, or None if the model should be hidden.

    Live providers can also list models missing from the bundled catalog.
    For known models, use the same pricing row as the defaults endpoint and
    the same fields as the catalog.

    Returns None when the name matches a non-text filter substring or maps to
    a litellm mode we don't surface (tts, moderation, etc.).

    When the name isn't in the cost map, ``mode_hint`` (read from the
    provider's own response — see ``_extract_mode_hint``) wins over name
    inference, so embedding models with non-obvious names like
    ``intfloat/multilingual-e5-large`` get classified correctly.
    """
    if is_hidden_model_name(name) or not is_model_candidate(name, provider_type):
        return None

    info = lookup_model_defaults(name, provider_type)

    if info is None:
        chosen = mode_hint or _infer_mode_from_name(name)
        if chosen is None:
            return None
        return {"name": name, "mode": chosen}

    litellm_mode = info.get("mode", "")
    mode = LITELLM_MODE_TO_OUR_MODE.get(litellm_mode)
    # A coarse hint such as "audio" cannot turn known speech synthesis
    # or another unsupported operation into a supported model.
    if mode is None:
        return None
    if mode_hint and mode_hint != mode:
        # A deployment may repurpose an ID. Its live type wins, but prices
        # and limits for another kind of request do not apply.
        return {"name": name, "mode": mode_hint}
    return {"mode": mode, **model_capability(name, mode, info)}


class ModelProviderService:
    """Service for managing model providers with credential encryption."""

    def __init__(
        self, repository: ModelProviderRepository, encryption: EncryptionService
    ):
        super().__init__()
        self.repository = repository
        self.encryption = encryption

    def _encrypt_credentials(self, credentials: dict[str, Any]) -> dict[str, Any]:
        """Encrypt sensitive credential fields."""
        encrypted_creds = credentials.copy()

        # Stored trimmed; a key that is only whitespace is stored as no key,
        # which is how _has_stored_api_key and masked_api_key already read it.
        api_key = encrypted_creds.get("api_key")
        if isinstance(api_key, str):
            api_key = api_key.strip()
        if api_key:
            encrypted_creds["api_key"] = self.encryption.encrypt(api_key)
        else:
            encrypted_creds.pop("api_key", None)

        # Add more credential fields here if needed in the future
        # e.g., client_secret, access_token, etc.

        return encrypted_creds

    def _decrypt_credentials(self, credentials: dict[str, Any]) -> dict[str, Any]:
        """Decrypt sensitive credential fields."""
        decrypted_creds = credentials.copy()

        # Decrypt API key if present
        if "api_key" in decrypted_creds and decrypted_creds["api_key"]:
            decrypted_creds["api_key"] = self.encryption.decrypt(
                decrypted_creds["api_key"]
            )

        return decrypted_creds

    def masked_api_key(self, provider: ModelProvider) -> str | None:
        """The provider's API key reduced to its last four characters, or None.

        The stored key is ciphertext when encryption is on, so it is decrypted
        here and only its last four characters leave this method. A key too
        short to hide, or one that cannot be decrypted, still reads as
        configured without revealing any of it.
        """
        stored_key = provider.credentials.get("api_key")
        if not stored_key:
            return None
        try:
            api_key = self.encryption.decrypt(stored_key)
        except (ValueError, EncryptionNotConfiguredException):
            return "****"
        return f"...{api_key[-4:]}" if len(api_key) > 4 else "****"

    async def get_all(self, active_only: bool = False) -> list[ModelProvider]:
        """Get all providers for the tenant."""
        return await self.repository.all(active_only=active_only)

    async def get_by_id(
        self, provider_id: UUID, *, for_update: bool = False
    ) -> ModelProvider:
        """Get a provider by ID; ``for_update`` holds its row lock until commit."""
        return await self.repository.get_by_id(provider_id, for_update=for_update)

    @staticmethod
    def _validate_required_fields(
        provider_type: str,
        credentials: dict[str, Any],
        config: dict[str, Any],
    ) -> None:
        """Validate that all required fields are present for the provider type."""
        from eneo.tenants.provider_field_config import get_field_definitions

        field_defs = get_field_definitions(provider_type)
        for field in field_defs:
            if field["required"]:
                source = credentials if field["in_"] == "credentials" else config
                value = source.get(field["name"])
                if not value or (isinstance(value, str) and not value.strip()):
                    raise BadRequestException(
                        f"Field '{field['name']}' is required for provider '{provider_type}'"
                    )

    def _apply_header_writes(
        self,
        stored: list[dict[str, Any]],
        writes: Sequence[OutboundHeaderWrite],
        provider_type: str,
    ) -> list[dict[str, Any]]:
        try:
            return apply_header_writes(
                stored,
                writes,
                provider_type=provider_type,
                encrypt=self.encryption.encrypt,
                decrypt=self.read_header_secret,
            )
        except OutboundHeaderConfigError as exc:
            raise BadRequestException(str(exc)) from exc

    def read_header_secret(self, ciphertext: str) -> str:
        """Decrypt a stored header secret. A rotated or missing key raises
        ``StoredSecretUnreadable``, which the edit that repairs it turns into
        a 400 instead of a 500."""
        try:
            return self.encryption.decrypt(ciphertext)
        except (ValueError, EncryptionNotConfiguredException):
            # Not chained: the message can quote the ciphertext.
            raise StoredSecretUnreadable from None

    def request_endpoint(self, provider: ModelProvider) -> str | None:
        """The endpoint this provider's requests go to.

        Resolved by the same lookup the request kwargs use, so an ``endpoint``
        in ``credentials`` shadowing the visible one in ``config`` is what gets
        checked. Only the endpoint is read: a stored key that no longer
        decrypts must not block the edit that replaces it. Unlike the
        module-level ``effective_endpoint``, which the API-key rule uses, there
        is no vendor default: headers need an explicitly configured endpoint.
        """
        return self._credential_resolver(provider).get_credential_field("endpoint")

    def _credential_resolver(
        self, provider: ModelProvider
    ) -> TenantModelCredentialResolver:
        return TenantModelCredentialResolver(
            provider_id=provider.id,
            provider_type=provider.provider_type,
            credentials=provider.credentials,
            config=provider.config,
            encryption_service=self.encryption,
        )

    def _header_destination_problem(
        self, provider: ModelProvider
    ) -> DestinationProblem | None:
        allowed = parse_allow_list(get_settings().outbound_headers_allowed_destinations)
        return destination_problem(self.request_endpoint(provider), allowed)

    def _check_header_destination(self, provider: ModelProvider) -> None:
        """Refuse to save headers aimed at a disallowed destination — including
        when only the endpoint changed. Re-checked at send as well."""
        if not provider.outbound_headers:
            return
        problem = self._header_destination_problem(provider)
        if problem is not None:
            raise BadRequestException(_DESTINATION_MESSAGES[problem])

    async def create(
        self,
        tenant_id: UUID,
        name: str,
        provider_type: str,
        credentials: dict[str, Any],
        config: dict[str, Any],
        is_active: bool = True,
        key_expires_on: date | None = None,
        outbound_headers: Sequence[OutboundHeaderWrite] = (),
    ) -> ModelProvider:
        """Create a new provider."""
        problem = provider_type_problem(provider_type)
        if problem is not None:
            raise BadRequestException(
                _PROVIDER_TYPE_MESSAGES[problem].format(provider_type=provider_type)
            )
        # Model routes are built from the stored type verbatim, so store the
        # canonical form the check above accepted.
        provider_type = get_canonical_provider_type(provider_type)

        # Check for duplicate names
        existing = await self.repository.get_by_name(name)
        if existing is not None:
            raise NameCollisionException(f"Provider with name '{name}' already exists")

        # Validate required fields for this provider type
        self._validate_required_fields(provider_type, credentials, config)

        # Encrypt credentials before storing
        encrypted_credentials = self._encrypt_credentials(credentials)

        # Create domain entity
        now = datetime.now(timezone.utc)
        provider = ModelProvider(
            id=uuid4(),
            tenant_id=tenant_id,
            name=name,
            provider_type=provider_type,
            credentials=encrypted_credentials,
            config=config,
            is_active=is_active,
            created_at=now,
            updated_at=now,
            key_expires_on=key_expires_on,
        )
        provider.outbound_headers = self._apply_header_writes(
            [], outbound_headers, provider_type
        )
        self._check_header_destination(provider)

        return await self.repository.create(provider)

    async def update(
        self,
        provider_id: UUID,
        name: Optional[str] = None,
        credentials: Optional[dict[str, Any]] = None,
        config: Optional[dict[str, Any]] = None,
        is_active: Optional[bool] = None,
        key_expires_on: date | None | Literal[Unchanged.UNCHANGED] = UNCHANGED,
        outbound_headers: Optional[Sequence[OutboundHeaderWrite]] = None,
    ) -> ModelProvider:
        """Update an existing provider.

        New credentials or a changed config clear the stored connection check:
        it describes settings the provider no longer has.

        ``outbound_headers`` replaces the header list (``None`` leaves it
        unchanged). The destination is re-validated when the header list or
        the destination changes, because an edit to ``config`` or
        ``credentials`` alone can move where headers are sent. An edit that
        changes neither, such as a rename or deactivation, is not refused for
        a destination the deployment no longer allows: sends stay blocked.
        """
        # Get existing provider
        provider = await self.repository.get_by_id(provider_id, for_update=True)
        connection_settings_changed = False
        # Captured before the edit: kept secrets were entered for this destination.
        kept_secrets = retained_secret_headers(
            provider.outbound_headers, outbound_headers
        )
        previous_headers = list(provider.outbound_headers)
        previous_destination = self.request_endpoint(provider)

        merged_config = {**provider.config, **(config or {})}
        next_credentials = (
            credentials if credentials is not None else provider.credentials
        )
        if credentials is not None or config is not None:
            # Checked as the provider ends up, not as the edit arrived. Kept
            # credentials are ciphertext here, which only has to be non-blank.
            self._validate_required_fields(
                provider.provider_type, next_credentials, merged_config
            )
        if embedding_provider_configuration(
            provider.provider_type, provider.credentials, provider.config
        ) != embedding_provider_configuration(
            provider.provider_type, next_credentials, merged_config
        ):
            # Locking the provider also blocks new model attachments until the
            # semantic edit commits. Model locks coordinate knowledge assignments.
            await guard_embedding_provider_update(self.repository.session, provider_id)
        # A frozen embedding route is refused above; an allowed destination
        # change still has to come with its own key.
        self._require_replacement_key_for_new_destination(
            provider, merged_config, credentials
        )

        # Check for duplicate names if name is being changed
        if name is not None and name != provider.name:
            existing = await self.repository.get_by_name(name)
            if existing is not None:
                raise NameCollisionException(
                    f"Provider with name '{name}' already exists"
                )
            provider.name = name

        if credentials is not None:
            provider.credentials = self._encrypt_credentials(credentials)
            connection_settings_changed = True

        if config is not None:
            # Merge with existing config so unchanged fields are preserved
            connection_settings_changed |= merged_config != provider.config
            provider.config = merged_config

        if is_active is not None:
            provider.is_active = is_active

        if key_expires_on is not UNCHANGED:
            provider.key_expires_on = key_expires_on

        if outbound_headers is not None:
            provider.outbound_headers = self._apply_header_writes(
                provider.outbound_headers, outbound_headers, provider.provider_type
            )
        destination_moved = normalize_destination(
            previous_destination
        ) != normalize_destination(self.request_endpoint(provider))
        if destination_moved or provider.outbound_headers != previous_headers:
            self._check_header_destination(provider)
        self._require_reentered_secrets_for_new_destination(
            provider, kept_secrets, previous_destination
        )

        return await self.repository.update(
            provider, clear_connection_check=connection_settings_changed
        )

    async def preview_outbound_headers(
        self, provider: ModelProvider, user: "UserInDB"
    ) -> tuple[list[HeaderOutcome], DestinationProblem | None, bool, str | None]:
        """What this provider's headers would do for ``user``, without sending.

        Returns the per-header outcomes, any destination problem, whether the
        user's requests would be blocked, and the reason the headers themselves
        block them (e.g. ``total_size_exceeded``, which no single header
        explains). Callers must not return a secret header's value.
        """
        problem = (
            self._header_destination_problem(provider)
            if provider.outbound_headers
            else None
        )
        try:
            headers = decrypt_stored_headers(provider.outbound_headers, self.encryption)
        except (ValueError, EncryptionNotConfiguredException):
            # Blocked at send for the same reason. Not logged: the exception
            # message can quote the ciphertext.
            return [], problem, True, "decryption_failed"
        outcomes = evaluate_headers(headers, user)
        try:
            request_headers(outcomes)
        except OutboundHeadersBlocked as exc:
            return outcomes, problem, True, exc.reason
        return outcomes, problem, problem is not None, None

    @staticmethod
    def _require_replacement_key_for_new_destination(
        provider: ModelProvider,
        merged_config: dict[str, Any],
        credentials: Optional[dict[str, Any]],
    ) -> None:
        """A stored key is never sent to a destination it was not entered for.

        When the effective endpoint changes and the provider holds a key, the
        update must carry an explicitly typed replacement. An omitted, blank
        or masked display value is rejected before anything is written. Keys
        entered for an unchanged destination are validated only for shape.
        """
        if credentials is not None:
            raw = credentials.get("api_key")
            if isinstance(raw, str) and raw.strip() and looks_masked(raw):
                raise BadRequestException(
                    "The API key looks like the masked display value; "
                    "enter the actual key."
                )

        current = normalize_destination(
            effective_endpoint(provider.provider_type, provider.config)
        )
        proposed = normalize_destination(
            effective_endpoint(provider.provider_type, merged_config)
        )
        if current == proposed or not _has_stored_api_key(provider.credentials):
            return

        replacement = credentials.get("api_key") if credentials is not None else None
        if not isinstance(replacement, str) or not replacement.strip():
            raise BadRequestException(
                "Changing the provider endpoint requires entering a new API key; "
                "the stored key is not reused for a different destination."
            )

    def _require_reentered_secrets_for_new_destination(
        self,
        provider: ModelProvider,
        kept_secrets: list[str],
        previous_destination: str | None,
    ) -> None:
        """A stored secret header value or fallback is never sent to a
        destination it was not entered for, just like the API key.

        Destinations are compared as the request resolves them (credentials
        before config). When the edit moves it, each secret header must be
        re-entered in full or removed.
        """
        if not kept_secrets:
            return
        if normalize_destination(previous_destination) == normalize_destination(
            self.request_endpoint(provider)
        ):
            return
        names = ", ".join(f"'{name}'" for name in kept_secrets)
        raise BadRequestException(
            "Changing the provider endpoint requires entering the value and any "
            f"fallback of each secret header again, or removing it: {names}. "
            "Stored secrets are not reused for a different destination."
        )

    async def delete(self, provider_id: UUID) -> None:
        """Delete a provider.

        Raises:
            BadRequestException: If the provider has models attached to it
        """
        # Check if provider has any models
        model_count = await self.repository.count_models_for_provider(provider_id)
        if model_count > 0:
            raise BadRequestException(
                f"Cannot delete provider: {model_count} model(s) are using this provider. "
                "Delete the models first."
            )

        await self.repository.delete(provider_id)

    async def get_decrypted_credentials(self, provider_id: UUID) -> dict[str, Any]:
        """Get decrypted credentials for a provider (for internal use only)."""
        provider = await self.repository.get_by_id(provider_id)
        return self._decrypt_credentials(provider.credentials)

    async def validate_model(
        self,
        provider_id: UUID,
        model_name: str,
        model_type: str,
        *,
        user: "UserInDB | None" = None,
    ) -> ModelValidationResult:
        """Run a small request with the same route, credentials and header policy as inference."""
        provider = await self.repository.get_by_id(provider_id)
        route = resolve_model_route(
            provider_type=provider.provider_type, model_name=model_name
        )
        # Transcription needs audio and image generation would incur a charge.
        if model_type in ("transcription", "image"):
            return {
                "success": True,
                "message": f"Validation skipped for {model_type} models",
            }

        try:
            kwargs = build_litellm_provider_kwargs(self._credential_resolver(provider))
            kwargs["model"] = route
            headers = ProviderOutboundHeaders.load(
                provider_id=provider.id,
                provider_type=provider.provider_type,
                stored=provider.outbound_headers,
                encryption=self.encryption,
                user=user,
            )
            apply_outbound_headers(kwargs, headers)
            if model_type == "embedding":
                await litellm_transport.aembedding(input=["test"], **kwargs)
            elif model_type == "rerank":
                await litellm_transport.arerank(
                    query="test",
                    documents=["test", "another document"],
                    top_n=1,
                    timeout=get_settings().rerank_request_timeout_seconds,
                    **kwargs,
                )
            else:
                await litellm_transport.acompletion(
                    messages=[{"role": "user", "content": "hi"}],
                    max_completion_tokens=10,
                    drop_params=True,
                    **kwargs,
                )
        except Exception as exc:
            if isinstance(
                exc,
                (APIKeyNotConfiguredException, litellm_transport.AuthenticationError),
            ):
                code = "provider_authentication_failed"
                message = "Invalid API key or provider configuration"
            elif isinstance(exc, ProviderRejectedRequestException):
                # Header policy errors have already been sanitized by the runtime.
                code = exc.code or "provider_rejected_request"
                message = str(exc)
            else:
                failure = litellm_transport.classify_provider_failure(exc)
                code, message = failure.code, failure.message
            _log_provider_failure(
                "model_provider.validation_failed", provider_id, code, exc
            )
            return {"success": False, "error": message, "code": code}
        return {"success": True, "message": "Model validated successfully"}

    async def _fetch_live_models(
        self, request: ProviderRequest
    ) -> list[DiscoveredModel]:
        """Fetch the live model list from a provider.

        Most providers expose ``GET /v1/models`` returning
        ``{"data": [{"id": ...}]}``. The two things that vary are the auth
        header and the base URL — captured by ``models_list_request``, which
        also skips providers without a usable list (see there). Fields beyond
        ``id`` are pulled opportunistically through fallback chains in
        ``_normalize_live_model`` so providers with richer responses get more
        metadata, while minimal-shape providers still work.

        Returns entries with ``id``, optional ``display_name``, a
        ``created_at`` epoch-seconds value used to sort newest-first, and
        an optional ``mode_hint`` from provider-supplied capability fields.
        """
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(request.url, headers=request.headers)
            resp.raise_for_status()
            payload: object = resp.json()
            data = (
                cast(Mapping[str, object], payload).get("data")
                if isinstance(payload, dict)
                else None
            )
            if not isinstance(data, list):
                raise ValueError("Invalid model list")
            return [
                model
                for item in cast(list[object], data)
                if (model := _normalize_live_model(item)) is not None
            ]

    async def list_available_models(
        self, provider_id: UUID, mode: str | None = None
    ) -> list[LiveModel] | list[ModelListError]:
        """List models available on a provider using its credentials, enriched
        with capability metadata from litellm.model_cost.

        Successful rows carry ``name`` and ``mode``. A failed lookup returns
        a single error row for catalog fallback. Completion entries include
        ``max_input_tokens``, ``max_output_tokens``, and ``supports_*``
        flags; embedding entries include ``max_input_tokens`` and
        ``output_vector_size``.

        Pass ``mode`` to filter the response to a single category — keeps
        consumers (frontend pickers, external API clients) from having to
        filter client-side.
        """
        provider = await self.repository.get_by_id(provider_id)
        decrypted_creds = self._decrypt_credentials(provider.credentials)
        api_key = str(decrypted_creds.get("api_key") or "").strip()
        provider_type = provider.provider_type.lower()
        endpoint = configured_endpoint(provider.config)

        request = models_list_request(provider_type, api_key, endpoint)
        if request is None:
            return []
        try:
            items = await self._fetch_live_models(request)
        except Exception as exc:
            error = _model_list_error(exc, request)
            _log_provider_failure(
                "model_provider.list_failed", provider_id, error["code"], exc
            )
            return [error]

        # Sort newest-first by provider-supplied created_at, with id as a
        # stable tiebreaker so models without a timestamp keep alphabetical order.
        sorted_items = sorted(items, key=lambda x: (-x["created_at"], x["id"]))

        enriched: list[LiveModel] = []
        seen: set[str] = set()
        for item in sorted_items:
            name = item["id"]
            if name in seen:
                continue
            seen.add(name)
            entry = _enrich_with_litellm_metadata(
                name, provider_type, mode_hint=item.get("mode_hint")
            )
            if entry is None:
                continue
            if mode is not None and entry.get("mode") != mode:
                continue
            display_name = item.get("display_name")
            if display_name:
                entry["display_name"] = display_name
            enriched.append(entry)
        return enriched

    async def check_connection(
        self, provider_id: UUID
    ) -> tuple[ModelProvider, ConnectionCheck]:
        """Call the provider with its stored credentials and store the result.

        The call lists the provider's models: authenticated, cheap and free of
        token costs. Returns the provider as stored afterwards (the result is
        dropped if its credentials changed during the call) and the result.

        Raises:
            ConnectionCheckNotSupportedException: No such call is known for
                this provider type without an endpoint.
        """
        provider = await self.repository.get_by_id(provider_id)
        provider_type = provider.provider_type.lower()
        # Stripped: a whitespace-only or newline-terminated stored key would
        # otherwise reach the wire as "Bearer \n", which h11 refuses to send.
        api_key = str(
            self._decrypt_credentials(provider.credentials).get("api_key") or ""
        ).strip()
        request = connection_check_request(
            provider_type, api_key, configured_endpoint(provider.config)
        )
        if request is None:
            raise ConnectionCheckNotSupportedException(
                f"Connection checks are not supported for provider type "
                f"'{provider.provider_type}' without an endpoint."
            )

        if not api_key and is_field_required(provider_type, "api_key"):
            check = ConnectionCheck.failed(ConnectionCheckError.MISSING_CREDENTIALS)
        else:
            check = await probe_connection(
                request, provider_label=f"{provider.id} ({provider_type})"
            )
        return await self.repository.record_connection_check(provider, check), check
