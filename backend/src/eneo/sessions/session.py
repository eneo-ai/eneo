from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from eneo.ai_models.completion_models.completion_model import CompletionModelPublic
from eneo.files.file_models import FilePublic
from eneo.info_blobs.info_blob import InfoBlobAskAssistantPublic
from eneo.main.models import DateTimeModelMixin, InDB
from eneo.questions.question import (
    ConsultationInfo,
    McpToolReferencePublic,
    Message,
    Question,
    ToolCallInfo,
    UseTools,
)
from eneo.widgets.domain.specialist_answer import WidgetSpecialistAnswer

if TYPE_CHECKING:
    from eneo.assistants.api.assistant_models import AssistantSparse


class SessionFeedback(BaseModel):
    value: Literal[-1, 1]
    text: Optional[str] = None


class SessionBase(BaseModel):
    name: str


class SessionAdd(SessionBase):
    test_draft_specialists: bool = False
    # A session belongs to one principal: a person (user_id), a service
    # principal (service_principal_id) or a widget visitor. api_key_id is the
    # key that started a service principal's session, not its owner.
    user_id: Optional[UUID] = None
    service_principal_id: Optional[UUID] = None
    api_key_id: Optional[UUID] = None
    # Capture the original retention limit when creating a widget conversation.
    widget_retention_days: Optional[int] = None
    # Widget visitors own sessions by widget + pseudonymous visitor id.
    widget_id: Optional[UUID] = None
    visitor_id: Optional[UUID] = None
    assistant_id: Optional[UUID] = None
    group_chat_id: Optional[UUID] = None


class SessionUpdate(SessionBase):
    id: UUID


class SessionInDB(SessionBase, InDB):
    test_draft_specialists: bool = False
    user_id: Optional[UUID] = None
    service_principal_id: Optional[UUID] = None
    api_key_id: Optional[UUID] = None
    widget_id: Optional[UUID] = None
    visitor_id: Optional[UUID] = None
    feedback_value: Optional[Literal[-1, 1]] = None
    feedback_text: Optional[str] = None
    # Read with the row, before its turns: see Sessions.history_revision.
    history_revision: int = 0

    questions: list[Question] = []
    assistant: Optional["AssistantSparse"] = None
    group_chat_id: Optional[UUID] = None


class SessionUpdateRequest(SessionBase):
    id: UUID


class SessionMetadataPublic(SessionUpdateRequest, DateTimeModelMixin):
    pass


class SessionPublic(SessionMetadataPublic):
    test_draft_specialists: bool = False
    messages: list[Message]
    feedback: Optional[SessionFeedback] = None


class SessionId(SessionUpdateRequest, DateTimeModelMixin):
    pass


class GroupChatInfo(BaseModel):
    """Information about the group chat related to this response"""

    id: UUID
    allow_mentions: bool
    show_response_label: bool


class AskChatResponse(BaseModel):
    id: Optional[UUID] = None
    # The protocol helper has always passed these along with the computed
    # pricing-gated completion model, but Pydantic silently dropped them while
    # they were undeclared. Declared so streamed first chunks carry the same
    # persisted identity a conversation reload provides.
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    completion_model: Optional[CompletionModelPublic] = None
    session_id: UUID
    question: str
    answer: str
    files: list[FilePublic]
    generated_files: list[FilePublic]
    references: list[InfoBlobAskAssistantPublic]
    tools: UseTools
    consultations: list[ConsultationInfo] = Field(
        default_factory=list[ConsultationInfo]
    )
    widget_specialist_answers: list[WidgetSpecialistAnswer] = Field(
        default_factory=list[WidgetSpecialistAnswer]
    )
    mcp_tool_references: list[McpToolReferencePublic] = []


class AskResponse(AskChatResponse):
    model: Optional[CompletionModelPublic] = None


class SessionResponse(BaseModel):
    sessions: list[SessionId]


# Server Sent Event Response Types


class EneoEventType(str, Enum):
    TOOL_CALL = "tool_call"
    TOOL_APPROVAL_REQUIRED = "tool_approval_required"
    TOOL_APPROVAL_TIMEOUT = "tool_approval_timeout"
    TOKEN_USAGE = "token_usage"
    CONSULTATION = "consultation"


class SSEBase(BaseModel):
    session_id: UUID


class SSEText(SSEBase):
    answer: str
    references: list[InfoBlobAskAssistantPublic]


class SSEReasoning(SSEBase):
    """Event carrying a chunk of the model's reasoning/thinking text."""

    reasoning: str


class SSEFiles(SSEBase):
    generated_files: list[FilePublic]
    # The tool call that produced the file, when one did; history carries the
    # same link as `generated_file_ids` on the tool call.
    tool_call_id: Optional[str] = None


class SSEWidgetSpecialistAnswer(SSEBase):
    eneo_event_type: Literal["widget_specialist_answer"] = "widget_specialist_answer"
    widget_specialist_answers: list[WidgetSpecialistAnswer]


class SSEConsultation(SSEBase):
    eneo_event_type: EneoEventType = EneoEventType.CONSULTATION
    consultations: list[ConsultationInfo]


