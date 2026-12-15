from __future__ import annotations

from collections.abc import AsyncIterable
from datetime import datetime
from enum import Enum
from typing import Optional, Union
from uuid import UUID

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    computed_field,
    field_validator,
)
from typing_extensions import TypedDict

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModelPublic,
    CompletionModelSparse,
    McpToolReference,
    ModelKwargs,
)
from eneo.ai_models.embedding_models.embedding_model import EmbeddingModelLegacy
from eneo.collections.presentation.collection_models import CollectionPublic
from eneo.completion_models.domain.ambient_context import StatedContext
from eneo.completion_models.domain.completion_model import CompletionModel
from eneo.data_retention.constants import MAX_RETENTION_DAYS, MIN_RETENTION_DAYS
from eneo.document_templates.models import DocumentTemplateChoicePublic
from eneo.files.file_models import File, FilePublic, FileRestrictions
from eneo.groups_legacy.api.group_models import GroupInDBBase
from eneo.info_blobs.info_blob import InfoBlobInDBWithScore
from eneo.integration.presentation.models import IntegrationKnowledgePublic
from eneo.main.models import (
    NOT_PROVIDED,
    InDB,
    MCPToolSetting,
    ModelId,
    NotProvided,
    ResourcePermissionsMixin,
    partial_model,
)
from eneo.mcp_servers.domain.capabilities import (
    CapabilityAvailability,
    CapabilityPurpose,
)
from eneo.prompts.api.prompt_models import PromptCreate, PromptPublic
from eneo.questions.question import ToolAssistant, UseTools
from eneo.sessions.session import SessionInDB
from eneo.skills.domain.skill import MAX_SKILL_ATTACHMENT_LIMIT
from eneo.skills.presentation.skill_models import AssistantSkillBindingInput
from eneo.users.user import UserSparse
from eneo.websites.presentation.website_models import WebsitePublic
from eneo.widgets.presentation.widget_models import WidgetExposureStatus


class AssistantType(str, Enum):
    ASSISTANT = "assistant"
    DEFAULT_ASSISTANT = "default-assistant"


class AssistantAttachmentInput(ModelId):
    inline_text: bool = Field(
        default=True,
        description=(
            "True: the attachment's text is placed in the prompt on every turn. "
            "False: the assistant gets a signed reference URL instead and opens "
            "the file with a tool when needed (requires a stored original and a "
            "model that can call tools; otherwise the text is inlined)."
        ),
    )


class AssistantAttachmentPublic(FilePublic):
    inline_text: bool = True


class KnowledgeMode(str, Enum):
    """How attached knowledge reaches the model.

    TOOL exposes knowledge as a searchable MCP tool the model calls on demand;
    INJECT retrieves on every turn and packs chunks into the prompt (legacy
    behavior, also the runtime fallback for models without tool calling).
    """

    TOOL = "tool"
    INJECT = "inject"


class ModelInfo(BaseModel):
    """Information about the model used by the assistant."""

    name: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    prompt_tokens: Optional[int] = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def token_limit(self) -> int | None:
        """Backward-compat: exposed in JSON responses for frontend."""
        return self.max_input_tokens


# Relationship models
class GroupWithEmbeddingModel(GroupInDBBase):
    embedding_model: Optional[EmbeddingModelLegacy] = None


# Models
class AssistantSpecialistInput(ModelId):
    """A specialist to consult, with an optional description for the orchestrator."""

    user_description: Optional[str] = Field(
        default=None,
        description=(
            "What to consult this specialist for. Empty means the specialist's "
            "own description applies."
        ),
    )


class AssistantSpecialistPublic(ToolAssistant):
    available_in_chat: bool = Field(
        default=False,
        description="Available through this link in ordinary chat under its publication policy.",
    )
    default_description: Optional[str] = None
    user_description: Optional[str] = None
    is_help_assistant: bool = Field(
        default=False,
        description=(
            "True when the specialist currently fills a Help Assistant role. "
            "Such a specialist is left out of every question and has no chat "
            "of its own. Only the single-assistant GET and update responses "
            "compute it; other responses default to False."
        ),
    )


