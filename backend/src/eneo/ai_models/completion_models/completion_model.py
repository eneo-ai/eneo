from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Optional, Protocol, Union, cast
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from eneo.completion_models.domain.model_kwargs_capabilities import (
    SupportedModelKwargs,
    coerce_model_kwargs_capabilities,
    resolve_supported_model_kwargs,
)
from eneo.files.file_models import File
from eneo.logging.logging import LoggingDetails
from eneo.main.exceptions import ValidationException
from eneo.main.models import NOT_PROVIDED, InDB, ModelId, NotProvided, partial_model
from eneo.model_providers.domain.model_route import resolve_model_route
from eneo.security_classifications.presentation.security_classification_models import (
    SecurityClassificationPublic,
)
from eneo.widgets.domain.specialist_answer import WidgetSpecialistAnswer

if TYPE_CHECKING:
    from eneo.completion_models.domain.completion_model import (
        CompletionModel as CompletionModelDomain,
    )
    from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore


class TokenUsage(BaseModel):
    """Provider usage for one logical completion.

    The base fields accumulate reported usage across every provider request made
    by that completion. The context fields retain only the final provider request
    and response, which is the snapshot relevant to model headroom.
    ``first_request_prompt_tokens`` is the first request alone: the one figure
    the estimate made before the turn can be held against.
    """

    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None
    context_prompt_tokens: Optional[int] = None
    context_completion_tokens: Optional[int] = None
    first_request_prompt_tokens: Optional[int] = None


class ResponseType(str, Enum):
    TEXT = "text"
    REASONING = "reasoning"
    TOOL_CALL = "tool_call"
    TOOL_CALL_DELTA = "tool_call_delta"
    TOOL_APPROVAL_REQUIRED = "tool_approval_required"
    TOOL_APPROVAL_TIMEOUT = "tool_approval_timeout"
    FILES = "image"
    FIRST_CHUNK = "first_chunk"
    TOKEN_USAGE = "token_usage"
    ERROR = "error"
    CONSULTATION = "consultation"
    WIDGET_SPECIALIST_ANSWER = "widget_specialist_answer"


@dataclass
class FunctionDefinition:
    name: str
    description: str
    schema: dict[str, object]


def function_definition_to_tool(
    definition: FunctionDefinition,
) -> dict[str, object]:
    """Serialize one built-in function exactly as it is sent to providers."""

    return {
        "type": "function",
        "function": {
            "name": definition.name,
            "description": definition.description,
            "parameters": definition.schema,
            "strict": True,
        },
    }


@dataclass
class FunctionCall:
    name: Optional[str] = None
    arguments: Optional[str] = None


