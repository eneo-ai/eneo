# Copyright (c) 2025 Sundsvalls Kommun

from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eneo.group_chat.presentation.deprecation import (
    DEPRECATED_JSON_SCHEMA,
    deprecated_description,
)
from eneo.main.models import ModelId
from eneo.mcp_servers.domain.capabilities import (
    CapabilityPurpose,
)
from eneo.questions.question import UseTools
from eneo.skills.domain.skill import SkillActivationEvidence


class _ConversationTarget(BaseModel):
    """Shared targeting fields for chat-style requests.

    Exactly one of `session_id`, `assistant_id`, or `group_chat_id` must be
    present. Centralized here so the validator stays in one place — adding a
    new target type later is a single edit.
    """

    session_id: Optional[UUID] = None
    assistant_id: Optional[UUID] = None
    group_chat_id: Optional[UUID] = Field(
        default=None,
        description=deprecated_description(
            "The group chat to start a new conversation with."
        ),
        json_schema_extra=DEPRECATED_JSON_SCHEMA,
    )

    @model_validator(mode="after")
    def _validate_exactly_one_target(self) -> "_ConversationTarget":
        ids = [
            value
            for value in (self.session_id, self.assistant_id, self.group_chat_id)
            if value is not None
        ]
        if len(ids) == 0:
            raise ValueError(
                "Provide exactly one of session_id, assistant_id, or group_chat_id."
            )
        if len(ids) > 1:
            raise ValueError(
                "Provide exactly one of session_id, assistant_id, or group_chat_id, not multiple."
            )
        return self


# Hard cap on attachments per preflight call. Mirrors a reasonable per-message
# upload limit and bounds the DB lookup + token-counting work a single request
# can trigger. Chat itself is already bounded by file-size limits.
_MAX_FILES_PER_PREFLIGHT = 50


class PreflightAttachment(ModelId):
    """A persistent attachment as the assistant editor is about to save it."""

    inline_text: bool = True


class PreflightRequest(_ConversationTarget):
    """Request shape for /conversations/preflight.

    Inherits the "exactly one target" rule from `_ConversationTarget`. Adds
    its own rule that at least one of `question` or `file_ids` must be
    non-empty, except for a bare assistant target. That empty assistant request
    is useful: it returns the assistant's always-present prompt/attachment
    baseline for a brand-new chat. `assistant_prompt` is an optional config-time
    override for that assistant baseline, used before prompt edits are saved.
    """

    question: str = ""
    file_ids: list[UUID] = Field(default=[], max_length=_MAX_FILES_PER_PREFLIGHT)
    tools: Optional[UseTools] = None
    assistant_prompt: Optional[str] = None
    # Config-time only: the editor's unsaved attachment set with each file's
    # mode, so the meter excludes attachments marked "open with tool" exactly
    # as the send path will. Counted into `file_tokens`.
    attachments: Optional[list[PreflightAttachment]] = Field(
        default=None, max_length=_MAX_FILES_PER_PREFLIGHT
    )

    @model_validator(mode="after")
    def _require_question_or_files(self) -> "PreflightRequest":
        if not self.question and not self.file_ids:
            if self.assistant_id is not None:
                return self
            raise ValueError(
                "Preflight requires at least one of `question` or `file_ids`, "
                "except for assistant baseline requests."
            )
        return self


class PreflightResponse(BaseModel):
    """Estimated token cost the next request will add to the context window.

    Excludes knowledge/RAG chunks and web-search results — those are selected
    at request time. Provider tokenization is authoritative and can differ from
    this local estimate, especially for multimodal inputs. The frontend pairs
    this delta with the persisted history tokens to project total context fill.

    `model_name` and `max_input_tokens` are echoed so a client can compute the
    percentage fill locally without a separate round-trip to fetch model
    metadata.

    `excluded_file_count` is the number of attached files we could not
    tokenise here (images and other binary payloads use provider-specific
    multimodal accounting). Callers should treat the response as a
    conservative lower bound when this is non-zero.
    """

    input_tokens: int
    file_tokens: int
    excluded_file_count: int = 0
    model_name: str
    max_input_tokens: int | None
    # Tokens kept free for the live question; persistent content (prompt +
    # attachments) must fit within max_input_tokens - context_reserve_tokens. Lets
    # a client draw the "won't fit" line without hardcoding the policy.
    context_reserve_tokens: int = 0
    # Persistent baseline for an assistant target: the system prompt and the
    # attachments sent on EVERY question. 0 for session/group-chat targets.
    # Kept separate from input_tokens/file_tokens (the per-message delta) so a
    # caller showing both never double-counts. The config-time meter reads the
    # live per-message file_tokens for accuracy on unsaved edits; these report
    # the always-present baseline for callers that need it (e.g. a turn-1 view).
    assistant_attachment_tokens: int = 0
    prompt_tokens: int = Field(
        default=0,
        description=(
            "Context reserved for the initial system message and Skill tool "
            "definitions. This is the budget the server enforces, so it can sit "
            "above what the provider ends up charging. Includes "
            "skill_context_tokens."
        ),
    )
    # The Skill-owned subset of prompt_tokens, reserved the same way. Callers
    # must not add it to the total a second time.
    skill_context_tokens: int = Field(
        default=0,
        description=(
            "Skill-owned subset of the reserved prompt_tokens. Already "
            "included; do not add it to the preflight total again."
        ),
    )