class AssistantGuard(BaseModel):
    guardrail_active: bool = True
    guardrail_string: str = ""
    on_fail_message: str = "Jag kan tyvärr inte svara på det. Fråga gärna något annat!"


class MCPServerPublicDict(TypedDict):
    id: str
    name: str
    description: str | None
    http_url: str | None
    http_auth_type: str | None
    purpose: str
    is_enabled: bool
    readiness_reason: str | None
    tags: list[str] | None
    icon_url: str | None
    security_classification: dict[str, object] | None
    tools: list[dict[str, object]]


def _empty_uuid_list() -> list[UUID]:
    return []


def _empty_mcp_server_public_dict_list() -> list[MCPServerPublicDict]:
    return []


def _empty_mcp_tool_setting_list() -> list[MCPToolSetting]:
    return []


def _empty_mcp_tool_reference_list() -> list[McpToolReference]:
    return []


def _empty_file_list() -> list[File]:
    return []


class EffectiveConfigPublic(BaseModel):
    available_capabilities: list[CapabilityAvailability] = Field(
        default_factory=list[CapabilityAvailability]
    )
    enabled_capabilities: list[CapabilityPurpose] = Field(
        default_factory=list[CapabilityPurpose]
    )
    default_disabled_capabilities: list[CapabilityPurpose] = Field(
        default_factory=list[CapabilityPurpose]
    )
    """Frontend hint surface for personal-assistant governance.

    Only meaningful on default assistants in personal spaces. `prompt_locked`
    is exposed as a boolean — we never leak the admin-prompt text to the
    user-facing API.
    """

    models_enforced: bool
    available_models: list[CompletionModelSparse]
    locked_model: CompletionModelSparse | None
    default_model: CompletionModelSparse | None
    mcp_enforced: bool
    available_mcp_servers: list[MCPServerPublicDict] = Field(
        default_factory=_empty_mcp_server_public_dict_list  # type: ignore[arg-type]
    )
    # Allowed servers that start switched OFF in the user's chat (UX seed
    # only — the user can still enable them per conversation).
    default_disabled_mcp_server_ids: list[UUID] = Field(
        default_factory=_empty_uuid_list
    )
    prompt_locked: bool
    default_reasoning_effort: str | None
    reasoning_effort_user_configurable: bool


class AssistantBase(BaseModel):
    name: str
    completion_model_kwargs: ModelKwargs | None = Field(default_factory=ModelKwargs)
    logging_enabled: bool | None = False

    @field_validator("completion_model_kwargs", mode="before")
    @classmethod
    def set_model_kwargs(cls, model_kwargs: ModelKwargs | None):
        # `default_factory` does not fire for explicit None; coerce here so
        # legacy NULL JSONB rows load. `is None` (not truthiness) so a
        # corrupt non-None value still raises ValidationError.
        if model_kwargs is None:
            return ModelKwargs()
        return model_kwargs


_DEPRECATED_DESCRIPTION = "This field is deprecated and will be ignored"
_DEPRECATED_JSON_SCHEMA: dict[str, JsonValue] = {"deprecated": True}