@dataclass
class ToolCallMetadata:
    """Metadata for MCP tool calls to be rendered by frontend."""

    server_name: str
    tool_name: str
    title: Optional[str] = None
    arguments: Optional[dict[str, object]] = (
        None  # The input values provided to the tool
    )
    tool_call_id: Optional[str] = None  # The tool call ID for approval flow
    approved: Optional[bool] = None  # True=approved, False=denied, None=pending/auto
    # Additive state field for richer clients; legacy `approved` remains authoritative.
    result_status: Optional[str] = None
    # Text extraction of the MCP tool result. Populated once the tool has executed
    # so it can be persisted on the Question and replayed to the LLM on later turns.
    result: Optional[str] = None
    # The prefixed tool identifier the LLM sees when calling (e.g.
    # `server__tool`). `tool_name` / `server_name` above are the split/display
    # forms used by the UI; this field preserves the exact identifier needed
    # to replay the tool_use so it matches the currently-registered tools.
    mcp_tool_name: Optional[str] = None
    # Capability the call serves ("web_search", "image_generation") when the
    # server is a capability provider, whichever server backs it; None for
    # general MCP servers and Eneo's own loopback servers. Clients render
    # capability calls by purpose, not by the provider's name.
    purpose: Optional[str] = None
    # Whether the call ran on one of Eneo's own servers (the loopback
    # knowledge and files servers, a built-in provider, Skill activation).
    # Decided by the server the call was routed to, never by its display name,
    # which an admin is free to set to "files" or "knowledge" on an external
    # server. Clients use it to tell Eneo's tools from look-alikes.
    is_internal: Optional[bool] = None
    # Whether the call ran on a server built into Eneo (the bundled tool
    # runtime), decided by the server's auth type, never by its name. Clients
    # label the provider as Eneo's own in the user's language.
    is_bundled: Optional[bool] = None
    # The tool result's MCP `_meta` (capped by the client). Servers use it for
    # out-of-band facts about the call, e.g. OpenTelemetry GenAI usage
    # attributes (`gen_ai.usage.input_tokens`) from a model-backed tool.
    meta: Optional[dict[str, Any]] = None
    # The tool result's MCP `structuredContent`, kept for a call whose tool
    # has an approved MCP App view (it is what the view renders from) and for
    # a call on one of Eneo's own servers (a flow run's id, for its run card).
    structured_content: Optional[dict[str, Any]] = None
    # The approved MCP App view of the tool, as `{"view_id", "mcp_server_id",
    # "ui"}`: the stored view to show for this call, the server it belongs to
    # and its render policy. Known from the moment
    # the call is announced, so a client can show the view while the call's
    # arguments are still being written.
    app_view: Optional[dict[str, Any]] = None
    generated_file_ids: list[UUID] | None = None
    # Server-issued resource IDs for a step whose details may be shown
    # without the files grant. An empty tuple means it produced no sources.
    upload_free_reference_ids: tuple[UUID, ...] | None = None

    @property
    def unfinished(self) -> bool:
        return self.result is None and self.result_status in (
            None,
            "pending",
            "approved",
            "awaiting_approval",
        )

    def record(self, steps: list[ToolCallMetadata], event: ResponseType | None) -> bool:
        """Apply one provider event. Return True when it starts a new stored step."""
        step = deepcopy(self)
        if event == ResponseType.TOOL_APPROVAL_TIMEOUT:
            step.approved = False
            step.result_status = step.result_status or "timeout_denied"
        for index in reversed(range(len(steps))):
            previous = steps[index]
            if not step.tool_call_id or previous.tool_call_id != step.tool_call_id:
                continue
            if (previous.server_name, previous.tool_name) != (
                step.server_name,
                step.tool_name,
            ):
                break
            # A denial decision and its final JSON payload are separate events.
            if not previous.unfinished:
                if previous == step:
                    return False
                if (
                    previous.result is None
                    and previous.result_status in ("denied", "timeout_denied")
                    and previous.result_status == step.result_status
                ):
                    if step.result is not None:
                        previous.result = step.result
                        previous.upload_free_reference_ids = (
                            step.upload_free_reference_ids
                        )
                    return False
                break
            # Approval events may carry only status. Keep the pending request,
            # never a completed result or an earlier step's visibility decision.
            if event in (
                ResponseType.TOOL_APPROVAL_REQUIRED,
                ResponseType.TOOL_APPROVAL_TIMEOUT,
            ):
                previous.approved = step.approved
                previous.result_status = step.result_status
                if step.arguments is not None:
                    previous.arguments = step.arguments
            else:
                steps[index] = step
            return False
        steps.append(step)
        return True


@dataclass
class McpToolReference:
    """An MCP resource content block captured from a tool call.

    Generic across MCP servers. The 8-char `<inref>` prefix used in the
    LLM-facing tool message is `str(id)[:8]`; minting is collision-checked
    against the other reference pools in a given message.
    """

    id: UUID
    tool_call_id: Optional[str]
    mcp_tool_name: Optional[str]
    uri: str
    mime_type: Optional[str]
    content: Optional[str]
    meta: dict[str, Any]
    order: int