class ConversationRequest(_ConversationTarget):
    """
    A unified model for asking questions to either assistants or group chats.

    Either session_id, assistant_id, or group_chat_id must be provided.
    If session_id is provided, the conversation will continue with the existing session.

    For group chats:
    - If tools.assistants contains an assistant, that specific assistant will be targeted
      (requires the group chat to have allow_mentions=True).
    - If no assistant is targeted, the most appropriate assistant will be selected.
    """

    question: str
    files: list[ModelId] = Field(default=[])
    stream: bool = False
    tools: Optional[UseTools] = None
    test_draft_specialists: bool = Field(
        default=False,
        description="Start a separate assistant editor conversation including readable drafts.",
    )
    require_tool_approval: bool = False
    flow_draft_editing_allowed: bool | None = Field(
        default=None,
        description=(
            "Set false to withhold flow editing tools for this message, even if "
            "another tab enabled editing. True or omitted follows the saved mode "
            "and permissions. Only applies to a flow authoring chat."
        ),
    )
    flow_sketch_enabled: bool = Field(
        default=False,
        description=(
            "Offer the sketch tool for this message in a flow authoring chat. "
            "Does not change editing permissions."
        ),
    )
    # The client can show a question the assistant asks (the built-in
    # eneo_ask_user tool): the model may end a turn by asking, and the
    # answer comes as the next message. Ignored for group chats and
    # without streaming.
    allow_questions: bool = False
    # MCP servers the user turned off in the composer for this message. Narrows
    # the otherwise-active set (assistant's own servers, or policy-granted ones
    # for a personal assistant); it can never enable a server that isn't active.
    disabled_mcp_server_ids: list[UUID] = Field(default=[])
    disabled_capabilities: list[CapabilityPurpose] = Field(
        default_factory=list[CapabilityPurpose]
    )

    @model_validator(mode="after")
    def _test_starts_with_an_assistant(self) -> "ConversationRequest":
        if self.test_draft_specialists and self.assistant_id is None:
            raise ValueError(
                "A specialist test must start a new assistant conversation."
            )
        return self


class ConversationRenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)

    @model_validator(mode="after")
    def validate_name(self) -> "ConversationRenameRequest":
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("name cannot be empty")
        return self


class ChatTurnDiagnostics(BaseModel):
    """Body-free Skill activation diagnostics for one persisted chat turn."""

    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    message_id: UUID
    skill_activation: SkillActivationEvidence | None


class RecentConversationPartner(BaseModel):
    """The assistant or group chat a recent conversation is held with."""

    type: Literal["assistant", "default-assistant", "group-chat"] = Field(
        description=(
            "`default-assistant` is the space's own assistant; in the personal "
            "space that is the personal chat."
        )
    )
    id: UUID
    name: str


class RecentConversationSpace(BaseModel):
    """The space the conversation's assistant or group chat belongs to."""

    id: UUID
    name: str
    personal: bool
    organization: bool


class RecentConversation(BaseModel):
    """One of the caller's own conversations, with what it takes to show and open it."""

    id: UUID = Field(description="The conversation (session) id.")
    name: str
    created_at: datetime
    last_activity_at: datetime = Field(
        description=(
            "When the latest question was asked; the creation time for a "
            "conversation without questions."
        )
    )
    partner: RecentConversationPartner
    space: RecentConversationSpace