class SSEToolCall(SSEBase):
    """Event emitted when MCP tools are being executed."""

    eneo_event_type: EneoEventType = EneoEventType.TOOL_CALL
    tools: list[ToolCallInfo]
    mcp_tool_references: list[McpToolReferencePublic] = []


class SSEToolCallDelta(SSEBase):
    """The next piece of a pending tool call's arguments, as raw JSON text.

    Sent while the model writes the call, so a client can show what it will
    do (the text of a document) before it runs. Signed reference tokens are
    redacted. The complete arguments follow in the call's `tool_call` event.
    """

    tool_call_id: str
    arguments_delta: str


class ToolCallResultPublic(BaseModel):
    """Lazy-loaded payload for a single tool call's upstream response.

    Keeping this out of the streaming hot path lets the SSE payload stay small
    even when a tool returns several KB of text.
    """

    tool_call_id: str
    result: Optional[str] = None
    mcp_tool_name: Optional[str] = None
    # What an MCP App view renders: the result's `structuredContent` (kept
    # only for calls that have a view) and whether the tool reported an error.
    structured_content: Optional[dict[str, Any]] = None
    is_error: bool = False


class DocumentExportRequest(BaseModel):
    """A Markdown document of the conversation, asked for in another format."""

    format: Literal["docx", "pdf"] = Field(description="The format to export to.")


# The most a document tool can be configured to accept (its max_content_chars
# ceiling), so a saved version is never longer than the tool could write.
MAX_DOCUMENT_VERSION_CHARS = 1_000_000


class DocumentVersionCreate(BaseModel):
    """A reader's edited Markdown of a conversation document, saved as its next version."""

    content: str = Field(
        min_length=1,
        max_length=MAX_DOCUMENT_VERSION_CHARS,
        description="The whole document as Markdown, as the reader left it.",
    )


class ViewToolCallRequest(BaseModel):
    """A tool call made by the interactive view (MCP App) of an earlier call."""

    view_id: UUID = Field(description="The view shown for the tool call.")
    name: str = Field(
        min_length=1,
        max_length=256,
        description="The tool to call, by its name on the view's own server.",
    )
    arguments: dict[str, Any] = Field(default_factory=dict)


class ViewToolCallText(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ViewToolCallResultPublic(BaseModel):
    """The tool's result, for the view that asked."""

    content: list[ViewToolCallText] = []
    structured_content: Optional[dict[str, Any]] = None
    is_error: bool = False


class SSEToolApprovalRequired(SSEBase):
    """Event emitted when MCP tools require user approval before execution."""

    eneo_event_type: EneoEventType = EneoEventType.TOOL_APPROVAL_REQUIRED
    approval_id: str  # UUID to correlate approval response
    tools: list[ToolCallInfo]  # Tools pending approval


class SSEToolApprovalTimeout(SSEBase):
    """Event emitted when tool approval timed out."""

    eneo_event_type: EneoEventType = EneoEventType.TOOL_APPROVAL_TIMEOUT
    approval_id: str
    tools: list[ToolCallInfo]


class TokenUsageEvent(BaseModel):
    prompt_tokens: int = Field(
        description=(
            "Cumulative prompt tokens across every provider request in this "
            "logical turn. Use context_prompt_tokens for context-window headroom."
        )
    )
    completion_tokens: int = Field(
        description=(
            "Cumulative completion tokens across every provider response in this "
            "logical turn. Use context_completion_tokens for context-window headroom."
        )
    )
    turn_tokens: int = Field(
        description="Cumulative prompt_tokens plus completion_tokens for this turn."
    )
    context_prompt_tokens: int = Field(
        description="Prompt tokens for the final provider request only."
    )
    context_completion_tokens: int = Field(
        description="Completion tokens for the final provider response only."
    )
    skill_context_tokens: int = Field(
        description=(
            "Model-aware Skill-owned subset of context_prompt_tokens. Already "
            "included; do not add it to context usage again."
        )
    )


class SSETokenUsage(SSEBase):
    eneo_event_type: EneoEventType = EneoEventType.TOKEN_USAGE
    usage: TokenUsageEvent


class SSEFirstChunk(AskChatResponse):
    pass


class SSEError(SSEBase):
    error: str
    error_code: Optional[int] = None
    # Why the answer failed, e.g. ``provider_unreachable``; the same reason
    # codes an HTTP error carries in ``code``.
    code: Optional[str] = None


class ToolApprovalResponse(BaseModel):
    status: str
    approval_id: str
    decisions_received: int
    decisions_remaining: int
    unrecognized_tool_call_ids: list[str] = []


# Add the SSE models here in order to include them in the openapi schema
SSE_MODELS = [
    SSEConsultation,
    SSEWidgetSpecialistAnswer,
    SSEText,
    SSEReasoning,
    SSEToolCall,
    SSEToolCallDelta,
    SSEToolApprovalRequired,
    SSEToolApprovalTimeout,
    SSETokenUsage,
    SSEFiles,
    SSEFirstChunk,
    SSEError,
]

# Add standalone enums that need to be included in the openapi schema
SSE_ENUMS = [EneoEventType]