@dataclass
class GeneratedFile:
    """A file produced by a tool call: an MCP ``image`` content block, or a
    binary embedded resource from a document or spreadsheet provider.

    Carried out of the model adapter as raw bytes; the ask path persists it as
    a generated file. The model itself only ever sees a text placeholder.
    ``filename`` is the provider's name for a document (images are named by
    their MIME type).
    """

    data: bytes
    mime_type: str
    tool_call_id: Optional[str] = None
    mcp_tool_name: Optional[str] = None
    filename: Optional[str] = None


@dataclass
class AssistantConsultation:
    """One specialist consultation, including its own observed tool steps.

    The containing question is the parent. Provider-local tool IDs are scoped
    by this consultation ID, so a second consultation never overwrites the
    first one's steps. System instructions and reasoning are not collected.
    """

    id: UUID
    ordinal: int
    assistant_id: UUID
    assistant_name: str
    question: str
    status: Literal[
        "running",
        "awaiting_approval",
        "complete",
        "denied",
        "timeout",
        "cancelled",
        "incomplete",
        "failed",
    ] = "running"
    answer: str = ""
    tool_calls: list[ToolCallMetadata] = field(default_factory=list[ToolCallMetadata])
    references: list[McpToolReference] = field(default_factory=list[McpToolReference])
    usage: TokenUsage | None = None
    approval_id: str | None = None
    # Provider IDs of the steps a pending approval decides. Internal tools in
    # the same round never need approval and are not listed.
    awaiting_tool_call_ids: list[str] = field(default_factory=list[str])
    # Server-issued identities are separate from provider-local approval IDs.
    step_ids: list[UUID] = field(default_factory=list[UUID])
    completion_model_id: UUID | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


UNKNOWN_FINISH_REASON = "unknown"


@dataclass
class Completion:
    reasoning_token_count: Optional[int] = 0
    text: Optional[str] = None
    raw_text_bytes: Optional[int] = None
    raw_text_sha256: Optional[str] = None
    # Retained only for truncated responses until rejection sampling consumes it.
    raw_text: Optional[str] = field(default=None, repr=False)
    reasoning_content: Optional[str] = None  # For REASONING events (thinking text)
    reference_chunks: Optional[list[InfoBlobChunkInDBWithScore]] = None
    tool_call: Optional[FunctionCall] = None
    tool_calls_metadata: Optional[list[ToolCallMetadata]] = None  # For TOOL_CALL events
    provider_response_id: Optional[str] = None
    # TOOL_CALL_DELTA events: the next piece of a pending call's argument JSON
    # as the model writes it, so a client can show the arguments (a document's
    # text) before the call runs. Never persisted.
    tool_call_id: Optional[str] = None
    arguments_delta: Optional[str] = None
    mcp_tool_references: Optional[list[McpToolReference]] = None
    approval_id: Optional[str] = None  # For TOOL_APPROVAL_REQUIRED events
    image: Optional[GeneratedFile] = None  # For FILES events (streaming)
    generated_images: Optional[list[GeneratedFile]] = None  # Non-streaming
    response_type: Optional[ResponseType] = None
    generated_file: Optional[File] = None
    # FILES events (streaming): a signed reference URL for the saved file,
    # set once it is stored so the model can hand it to another tool in the
    # same turn. Never persisted.
    reference_url: Optional[str] = None
    stop: bool = False
    # Why the provider ended the answer, as it reported it. The stream ending
    # does not imply the provider finished its answer: a stream that closed
    # without a reason ends with UNKNOWN_FINISH_REASON.
    finish_reason: Optional[str] = None
    error: Optional[str] = None
    error_code: Optional[int] = None
    # Public reason for an ERROR event, e.g. ``provider_unreachable``.
    error_reason: Optional[str] = None
    usage: Optional[TokenUsage] = None
    # Cumulative request-payload count when at least one provider round omitted
    # prompt usage. Provider-reported usage remains separate and authoritative.
    input_token_estimate: Optional[int] = None
    # Final request only, for context-window headroom when the provider omits
    # prompt usage.
    context_input_token_estimate: Optional[int] = None
    # Cumulative generated-output count when at least one provider round omitted
    # completion usage. Provider-reported usage remains separate and authoritative.
    output_token_estimate: Optional[int] = None
    # Final response only, for context-window headroom when the provider omits
    # completion usage.
    context_output_token_estimate: Optional[int] = None
    # LiteLLM-measured Skill-owned subset of the final provider prompt.
    skill_context_tokens: Optional[int] = None
    widget_specialist_answers: list[WidgetSpecialistAnswer] | None = None
    consultations: list[AssistantConsultation] | None = None
    consultation_id: UUID | None = None
    execution_model_id: UUID | None = None