# Pydantic v2 emits UnsupportedFieldAttributeWarning when `deprecated=True` is
# attached to a `Field()` on a Union (incl. Optional). Routing the flag through
# `json_schema_extra` keeps the OpenAPI spec marking the field deprecated.
class AssistantCreatePublic(AssistantBase):
    enabled_capabilities: list[CapabilityPurpose] | None = None
    space_id: UUID
    hidden: bool = False
    prompt: Optional[PromptCreate] = Field(
        default=None,
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    groups: list[ModelId] = Field(
        default_factory=lambda: list[ModelId](),
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    websites: list[ModelId] = Field(
        default_factory=lambda: list[ModelId](),
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    integration_knowledge_list: list[ModelId] = Field(
        default_factory=lambda: list[ModelId](),
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    mcp_servers: list[ModelId] = Field(
        default_factory=lambda: list[ModelId](),
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    guardrail: Optional[AssistantGuard] = Field(
        default=None,
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    completion_model: Optional[ModelId] = Field(
        default=None,
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    logging_enabled: Optional[bool] = Field(
        default=None,
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )
    completion_model_kwargs: Optional[ModelKwargs] = Field(
        default=None,
        description=_DEPRECATED_DESCRIPTION,
        json_schema_extra=_DEPRECATED_JSON_SCHEMA,
    )


@partial_model
class AssistantUpdatePublic(AssistantCreatePublic):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Flow Step Assistant",
                "description": "Summarizes extracted contract fields into a reviewer-ready note.",
                "metadata_json": {"origin": "flow_managed"},
                "icon_id": "00000000-0000-0000-0000-000000000099",
            }
        }
    )

    enabled_capabilities: list[CapabilityPurpose] | None = None
    document_template: Optional[DocumentTemplateChoicePublic] = Field(
        default=None,
        description=(
            "Which document template the file-creation capability renders with: "
            "the organisation's default, a selected template, or Eneo's built-in."
        ),
    )
    prompt: Optional[PromptCreate] = None
    completion_model: Optional[ModelId] = None
    completion_model_kwargs: Optional[ModelKwargs] = None
    logging_enabled: Optional[bool] = None
    attachments: Optional[list[AssistantAttachmentInput]] = None
    groups: Optional[list[ModelId]] = None  # type: ignore[assignment]
    websites: Optional[list[ModelId]] = None  # type: ignore[assignment]
    integration_knowledge_list: Optional[list[ModelId]] = None  # type: ignore[assignment]
    mcp_servers: Optional[list[ModelId]] = None  # type: ignore[assignment]
    mcp_tools: Optional[list[MCPToolSetting]] = None
    specialists: Optional[list[AssistantSpecialistInput]] = Field(
        default=None,
        description=(
            "Other assistants in the same space this assistant consults before "
            "answering. The list replaces the current one; an empty list clears it."
        ),
    )
    description: Optional[str] = Field(  # type: ignore[assignment]  # NOT_PROVIDED sentinel default
        default=NOT_PROVIDED,
        description=(
            "A short description of the assistant. It is also the default "
            "description shown to an orchestrating assistant that consults this "
            "one as a specialist, and to a group chat that has it as a member."
        ),
        json_schema_extra={"example": "This is a helpful AI assistant"},
    )
    insight_enabled: Optional[bool] = Field(
        default=None,
        description=(
            "Whether insights are enabled for this assistant. If enabled, users with "
            "appropriate permissions can see all sessions for this assistant."
        ),
    )
    inline_file_text: Optional[bool] = Field(
        default=None,
        description=(
            "Whether to inline attached file text into the prompt. When False, a file "
            "whose original is available via signed URL is surfaced as that URL only "
            "(e.g. to avoid large files blowing the context window)."
        ),
    )
    knowledge_mode: Optional[KnowledgeMode] = Field(
        default=None,
        description=(
            "How attached knowledge reaches the model: 'tool' exposes it as a "
            "searchable MCP tool the model calls on demand; 'inject' retrieves on "
            "every turn and packs results into the prompt."
        ),
    )
    data_retention_days: Optional[int] = Field(
        default=None,
        ge=MIN_RETENTION_DAYS,
        le=MAX_RETENTION_DAYS,
        description=(
            "Conversation retention override. Requires space administration permission "
            "in shared and organization spaces. "
            "Set to null to inherit the space policy; omit to leave unchanged."
        ),
    )
    metadata_json: Union[dict[str, object], None, NotProvided] = Field(
        default=NOT_PROVIDED,
        description="Metadata for the assistant",
    )
    icon_id: Union[UUID, None, NotProvided] = Field(
        default=NOT_PROVIDED,
        description="Icon ID referencing an uploaded icon. Set to null to remove.",
    )
    rerank_model_id: Union[UUID, None, NotProvided] = Field(
        default=NOT_PROVIDED,
        description=(
            "Rerank model that re-scores retrieved knowledge before it reaches "
            "the model. Must be enabled and meet the space's security "
            "classification. Set to null to search in vector order only."
        ),
    )
    skill_bindings: Optional[list[AssistantSkillBindingInput]] = Field(
        default=None, max_length=MAX_SKILL_ATTACHMENT_LIMIT
    )


class AssistantCreate(AssistantBase):
    prompt: Optional[PromptCreate] = None
    space_id: UUID
    user_id: UUID
    groups: list[UUID] = Field(default_factory=_empty_uuid_list)
    websites: list[UUID] = Field(default_factory=_empty_uuid_list)
    guardrail_active: Optional[bool] = None
    completion_model_id: UUID = Field(
        validation_alias=AliasChoices(
            AliasPath("completion_model", "id"), "completion_model_id"
        )
    )


@partial_model
class AssistantUpdate(AssistantCreate):
    id: UUID


class AssistantPublicBase(InDB):
    name: str
    prompt: PromptCreate
    completion_model_kwargs: Optional[ModelKwargs] = None
    logging_enabled: bool | None
    space_id: Optional[UUID] = None


class AskAssistant(BaseModel):
    disabled_capabilities: list[CapabilityPurpose] = Field(
        default_factory=list[CapabilityPurpose]
    )
    disabled_mcp_server_ids: list[UUID] = Field(default_factory=list[UUID])
    question: str
    session_id: Optional[UUID] = None  # Add optional session_id field
    files: list[UUID] = Field(default_factory=_empty_uuid_list)
    stream: bool = False
    tools: Optional[UseTools] = None


class AssistantResponse(BaseModel):
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    session: SessionInDB
    question: str
    question_id: Optional[UUID] = None
    files: list[File]
    # The files the answer's tools made; only known up front for a complete
    # (non-streaming) answer, since a stream delivers each file as it comes.
    generated_files: list[File] = Field(default_factory=_empty_file_list)
    answer: str | AsyncIterable[Completion]
    info_blobs: list[InfoBlobInDBWithScore]
    completion_model: CompletionModel | CompletionModelPublic
    tools: UseTools
    mcp_tool_references: list[McpToolReference] = Field(
        default_factory=_empty_mcp_tool_reference_list
    )
    # What the turn told the model about the present, for the reader to see.
    stated_context: StatedContext | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)
    description: Optional[str] = None


class AssistantSparse(ResourcePermissionsMixin, AssistantBase, InDB):
    user_id: UUID
    published: bool = False
    description: Optional[str] = None
    metadata_json: Optional[dict[str, object]] = Field(
        default=None,
        description="Metadata for the assistant",
    )
    type: AssistantType
    icon_id: Optional[UUID] = Field(
        default=None,
        description="Icon ID referencing an uploaded icon",
    )
    completion_model_id: Optional[UUID] = Field(
        default=None,
        description="ID of the completion model, or None if not configured",
    )
    specialist_ids: list[UUID] = Field(
        default_factory=list[UUID],
        description=(
            "IDs of the assistants in the same space this one consults before "
            "answering, limited to those in the same list. Filled in a space's "
            "application list; empty where an assistant is embedded elsewhere. "
            "Consulting needs a model that supports tool calling."
        ),
    )
    configured_specialist_ids: list[UUID] | None = Field(
        default=None,
        description=(
            "Saved links, including readable drafts, for interactive editors in "
            "the space applications list. Null when configuration is not exposed. "
            "Use specialist_ids for ordinary chat."
        ),
    )


class AssistantWidgetStatus(WidgetExposureStatus):
    pass


class AssistantPublic(InDB, ResourcePermissionsMixin):
    enabled_capabilities: list[CapabilityPurpose] = Field(
        default_factory=list[CapabilityPurpose]
    )
    document_template: DocumentTemplateChoicePublic = Field(
        default_factory=DocumentTemplateChoicePublic
    )
    available_capabilities: list[CapabilityAvailability] = Field(
        default_factory=list[CapabilityAvailability]
    )
    name: str
    prompt: Optional[PromptPublic] = None
    space_id: UUID
    completion_model_kwargs: ModelKwargs
    logging_enabled: bool | None
    attachments: list[AssistantAttachmentPublic]
    allowed_attachments: FileRestrictions
    groups: list[CollectionPublic]
    websites: list[WebsitePublic]
    integration_knowledge_list: list[IntegrationKnowledgePublic]
    mcp_servers: list[MCPServerPublicDict] = Field(
        default_factory=_empty_mcp_server_public_dict_list
    )
    mcp_tools: list[MCPToolSetting] = Field(
        default_factory=_empty_mcp_tool_setting_list
    )  # Tool-level overrides
    completion_model: Optional[CompletionModelSparse] = None
    published: bool = False
    user: UserSparse
    tools: UseTools
    specialists: list[AssistantSpecialistPublic] = Field(
        default_factory=lambda: list[AssistantSpecialistPublic](),
        description=(
            "Assistants in the same space this one consults before answering. "
            "Consulting needs a model that supports tool calling."
        ),
    )
    type: AssistantType
    model_info: Optional[ModelInfo] = None
    description: Optional[str] = Field(
        default=None,
        description=(
            "A short description of the assistant. It is also the default "
            "description shown to an orchestrating assistant that consults this "
            "one as a specialist, and to a group chat that has it as a member."
        ),
        json_schema_extra={"example": "This is a helpful AI assistant"},
    )
    icon_id: Optional[UUID] = Field(
        default=None,
        description="Icon ID referencing an uploaded icon",
    )
    rerank_model_id: Optional[UUID] = Field(
        default=None,
        description="ID of the rerank model, or None for vector order only",
    )
    insight_enabled: bool = Field(
        description=(
            "Whether insights are enabled for this assistant. If enabled, users with "
            "appropriate permissions can see all sessions for this assistant."
        ),
    )
    inline_file_text: bool = Field(
        description=(
            "Whether attached file text is inlined into the prompt (True) or the file "
            "is surfaced to the model as a signed URL only (False)."
        ),
    )
    knowledge_mode: KnowledgeMode = Field(
        description=(
            "How attached knowledge reaches the model: 'tool' (searchable MCP tool, "
            "called on demand) or 'inject' (retrieved and packed into the prompt on "
            "every turn)."
        ),
    )
    data_retention_days: Optional[int] = Field(
        default=None,
        description="Number of days to retain data for this assistant",
    )
    metadata_json: Optional[dict[str, object]] = Field(
        default=None,
        description="Metadata for the assistant",
    )
    effective_config: Optional[EffectiveConfigPublic] = Field(
        default=None,
        description=(
            "Personal-assistant governance hints. Only populated for personal "
            "default assistants when a tenant policy applies."
        ),
    )
    is_help_assistant: bool = Field(
        default=False,
        description=(
            "True when this assistant currently fills a Help Assistant role "
            "(it has an active row in org_space_assistant_roles). Help "
            "assistants have logging permanently disabled; the edit UI uses "
            "this flag to surface that explanation. Only the single-assistant "
            "GET endpoint computes it; other responses default to False."
        ),
    )


class DefaultAssistant(AssistantPublic):
    completion_model: Optional[CompletionModelSparse] = None
    insight_enabled: bool = False
    inline_file_text: bool = True
    knowledge_mode: KnowledgeMode = KnowledgeMode.INJECT


SessionInDB.model_rebuild()