# Writing any of these can give a completion model a different provider route.
COMPLETION_MODEL_ROUTE_FIELDS = ("name", "litellm_model_name")


class DeclaredToolCapabilities(Protocol):
    supports_tool_calling: bool
    supports_strict_tool_schema: bool


def sends_strict_tool_schemas(model: DeclaredToolCapabilities) -> bool:
    """Return the effective strict tool schema support of one model.

    A strict tool schema is still a tool schema, so a model that cannot call
    tools never gets one, whatever it declares.
    """
    return model.supports_strict_tool_schema and model.supports_tool_calling


def moves_completion_model_route(
    *,
    current: Mapping[str, object],
    provided: Mapping[str, object],
    provider_type: str | None = None,
) -> bool:
    """Return whether a write gives the model a different provider route.

    Compares the routes the canonical resolver produces, so a rename that the
    model's explicit LiteLLM route overrides is not mistaken for a move. Every
    write interface asks this before keeping a strict tool schema declaration.
    """
    proposed = {**current, **provided}
    return _resolved_route(current, provider_type) != _resolved_route(
        proposed, provider_type
    )


def _resolved_route(fields: Mapping[str, object], provider_type: str | None) -> str:
    name = fields.get("name")
    litellm_model_name = fields.get("litellm_model_name")
    return resolve_model_route(
        model_name=str(name) if name is not None else "",
        provider_type=provider_type,
        litellm_model_name=(
            str(litellm_model_name) if litellm_model_name is not None else None
        ),
    )


class CompletionModelBase(BaseModel):
    name: str
    nickname: Optional[str] = None
    family: Optional[str] = None
    max_input_tokens: int | None = Field(
        gt=0,
        description=(
            "Max input tokens. Null only on a stored model whose limit is "
            "missing; it cannot serve requests until an admin enters it."
        ),
    )
    max_output_tokens: int | None = Field(
        gt=0,
        description=(
            "Max output tokens. Null only on a stored model whose limit is "
            "missing; it cannot serve requests until an admin enters it."
        ),
    )
    is_deprecated: bool
    nr_billion_parameters: Optional[int] = None
    hf_link: Optional[str] = None
    stability: Optional[str] = None
    hosting: Optional[str] = None
    open_source: Optional[bool] = None
    description: Optional[str] = None
    deployment_name: Optional[str] = None
    org: Optional[str] = None
    vision: bool
    reasoning: bool
    supports_tool_calling: bool = False
    supports_strict_tool_schema: bool = Field(
        default=False,
        description=(
            "Declared support for native strict tool schemas on this model's "
            "provider route. Effective support also requires "
            "supports_tool_calling, and the declaration is withdrawn when the "
            "model resolves to a different provider route or its provider "
            "endpoint moves."
        ),
    )
    base_url: Optional[str] = None
    litellm_model_name: Optional[str] = None
    model_kwargs_capabilities: Optional[SupportedModelKwargs] = None
    # Indicative USD ratecard. NULL = unknown / self-hosted.
    input_cost_per_token: Optional[Decimal] = None
    output_cost_per_token: Optional[Decimal] = None

    @model_validator(mode="before")
    @classmethod
    def ignore_invalid_stored_model_kwargs_capabilities(cls, data: object) -> object:
        if isinstance(data, dict):
            return cast(dict[str, object], data)

        raw_capabilities = getattr(data, "model_kwargs_capabilities", None)
        if raw_capabilities is None:
            return data

        # The stored JSON is read once, by its owner: a legacy untagged
        # snapshot is kept, and a malformed one fails closed instead of being
        # validated here as if its tag did not matter.
        values: dict[str, object] = {}
        for field_name in cls.model_fields:
            if hasattr(data, field_name):
                values[field_name] = getattr(data, field_name)
        values["model_kwargs_capabilities"] = coerce_model_kwargs_capabilities(
            raw_capabilities,
            completion_model_id=getattr(data, "id", None),
            tenant_id=getattr(data, "tenant_id", None),
        )
        return values

    @computed_field  # type: ignore[prop-decorator]
    @property
    def token_limit(self) -> int | None:
        """Backward-compat: exposed in JSON responses for frontend."""
        return self.max_input_tokens

    @computed_field  # type: ignore[prop-decorator]
    @property
    def supported_model_kwargs(self) -> SupportedModelKwargs:
        return resolve_supported_model_kwargs(
            model_kwargs_capabilities=self.model_kwargs_capabilities,
            reasoning=self.reasoning,
            provider_type=self._provider_type(),
            litellm_model_name=self.litellm_model_name,
            completion_model_id=getattr(self, "id", None),
            tenant_id=getattr(self, "tenant_id", None),
        )

    def _provider_type(self) -> str | None:
        # Keep provider_type out of create/update schemas; response projections
        # that know the provider override this method.
        return None

    def get_model_route(self, *, provider_type: str | None = None) -> str:
        """Return the provider route used for both requests and tokenization."""
        return resolve_model_route(
            model_name=self.name,
            provider_type=provider_type or self._provider_type(),
            litellm_model_name=self.litellm_model_name,
        )


TOKEN_LIMIT_REQUIRED = "token_limit_required"
TOKEN_LIMIT_REQUIRED_MESSAGE = (
    "A completion model needs both max_input_tokens and max_output_tokens, "
    "so a token limit cannot be blank"
)
COMPLETION_MODEL_TOKEN_LIMITS = ("max_input_tokens", "max_output_tokens")


def refuse_blank_token_limit(value: int | None) -> int | None:
    """Refuse a write that states a token limit as blank.

    A completion model needs both limits to serve any request, so a create or
    update may set a limit to a positive number or leave it out (an update
    then keeps the stored value), but never clear it.
    """
    if value is None:
        raise PydanticCustomError(TOKEN_LIMIT_REQUIRED, TOKEN_LIMIT_REQUIRED_MESSAGE)
    return value


def require_token_limits(
    *, max_input_tokens: int | None, max_output_tokens: int | None
) -> None:
    """Refuse to save a completion model whose resulting limits are missing.

    A stored limit can be empty on a model an earlier release damaged; the
    save that touches it must enter the limit, and the error says which.
    """
    missing = [
        field
        for field, value in (
            ("max_input_tokens", max_input_tokens),
            ("max_output_tokens", max_output_tokens),
        )
        if value is None
    ]
    if missing:
        raise ValidationException(
            f"{' and '.join(missing)} must be set before this model can be "
            "saved: a completion model needs both token limits"
        )


def _token_limit_write_schema(description: str, *, required: bool):
    """Publish the token limits of a write request as they are validated.

    The fields are typed ``int | None`` because they are shared with the
    stored-model projections, where a damaged row can hold null; a write never
    accepts null, so its schema drops the null option.
    """

    def rewrite(schema: dict[str, Any]) -> None:
        properties = cast(dict[str, dict[str, Any]], schema.get("properties", {}))
        for field_name, label in zip(
            COMPLETION_MODEL_TOKEN_LIMITS, ("Max input tokens", "Max output tokens")
        ):
            prop = properties.get(field_name)
            if prop is None:
                continue
            options = cast(list[dict[str, Any]], prop.pop("anyOf", []))
            for option in options:
                if option.get("type") != "null":
                    prop.update(option)
            prop.pop("default", None)
            prop["description"] = f"{label}. {description}"
        if required:
            schema["required"] = sorted(
                {*schema.get("required", []), *COMPLETION_MODEL_TOKEN_LIMITS}
            )

    return rewrite


TOKEN_LIMIT_UPDATE_SCHEMA = _token_limit_write_schema(
    "A positive whole number. Omit to keep the stored value; null is refused.",
    required=False,
)


class CompletionModelCreate(CompletionModelBase):
    model_config = ConfigDict(
        json_schema_extra=_token_limit_write_schema(
            "Required, a positive whole number; null is refused.", required=True
        )
    )

    @field_validator("max_input_tokens", "max_output_tokens")
    @classmethod
    def _refuse_blank_token_limit(cls, value: int | None) -> int | None:
        return refuse_blank_token_limit(value)


@partial_model
class CompletionModelUpdate(CompletionModelBase):
    model_config = ConfigDict(json_schema_extra=TOKEN_LIMIT_UPDATE_SCHEMA)

    id: UUID

    @field_validator("max_input_tokens", "max_output_tokens")
    @classmethod
    def _refuse_blank_token_limit(cls, value: int | None) -> int | None:
        return refuse_blank_token_limit(value)


class CompletionModelUpdateFlags(BaseModel):
    is_org_enabled: Optional[bool] = None
    is_org_default: Optional[bool] = None
    security_classification: Union[ModelId, None, NotProvided] = NOT_PROVIDED


class CompletionModel(CompletionModelBase, InDB):
    is_org_enabled: bool = False
    is_org_default: bool = False
    # Tenant model fields (required for provider-based architecture)
    tenant_id: Optional[UUID] = None
    provider_id: Optional[UUID] = None
    provider_type: Optional[str] = None
    migrated_to_model_id: Optional[UUID] = None

    def _provider_type(self) -> str | None:
        return self.provider_type


class CompletionModelPublic(CompletionModel):
    can_access: bool = False
    is_locked: bool = True
    lock_reason: Optional[str] = None
    credential_provider: Optional[str] = None
    security_classification: Optional[SecurityClassificationPublic] = None
    provider_name: Optional[str] = None
    deprecation_date: Optional[str] = None
    migrated_to_model_id: Optional[UUID] = None

    @classmethod
    def from_domain(
        cls, completion_model: CompletionModelDomain, *, show_pricing: bool = True
    ):
        return cls(
            id=completion_model.id,
            created_at=completion_model.created_at,
            updated_at=completion_model.updated_at,
            name=completion_model.name,
            nickname=completion_model.nickname,
            family=completion_model.family,
            max_input_tokens=completion_model.max_input_tokens,
            max_output_tokens=completion_model.max_output_tokens,
            is_deprecated=completion_model.is_effectively_deprecated,
            nr_billion_parameters=completion_model.nr_billion_parameters,
            hf_link=completion_model.hf_link,
            stability=completion_model.stability,
            hosting=completion_model.hosting,
            open_source=completion_model.open_source,
            description=completion_model.description,
            deployment_name=completion_model.deployment_name,
            org=completion_model.org,
            vision=completion_model.vision,
            reasoning=completion_model.reasoning,
            supports_tool_calling=completion_model.supports_tool_calling,
            supports_strict_tool_schema=completion_model.supports_strict_tool_schema,
            base_url=completion_model.base_url,
            litellm_model_name=completion_model.litellm_model_name,
            model_kwargs_capabilities=completion_model.model_kwargs_capabilities,
            input_cost_per_token=(
                getattr(completion_model, "input_cost_per_token", None)
                if show_pricing
                else None
            ),
            output_cost_per_token=(
                getattr(completion_model, "output_cost_per_token", None)
                if show_pricing
                else None
            ),
            is_org_enabled=completion_model.is_org_enabled,
            is_org_default=completion_model.is_org_default,
            can_access=completion_model.can_access,
            is_locked=completion_model.is_locked,
            lock_reason=completion_model.lock_reason,
            credential_provider=completion_model.get_credential_provider_name(),
            security_classification=SecurityClassificationPublic.from_domain(
                completion_model.security_classification,
                return_none_if_not_enabled=False,
            ),
            tenant_id=completion_model.tenant_id,
            provider_id=completion_model.provider_id,
            provider_name=completion_model.provider_name,
            provider_type=completion_model.provider_type,
            deprecation_date=completion_model.litellm_deprecation_date,
            migrated_to_model_id=getattr(
                completion_model, "migrated_to_model_id", None
            ),
        )


class CompletionModelSecurityStatus(CompletionModelPublic):
    meets_security_classification: Optional[bool] = None


class CompletionModelResponse(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    completion: Union[str, Any]  # Pydantic doesn't support AsyncIterable
    model: CompletionModel
    extended_logging: Optional[LoggingDetails] = None
    total_token_count: int
    knowledge_trace: Optional["KnowledgeTrace"] = None
    usage: Optional[TokenUsage] = None


class MessageToolCall(BaseModel):
    """A replayable tool-use record for the LLM-facing Message.

    Carries only the fields needed to reconstruct OpenAI-style tool_calls +
    role:"tool" result messages in history. The persisted ToolCallInfo
    (eneo.questions.question) is a superset — this type deliberately excludes
    approval metadata and non-replayable fields.

    `tool_name` here is the LLM-visible prefixed identifier (e.g.
    `server__tool`) — matching the currently-registered tools — not the
    split/display form that the UI uses.
    """

    tool_call_id: str
    tool_name: str
    arguments: Optional[dict[str, object]] = None
    result: str


class Message(BaseModel):
    question: str
    answer: str
    images: list[File] = []
    generated_images: list[File] = []
    tool_calls: list[MessageToolCall] = []


class KnowledgeTraceGroup(BaseModel):
    source_id: str
    source_id_short: str
    source_title: Optional[str] = None
    start_chunk: int
    end_chunk: int
    chunk_count: int
    relevance_score: Optional[float] = None


class KnowledgeTrace(BaseModel):
    version: int = 1
    selection_basis: str
    raw_source_count: int = 0
    raw_chunk_count: int = 0
    included_source_count: int = 0
    not_included_source_count: int = 0
    included_chunk_count: int = 0
    knowledge_tokens: int = 0
    truncated_by_token_budget: bool = False
    included_source_ids: list[str] = []
    not_included_source_ids: list[str] = []
    included_groups: list[KnowledgeTraceGroup] = []


class Context(BaseModel):
    input: str
    token_count: int = 0
    prompt: str = ""
    messages: list[Message] = []
    images: list[File] = []
    function_definitions: list[FunctionDefinition] = []
    knowledge_trace: Optional[KnowledgeTrace] = None


class ModelKwargs(BaseModel):
    # Finite numbers only: NaN and infinity compare false against every
    # advertised range, so they are refused here, before edits or requests.
    temperature: Optional[FiniteFloat] = None
    top_p: Optional[FiniteFloat] = None
    reasoning_effort: Optional[str] = None
    verbosity: Optional[str] = None
    response_format: Optional[dict[str, object]] = None
    presence_penalty: Optional[FiniteFloat] = None
    frequency_penalty: Optional[FiniteFloat] = None
    top_k: Optional[int] = None

    def filter_unsupported(self, supported: SupportedModelKwargs) -> "ModelKwargs":
        # Strip stored values whose capability is currently disabled so a kwarg
        # saved while the capability was enabled (e.g. reasoning_effort on a
        # model whose reasoning flag was later turned off) does not leak to the
        # provider. response_format is intentionally unmanaged here — it is not
        # a SupportedModelKwargs field.
        updates: dict[str, None] = {}
        for field_name in (
            "temperature",
            "top_p",
            "reasoning_effort",
            "verbosity",
            "presence_penalty",
            "frequency_penalty",
            "top_k",
        ):
            capability = getattr(supported, field_name)
            value = getattr(self, field_name)
            if not capability.accepts(value):
                updates[field_name] = None
        if not updates:
            return self
        return self.model_copy(update=updates)


class CompletionModelSparse(CompletionModelBase, InDB):
    provider_type: Optional[str] = None

    def _provider_type(self) -> str | None:
        return self.provider_type
