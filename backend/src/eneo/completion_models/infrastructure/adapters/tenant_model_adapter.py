"""Minimal adapter for tenant models using LiteLLM."""

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Sequence, Sized
from contextlib import aclosing, nullcontext
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncGenerator,
    AsyncIterator,
    Literal,
    NoReturn,
    Optional,
    Protocol,
    TypeAlias,
    TypedDict,
    TypeVar,
    cast,
)
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from typing_extensions import override

from eneo.ai_models.completion_models.completion_model import (
    UNKNOWN_FINISH_REASON,
    Completion,
    GeneratedFile,
    McpToolReference,
    ModelKwargs,
    ResponseType,
    TokenUsage,
    ToolCallMetadata,
    function_definition_to_tool,
)
from eneo.assistants.delegation import (
    CONSULT_ASSISTANT_TOOL,
    AssistantDelegation,
    current_assistant_delegation,
)
from eneo.authentication.signed_urls import redact_reference_tokens_in_json
from eneo.completion_models.domain.execution_budget import (
    ExecutionLimitReached,
    current_execution_budget,
)
from eneo.completion_models.domain.model_capacity import (
    ModelCapacity,
    ModelCapacityNoFit,
    UnknownModelCapacityError,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    resolve_supported_model_kwargs,
)
from eneo.completion_models.domain.request_preflight import (
    DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS,
    CompletionOutputCapacityError,
    CompletionRequestPackage,
)
from eneo.completion_models.domain.skill_activation import (
    SKILL_ACTIVATION_TOOL_NAME,
    InvalidSkillToolCallError,
    ProviderToolCall,
    SkillActivationRuntime,
    SkillPromptOwnershipError,
    SkillToolCallApplication,
)
from eneo.completion_models.domain.user_questions import (
    ASK_USER_TOOL_NAME,
    QUESTION_TOOL_NAME,
    QUESTIONS_SERVER_NAME,
    InvalidQuestionError,
    asked_question_result,
    parse_asked_question,
    pending_question_result,
    refused_question_result,
)
from eneo.completion_models.infrastructure.adapters.base_adapter import (
    CompletionModelAdapter,
    ProviderInput,
)
from eneo.completion_models.infrastructure.context_builder import (
    MIN_PERCENTAGE_KNOWLEDGE,
    ContextWindowExceededError,
)
from eneo.completion_models.infrastructure.message_payload import (
    TurnToolCallIds,
    build_content,
    build_turn_messages,
)
from eneo.completion_models.infrastructure.provider_response_ids import (
    extract_provider_response_id,
)
from eneo.completion_models.infrastructure.static_prompts import (
    MCP_TOOL_REFERENCES_INSTRUCTION,
)
from eneo.completion_models.infrastructure.stream_collector import (
    ProviderJsonWhitespaceAbort,
    ProviderStreamCollector,
    ProviderStreamError,
    native_json_request,
)
from eneo.completion_models.infrastructure.tenant_model_capabilities import (
    StructuredOutputCapabilityDecision,
    normalize_reasoning_effort,
    resolve_structured_output_capability,
)
from eneo.completion_models.infrastructure.tenant_model_capabilities import (
    get_supported_openai_params as get_model_supported_openai_params,
)
from eneo.files.model_file_references import file_handle
from eneo.flows.runtime.step_deadline import (
    StepDeadlineExceeded,
    settle_provider_request,
)
from eneo.logging.logging import LoggingDetails
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    APIKeyNotConfiguredException,
    OpenAIException,
    ProviderCapabilityRejectedException,
    ProviderRejectedRequestException,
    TypedIOValidationException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.main.stream_lifecycle import close_provider_stream
from eneo.model_providers.domain.provider_call_observer import (
    CompletionCallResultFacts,
    ProviderCallObserver,
    ProviderCallObserverError,
    ProviderCallReason,
    build_provider_call_request_facts,
)
from eneo.model_providers.infrastructure import litellm_transport
from eneo.model_providers.infrastructure.litellm_provider import (
    build_litellm_provider_kwargs,
)
from eneo.model_providers.infrastructure.outbound_headers_runtime import (
    ProviderOutboundHeaders,
    apply_outbound_headers,
    mask_outbound_headers,
)
from eneo.model_providers.infrastructure.tenant_model_credential_resolver import (
    TenantModelCredentialResolver,
)
from eneo.observability.error_log import log_error
from eneo.tokens.token_utils import (
    count_tokens,
    measure_provider_input_reserve,
    measure_provider_input_tokens,
)
from eneo.widgets.application.widget_question_tokens import (
    current_widget_question_tokens,
    finish_widget_model_call,
)

logger = get_logger(__name__)


# Regex to match Qwen3 thinking blocks: <think>...</think>
THINKING_BLOCK_PATTERN = re.compile(r"<think>.*?</think>\s*", re.DOTALL)
_LOGGED_PARAM_MAX_CHARS = 200

# Stands in for an MCP ``image`` content block in the model-facing and
# persisted tool-result text; the bytes themselves become a generated file.
MCP_IMAGE_PLACEHOLDER_TEMPLATE = (
    "[Image {index} ({mime_type}) was generated and is shown to the user.]"
)
# The same for a generated document or spreadsheet (an admitted binary
# resource); the user opens or downloads it from the answer.
MCP_FILE_PLACEHOLDER_TEMPLATE = (
    "[File {index} ({filename}) was created and is shown to the user with your answer.]"
)

# Markdown image token: ![alt](url "optional title"). Captures the url only.
_MARKDOWN_IMAGE_PATTERN = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?[^)]*\)")


def _canonical_resource_key(uri: str) -> str:
    """Signature-independent identity for an MCP resource URL.

    Signed URLs for the same object differ only in the query (HMAC/expiry) and
    sometimes the fragment, so dedup must ignore those; identity lives in
    scheme+host+path. The path extension is deliberately preserved: crawl-origin
    images distinguish themselves by extension (``a.png`` vs ``a.jpg`` are
    different assets), and for uploaded-doc images the inline and resource_link
    surfaces carry the same path verbatim, so query-stripping alone collapses
    them. For opaque uris (custom scheme, no host) the whole string is the key.
    """
    if not uri:
        return ""
    parts = urlsplit(uri)
    if not parts.scheme or not parts.netloc:
        return uri.strip()
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))


def _inline_image_keys(text: str) -> set[str]:
    """Canonical keys of every Markdown image already embedded in ``text``."""
    if not text:
        return set()
    return {
        _canonical_resource_key(m.group(1))
        for m in _MARKDOWN_IMAGE_PATTERN.finditer(text)
    }


def _mint_ref_id(existing_prefixes: set[str]) -> uuid.UUID:
    """Mint a UUID whose 8-char hex prefix is unique within this Message.

    ``existing_prefixes`` is mutated in place so frontend prefix lookup stays
    unambiguous across multi-tool-call turns.
    """
    ref_id = uuid.uuid4()
    attempt = 0
    while str(ref_id)[:8] in existing_prefixes and attempt < 8:
        ref_id = uuid.uuid4()
        attempt += 1
    existing_prefixes.add(str(ref_id)[:8])
    return ref_id


def _upload_free_reference_ids(
    proxy: "MCPProxySession | None", references: Sequence[McpToolReference] = ()
) -> tuple[uuid.UUID, ...] | None:
    if proxy is not None and proxy.tool_context_without_uploads:
        return tuple(reference.id for reference in references)
    return None


def _build_tool_result_with_references(
    content_list: list[dict[str, Any]],
    tool_call_id: Optional[str],
    mcp_tool_name: Optional[str],
    existing_prefixes: set[str],
) -> tuple[str, str, list[McpToolReference], list[GeneratedFile]]:
    """Build LLM-facing and user-facing tool result texts; capture resource refs.

    Two texts are produced because they serve different audiences:

    - ``llm_text`` (forwarded to the LLM): upstream text blocks, then each
      resource rendered as a self-describing, triple-quoted block whose
      attribution rides in the server-provided ``resource.text``. Eneo prepends
      only an 8-char ``source_id`` line so the model can cite, mirroring the
      knowledge-base source format in ``context_builder``. ``_meta`` is not
      forwarded: per MCP it is implementation metadata, not model-facing.
    - ``display_text`` (persisted on ``ToolCallInfo.result`` for raw-result
      API consumers): upstream text blocks plus each resource's own text,
      exactly what a vanilla MCP client would render. No source_id markers.

    Resource blocks are captured as ``McpToolReference`` rows for separate
    persistence (the structured channel the frontend renders, where ``uri`` and
    ``meta`` live). ``existing_prefixes`` is mutated in place so multi-tool-call
    turns don't mint colliding 8-char prefixes.

    Image ``resource_link`` blocks (MCP spec, 2025-11-25) are also captured as
    rows, but display-only: no text, no source_id, absent from ``llm_text``.
    They are audience-gated (``user`` or unstated) and de-duplicated against
    inline Markdown images by signature-independent URL identity, so a server
    that emits both an inline ``![](url)`` and a ``resource_link`` for the same
    object renders it once (inline wins).

    ``image`` blocks (base64 bytes) and ``file`` blocks (binary resources the
    proxy admitted from a document or spreadsheet provider) become
    ``GeneratedFile`` values that the ask path persists as generated files.
    The base64 never reaches the model or the persisted result text; both see
    a short placeholder instead.
    """
    text_parts: list[str] = []
    resource_texts: list[str] = []
    llm_blocks: list[str] = []
    refs: list[McpToolReference] = []
    images: list[GeneratedFile] = []
    # Placeholders number images and documents separately ("Image N",
    # "File N"); replay appends reference urls in the same numbering.
    pictures = 0
    documents = 0

    # Inline Markdown wins. Collect every image url already embedded in any
    # text/resource block so a resource_link for the same object is suppressed
    # (a host that renders both surfaces would otherwise show it twice).
    inline_image_keys: set[str] = set()
    for ci in content_list:
        if ci.get("type") in ("text", "resource"):
            inline_image_keys |= _inline_image_keys(ci.get("text") or "")
    seen_link_keys: set[str] = set()

    for ci in content_list:
        block_type = ci.get("type")
        if block_type == "text":
            text_parts.append(ci.get("text") or "")
        elif block_type == "resource":
            uri = ci.get("uri") or ""
            if not uri:
                # Resource without a URI has nothing to cite. Skip.
                continue
            ref_id = _mint_ref_id(existing_prefixes)
            prefix = str(ref_id)[:8]
            resource_text = ci.get("text") or ""
            refs.append(
                McpToolReference(
                    id=ref_id,
                    tool_call_id=tool_call_id,
                    mcp_tool_name=mcp_tool_name,
                    uri=uri,
                    mime_type=ci.get("mime_type"),
                    content=ci.get("text"),
                    meta=ci.get("meta") or {},
                    order=len(refs),
                )
            )
            resource_texts.append(resource_text)
            llm_blocks.append(f'"""source_id: {prefix}\n{resource_text}"""')
        elif block_type == "image":
            raw = ci.get("data") or ""
            mime_type = ci.get("mime_type") or "image/png"
            try:
                data = base64.b64decode(raw, validate=True)
            except (binascii.Error, ValueError):
                continue
            if not data:
                continue
            images.append(
                GeneratedFile(
                    data=data,
                    mime_type=mime_type,
                    tool_call_id=tool_call_id,
                    mcp_tool_name=mcp_tool_name,
                )
            )
            pictures += 1
            text_parts.append(
                MCP_IMAGE_PLACEHOLDER_TEMPLATE.format(
                    index=pictures, mime_type=mime_type
                )
            )
        elif block_type == "file":
            try:
                data = base64.b64decode(ci.get("data") or "", validate=True)
            except (binascii.Error, ValueError):
                continue
            if not data:
                continue
            filename = ci.get("filename") or "document"
            images.append(
                GeneratedFile(
                    data=data,
                    mime_type=ci.get("mime_type") or "application/octet-stream",
                    tool_call_id=tool_call_id,
                    mcp_tool_name=mcp_tool_name,
                    filename=filename,
                )
            )
            documents += 1
            text_parts.append(
                MCP_FILE_PLACEHOLDER_TEMPLATE.format(index=documents, filename=filename)
            )
        elif block_type == "resource_link":
            # Typed image block (MCP spec, 2025-11-25). Display-only: it carries
            # no citable text, so it rides the structured channel (the
            # McpToolReference row the frontend renders as a thumbnail) and is
            # not added to the LLM-facing text.
            uri = ci.get("uri") or ""
            mime = ci.get("mime_type") or ""
            if not uri or not mime.startswith("image/"):
                # Scope: only image resource_links get a display surface today.
                continue
            audience = ci.get("audience")
            if audience is not None and "user" not in audience:
                # Marked for the model only; not a user-facing figure.
                # Absent audience == default == render.
                continue
            key = _canonical_resource_key(uri)
            if key in inline_image_keys or key in seen_link_keys:
                # Inline Markdown already renders this image (inline wins), or a
                # prior resource_link covered it. Suppress to avoid double-render.
                continue
            seen_link_keys.add(key)
            refs.append(
                McpToolReference(
                    id=_mint_ref_id(existing_prefixes),
                    tool_call_id=tool_call_id,
                    mcp_tool_name=mcp_tool_name,
                    uri=uri,
                    mime_type=ci.get("mime_type"),
                    content=None,
                    meta=ci.get("meta") or {},
                    order=len(refs),
                )
            )

    upstream_text = "".join(text_parts)
    if not refs:
        return upstream_text, upstream_text, refs, images

    display_text = "\n\n".join(
        seg.strip() for seg in (upstream_text, *resource_texts) if seg.strip()
    )
    llm_segments = [seg for seg in (upstream_text, *llm_blocks) if seg]
    llm_text = "\n".join(llm_segments) + "\n\n" + MCP_TOOL_REFERENCES_INSTRUCTION
    return llm_text, display_text, refs, images


class _GeneratedFileChunks:
    """The FILES chunks of one tool result, and the reference lines they earn.

    The consumer saves each file when its chunk is yielded and the service
    then sets ``reference_url`` on that same chunk. Lines follow the result's
    "[Image N ...]" and "[File N ...]" placeholders, like history replay.
    """

    def __init__(self, files: list[GeneratedFile]) -> None:
        self.chunks = [
            Completion(response_type=ResponseType.FILES, image=file) for file in files
        ]

    def append_references(self, text: str) -> str:
        lines: list[str] = []
        pictures = documents = 0
        for chunk in self.chunks:
            assert chunk.image is not None
            if chunk.image.filename is None:
                pictures += 1
                label = f"Image {pictures}"
            else:
                documents += 1
                label = f"File {documents}"
            if chunk.reference_url and chunk.generated_file is not None:
                lines.append(
                    f"File reference for {label}: {file_handle(chunk.generated_file.id)}"
                )
        return "\n".join([text, *lines]) if text else "\n".join(lines)


class _ArgumentDeltas:
    """The argument text of pending tool calls, handed out in pieces.

    A client shows what a call still being written will do (the text of a
    document) from these pieces. Each piece is cut from the redacted text so
    far, so a signed reference token is never sent. A call whose redacted
    text stops extending what was already sent gets no further pieces.
    """

    # Smaller pieces wait for more text: one event per provider token would
    # rescan a long document's arguments thousands of times.
    _MIN_PIECE = 32

    def __init__(self) -> None:
        self._sent: dict[int, str] = {}
        self._seen: dict[int, int] = {}
        self._stopped: set[int] = set()

    def next(self, index: int, arguments: str, *, flush: bool = False) -> str | None:
        """The text of call ``index`` not yet handed out, or None to wait."""
        if index in self._stopped:
            return None
        unseen = len(arguments) - self._seen.get(index, 0)
        if unseen <= 0 or (unseen < self._MIN_PIECE and not flush):
            return None
        self._seen[index] = len(arguments)
        sent = self._sent.get(index, "")
        redacted = redact_reference_tokens_in_json(arguments)
        if not redacted.startswith(sent):
            self._stopped.add(index)
            return None
        self._sent[index] = redacted
        return redacted[len(sent) :] or None


async def _has_app_view(mcp_proxy: Any, prefixed_tool_name: str) -> bool:
    """Whether the tool has an approved MCP App view.

    A call's `structuredContent` is kept for such a tool (its view renders
    from it) and for a tool of one of Eneo's own servers (a flow run's id,
    which the flow chat shows as a run card); it is dropped for other tools.

    Stub proxies without ``approved_app_view`` and every lookup failure read
    as no view.
    """
    lookup = getattr(mcp_proxy, "approved_app_view", None)
    if lookup is None:
        return False
    try:
        return await lookup(prefixed_tool_name) is not None
    except Exception:
        logger.warning("Failed to resolve MCP app view for %s", prefixed_tool_name)
        return False


class _LiteLLMUsageDetails(Protocol):
    reasoning_tokens: int | None


class _LiteLLMUsage(Protocol):
    prompt_tokens: int | None
    completion_tokens: int | None
    completion_tokens_details: _LiteLLMUsageDetails | None


class _LiteLLMFunction(Protocol):
    name: str
    arguments: str


class _LiteLLMToolCall(Protocol):
    id: str
    function: _LiteLLMFunction


class _LiteLLMMessage(Protocol):
    content: str | None
    reasoning_content: str | None
    tool_calls: list[_LiteLLMToolCall] | None


class _LiteLLMChoice(Protocol):
    message: _LiteLLMMessage
    finish_reason: str | None


class _LiteLLMStreamFunction(Protocol):
    name: str | None
    arguments: str | None


class _LiteLLMStreamToolCall(Protocol):
    index: int
    id: str | None
    function: _LiteLLMStreamFunction | None


class _LiteLLMDelta(Protocol):
    content: str | None
    reasoning_content: str | None
    tool_calls: list[_LiteLLMStreamToolCall] | None


class _LiteLLMStreamChoice(Protocol):
    delta: _LiteLLMDelta
    finish_reason: str | None


class _LiteLLMResponse(Protocol):
    usage: _LiteLLMUsage | None
    choices: list[_LiteLLMChoice]


class _LiteLLMStreamChunk(Protocol):
    usage: _LiteLLMUsage | None
    choices: list[_LiteLLMStreamChoice]


class _LiteLLMHasUsage(Protocol):
    usage: _LiteLLMUsage | None


class _AccumulatedToolFunction(TypedDict):
    name: str
    arguments: str


class _AccumulatedToolCall(TypedDict):
    id: str | None
    type: Literal["function"]
    function: _AccumulatedToolFunction


# A streamed call beside its own parsed metadata. A provider can reuse a call
# id within a round, so a round carries these pairs rather than looking a
# call's metadata up by its id.
_RoundCall: TypeAlias = tuple[_AccumulatedToolCall, ToolCallMetadata]

_Call = TypeVar("_Call")

# A round's tool replies, keyed by the call object each answers (``id(call)``)
# rather than its provider id, which can be reused. They are sent in the order
# of the calls once every call has its outcome.
_Replies: TypeAlias = dict[int, dict[str, Any]]


@dataclass
class PreparedModelStream:
    stream: AsyncIterator[_LiteLLMStreamChunk]
    messages: list[dict[str, Any]]
    kwargs: dict[str, Any]
    mcp_proxy: "MCPProxySession | None"
    has_tools: bool
    skill_runtime: SkillActivationRuntime | None = None
    delegation: AssistantDelegation | None = None
    # Eneo built-in tools (web search, etc.) kept so iterate_stream can
    # re-merge with refreshed MCP tools after a tools/list_changed without
    # recomputing the built-ins.
    eneo_tools: list[dict[str, Any]] = field(
        default_factory=lambda: cast("list[dict[str, Any]]", [])
    )


def _get_supported_openai_params(model: str) -> list[str] | None:
    supported = get_model_supported_openai_params(model=model)
    return list(supported) if supported is not None else None


async def _acompletion_call(**kwargs: Any) -> Any:
    from eneo.assistants.delegation import authorize_current_execution
    from eneo.completion_models.domain.execution_budget import (
        current_execution_budget,
    )

    budget = current_execution_budget()
    input_bytes = 0
    if budget is not None:
        budget.check_active()
        await authorize_current_execution()
        payload = json.dumps(
            {"messages": kwargs.get("messages"), "tools": kwargs.get("tools")},
            ensure_ascii=False,
        )
        input_bytes = len(payload.encode("utf-8"))
    kwargs.setdefault("timeout", get_settings().completion_request_timeout_seconds)
    question = current_widget_question_tokens()
    # A standalone assistant and a widget activated before packages keep their
    # existing provider settings. Only an orchestrated widget turn has both scopes.
    if question is None or budget is None:
        if budget is not None:
            budget.reserve_model_request(input_bytes)
        return await litellm_transport.acompletion(**kwargs)

    prompt = measure_provider_input_tokens(
        kwargs["messages"], kwargs.get("tools") or [], kwargs["model"]
    ).tokens
    output_param = (
        "max_completion_tokens"
        if kwargs.get("max_completion_tokens") is not None
        else "max_tokens"
    )
    maximum = kwargs.get(output_param) or 4096
    call = question.admit(prompt, maximum, budget=budget, input_bytes=input_bytes)
    kwargs[output_param] = call.output_tokens
    # Each retry must pass admission. The selected output limit must reach the provider.
    kwargs["num_retries"] = 0
    kwargs["allowed_openai_params"] = [
        *(kwargs.get("allowed_openai_params") or []),
        output_param,
    ]
    response = await litellm_transport.acompletion(**kwargs)
    call.response = response
    return response


async def _settled_provider_stream(
    stream: AsyncIterator[_LiteLLMStreamChunk],
) -> AsyncIterator[_LiteLLMStreamChunk]:
    try:
        async for chunk in stream:
            yield chunk
    except (asyncio.CancelledError, GeneratorExit, Exception):
        settle_provider_request(known=False)
        raise
    else:
        settle_provider_request(known=True)


def _tool_request_message(
    calls: tuple[ProviderToolCall, ...], content: str | None
) -> dict[str, object]:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call.call_id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in calls
        ],
    }


def _is_provider_unavailable_error(exc: BaseException) -> bool:
    return litellm_transport.is_provider_unavailable_error(exc)


@dataclass(frozen=True)
class _InternalToolRound:
    """What a tool round leaves after the calls Eneo answers itself."""

    activation: SkillToolCallApplication | None
    # The calls for the MCP servers; empty when the round ends the turn or
    # the model must read a refusal first.
    tool_calls: "list[_AccumulatedToolCall]"
    metadata: list[ToolCallMetadata]
    # The model asked the person a question: the turn ends here.
    ends_turn: bool


@dataclass(frozen=True)
class _UserQuestionRound:
    """A tool round in which the model asked the person a question."""

    # Whether a question is shown: the turn ends with it.
    asked: bool
    metadata: list[ToolCallMetadata]


def _tool_metadata_arguments(tool: ToolCallMetadata) -> dict[str, Any] | None:
    return cast(dict[str, Any] | None, cast(Any, tool).arguments)


# The id prefix of the steps that show the always-active Skills of a turn.
_ALWAYS_ACTIVE_SKILL_STEP_PREFIX = "skill-always-"


# The tool result of a call that needs the person's confirmation in a turn
# that cannot ask for it: a request without a stream, a group chat, a widget
# visitor or a service key. The call is not run.
CONFIRMATION_UNAVAILABLE_RESULT: dict[str, Any] = {
    "denied": True,
    "reason": "confirmation_unavailable",
    "message": (
        "This action needs the person's confirmation, and this request cannot "
        "ask for it, so it was not done. Tell the person to do it themselves "
        "from the page where it is managed."
    ),
}


# The tool result of a call withheld because the provider gave its call id to
# several calls of one round and a call under that id needs the person's
# decision (_split_withheld_calls). The call is not run.
SHARED_CALL_ID_RESULT: dict[str, Any] = {
    "denied": True,
    "reason": "shared_call_id",
    "message": (
        "This call shared its call id with other calls in the same response, "
        "and a call under that id needs the person's decision, which names a "
        "call only by its id. So none of the calls under that id were done. "
        "Request them again as separate calls if they are still needed."
    ),
}


# What the model is told when the person was asked to confirm a call and it
# did not run: they declined it, or the confirmation timed out unanswered.
CONFIRMATION_DECLINED_MESSAGE = (
    "The person declined this action in the chat, so it was not done. Do not "
    "repeat it unless they ask for it again."
)
CONFIRMATION_TIMEOUT_MESSAGE = (
    "The person did not answer the confirmation in time, so this action was "
    "not done. Do not repeat it unless they ask for it again."
)


def _denial_payload(
    *, unasked: bool, confirmation: bool, timed_out: bool
) -> dict[str, Any]:
    """The tool result of a call that did not run. A call that needed the
    person's confirmation says who said no, so the model does not report the
    refusal as the tool's own: nobody could be asked (``unasked``), or the
    person declined or did not answer in time."""
    if unasked:
        return dict(CONFIRMATION_UNAVAILABLE_RESULT)
    if confirmation:
        return {
            "denied": True,
            "message": (
                CONFIRMATION_TIMEOUT_MESSAGE
                if timed_out
                else CONFIRMATION_DECLINED_MESSAGE
            ),
        }
    return {"denied": True}


def _needs_decision(
    mcp_proxy: "MCPProxySession",
    tool_metadata: ToolCallMetadata,
    *,
    require_tool_approval: bool,
) -> bool:
    """Whether a call waits for the person's decision.

    Tools of Eneo's own loopback servers (knowledge, files, built-in
    providers) are core capabilities and run unasked, unless the tool
    requires confirmation: such a call always waits for the person's
    decision. External MCP servers are asked about only when the request
    requires approval, even when both kinds are called in one round.
    Internal is a property of the server entity, not of its name, so an
    external server named like an internal one still goes through approval.
    """
    name = tool_metadata.mcp_tool_name
    if name is not None and mcp_proxy.requires_confirmation(name):
        return True
    return require_tool_approval and (
        name is None or not mcp_proxy.is_internal_tool(name)
    )


def _approval_round(
    mcp_proxy: "MCPProxySession",
    tool_metadata: list[ToolCallMetadata],
    *,
    require_tool_approval: bool,
) -> tuple[set[str], set[str], list[ToolCallMetadata]]:
    """Who decides each call of one tool round: the ids of the calls that run
    without asking, the ids of the calls that need the person's
    confirmation, and the calls to ask the person about (_needs_decision).

    Each call is classified on its own, but the ids returned stand for
    calls: after _split_withheld_calls, a call that needs a decision has its
    own id.
    """
    to_ask = [
        tm
        for tm in tool_metadata
        if _needs_decision(mcp_proxy, tm, require_tool_approval=require_tool_approval)
    ]
    confirmation = {
        tm.tool_call_id
        for tm in to_ask
        if tm.tool_call_id is not None
        and tm.mcp_tool_name is not None
        and mcp_proxy.requires_confirmation(tm.mcp_tool_name)
    }
    asked = {tm.tool_call_id for tm in to_ask}
    unasked = {
        tm.tool_call_id
        for tm in tool_metadata
        if tm.tool_call_id is not None and tm.tool_call_id not in asked
    }
    return unasked, confirmation, to_ask


def _split_withheld_calls(
    mcp_proxy: "MCPProxySession",
    calls: Sequence[_Call],
    *,
    tool_call: Callable[[_Call], tuple[str, dict[str, Any] | None]],
    call_id: Callable[[_Call], str | None],
    needs_decision: Callable[[_Call], bool],
) -> tuple[list[_Call], list[tuple[_Call, str | None]]]:
    """Check the complete round for conflicts before approvals or budget cuts.

    Also withhold the MCP calls of a round under a call id the provider reused,
    when any call under that id needs the person's decision in this turn:
    approval, or confirmation where nobody can be asked.

    A decision names a call only by its id, so it could not tell such calls
    apart and might let one run that nobody was asked about; and a call that
    runs would answer under the same id as one that did not. So every call
    under that id is withheld before the window and never runs
    (_withheld_result). Calls that share an id only with calls that need no
    decision stay, and the budget applies to each of them on its own.

    Keep both groups in round order, pairing each withheld call with any
    refusal from the proxy.
    """
    refusals = mcp_proxy.round_refusals(tool_call(call) for call in calls)
    uses = Counter(call_id(call) for call in calls)
    withheld_ids = {
        call_id(call)
        for call in calls
        if uses[call_id(call)] > 1 and needs_decision(call)
    }
    stay: list[_Call] = []
    withheld: list[tuple[_Call, str | None]] = []
    for index, call in enumerate(calls):
        reason = refusals.get(index)
        if call_id(call) in withheld_ids or reason is not None:
            withheld.append((call, reason))
        else:
            stay.append(call)
    return stay, withheld


def _withheld_result(
    mcp_proxy: "MCPProxySession", name: str, reason: str | None, *, can_ask: bool
) -> dict[str, Any]:
    """Tell the model why a call was refused before approval."""
    if reason is not None:
        return {"error": reason}
    if not can_ask and mcp_proxy.requires_confirmation(name):
        return dict(CONFIRMATION_UNAVAILABLE_RESULT)
    return dict(SHARED_CALL_ID_RESULT)


def _unasked_round(
    tool_metadata: list[ToolCallMetadata], refused: set[str]
) -> list[ToolCallMetadata]:
    """The snapshot of a round nobody was asked about: every call approved
    to run, except the ``refused`` ones, whose confirmation nobody can give."""
    return [
        ToolCallMetadata(
            server_name=tm.server_name,
            tool_name=tm.tool_name,
            title=tm.title,
            arguments=_tool_metadata_arguments(tm),
            tool_call_id=tm.tool_call_id,
            approved=False if tm.tool_call_id in refused else tm.approved,
            result_status="denied" if tm.tool_call_id in refused else "approved",
            mcp_tool_name=tm.mcp_tool_name,
            purpose=tm.purpose,
            is_internal=tm.is_internal,
            is_bundled=tm.is_bundled,
        )
        for tm in tool_metadata
    ]


def _tool_names(
    mcp_proxy: "MCPProxySession | None", name: str
) -> tuple[str, str, str | None]:
    info = mcp_proxy.get_tool_info(name) if mcp_proxy else None
    if info:
        return info
    if "__" in name:
        server, tool = name.split("__", 1)
        return server, tool, None
    return "", name, None


def _unasked_call_metadata(
    mcp_proxy: "MCPProxySession",
    call: ProviderToolCall,
    arguments: dict[str, Any] | None,
    result: dict[str, Any] = CONFIRMATION_UNAVAILABLE_RESULT,
) -> ToolCallMetadata:
    """The record of a call refused without asking, with ``result`` as its
    tool result."""
    server_name, tool_name, title = _tool_names(mcp_proxy, call.name)
    return ToolCallMetadata(
        server_name=server_name,
        tool_name=tool_name,
        title=title,
        arguments=arguments,
        tool_call_id=call.call_id,
        approved=False,
        result_status="denied",
        result=json.dumps(result),
        mcp_tool_name=call.name,
        upload_free_reference_ids=_upload_free_reference_ids(mcp_proxy),
        purpose=mcp_proxy.get_tool_purpose(call.name),
        is_internal=mcp_proxy.is_internal_tool(call.name),
        is_bundled=mcp_proxy.is_bundled_tool(call.name),
    )


def _answer_withheld_calls(
    mcp_proxy: "MCPProxySession",
    calls: list[tuple[_RoundCall, str | None]],
    *,
    can_ask: bool,
    replies: _Replies,
) -> list[ToolCallMetadata]:
    """Answer the calls of a streamed round withheld before approval
    (_split_withheld_calls).

    Each gets its _withheld_result as the tool result in ``replies``. The
    records returned show the reader that it was denied, with the same text.
    """
    records: list[ToolCallMetadata] = []
    for (tc, tool_metadata), reason in calls:
        payload = json.dumps(
            _withheld_result(mcp_proxy, tc["function"]["name"], reason, can_ask=can_ask)
        )
        replies[id(tc)] = {"role": "tool", "tool_call_id": tc["id"], "content": payload}
        records.append(
            replace(
                tool_metadata, approved=False, result_status="denied", result=payload
            )
        )
    return records


def _consultation_calls(
    delegation: AssistantDelegation | None, calls: list[_AccumulatedToolCall]
) -> list[_AccumulatedToolCall]:
    """The calls of a streamed round that consult a specialist."""
    if delegation is None:
        return []
    return [tc for tc in calls if tc["function"]["name"] == CONSULT_ASSISTANT_TOOL]


def _known_tool_names(
    server_tools: set[str], *, activation: bool, questions: bool, consultation: bool
) -> set[str]:
    """The tool names a turn offered: its servers' and Eneo's own."""
    names = set(server_tools)
    if activation:
        names.add(SKILL_ACTIVATION_TOOL_NAME)
    if questions:
        names.add(ASK_USER_TOOL_NAME)
    if consultation:
        names.add(CONSULT_ASSISTANT_TOOL)
    return names


def _answer_calls_not_run(
    *,
    replies: _Replies,
    denied: list[_RoundCall],
    over_limit: list[_RoundCall],
    decisions: dict[str, tuple[bool, str | None]],
    unasked_call_ids: set[str],
    confirmation_call_ids: set[str],
    timed_out: bool,
) -> list[ToolCallMetadata]:
    """Answer the calls of a streamed round that were decided and did not run.

    A call the person denied, or that nobody could be asked about, gets its
    denial as the tool result; a call beyond a limit gets the limit message.
    The calls withheld under a reused id are answered earlier
    (_answer_withheld_calls).
    The records returned show the reader what happened to each, built from
    the call's own parsed metadata.
    """
    denied_metadata: list[ToolCallMetadata] = []
    for tc, tool_metadata in denied:
        denial_reason = decisions.get(tc["id"] or "", (False, None))[1]
        denial_payload = _denial_payload(
            unasked=tc["id"] in unasked_call_ids,
            confirmation=tc["id"] in confirmation_call_ids,
            timed_out=timed_out,
        )
        if denial_reason:
            denial_payload["user_reason"] = denial_reason
        replies[id(tc)] = {
            "role": "tool",
            "tool_call_id": tc["id"],
            "content": json.dumps(denial_payload),
        }
        denied_metadata.append(
            replace(
                tool_metadata,
                approved=False,
                result_status="timeout_denied" if timed_out else "denied",
                result=json.dumps(denial_payload),
            )
        )
    denied_metadata.extend(_refuse_over_limit_calls(over_limit, replies=replies))
    return denied_metadata


def _refuse_over_limit_calls(
    calls: list[_RoundCall], *, replies: _Replies
) -> list[ToolCallMetadata]:
    """Answer a streamed round's calls beyond the limit, without running them.

    Each gets its tool result in ``replies``, since a provider rejects a
    transcript with an unanswered call. The records returned show the reader
    that they did not run.
    """
    payload = json.dumps({"error": TOOL_CALL_LIMIT_MESSAGE})
    for call, _ in calls:
        replies[id(call)] = {
            "role": "tool",
            "tool_call_id": call["id"] or "",
            "content": payload,
        }
    return [_over_limit_record(tool_metadata) for _, tool_metadata in calls]


def _raised_code(error: BaseException) -> str | None:
    """The reason code of a refusal Eneo raised itself, for the log."""
    return error.code if isinstance(error, OpenAIException) else None


def _over_limit_call_metadata(
    mcp_proxy: "MCPProxySession",
    call: ProviderToolCall,
    arguments: dict[str, Any] | None,
) -> ToolCallMetadata:
    """The record of a call refused with TOOL_CALL_LIMIT_MESSAGE."""
    return _over_limit_record(_unasked_call_metadata(mcp_proxy, call, arguments))


def _over_limit_record(tool_metadata: ToolCallMetadata) -> ToolCallMetadata:
    """A call's record once it is refused with TOOL_CALL_LIMIT_MESSAGE."""
    return replace(
        tool_metadata,
        approved=None,
        result_status="failed",
        result=json.dumps({"error": TOOL_CALL_LIMIT_MESSAGE}),
    )


TOOL_RESULT_BUDGET_NOTICE = (
    "Tool-result budget for this turn is exhausted; this result was withheld. "
    "Stop calling tools and answer now using the information already gathered."
)


class _ToolResultBudget:
    """Aggregate cap on tool-result text fed back to the model in one turn.

    Inject mode reserves at most ``MIN_PERCENTAGE_KNOWLEDGE`` of the context
    window for retrieved knowledge; in tool mode the model steers retrieval
    itself, so the same share is enforced here as an admission cap instead.
    Per-call limits (proxy output truncation, the round cap) bound one call;
    this bounds the turn, so a tool-happy model degrades to an explicit
    notice instead of a provider-side context overflow failing the turn.
    """

    def __init__(self, *, token_limit: int, litellm_model: str) -> None:
        self._remaining = int(token_limit * MIN_PERCENTAGE_KNOWLEDGE)
        self._litellm_model = litellm_model
        self._exhausted_logged = False

    def admit(self, llm_text: str) -> str:
        """Return ``llm_text`` while budget remains, the withhold notice after.

        The result that crosses the line is admitted in full (a single result
        is already bounded by the proxy's output truncation); only results
        after exhaustion are withheld.
        """
        if self._remaining <= 0:
            if not self._exhausted_logged:
                logger.warning(
                    "[MCP] Tool-result budget exhausted; withholding further "
                    "tool results this turn"
                )
                self._exhausted_logged = True
            return TOOL_RESULT_BUDGET_NOTICE
        self._remaining -= count_tokens(llm_text, self._litellm_model)
        return llm_text

    @property
    def exhausted(self) -> bool:
        return self._remaining <= 0


TOOL_CALL_LIMIT_MESSAGE = (
    "Too many tool calls were requested; this call was not run. Work with the "
    "results you have, and request it again in a later step only if it is "
    "still needed."
)


class _ToolCallBudget:
    """How many tool calls one turn may run, and one model response of it.

    The round cap counts model responses however many calls each holds, so on
    its own it bounds neither a burst of parallel calls nor the turn's total.
    """

    def __init__(self, *, per_round: int, per_turn: int) -> None:
        self._per_round = per_round
        self.per_turn = per_turn
        self._run = 0

    @classmethod
    def from_settings(cls) -> "_ToolCallBudget":
        settings = get_settings()
        return cls(
            per_round=settings.max_tool_calls_per_round,
            per_turn=settings.max_tool_calls_per_turn,
        )

    def split(self, calls: list[_Call]) -> tuple[list[_Call], list[_Call]]:
        """A response's calls as those that run and those that are refused."""
        granted = self.take(len(calls))
        return calls[:granted], calls[granted:]

    @property
    def available(self) -> int:
        """Maximum calls that can still be executed in a fresh response."""
        return min(self._per_round, self.per_turn - self._run)

    def take(self, wanted: int) -> int:
        """How many of a response's ``wanted`` calls run; the rest are refused."""
        granted = max(0, min(wanted, self.available))
        self._run += granted
        if granted < wanted:
            logger.warning(
                "[MCP] Tool-call limit: running %s of %s requested calls",
                granted,
                wanted,
            )
        return granted

    @property
    def spent(self) -> bool:
        return self._run >= self.per_turn


TOOL_TURN_LIMIT_MESSAGE = (
    "The tool limit for this turn is reached; no further tool calls are "
    "possible. Answer now using the information already gathered. If the "
    "task is unfinished, say so and tell the user they can continue in a "
    "follow-up message."
)


@dataclass(frozen=True)
class _TurnLimit:
    """A limit that ends tool use for the rest of the turn."""

    reached: str
    refusal: str


@dataclass(frozen=True)
class _TurnLimits:
    """The limits on one turn's tool use."""

    max_rounds: int
    call_budget: _ToolCallBudget
    result_budget: _ToolResultBudget

    def follow_up_kwargs(
        self, tool_round: int, kwargs: dict[str, object]
    ) -> dict[str, object]:
        """Request a final answer as soon as the turn has spent its budget."""
        if self.reached(tool_round) is not None:
            return {**kwargs, "tool_choice": "none"}
        return kwargs

    def reached(self, tool_round: int) -> _TurnLimit | None:
        """The limit the turn has reached after ``tool_round`` rounds, if any."""
        if tool_round >= self.max_rounds:
            return _TurnLimit(
                f"max tool rounds ({self.max_rounds})",
                TenantModelAdapter.TOOL_ROUND_LIMIT_MESSAGE,
            )
        if self.call_budget.spent:
            return _TurnLimit(
                f"max tool calls per turn ({self.call_budget.per_turn})",
                TOOL_TURN_LIMIT_MESSAGE,
            )
        if self.result_budget.exhausted:
            return _TurnLimit("the tool-result budget", TOOL_TURN_LIMIT_MESSAGE)
        return None


class _RoundJoiner:
    """Separates the text successive model rounds stream into one string.

    Callers append every chunk of a turn's answer (or reasoning), so the text
    a model writes before a tool call would run straight into the next
    round's text. The first chunk of a later round therefore starts a new
    paragraph unless a newline already divides the rounds; text within a
    round passes through unchanged.
    """

    def __init__(self) -> None:
        self._ends_mid_line = False
        self._round_started = False

    def start_round(self) -> None:
        self._round_started = False

    def join(self, text: str) -> str:
        if (
            not self._round_started
            and self._ends_mid_line
            and not text.startswith("\n")
        ):
            text = f"\n\n{text}"
        self._round_started = True
        self._ends_mid_line = not text.endswith("\n")
        return text


if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModel as APICompletionModel,
    )
    from eneo.ai_models.completion_models.completion_model import (
        Context,
    )
    from eneo.completion_models.domain.completion_model import (
        CompletionModel as DomainCompletionModel,
    )
    from eneo.mcp_servers.infrastructure.proxy import MCPProxySession
    from eneo.mcp_servers.infrastructure.tool_approval import ToolApprovalManager

    TenantCompletionModel: TypeAlias = APICompletionModel | DomainCompletionModel


class TenantModelAdapter(CompletionModelAdapter):
    """
    Minimal adapter for tenant models that conform to LiteLLM standards.
    Auto-constructs LiteLLM model name from provider type + model name.
    No special cases - just passes credentials and endpoint to LiteLLM.

    Examples:
        - OpenAI: "openai/gpt-4o"
        - Azure: "azure/my-deployment"
        - vLLM: "openai/meta-llama/Meta-Llama-3-70B-Instruct"
        - Anthropic: "anthropic/claude-3-5-sonnet-20241022"
    """

    # From this many rounds before the cap, the model is told how many remain
    # so it can finish on its own instead of being cut off mid-task.
    TOOL_ROUNDS_LEFT_WARNING = 2

    # Class-level default so adapters built without __init__ (tests) send none.
    outbound_headers: ProviderOutboundHeaders | None = None

    # Tool-result payload for calls refused because the round budget ran out.
    # The forced follow-up runs with tool_choice="none", so the model must
    # produce a final answer from what it already gathered instead of the
    # message hard-failing with tool_round_limit.
    TOOL_ROUND_LIMIT_MESSAGE = (
        "Tool round limit reached for this turn; no further tool calls are "
        "possible. Answer now using the information already gathered. If the "
        "task is unfinished, say so and tell the user they can continue in a "
        "follow-up message."
    )

    def __init__(
        self,
        model: "TenantCompletionModel",
        credential_resolver: TenantModelCredentialResolver,
        provider_type: str,
        outbound_headers: ProviderOutboundHeaders | None = None,
    ):
        """
        Initialize adapter with tenant model.

        Args:
            model: Tenant completion model (must have provider_id)
            credential_resolver: Resolver for tenant provider credentials
            provider_type: LiteLLM provider type (e.g., "openai", "azure", "anthropic")
            outbound_headers: The provider's configured headers for the acting user

        Raises:
            ValueError: If model is not a tenant model
        """
        if not hasattr(model, "provider_id") or not model.provider_id:
            raise ValueError(
                "TenantModelAdapter requires a tenant model with provider_id"
            )

        self.model = model
        self.credential_resolver = credential_resolver

        self.litellm_model = model.get_model_route(provider_type=provider_type)
        self.provider_type = provider_type
        self.outbound_headers = outbound_headers

    def resolve_litellm_params(self) -> tuple[str, dict[str, object]]:
        return self.litellm_model, build_litellm_provider_kwargs(
            self.credential_resolver
        )

    def resolve_structured_output_capability(
        self,
    ) -> StructuredOutputCapabilityDecision:
        return resolve_structured_output_capability(
            litellm_model=self.litellm_model,
            provider_type=self.provider_type,
        )

    def _record_provider_unavailable(
        self,
        *,
        phase: str,
        exc: BaseException,
        failure: litellm_transport.ProviderFailure,
    ) -> None:
        span = trace.get_current_span()
        if span.is_recording():
            is_streaming = phase in {"stream_preparation", "stream_iteration"}
            span.set_attribute("gen_ai.operation.name", "chat")
            span.set_attribute("gen_ai.provider.name", self.provider_type)
            span.set_attribute("gen_ai.request.model", self.model.name)
            span.set_attribute("gen_ai.request.stream", is_streaming)
            span.set_attribute("error.type", failure.code)
            span.set_attribute("eneo.ai.provider_unavailable", True)
            span.set_attribute("eneo.ai.provider_type", self.provider_type)
            span.set_attribute("eneo.ai.model", self.litellm_model)
            span.set_attribute("eneo.ai.operation", phase)
            span.set_attribute("eneo.ai.error_type", exc.__class__.__name__)
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, failure.message))

        log_error(
            logger,
            logging.ERROR,
            "[TenantModelAdapter] Provider unavailable for %s during %s",
            self.litellm_model,
            phase,
            error=exc,
            extra={
                "provider_type": self.provider_type,
                "model": self.litellm_model,
                "operation": phase,
                "error_code": failure.code,
            },
        )

    def _raise_provider_unavailable(
        self, *, phase: str, exc: BaseException
    ) -> NoReturn:
        failure = litellm_transport.classify_provider_failure(exc)
        self._record_provider_unavailable(phase=phase, exc=exc, failure=failure)
        raise failure.to_exception() from exc

    def _mask_sensitive_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return copy of params with masked API key and header values for safe logging."""
        safe_params = mask_outbound_headers(params.copy())
        if "api_key" in safe_params:
            key = safe_params["api_key"]
            safe_params["api_key"] = f"...{key[-4:]}" if len(key) > 4 else "***"
        return safe_params

    def _get_dropped_params(self, litellm_kwargs: dict[str, Any]) -> set[str]:
        """Get which params will be dropped by LiteLLM for this model."""
        # Params that are not model params (credentials, config)
        non_model_params = {
            "api_key",
            "api_base",
            "api_version",
            "api_type",
            "organization",
            "deployment_name",
            "extra_headers",
            "client",
        }

        try:
            # Get supported params for this model
            supported = _get_supported_openai_params(self.litellm_model)
            if supported is None:
                logger.debug(
                    f"Could not determine supported params for {self.litellm_model}"
                )
                return set()

            supported_set = set(supported)
            params_to_send = set(litellm_kwargs.keys()) - non_model_params
            dropped = params_to_send - supported_set

            if dropped:
                logger.warning(
                    f"[TenantModelAdapter] Dropping unsupported params for {self.litellm_model}: {dropped}"
                )

            return dropped
        except Exception as e:
            # Don't fail the request if we can't check params
            logger.debug(
                f"Could not check supported params for {self.litellm_model}: {e}"
            )
            return set()

    def _get_effective_params(
        self, litellm_kwargs: dict[str, Any], dropped: set[str]
    ) -> dict[str, Any]:
        """For logging: the params that are sent, masked and without their bulk."""
        effective = {k: v for k, v in litellm_kwargs.items() if k not in dropped}
        return {
            name: self._param_log_summary(name, value)
            for name, value in self._mask_sensitive_params(effective).items()
        }

    @staticmethod
    def _param_log_summary(name: str, value: Any) -> Any:
        """A param's shape in place of the tool definitions or schema it holds.

        A chat with MCP servers sends every tool definition on each request;
        logged whole, one request is tens of kilobytes of log.
        """
        if name == "extra_headers":
            return value
        if name == "tools" and isinstance(value, list):
            return f"<{len(cast(list[Any], value))} tools>"
        if isinstance(value, dict):
            fields = cast(dict[str, Any], value)
            kind = fields.get("type")
            if name == "response_format" and isinstance(kind, str):
                return f"<{kind}>"
            return f"<dict with {len(fields)} keys>"
        if isinstance(value, (list, tuple, set)):
            items = cast("Sized", value)
            return f"<{type(items).__name__} of {len(items)}>"
        if isinstance(value, str) and len(value) > _LOGGED_PARAM_MAX_CHARS:
            return f"<{len(value)} characters>"
        return value

    def _strip_thinking_content(self, text: str) -> str:
        """
        Strip Qwen3-style thinking blocks from response text.

        Qwen3 models with thinking enabled wrap reasoning in <think>...</think> tags.
        This method removes those blocks to return only the final response.

        Args:
            text: Response text potentially containing thinking blocks

        Returns:
            str: Text with thinking blocks removed
        """
        if not text:
            return text
        return THINKING_BLOCK_PATTERN.sub("", text).strip()

    @staticmethod
    def _parse_tool_arguments(arguments: str | None) -> dict[str, Any]:
        if not arguments:
            return {}
        try:
            parsed = json.loads(arguments)
        except (json.JSONDecodeError, TypeError) as exc:
            raise OpenAIException(
                "The model produced invalid tool arguments.",
                code="invalid_tool_arguments",
            ) from exc
        if not isinstance(parsed, dict):
            raise OpenAIException(
                "The model produced invalid tool arguments.",
                code="invalid_tool_arguments",
            )
        return cast(dict[str, Any], parsed)

    @classmethod
    def _try_parse_tool_arguments(cls, arguments: str | None) -> dict[str, Any] | None:
        """Inspect even calls that may be withheld. Dispatch still parses strictly."""
        try:
            return cls._parse_tool_arguments(arguments)
        except OpenAIException:
            return None

    @staticmethod
    def _apply_skill_activation_tool_calls(
        *,
        runtime: SkillActivationRuntime | None,
        calls: tuple[ProviderToolCall, ...],
        messages: list[dict[str, object]],
        provider_tools: list[dict[str, object]],
        assistant_content: str | None,
    ) -> SkillToolCallApplication | None:
        if runtime is None:
            return None
        budget = current_execution_budget()
        if budget is not None:
            for call in calls:
                if call.name == SKILL_ACTIVATION_TOOL_NAME:
                    budget.reserve_tool_call()
        try:
            return runtime.apply_provider_tool_calls(
                calls=calls,
                messages=messages,
                provider_tools=provider_tools,
                assistant_content=assistant_content,
            )
        except SkillPromptOwnershipError as error:
            raise OpenAIException(
                str(error),
                code="skill_prompt_ownership",
            ) from error
        except InvalidSkillToolCallError as error:
            raise OpenAIException(
                str(error),
                code="invalid_tool_call",
            ) from error

    @staticmethod
    def _skill_activation_metadata(
        activation: SkillToolCallApplication | None,
    ) -> list[ToolCallMetadata]:
        """Surface Skill activations to the chat as steps on the built-in
        ``skills`` server, so the UI can show them the way it shows other
        internal tool calls and persist them with the turn."""
        if activation is None:
            return []
        metadata: list[ToolCallMetadata] = []
        for outcome in activation.outcomes:
            rejected = outcome.status == "rejected"
            arguments: dict[str, object] = {
                "skill_key": outcome.activation_key,
                "mode": "on_demand",
            }
            if rejected and outcome.reason is not None:
                arguments["reason"] = outcome.reason.value
            metadata.append(
                ToolCallMetadata(
                    server_name="skills",
                    tool_name=(outcome.activation_key or "unknown")
                    if not rejected
                    else SKILL_ACTIVATION_TOOL_NAME,
                    upload_free_reference_ids=None if rejected else (),
                    title=outcome.display_name,
                    arguments=arguments,
                    tool_call_id=outcome.call_id,
                    approved=True,
                    result_status="failed" if rejected else "completed",
                    result=json.dumps(
                        {
                            "activated": not rejected,
                            "already_active": outcome.status == "already_active",
                            "reason": outcome.reason.value if outcome.reason else None,
                        }
                    ),
                    mcp_tool_name=SKILL_ACTIVATION_TOOL_NAME,
                    is_internal=True,
                )
            )
        return metadata

    async def _consult_specialists(
        self,
        *,
        delegation: AssistantDelegation,
        calls: list[_AccumulatedToolCall],
        requested_calls: list[_AccumulatedToolCall],
        assistant_content: str | None,
        messages: list[dict[str, Any]],
        result_budget: _ToolResultBudget,
    ) -> AsyncGenerator[Completion, None]:
        """Answer a streamed round's consultations of specialists.

        ``requested_calls`` are every call of the round when its request is
        not in the transcript yet: the request is appended first, since each
        consultation's result answers it. The events of a consultation are
        passed on as they come, then its sources, and its result goes to the
        model as the call's tool result.
        """
        if requested_calls:
            messages.append(
                cast(
                    "dict[str, Any]",
                    _tool_request_message(
                        tuple(
                            ProviderToolCall(
                                call_id=cast(str, tc["id"]),
                                name=tc["function"]["name"],
                                arguments=tc["function"]["arguments"],
                            )
                            for tc in requested_calls
                        ),
                        assistant_content,
                    ),
                )
            )
        for tc in calls:
            call_id = cast(str, tc["id"])
            async with aclosing(
                delegation.call(call_id=call_id, arguments=tc["function"]["arguments"])
            ) as consultation_stream:
                async for event in consultation_stream:
                    yield event
            references = delegation.references_for(call_id)
            if references:
                yield Completion(
                    response_type=ResponseType.TOOL_CALL,
                    mcp_tool_references=references,
                )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": result_budget.admit(
                        delegation.result_for(call_id)
                        + "\n\n"
                        + MCP_TOOL_REFERENCES_INSTRUCTION
                    ),
                }
            )

    def _close_internal_tool_calls(
        self,
        *,
        skill_runtime: SkillActivationRuntime | None,
        calls: list[_AccumulatedToolCall],
        messages: list[dict[str, Any]],
        provider_tools: list[dict[str, object]],
        assistant_content: str | None,
        resolve_tool_names: Callable[[str], tuple[str, str, str | None]],
        tool_purpose: Callable[[str], str | None],
        tool_is_internal: Callable[[str], bool],
        tool_is_bundled: Callable[[str], bool],
        provider_id_for: Callable[[str], str] | None = None,
    ) -> _InternalToolRound:
        """Answers the calls of a streamed tool round that never reach a
        server: Skill activations, then the question to the person. Returns
        the steps to show for them and the calls left for the MCP servers."""
        provider_calls = tuple(
            ProviderToolCall(
                call_id=cast(str, tool_call["id"]),
                provider_id=(
                    provider_id_for(cast(str, tool_call["id"]))
                    if provider_id_for is not None
                    else None
                ),
                name=tool_call["function"]["name"],
                arguments=tool_call["function"]["arguments"],
            )
            for tool_call in calls
        )
        activation = self._apply_skill_activation_tool_calls(
            runtime=skill_runtime,
            calls=provider_calls,
            messages=cast("list[dict[str, object]]", messages),
            provider_tools=provider_tools,
            assistant_content=assistant_content,
        )
        external_calls = (
            activation.external_calls if activation is not None else provider_calls
        )
        external_call_ids = {call.call_id for call in external_calls}
        tool_calls = [
            tool_call for tool_call in calls if tool_call["id"] in external_call_ids
        ]
        metadata = self._skill_activation_metadata(activation)
        question_round = self._apply_user_question_calls(
            calls=tool_calls,
            messages=messages,
            assistant_content=assistant_content,
            activation=activation,
            resolve_tool_names=resolve_tool_names,
            tool_purpose=tool_purpose,
            tool_is_internal=tool_is_internal,
            tool_is_bundled=tool_is_bundled,
        )
        ends_turn = False
        if question_round is not None:
            metadata = [*metadata, *question_round.metadata]
            # A shown question ends the turn; a refused one goes back to the
            # model, which reads why from the transcript and answers or
            # asks again before any other call runs.
            tool_calls = []
            ends_turn = question_round.asked
        return _InternalToolRound(
            activation=activation,
            tool_calls=tool_calls,
            metadata=metadata,
            ends_turn=ends_turn,
        )

    def _apply_user_question_calls(
        self,
        *,
        calls: list[_AccumulatedToolCall],
        messages: list[dict[str, Any]],
        assistant_content: str | None,
        activation: SkillToolCallApplication | None,
        resolve_tool_names: Callable[[str], tuple[str, str, str | None]],
        tool_purpose: Callable[[str], str | None],
        tool_is_internal: Callable[[str], bool],
        tool_is_bundled: Callable[[str], bool],
    ) -> _UserQuestionRound | None:
        """Closes a round in which the model asked the person a question.

        The first well-formed ``eneo_ask_user`` call becomes the turn's
        question: a step on the built-in ``questions`` server carrying the
        question as structured content and a receipt that leaves the
        person's next message open. A second question
        in the same round, or one the client could not show, is refused
        with the reason as its result. Every other call of the round is
        deferred, since the turn ends with the question. None when the
        round asked nothing.
        """
        if not any(tc["function"]["name"] == ASK_USER_TOOL_NAME for tc in calls):
            return None
        if activation is None or not activation.assistant_message_appended:
            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_content,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["function"]["name"],
                                "arguments": tc["function"]["arguments"],
                            },
                        }
                        for tc in calls
                    ],
                }
            )
        asked = False
        metadata: list[ToolCallMetadata] = []
        for tc in calls:
            name = tc["function"]["name"]
            try:
                arguments = self._parse_tool_arguments(tc["function"]["arguments"])
            except OpenAIException:
                arguments = None
            if name != ASK_USER_TOOL_NAME:
                server_name, tool_name, title = resolve_tool_names(name)
                result_text = pending_question_result()
                metadata.append(
                    ToolCallMetadata(
                        server_name=server_name,
                        tool_name=tool_name,
                        title=title,
                        arguments=arguments,
                        tool_call_id=tc["id"],
                        result_status="deferred",
                        result=result_text,
                        mcp_tool_name=name,
                        purpose=tool_purpose(name),
                        is_internal=tool_is_internal(name),
                        is_bundled=tool_is_bundled(name),
                    )
                )
            else:
                structured_content: dict[str, Any] | None = None
                result_status = "failed"
                if asked:
                    result_text = refused_question_result(
                        "one question per turn: the earlier call of this round "
                        "is the question"
                    )
                elif arguments is None:
                    result_text = refused_question_result(
                        "the arguments are not valid JSON"
                    )
                else:
                    try:
                        question = parse_asked_question(arguments)
                    except InvalidQuestionError as error:
                        result_text = refused_question_result(str(error))
                    else:
                        asked = True
                        result_status = "succeeded"
                        result_text = asked_question_result()
                        structured_content = question.structured_content()
                metadata.append(
                    ToolCallMetadata(
                        server_name=QUESTIONS_SERVER_NAME,
                        tool_name=QUESTION_TOOL_NAME,
                        arguments=arguments,
                        tool_call_id=tc["id"],
                        approved=True,
                        result_status=result_status,
                        result=result_text,
                        mcp_tool_name=ASK_USER_TOOL_NAME,
                        is_internal=True,
                        structured_content=structured_content,
                    )
                )
            messages.append(
                {"role": "tool", "tool_call_id": tc["id"], "content": result_text}
            )
        return _UserQuestionRound(asked=asked, metadata=metadata)

    @staticmethod
    def _offers_questions(prepared: PreparedModelStream | None) -> bool:
        """Whether the turn offers the question tool among Eneo's own tools."""
        if prepared is None:
            return False
        return any(
            isinstance(tool.get("function"), dict)
            and tool["function"].get("name") == ASK_USER_TOOL_NAME
            for tool in prepared.eneo_tools
        )

    @staticmethod
    def _always_active_skill_metadata(
        runtime: SkillActivationRuntime | None,
    ) -> list[ToolCallMetadata]:
        """Skills in context from turn start ("Alltid") never go through the
        activation tool, so surface them as steps up front: the chat shows
        which Skills shaped the reply either way."""
        if runtime is None:
            return []
        return [
            ToolCallMetadata(
                server_name="skills",
                tool_name=key,
                upload_free_reference_ids=(),
                title=display_name,
                arguments={"skill_key": key, "mode": "always"},
                tool_call_id=f"{_ALWAYS_ACTIVE_SKILL_STEP_PREFIX}{key}",
                approved=True,
                result_status="completed",
                result=json.dumps({"activated": True, "mode": "always"}),
                mcp_tool_name=SKILL_ACTIVATION_TOOL_NAME,
                is_internal=True,
            )
            for key, display_name in runtime.initially_active_skills()
        ]

    @staticmethod
    def is_always_active_skill_step(tool_call_id: str | None) -> bool:
        """Whether a call is a step from ``_always_active_skill_metadata``:
        the adapter adds it to the turn, the model did not make it."""
        return tool_call_id is not None and tool_call_id.startswith(
            _ALWAYS_ACTIVE_SKILL_STEP_PREFIX
        )

    def _extract_usage(self, response: _LiteLLMHasUsage) -> TokenUsage | None:
        """Extract token usage from a LiteLLM response."""
        usage = getattr(response, "usage", None)
        if not usage:
            return None

        reasoning_tokens = None
        # Check for reasoning tokens in completion_tokens_details (OpenAI/Anthropic)
        details = getattr(usage, "completion_tokens_details", None)
        if details:
            reasoning_tokens = getattr(details, "reasoning_tokens", None)

        prompt_tokens = getattr(usage, "prompt_tokens", None)
        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=getattr(usage, "completion_tokens", None),
            reasoning_tokens=reasoning_tokens,
            context_prompt_tokens=prompt_tokens,
            context_completion_tokens=getattr(usage, "completion_tokens", None),
            first_request_prompt_tokens=prompt_tokens,
        )

    @staticmethod
    def _combine_usage(
        existing: TokenUsage | None, new: TokenUsage | None
    ) -> TokenUsage | None:
        """Combine provider calls without presenting partial totals as complete.

        A dimension is summed only when both calls report it. Two calls that
        both omit usage remain ``None``; an all-``None`` usage object means one
        call reported usage while another omitted it.
        """
        if existing is None and new is None:
            return None
        if existing is None or new is None:
            return TokenUsage(
                context_prompt_tokens=(
                    new.context_prompt_tokens if new is not None else None
                ),
                context_completion_tokens=(
                    new.context_completion_tokens if new is not None else None
                ),
                first_request_prompt_tokens=(
                    existing.first_request_prompt_tokens
                    if existing is not None
                    else None
                ),
            )

        def _add(a: int | None, b: int | None) -> int | None:
            if a is None or b is None:
                return None
            return a + b

        return TokenUsage(
            prompt_tokens=_add(existing.prompt_tokens, new.prompt_tokens),
            completion_tokens=_add(existing.completion_tokens, new.completion_tokens),
            reasoning_tokens=_add(existing.reasoning_tokens, new.reasoning_tokens),
            context_prompt_tokens=new.context_prompt_tokens,
            context_completion_tokens=new.context_completion_tokens,
            first_request_prompt_tokens=existing.first_request_prompt_tokens,
        )

    def _note_tool_rounds_left(
        self, messages: list[dict[str, Any]], *, rounds_left: int
    ) -> None:
        """Tell the model how many tool rounds remain once few are left.

        The note rides on the round's last tool result, the one message
        every provider accepts at this point of the exchange.
        """
        if rounds_left > self.TOOL_ROUNDS_LEFT_WARNING or not messages:
            return
        last = messages[-1]
        if last.get("role") != "tool" or not isinstance(last.get("content"), str):
            return
        if rounds_left == 0:
            note = (
                "No tool rounds remain in this turn. Answer now using the "
                "information already gathered."
            )
        else:
            note = (
                f"{rounds_left} tool round(s) remain in this turn. Use them for "
                "what the answer still needs; if the task cannot be finished, "
                "say what is left."
            )
        last["content"] = f"{last['content']}\n\n[{note}]"

    def _append_tool_round_limit_refusal(
        self,
        messages: list[dict[str, Any]],
        *,
        refusal: str,
        assistant_content: str | None,
        calls: list[ProviderToolCall],
        mcp_proxy: "MCPProxySession | None",
        known_tool_names: Collection[str] | None = None,
    ) -> list[ToolCallMetadata]:
        """Refuse pending tool calls once a turn limit is reached.

        Appends the assistant's pending tool-call message and one refusal
        result per call so the transcript stays well-formed for the forced
        toolless follow-up. Return the same refusals for conversation history.
        Leave the transcript and history untouched when
        any call lacks an id or name — an incomplete exchange would be
        rejected by the provider, and the follow-up works from the prior
        messages alone. With ``known_tool_names``, a name outside them is
        recorded as ``unknown_tool`` instead of the model's own text.
        """
        if not calls or any(not call.call_id or not call.name for call in calls):
            return []
        messages.append(
            {
                "role": "assistant",
                "content": assistant_content,
                "tool_calls": [
                    {
                        "id": call.call_id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": call.arguments,
                        },
                    }
                    for call in calls
                ],
            }
        )
        refusal_payload = json.dumps({"error": refusal})
        refused: list[ToolCallMetadata] = []
        for call in calls:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "content": refusal_payload,
                }
            )
            try:
                arguments = self._parse_tool_arguments(call.arguments)
            except OpenAIException:
                arguments = None
            registered = known_tool_names is None or call.name in known_tool_names
            display_name = call.name if registered else "unknown_tool"
            server, tool, title = (
                _tool_names(mcp_proxy, call.name)
                if registered
                else ("", display_name, None)
            )
            refused.append(
                ToolCallMetadata(
                    server_name=server,
                    tool_name=tool,
                    title=title,
                    arguments=arguments,
                    tool_call_id=call.call_id,
                    result_status="failed",
                    result=refusal_payload,
                    upload_free_reference_ids=_upload_free_reference_ids(mcp_proxy),
                    mcp_tool_name=display_name,
                    purpose=mcp_proxy.get_tool_purpose(call.name)
                    if mcp_proxy
                    else None,
                    is_internal=mcp_proxy.is_internal_tool(call.name)
                    if mcp_proxy
                    else False,
                    is_bundled=mcp_proxy.is_bundled_tool(call.name)
                    if mcp_proxy
                    else False,
                )
            )
        return refused

    def _resolve_request_input_tokens(
        self,
        *,
        response: _LiteLLMHasUsage,
        messages: list[dict[str, Any]],
        provider_tools: list[dict[str, Any]],
    ) -> tuple[int, bool]:
        """Return one provider request's input count and whether it is estimated."""

        usage = self._extract_usage(response)
        if usage is not None and usage.prompt_tokens is not None:
            return usage.prompt_tokens, False
        measurement = measure_provider_input_tokens(
            messages,
            provider_tools,
            self.litellm_model,
        )
        return measurement.tokens, True

    def _resolve_request_output_tokens(
        self,
        *,
        response: _LiteLLMResponse,
    ) -> tuple[int, bool]:
        """Return one provider response's output count and whether it is estimated."""

        usage = self._extract_usage(response)
        if usage is not None and usage.completion_tokens is not None:
            return usage.completion_tokens, False
        if not response.choices:
            return 0, True

        message = response.choices[0].message
        tool_calls = (
            cast(
                "list[_LiteLLMToolCall] | None",
                getattr(message, "tool_calls", None),
            )
            or []
        )
        tool_call_payload = (
            json.dumps(
                [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }
                    for call in tool_calls
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if tool_calls
            else ""
        )
        return (
            self._estimate_request_output_tokens(
                content=cast("str | None", getattr(message, "content", None)),
                reasoning_content=cast(
                    "str | None",
                    getattr(message, "reasoning_content", None),
                ),
                tool_call_payload=tool_call_payload,
            ),
            True,
        )

    def _estimate_request_output_tokens(
        self,
        *,
        content: str | None,
        reasoning_content: str | None,
        tool_call_payload: str,
    ) -> int:
        """Estimate distinct provider output channels with LiteLLM's tokenizer."""

        return (
            count_tokens(content or "", self.litellm_model)
            + count_tokens(reasoning_content or "", self.litellm_model)
            + count_tokens(tool_call_payload, self.litellm_model)
        )

    def _build_tools_from_context(self, context: "Context") -> list[dict[str, Any]]:
        """
        Build tools/functions array from context function definitions.

        Args:
            context: Context with function definitions

        Returns:
            list[dict]: Tools in format appropriate for provider
        """
        if not context.function_definitions:
            return []

        return [
            cast(dict[str, Any], function_definition_to_tool(func_def))
            for func_def in context.function_definitions
        ]

    def _merge_mcp_tools(
        self,
        eneo_tools: list[dict[str, Any]],
        mcp_proxy: "MCPProxySession | None",
        skill_runtime: SkillActivationRuntime | None = None,
    ) -> list[dict[str, Any]]:
        """Merge Eneo built-in tools with MCP proxy tools.

        Only includes MCP tools if the model supports tool calling.
        Models without tool support (e.g. vLLM without --enable-auto-tool-choice)
        will reject requests containing tools.
        """
        if not self.model.supports_tool_calling:
            if eneo_tools or mcp_proxy:
                logger.info(
                    f"[Tools] Skipping tools for model '{self.model.name}' "
                    f"(supports_tool_calling=False)"
                )
            return []
        mcp_tools = mcp_proxy.get_tools_for_llm() if mcp_proxy else []
        delegation = current_assistant_delegation()
        if delegation is not None:
            eneo_tools = [
                *eneo_tools,
                function_definition_to_tool(delegation.tool_definition),
            ]
        built_in_names = {
            tool.get("function", {}).get("name")
            for tool in eneo_tools
            if isinstance(tool.get("function"), dict)
        }
        filtered_mcp_tools = [
            tool
            for tool in mcp_tools
            if not (
                isinstance(tool.get("function"), dict)
                and (
                    tool["function"].get("name") in built_in_names
                    or tool["function"].get("name")
                    in (SKILL_ACTIVATION_TOOL_NAME, ASK_USER_TOOL_NAME)
                )
            )
        ]
        if skill_runtime is not None and any(
            isinstance(tool.get("function"), dict)
            and tool["function"].get("name") == SKILL_ACTIVATION_TOOL_NAME
            for tool in mcp_tools
        ):
            skill_runtime.record_reserved_tool_collision()
        return eneo_tools + filtered_mcp_tools

    async def _refresh_mcp_tools_after_round(
        self,
        mcp_proxy: "MCPProxySession",
        eneo_tools: list[dict[str, Any]],
        tool_names: list[str],
        litellm_kwargs: dict[str, Any],
        skill_runtime: SkillActivationRuntime | None = None,
        *,
        messages: list[dict[str, object]],
    ) -> None:
        """Re-list MCP tools after a tool round; re-advertise them if changed.

        Progressive-discovery MCP servers reveal tools lazily: a tool such as
        ``load_tools`` activates new tools and the server emits
        ``notifications/tools/list_changed``. Without re-listing, the model never
        sees the activated tools and loops calling the activator. When the tool
        set changed, rewrite ``litellm_kwargs["tools"]`` (consumed by the
        follow-up request). The proxy's allow-list follows the refreshed set, so
        both tool loops validate each round against ``get_allowed_tool_names()``.
        """
        try:
            tools_changed = await mcp_proxy.refresh_tools(touched_tool_names=tool_names)
        except Exception as exc:
            logger.warning(f"[MCP] Tool refresh failed: {exc}")
            return

        if not tools_changed:
            return

        refreshed_tools = self._merge_mcp_tools(
            eneo_tools,
            mcp_proxy,
            skill_runtime,
        )
        if refreshed_tools:
            litellm_kwargs["tools"] = refreshed_tools
        else:
            litellm_kwargs.pop("tools", None)
        if skill_runtime is not None and skill_runtime.has_tool_references:
            try:
                skill_runtime.refresh_reference_tools(
                    mcp_proxy.get_model_tool_identities(), messages=messages
                )
            except SkillPromptOwnershipError as error:
                raise OpenAIException(
                    str(error), code="skill_prompt_ownership"
                ) from error

    def _create_messages_from_context(self, context: "Context") -> list[dict[str, Any]]:
        """
        Convert Eneo context to OpenAI message format with vision support.

        Args:
            context: Eneo context with messages in question/answer format

        Returns:
            list: Messages in OpenAI format with role/content (including images)
        """
        messages: list[dict[str, Any]] = []

        # Add system message if prompt exists
        if context.prompt:
            messages.append({"role": "system", "content": context.prompt})

        # Convert previous Q&A pairs to canonical replay messages (with images
        # and tool calls) — the same shape token counting uses.
        for msg in context.messages:
            messages.extend(
                build_turn_messages(
                    question=msg.question,
                    answer=msg.answer,
                    images=msg.images + msg.generated_images,
                    tool_calls=msg.tool_calls,
                )
            )

        # Add current question with images
        messages.append(
            {
                "role": "user",
                "content": build_content(context.input, context.images),
            }
        )

        return messages

    @override
    def prepare_provider_input(
        self,
        context: "Context",
        *,
        mcp_proxy: "MCPProxySession | None" = None,
        skill_runtime: SkillActivationRuntime | None = None,
    ) -> ProviderInput:
        """Build the canonical payload shared by preflight and provider calls."""
        messages = self._create_messages_from_context(context)
        eneo_tools = self._build_tools_from_context(context)
        tools = self._merge_mcp_tools(
            eneo_tools,
            mcp_proxy,
            skill_runtime,
        )
        return ProviderInput(
            messages=messages,
            tools=tools,
            built_in_tools=eneo_tools,
        )

    def _prepare_reasoning_effort(self, effort: object) -> dict[str, Any]:
        """The reasoning controls a model's stored capabilities allow, which
        are authoritative even when LiteLLM cannot recognize an opaque
        deployment name. Resolution also applies the model's flags."""
        capability = resolve_supported_model_kwargs(
            model_kwargs_capabilities=self.model.model_kwargs_capabilities,
            reasoning=self.model.reasoning,
        ).reasoning_effort
        if not capability.accepts(effort):
            return {}
        kwargs: dict[str, Any] = {"reasoning_effort": effort}
        if self.provider_type == "azure":
            # LiteLLM's Azure mapping otherwise drops reasoning for opaque
            # routes, including when drop_params=True is used.
            kwargs["allowed_openai_params"] = ["reasoning_effort"]
        return kwargs

    def _prepare_kwargs(
        self,
        model_kwargs: ModelKwargs | dict[str, Any] | None = None,
        **additional_kwargs: Any,
    ) -> dict[str, Any]:
        """
        Prepare kwargs for LiteLLM call with credentials and provider-specific handling.

        Args:
            model_kwargs: Model parameters (temperature, etc.)
            **additional_kwargs: Additional parameters to pass to LiteLLM

        Returns:
            dict: LiteLLM kwargs with api_key, api_base, and config fields
        """
        kwargs = build_litellm_provider_kwargs(self.credential_resolver)

        # Process model kwargs with provider-specific adjustments
        if model_kwargs:
            # Convert Pydantic ModelKwargs to dict if needed.
            if isinstance(model_kwargs, dict):
                model_kwargs_dict = dict(model_kwargs)
            else:
                model_kwargs_dict = model_kwargs.model_dump(exclude_none=True)

            # Claude-specific: Scale temperature from (0, 2) to (0, 1)
            if self.provider_type == "anthropic" and "temperature" in model_kwargs_dict:
                temp = model_kwargs_dict["temperature"]
                if temp is not None:
                    model_kwargs_dict["temperature"] = temp / 2
                    logger.debug(
                        f"Scaled temperature for Anthropic: {temp} -> {temp / 2}"
                    )

            kwargs.update(model_kwargs_dict)

        # Remove non-serializable params that must not reach litellm
        for key in ("mcp_proxy", "require_tool_approval", "approval_manager"):
            additional_kwargs.pop(key, None)

        # Merge with additional kwargs
        kwargs.update(additional_kwargs)
        effort = kwargs.get("reasoning_effort")
        if (
            effort not in (None, "")
            and getattr(self.model, "model_kwargs_capabilities", None) is not None
        ):
            del kwargs["reasoning_effort"]
            kwargs.update(self._prepare_reasoning_effort(effort))
        elif model_kwargs or effort not in (None, ""):
            kwargs = normalize_reasoning_effort(
                litellm_model=self.litellm_model,
                provider_type=self.provider_type,
                model_kwargs=kwargs,
                openai_absent_effort="low",
            )

        # Last, so the destination check sees the final api_base. Every
        # _acompletion_call site spreads these kwargs, tool rounds included.
        apply_outbound_headers(kwargs, self.outbound_headers)

        return kwargs

    @override
    def package_request(
        self,
        provider_input: ProviderInput,
        *,
        model_kwargs: ModelKwargs | dict[str, Any] | None = None,
        useful_output_reserve_tokens: int = DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS,
    ) -> CompletionRequestPackage:
        kwargs = self._prepare_kwargs(model_kwargs=model_kwargs)
        kwargs["useful_output_reserve_tokens"] = useful_output_reserve_tokens
        if provider_input.tools:
            kwargs["tools"] = provider_input.tools
        package, _ = self._package_request(provider_input.messages, kwargs)
        return package

    def _package_request(
        self, messages: list[dict[str, Any]], kwargs: dict[str, Any]
    ) -> tuple[CompletionRequestPackage, dict[str, Any]]:
        capacity = ModelCapacity(self.model.token_limit, self.model.max_output_tokens)
        prepared = dict(kwargs)
        useful_output_reserve_tokens = prepared.pop(
            "useful_output_reserve_tokens", DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS
        )
        if (
            type(useful_output_reserve_tokens) is not int
            or useful_output_reserve_tokens < 1
        ):
            raise ValueError("The useful output reserve must be a positive integer.")
        caller_caps: list[int] = []
        for name in ("max_tokens", "max_completion_tokens"):
            value = prepared.pop(name, None)
            if value is not None:
                if type(value) is not int or value < 1:
                    raise ProviderRejectedRequestException(
                        "The output token cap must be a positive integer.",
                        code="provider_rejected_request",
                        details={"reason": "invalid_output_cap", "retryable": False},
                    )
                caller_caps.append(value)
        reserve = measure_provider_input_reserve(
            messages,
            prepared.get("tools") or [],
            self.litellm_model,
            response_format=prepared.get("response_format"),
        )
        cap = capacity.resolve_output_cap(
            input_tokens=reserve.tokens,
            safety_tokens=0,
            caller_cap=min(caller_caps) if caller_caps else None,
        )
        return CompletionRequestPackage(
            messages=messages,
            tools=prepared.get("tools") or [],
            response_format=prepared.get("response_format"),
            input_reserve=reserve,
            useful_output_reserve_tokens=useful_output_reserve_tokens,
            output_cap_tokens=None if isinstance(cap, ModelCapacityNoFit) else cap,
        ), prepared

    def _prepare_dispatch_kwargs(
        self, messages: list[dict[str, Any]], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        package, prepared = self._package_request(messages, kwargs)
        if not package.fits:
            capacity = ModelCapacity(
                self.model.token_limit, self.model.max_output_tokens
            )
            input_fits = capacity.admits_input(
                package.input_reserve.tokens + package.useful_output_reserve_tokens,
                safety_tokens=0,
            )
            if input_fits or not capacity.output_reserve_fits(
                package.useful_output_reserve_tokens
            ):
                raise CompletionOutputCapacityError(
                    input_reserve_tokens=package.input_reserve.tokens,
                    useful_output_reserve_tokens=package.useful_output_reserve_tokens,
                    max_input_tokens=capacity.require_input_tokens(),
                    max_output_tokens=(
                        package.output_cap_tokens
                        if input_fits and package.output_cap_tokens is not None
                        else capacity.require_output_tokens()
                    ),
                )
            raise ContextWindowExceededError(
                estimated_tokens=package.input_reserve.tokens,
                max_tokens=capacity.input_allowance(
                    output_reserve_tokens=package.useful_output_reserve_tokens,
                    safety_tokens=0,
                ),
            )
        supported = _get_supported_openai_params(self.litellm_model) or []
        cap_parameter = next(
            (
                name
                for name in ("max_tokens", "max_completion_tokens")
                if name in supported
            ),
            None,
        )
        if cap_parameter is None:
            raise ProviderRejectedRequestException(
                "The selected model route cannot enforce an output token cap.",
                code="provider_rejected_request",
                details={"reason": "output_cap_unsupported", "retryable": False},
            )
        prepared[cap_parameter] = package.output_cap_tokens
        return prepared

    def _use_prepared_request(
        self,
        provider_input: ProviderInput,
        kwargs: dict[str, Any],
        prepared_request: CompletionRequestPackage | None,
    ) -> ProviderInput:
        if prepared_request is not None:
            # Tool rounds may append messages and replace the tool catalogue.
            provider_input = ProviderInput(
                messages=deepcopy(prepared_request.messages),
                tools=deepcopy(prepared_request.tools),
                built_in_tools=provider_input.built_in_tools,
            )
            kwargs.pop("response_format", None)
            if prepared_request.response_format is not None:
                kwargs["response_format"] = deepcopy(prepared_request.response_format)
            kwargs.pop("tools", None)
        if provider_input.tools:
            kwargs["tools"] = provider_input.tools
        return provider_input

    @override
    async def get_response(
        self,
        context: "Context",
        model_kwargs: ModelKwargs | dict[str, Any] | None,
        mcp_proxy: "MCPProxySession | None" = None,
        skill_runtime: SkillActivationRuntime | None = None,
        provider_call_observer: ProviderCallObserver | None = None,
        provider_call_reason: ProviderCallReason = "initial",
        useful_output_reserve_tokens: int | None = None,
        prepared_request: CompletionRequestPackage | None = None,
        **kwargs: Any,
    ) -> Completion:
        """
        Get non-streaming completion from tenant model.

        Args:
            context: Conversation context with messages
            model_kwargs: Model parameters (temperature, etc.)
            mcp_proxy: Optional MCP proxy session for tool execution
            **kwargs: Additional kwargs

        Returns:
            Completion: Response from model

        Raises:
            APIKeyNotConfiguredException: If credentials are invalid
            OpenAIException: For API errors, rate limits, network issues
        """
        self.get_token_limit_of_model()
        # Prepare LiteLLM kwargs with credentials and provider-specific handling
        litellm_kwargs = self._prepare_kwargs(model_kwargs=model_kwargs, **kwargs)

        provider_input = self.prepare_provider_input(
            context,
            mcp_proxy=mcp_proxy,
            skill_runtime=skill_runtime,
        )
        provider_input = self._use_prepared_request(
            provider_input, litellm_kwargs, prepared_request
        )
        messages = provider_input.messages
        delegation = current_assistant_delegation()

        # Check which params will be dropped and log effective params
        dropped = self._get_dropped_params(litellm_kwargs)

        logger.info(
            f"[TenantModelAdapter] Making completion request to {self.litellm_model} "
            f"with {len(messages)} messages, params: {self._get_effective_params(litellm_kwargs, dropped)}"
        )

        if useful_output_reserve_tokens is None:
            useful_output_reserve_tokens = (
                prepared_request.useful_output_reserve_tokens
                if prepared_request is not None
                else DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS
            )
        elif prepared_request is not None:
            useful_output_reserve_tokens = max(
                useful_output_reserve_tokens,
                prepared_request.useful_output_reserve_tokens,
            )
        litellm_kwargs["useful_output_reserve_tokens"] = useful_output_reserve_tokens
        completed_provider_calls = 0
        try:
            cumulative_input_tokens = 0
            used_input_estimate = False
            context_input_token_estimate: int | None = None
            cumulative_output_tokens = 0
            used_output_estimate = False
            context_output_token_estimate: int | None = None
            response = await self._observed_provider_call(
                messages=messages,
                litellm_kwargs=litellm_kwargs,
                observer=provider_call_observer,
                reason=provider_call_reason,
                retry_without_capability_safe=True,
            )
            completed_provider_calls += 1
            request_input_tokens, request_was_estimated = (
                self._resolve_request_input_tokens(
                    response=response,
                    messages=messages,
                    provider_tools=cast(
                        "list[dict[str, Any]]",
                        litellm_kwargs.get("tools") or [],
                    ),
                )
            )
            cumulative_input_tokens += request_input_tokens
            used_input_estimate = used_input_estimate or request_was_estimated
            context_input_token_estimate = (
                request_input_tokens if request_was_estimated else None
            )
            request_output_tokens, request_output_was_estimated = (
                self._resolve_request_output_tokens(response=response)
            )
            finish_widget_model_call(
                response, request_input_tokens, request_output_tokens
            )
            cumulative_output_tokens += request_output_tokens
            used_output_estimate = used_output_estimate or request_output_was_estimated
            context_output_token_estimate = (
                request_output_tokens if request_output_was_estimated else None
            )

            # Extract token usage from provider response
            usage = self._extract_usage(response)
            completion = Completion()
            if response.choices:
                choice = response.choices[0]
                msg = choice.message

                call_ids = TurnToolCallIds()
                tool_round = 0
                max_rounds = get_settings().max_tool_rounds
                shared_budget = current_execution_budget()
                seen_prefixes = (
                    shared_budget.reference_prefixes if shared_budget else set[str]()
                )
                captured_refs: list[McpToolReference] = []
                captured_images: list[GeneratedFile] = []
                collected_tool_metadata: list[ToolCallMetadata] = (
                    self._always_active_skill_metadata(skill_runtime)
                )
                result_budget = _ToolResultBudget(
                    token_limit=self.get_token_limit_of_model(),
                    litellm_model=self.litellm_model,
                )
                call_budget = _ToolCallBudget.from_settings()
                turn_limits = _TurnLimits(max_rounds, call_budget, result_budget)
                activation_available = (
                    skill_runtime is not None
                    and skill_runtime.tool_definition is not None
                )
                forced_final = False
                answer_rounds = _RoundJoiner()
                reasoning_rounds = _RoundJoiner()
                answer_text: str | None = None
                reasoning_text: str | None = None

                def _keep_round(round_msg: _LiteLLMMessage) -> None:
                    # Every round's text and reasoning belong to the answer,
                    # as they do when the same turn is streamed.
                    nonlocal answer_text, reasoning_text
                    answer_rounds.start_round()
                    reasoning_rounds.start_round()
                    if round_msg.content:
                        text = self._strip_thinking_content(round_msg.content)
                        joined = answer_rounds.join(text) if text else ""
                        answer_text = (answer_text or "") + joined
                    reasoning = getattr(round_msg, "reasoning_content", None)
                    if reasoning:
                        joined = reasoning_rounds.join(reasoning)
                        reasoning_text = (reasoning_text or "") + joined

                _keep_round(msg)

                async def _follow_up_completion() -> bool:
                    """Run the next completion and refresh msg; False when empty."""
                    nonlocal response, usage, choice, msg
                    nonlocal completed_provider_calls
                    nonlocal cumulative_input_tokens, used_input_estimate
                    nonlocal context_input_token_estimate
                    nonlocal cumulative_output_tokens, used_output_estimate
                    nonlocal context_output_token_estimate
                    response = await self._observed_provider_call(
                        messages=messages,
                        litellm_kwargs=turn_limits.follow_up_kwargs(
                            tool_round, litellm_kwargs
                        ),
                        observer=provider_call_observer,
                        reason="tool_round",
                        retry_without_capability_safe=False,
                    )
                    completed_provider_calls += 1
                    request_input_tokens, request_was_estimated = (
                        self._resolve_request_input_tokens(
                            response=response,
                            messages=messages,
                            provider_tools=cast(
                                "list[dict[str, Any]]",
                                litellm_kwargs.get("tools") or [],
                            ),
                        )
                    )
                    cumulative_input_tokens += request_input_tokens
                    used_input_estimate = used_input_estimate or request_was_estimated
                    context_input_token_estimate = (
                        request_input_tokens if request_was_estimated else None
                    )
                    request_output_tokens, request_output_was_estimated = (
                        self._resolve_request_output_tokens(response=response)
                    )
                    finish_widget_model_call(
                        response, request_input_tokens, request_output_tokens
                    )
                    cumulative_output_tokens += request_output_tokens
                    used_output_estimate = (
                        used_output_estimate or request_output_was_estimated
                    )
                    context_output_token_estimate = (
                        request_output_tokens if request_output_was_estimated else None
                    )
                    usage = self._combine_usage(usage, self._extract_usage(response))
                    if not response.choices:
                        return False
                    choice = response.choices[0]
                    msg = choice.message
                    _keep_round(msg)
                    return True

                while (
                    msg.tool_calls
                    and choice.finish_reason != "length"
                    and (mcp_proxy or activation_available or delegation)
                ):
                    turn_limit = turn_limits.reached(tool_round)
                    if turn_limit is not None:
                        if forced_final:
                            logger.warning(
                                "[MCP] Model attempted tool calls after tools "
                                "were disabled; failing the turn"
                            )
                            raise OpenAIException(
                                "The model could not finish after reaching the "
                                "tool round limit.",
                                code="tool_round_limit",
                            )
                        forced_final = True
                        logger.warning(
                            f"[MCP] Reached {turn_limit.reached}; forcing a "
                            "final answer without tools"
                        )
                        refused = self._append_tool_round_limit_refusal(
                            messages,
                            refusal=turn_limit.refusal,
                            assistant_content=msg.content,
                            mcp_proxy=mcp_proxy,
                            calls=[
                                ProviderToolCall(
                                    call_id=call_ids.claim(tc.id),
                                    name=tc.function.name,
                                    arguments=tc.function.arguments,
                                )
                                for tc in msg.tool_calls
                            ],
                        )
                        collected_tool_metadata.extend(refused)
                        if not await _follow_up_completion():
                            break
                        continue
                    tool_round += 1

                    provider_calls = tuple(
                        ProviderToolCall(
                            call_id=call_ids.claim(tc.id),
                            provider_id=tc.id,
                            name=tc.function.name,
                            arguments=tc.function.arguments,
                        )
                        for tc in msg.tool_calls
                    )
                    activation = self._apply_skill_activation_tool_calls(
                        runtime=skill_runtime,
                        calls=provider_calls,
                        messages=cast("list[dict[str, object]]", messages),
                        provider_tools=cast(
                            "list[dict[str, object]]",
                            litellm_kwargs.get("tools") or [],
                        ),
                        assistant_content=msg.content,
                    )
                    collected_tool_metadata.extend(
                        self._skill_activation_metadata(activation)
                    )
                    external_calls = (
                        activation.external_calls
                        if activation is not None
                        else provider_calls
                    )
                    if not activation or not activation.assistant_message_appended:
                        messages.append(
                            _tool_request_message(provider_calls, msg.content)
                        )
                    if delegation is not None:
                        for call in external_calls:
                            if call.name != CONSULT_ASSISTANT_TOOL:
                                continue
                            async with aclosing(
                                delegation.call(
                                    call_id=call.call_id, arguments=call.arguments
                                )
                            ) as consultation_stream:
                                async for _ in consultation_stream:
                                    pass
                            captured_refs.extend(
                                delegation.references_for(call.call_id)
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call.call_id,
                                    "content": result_budget.admit(
                                        delegation.result_for(call.call_id)
                                        + "\n\n"
                                        + MCP_TOOL_REFERENCES_INSTRUCTION
                                    ),
                                }
                            )
                        external_calls = tuple(
                            call
                            for call in external_calls
                            if call.name != CONSULT_ASSISTANT_TOOL
                        )
                    if external_calls and mcp_proxy is None:
                        break

                    results: list[dict[str, Any]] = []
                    proxy_calls: list[tuple[str, dict[str, Any]]] = []
                    replies: _Replies = {}
                    # A request without a stream cannot ask the person, so a
                    # call that needs their confirmation is refused, never run,
                    # with every call under its id (_split_withheld_calls).
                    run_calls: list[ProviderToolCall] = []
                    unasked_calls: list[tuple[ProviderToolCall, str | None]] = []
                    over_limit_calls: list[ProviderToolCall] = []
                    if external_calls:
                        assert mcp_proxy is not None
                        proxy = mcp_proxy
                        allowed_tools = proxy.get_allowed_tool_names()
                        for call in external_calls:
                            if call.name not in allowed_tools:
                                raise OpenAIException(
                                    "The model requested an unauthorized tool.",
                                    code="unauthorized_tool",
                                )
                        kept_calls, unasked_calls = _split_withheld_calls(
                            proxy,
                            external_calls,
                            tool_call=lambda call: (
                                call.name,
                                self._try_parse_tool_arguments(call.arguments),
                            ),
                            call_id=lambda call: call.call_id,
                            needs_decision=lambda call: proxy.requires_confirmation(
                                call.name
                            ),
                        )
                        for call in kept_calls:
                            if proxy.requires_confirmation(call.name):
                                unasked_calls.append((call, None))
                            else:
                                run_calls.append(call)
                        run_calls, over_limit_calls = call_budget.split(run_calls)
                        proxy_calls = [
                            (
                                call.name,
                                self._parse_tool_arguments(call.arguments),
                            )
                            for call in run_calls
                        ]
                        if proxy_calls:
                            results = await mcp_proxy.call_tools_parallel(proxy_calls)

                    # Add tool results to messages. Resource content blocks are
                    # captured as McpToolReferences (buffered on completion for
                    # later persistence) and woven into the LLM-facing text via
                    # a structured MCP source context so the model can emit
                    # <inref/> markers without relying on server-specific shapes.
                    # Each call is also captured as ToolCallMetadata (buffered on
                    # completion) so the caller can persist arguments + result
                    # for replay on later turns, matching the streaming path.
                    for call, (_, call_args), result in zip(
                        run_calls, proxy_calls, results
                    ):
                        content_list = cast(
                            list[dict[str, Any]], result.get("content") or []
                        )
                        (
                            llm_text,
                            display_text,
                            refs_for_call,
                            images_for_call,
                        ) = _build_tool_result_with_references(
                            content_list=content_list,
                            tool_call_id=call.call_id,
                            mcp_tool_name=call.name,
                            existing_prefixes=seen_prefixes,
                        )
                        assert mcp_proxy is not None
                        keeps_structured = not result.get("is_error") and (
                            mcp_proxy.is_internal_tool(call.name)
                            or await _has_app_view(mcp_proxy, call.name)
                        )
                        captured_refs.extend(refs_for_call)
                        captured_images.extend(images_for_call)
                        result_status = "succeeded"
                        if result.get("is_error"):
                            llm_text = json.dumps(
                                {"error": llm_text or "Tool execution failed"}
                            )
                            display_text = llm_text
                            result_status = "failed"
                        assert mcp_proxy is not None
                        llm_text = mcp_proxy.model_result_text(llm_text)
                        replies[id(call)] = {
                            "role": "tool",
                            "tool_call_id": call.call_id,
                            "content": result_budget.admit(llm_text),
                        }
                        assert mcp_proxy is not None
                        server_name, tool_name, title = _tool_names(
                            mcp_proxy, call.name
                        )
                        collected_tool_metadata.append(
                            ToolCallMetadata(
                                server_name=server_name,
                                tool_name=tool_name,
                                title=title,
                                arguments=call_args,
                                tool_call_id=call.call_id,
                                approved=True,
                                result_status=result_status,
                                result=display_text,
                                mcp_tool_name=call.name,
                                upload_free_reference_ids=_upload_free_reference_ids(
                                    mcp_proxy, refs_for_call
                                ),
                                purpose=mcp_proxy.get_tool_purpose(call.name),
                                is_internal=mcp_proxy.is_internal_tool(call.name),
                                is_bundled=mcp_proxy.is_bundled_tool(call.name),
                                meta=result.get("meta") or None,
                                structured_content=(
                                    result.get("structured_content")
                                    if keeps_structured
                                    else None
                                ),
                            )
                        )
                    for call, reason in unasked_calls:
                        assert mcp_proxy is not None
                        unasked_args = self._try_parse_tool_arguments(call.arguments)
                        unasked_result = _withheld_result(
                            mcp_proxy, call.name, reason, can_ask=False
                        )
                        replies[id(call)] = {
                            "role": "tool",
                            "tool_call_id": call.call_id,
                            "content": json.dumps(unasked_result),
                        }
                        collected_tool_metadata.append(
                            _unasked_call_metadata(
                                mcp_proxy, call, unasked_args, unasked_result
                            )
                        )
                    for call in over_limit_calls:
                        assert mcp_proxy is not None
                        over_limit_args = self._try_parse_tool_arguments(call.arguments)
                        replies[id(call)] = {
                            "role": "tool",
                            "tool_call_id": call.call_id,
                            "content": json.dumps({"error": TOOL_CALL_LIMIT_MESSAGE}),
                        }
                        collected_tool_metadata.append(
                            _over_limit_call_metadata(mcp_proxy, call, over_limit_args)
                        )
                    # The replies follow the calls, whatever became of each.
                    messages.extend(replies[id(call)] for call in external_calls)
                    if external_calls:
                        assert mcp_proxy is not None
                        await self._refresh_mcp_tools_after_round(
                            mcp_proxy=mcp_proxy,
                            eneo_tools=provider_input.built_in_tools,
                            tool_names=[call.name for call in external_calls],
                            litellm_kwargs=litellm_kwargs,
                            skill_runtime=skill_runtime,
                            messages=cast("list[dict[str, object]]", messages),
                        )
                    self._note_tool_rounds_left(
                        messages, rounds_left=max_rounds - tool_round
                    )
                    if not await _follow_up_completion():
                        break

                if captured_refs:
                    completion.mcp_tool_references = captured_refs
                if captured_images:
                    completion.generated_images = captured_images
                if collected_tool_metadata:
                    completion.tool_calls_metadata = collected_tool_metadata
                if msg.content is not None:
                    raw_bytes = msg.content.encode("utf-8")
                    completion.raw_text_bytes = len(raw_bytes)
                    completion.raw_text_sha256 = hashlib.sha256(raw_bytes).hexdigest()
                    if choice.finish_reason == "length":
                        completion.raw_text = msg.content
                completion.text = answer_text
                completion.reasoning_content = reasoning_text
                completion.provider_response_id = extract_provider_response_id(response)
                completion.stop = choice.finish_reason == "stop"
                completion.finish_reason = choice.finish_reason
                if delegation is not None:
                    completion.consultations = deepcopy(delegation.consultations)

            if used_input_estimate:
                completion.input_token_estimate = cumulative_input_tokens
                if usage is not None:
                    usage = usage.model_copy(update={"prompt_tokens": None})
            if used_output_estimate:
                completion.output_token_estimate = cumulative_output_tokens
                if usage is not None:
                    usage = usage.model_copy(update={"completion_tokens": None})
            completion.context_input_token_estimate = context_input_token_estimate
            completion.context_output_token_estimate = context_output_token_estimate
            completion.usage = usage
            logger.info(
                f"[TenantModelAdapter] {self.litellm_model}: Completion successful"
            )
            return completion

        except (
            ProviderCallObserverError,
            TypedIOValidationException,
            ProviderStreamError,
        ):
            raise
        except Exception as exc:
            # A provider's error can echo the prompt: log its kinds, not its text.
            log_error(
                logger,
                logging.ERROR,
                "[TenantModelAdapter] Unexpected error for %s",
                self.litellm_model,
                error=exc,
                extra={
                    "provider_type": self.provider_type,
                    "model": self.litellm_model,
                    "operation": "completion",
                },
            )
            if isinstance(
                exc,
                (
                    OpenAIException,
                    APIKeyNotConfiguredException,
                    UnknownModelCapacityError,
                    ContextWindowExceededError,
                ),
            ):
                raise
            litellm_transport.raise_public_litellm_error(
                exc,
                provider_type=self.provider_type,
                is_unavailable=_is_provider_unavailable_error,
                raise_unavailable=lambda error: self._raise_provider_unavailable(
                    phase="completion", exc=error
                ),
                retry_without_capability_safe=completed_provider_calls == 0,
            )

    async def _request_completion(
        self,
        *,
        phase: str,
        retry_without_capability_safe: bool = False,
        **kwargs: Any,
    ) -> Any:
        try:
            response = await _acompletion_call(**kwargs)
        except TypedIOValidationException:
            raise
        except asyncio.CancelledError:
            settle_provider_request(known=False)
            raise
        except Exception as exc:
            if litellm_transport.classify_stream_failure(exc) is None:
                # Not raised by the provider call, so not the provider's
                # failure: a stream reports it as Eneo's own, and a plain
                # request maps it where it is caught.
                settle_provider_request(known=False)
                raise
            try:
                litellm_transport.raise_public_litellm_error(
                    exc,
                    provider_type=self.provider_type,
                    is_unavailable=_is_provider_unavailable_error,
                    raise_unavailable=lambda error: self._raise_provider_unavailable(
                        phase=phase, exc=error
                    ),
                    retry_without_capability_safe=retry_without_capability_safe,
                )
            except ProviderRejectedRequestException:
                settle_provider_request(known=True)
                raise
            except Exception:
                settle_provider_request(known=False)
                raise
        if not kwargs.get("stream"):
            settle_provider_request(known=True)
        return response

    async def _observed_provider_call(
        self,
        *,
        messages: list[dict[str, Any]],
        litellm_kwargs: dict[str, Any],
        observer: ProviderCallObserver | None,
        reason: ProviderCallReason,
        retry_without_capability_safe: bool,
    ) -> _LiteLLMResponse:
        litellm_kwargs = self._prepare_dispatch_kwargs(messages, litellm_kwargs)
        stream = native_json_request(litellm_kwargs) and "stream" in (
            _get_supported_openai_params(self.litellm_model) or ()
        )
        if stream:
            litellm_kwargs = {
                **litellm_kwargs,
                "stream_options": {"include_usage": True},
            }
        call_id: UUID | None = None
        if observer is not None:
            request = build_provider_call_request_facts(
                requested_model=self.litellm_model,
                provider=self.provider_type,
                messages=cast("list[dict[str, object]]", messages),
                request_kwargs=cast(
                    "dict[str, object]", {**litellm_kwargs, "stream": stream}
                ),
                reason=reason,
            )
            call_id = await observer.started(request)

        try:
            async with ProviderStreamCollector() as collector:
                received = await self._request_completion(
                    phase="completion",
                    retry_without_capability_safe=retry_without_capability_safe,
                    model=self.litellm_model,
                    messages=messages,
                    stream=stream,
                    drop_params=True,
                    **litellm_kwargs,
                )
                response = cast(
                    _LiteLLMResponse,
                    await collector.collect(received, request=litellm_kwargs)
                    if stream
                    else received,
                )
            if stream:
                settle_provider_request(known=True)
        except ProviderJsonWhitespaceAbort:
            settle_provider_request(known=False)
            if observer is not None and call_id is not None:
                await observer.outcome_unknown(call_id, "request_cancelled")
            raise
        except asyncio.CancelledError:
            settle_provider_request(known=False)
            if observer is not None and call_id is not None:
                await observer.outcome_unknown(call_id, "request_cancelled")
            raise
        except StepDeadlineExceeded:
            if observer is not None and call_id is not None:
                await observer.rejected(call_id, "budget_exhausted")
            raise
        except TypedIOValidationException:
            raise
        except ProviderCapabilityRejectedException:
            if observer is not None and call_id is not None:
                await observer.rejected(call_id, "response_format_rejected")
            raise
        except ProviderRejectedRequestException:
            if observer is not None and call_id is not None:
                await observer.rejected(call_id, "provider_rejected")
            raise
        except Exception:
            settle_provider_request(known=False)
            if observer is not None and call_id is not None:
                await observer.outcome_unknown(call_id, "provider_error")
            raise

        if observer is not None and call_id is not None:
            usage = self._extract_usage(response)
            try:
                await observer.completed(
                    call_id,
                    CompletionCallResultFacts(
                        response_model=getattr(response, "model", None),
                        provider_response_id=extract_provider_response_id(response),
                        num_tokens_input=(
                            usage.prompt_tokens if usage is not None else None
                        ),
                        num_tokens_output=(
                            usage.completion_tokens if usage is not None else None
                        ),
                    ),
                )
            except ProviderCallObserverError as exc:
                # The plain base error is reserved for failures before provider I/O.
                # Keep typed persistence subclasses intact, but contain a custom or
                # test observer that violates the phase contract after work completed.
                if type(exc) is ProviderCallObserverError:
                    raise RuntimeError(
                        "Provider-call observation failed after provider I/O."
                    ) from exc
                raise
        return response

    @override
    async def prepare_streaming(
        self,
        context: "Context",
        model_kwargs: ModelKwargs | dict[str, Any] | None = None,
        mcp_proxy: "MCPProxySession | None" = None,
        skill_runtime: SkillActivationRuntime | None = None,
        useful_output_reserve_tokens: int | None = None,
        prepared_request: CompletionRequestPackage | None = None,
        **kwargs: Any,
    ) -> PreparedModelStream:
        """
        Initialize streaming completion from tenant model.
        Phase 1: Create stream connection before EventSourceResponse.

        Args:
            context: Conversation context with messages
            model_kwargs: Model parameters (temperature, etc.)
            mcp_proxy: Optional MCP proxy session for tool execution
            **kwargs: Additional kwargs

        Returns:
            AsyncIterator: Stream of completion chunks

        Raises:
            APIKeyNotConfiguredException: If credentials are invalid
            OpenAIException: For API errors, rate limits, network issues
        """
        self.get_token_limit_of_model()
        # Prepare LiteLLM kwargs with credentials and provider-specific handling
        litellm_kwargs = self._prepare_kwargs(model_kwargs=model_kwargs, **kwargs)

        provider_input = self.prepare_provider_input(
            context,
            mcp_proxy=mcp_proxy,
            skill_runtime=skill_runtime,
        )
        provider_input = self._use_prepared_request(
            provider_input, litellm_kwargs, prepared_request
        )
        messages = provider_input.messages

        # Check which params will be dropped and log effective params
        dropped = self._get_dropped_params(litellm_kwargs)

        logger.info(
            f"[TenantModelAdapter] Creating streaming connection to {self.litellm_model} "
            f"with {len(messages)} messages, params: {self._get_effective_params(litellm_kwargs, dropped)}"
        )

        if useful_output_reserve_tokens is None:
            useful_output_reserve_tokens = (
                prepared_request.useful_output_reserve_tokens
                if prepared_request is not None
                else DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS
            )
        elif prepared_request is not None:
            useful_output_reserve_tokens = max(
                useful_output_reserve_tokens,
                prepared_request.useful_output_reserve_tokens,
            )
        litellm_kwargs["useful_output_reserve_tokens"] = useful_output_reserve_tokens
        try:
            # Request usage info on the final chunk when the provider returns it.
            stream = cast(
                AsyncIterator[_LiteLLMStreamChunk],
                await self._request_completion(
                    phase="stream_preparation",
                    model=self.litellm_model,
                    messages=messages,
                    stream=True,
                    drop_params=True,
                    stream_options={"include_usage": True},
                    **self._prepare_dispatch_kwargs(messages, litellm_kwargs),
                ),
            )

            logger.info(
                f"[TenantModelAdapter] {self.litellm_model}: Stream connection created successfully"
            )
            return PreparedModelStream(
                stream=stream,
                messages=messages,
                kwargs=litellm_kwargs,
                mcp_proxy=mcp_proxy,
                skill_runtime=skill_runtime,
                delegation=current_assistant_delegation(),
                has_tools=bool(provider_input.tools),
                eneo_tools=provider_input.built_in_tools,
            )

        except TypedIOValidationException:
            raise
        except Exception as exc:
            log_error(
                logger,
                logging.ERROR,
                "[TenantModelAdapter] Unexpected error creating stream for %s",
                self.litellm_model,
                error=exc,
                extra={
                    "provider_type": self.provider_type,
                    "model": self.litellm_model,
                    "operation": "stream_preparation",
                },
            )
            if isinstance(
                exc,
                (
                    OpenAIException,
                    APIKeyNotConfiguredException,
                    UnknownModelCapacityError,
                    ContextWindowExceededError,
                ),
            ):
                raise
            litellm_transport.raise_public_litellm_error(
                exc,
                provider_type=self.provider_type,
                is_unavailable=_is_provider_unavailable_error,
                raise_unavailable=lambda error: self._raise_provider_unavailable(
                    phase="stream_preparation", exc=error
                ),
            )

    @override
    async def iterate_stream(
        self,
        stream: PreparedModelStream | AsyncIterator[_LiteLLMStreamChunk],
        context: Optional["Context"] = None,
        model_kwargs: ModelKwargs | dict[str, Any] | None = None,
        require_tool_approval: bool = False,
        approval_manager: "ToolApprovalManager | None" = None,
        approval_context: dict[str, Any] | None = None,
        pending_approval_ids: set[str] | None = None,
    ) -> AsyncGenerator[Completion, None]:
        """
        Iterate streaming response from tenant model.
        Phase 2: Iterate pre-created stream inside EventSourceResponse.

        Handles both thinking-block stripping (Qwen3) and MCP tool call
        accumulation/execution with multi-turn loop support.

        Args:
            stream: Stream from prepare_streaming()
            context: Optional conversation context (for logging)
            model_kwargs: Optional model parameters (for logging)
            require_tool_approval: Whether external MCP tool calls need user approval
            approval_manager: Manager for tool approval flow
            approval_context: Context map with tenant_id, user_id, session_id, assistant_id.
                With a manager, it means the person can be asked: a tool that
                requires confirmation is asked about, and refused without them.
            pending_approval_ids: Mutable set to track approvals for disconnect cleanup

        Yields:
            Completion: Chunks of completion (yields error events for mid-stream failures)
        """
        # The provider stream currently being read. Each tool round replaces
        # it; whichever one is active when the loop ends is closed below.
        active_provider_stream: AsyncIterator[_LiteLLMStreamChunk] | None = None
        try:
            logger.info(
                f"[TenantModelAdapter] {self.litellm_model}: Starting stream iteration"
            )

            prepared = stream if isinstance(stream, PreparedModelStream) else None
            source_stream = (
                prepared.stream
                if prepared
                else cast(AsyncIterator[_LiteLLMStreamChunk], stream)
            )
            active_provider_stream = source_stream
            mcp_proxy = prepared.mcp_proxy if prepared else None
            skill_runtime = prepared.skill_runtime if prepared else None
            delegation = prepared.delegation if prepared else None
            activation_available = (
                skill_runtime is not None and skill_runtime.tool_definition is not None
            )
            questions_available = self._offers_questions(prepared)
            always_active_metadata = self._always_active_skill_metadata(skill_runtime)
            if always_active_metadata:
                yield Completion(
                    response_type=ResponseType.TOOL_CALL,
                    tool_calls_metadata=always_active_metadata,
                )
            mcp_tools_active = bool(mcp_proxy and prepared and prepared.has_tools)

            def _allowed_tool_names() -> set[str]:
                # Read live: a refresh after a tool round can activate tools.
                return mcp_proxy.get_allowed_tool_names() if mcp_proxy else set()

            def _resolve_tool_names(name: str) -> tuple[str, str, str | None]:
                return _tool_names(mcp_proxy, name)

            def _tool_purpose(name: str) -> str | None:
                return mcp_proxy.get_tool_purpose(name) if mcp_proxy else None

            def _tool_is_internal(name: str) -> bool:
                return mcp_proxy.is_internal_tool(name) if mcp_proxy else False

            def _tool_is_bundled(name: str) -> bool:
                return mcp_proxy.is_bundled_tool(name) if mcp_proxy else False

            call_ids = TurnToolCallIds()

            # Shared state for tool call accumulation and usage across stream draining
            class _StreamResult:
                def __init__(self) -> None:
                    super().__init__()
                    self.has_tool_calls: bool = False
                    self.tool_calls_acc: dict[int, _AccumulatedToolCall] = {}
                    self.assistant_content: list[str] = []
                    self.raw_text_bytes: int | None = None
                    self.raw_text_hasher = hashlib.sha256()
                    self.finish_reason: str = UNKNOWN_FINISH_REASON
                    self.usage: TokenUsage | None = None
                    self.drained_a_stream: bool = False
                    self.cumulative_input_tokens = 0
                    self.used_input_estimate = False
                    self.context_input_token_estimate: int | None = None
                    self.reasoning_content: list[str] = []
                    self.cumulative_output_tokens = 0
                    self.used_output_estimate = False
                    self.context_output_token_estimate: int | None = None
                    self.answer_rounds = _RoundJoiner()
                    self.reasoning_rounds = _RoundJoiner()

                def usage_completion(self, *, stop: bool) -> Completion:
                    usage = self.usage
                    if self.used_input_estimate and usage is not None:
                        usage = usage.model_copy(update={"prompt_tokens": None})
                    if self.used_output_estimate and usage is not None:
                        usage = usage.model_copy(update={"completion_tokens": None})
                    return Completion(
                        response_type=None if stop else ResponseType.TOKEN_USAGE,
                        text="",
                        stop=stop,
                        finish_reason=self.finish_reason if stop else None,
                        usage=usage,
                        input_token_estimate=(
                            self.cumulative_input_tokens
                            if self.used_input_estimate
                            else None
                        ),
                        context_input_token_estimate=self.context_input_token_estimate,
                        output_token_estimate=(
                            self.cumulative_output_tokens
                            if self.used_output_estimate
                            else None
                        ),
                        context_output_token_estimate=self.context_output_token_estimate,
                    )

            result = _StreamResult()

            async def _drain_stream(
                s: AsyncIterator[_LiteLLMStreamChunk],
                res: _StreamResult,
                *,
                request_messages: list[dict[str, Any]] | None = None,
                provider_tools: list[dict[str, Any]] | None = None,
                emit_pending: bool = True,
            ) -> AsyncIterator[Completion]:
                """Drain a stream: yield text Completions, accumulate tool calls into res.

                ``emit_pending=False`` suppresses the early "pending" TOOL_CALL
                events. Used for the forced toolless final response: a provider
                that ignores tool_choice="none" would otherwise surface a
                pending step that nothing ever resolves, and that unresolved
                status would be persisted.
                """
                buffer = ""
                inside_thinking = False
                thinking_stripped = False
                pending_emitted: set[int] = set()
                argument_deltas = _ArgumentDeltas()
                request_usage: TokenUsage | None = None
                request_prompt_tokens = 0
                provider_reported_prompt_tokens = False
                request_completion_tokens = 0
                provider_reported_completion_tokens = False
                res.has_tool_calls = False
                res.tool_calls_acc = {}
                res.assistant_content = []
                res.raw_text_bytes = None
                res.raw_text_hasher = hashlib.sha256()
                res.finish_reason = UNKNOWN_FINISH_REASON
                res.reasoning_content = []
                res.answer_rounds.start_round()
                res.reasoning_rounds.start_round()
                if res.usage is not None:
                    res.usage = res.usage.model_copy(
                        update={
                            "context_prompt_tokens": None,
                            "context_completion_tokens": None,
                        }
                    )

                async for chunk in _settled_provider_stream(s):
                    # Capture usage from final chunk (when stream_options include_usage is set)
                    chunk_usage_obj = getattr(chunk, "usage", None)
                    if chunk_usage_obj:
                        chunk_usage = self._extract_usage(chunk)
                        if chunk_usage:
                            # Provider usage chunks are snapshots of this round. Some
                            # omit unchanged fields, including reasoning on the last chunk.
                            if request_usage is None:
                                request_usage = chunk_usage
                            else:
                                request_usage = request_usage.model_copy(
                                    update=chunk_usage.model_dump(exclude_none=True)
                                )
                            if chunk_usage.prompt_tokens is not None:
                                request_prompt_tokens = chunk_usage.prompt_tokens
                                provider_reported_prompt_tokens = True
                            if chunk_usage.completion_tokens is not None:
                                request_completion_tokens = (
                                    chunk_usage.completion_tokens
                                )
                                provider_reported_completion_tokens = True

                    if not chunk.choices:
                        continue

                    delta = chunk.choices[0].delta
                    finish_reason = chunk.choices[0].finish_reason
                    if finish_reason is not None:
                        res.finish_reason = finish_reason

                    # Forward provider reasoning/thinking deltas (e.g. Anthropic
                    # extended thinking surfaced by LiteLLM as reasoning_content)
                    # as REASONING chunks. Kept separate from text so it never
                    # pollutes the persisted answer.
                    reasoning_delta = getattr(delta, "reasoning_content", None)
                    if reasoning_delta:
                        res.reasoning_content.append(reasoning_delta)
                        yield Completion(
                            reasoning_content=res.reasoning_rounds.join(
                                reasoning_delta
                            ),
                            response_type=ResponseType.REASONING,
                        )

                    # Accumulate tool call deltas
                    if delta.tool_calls:
                        res.has_tool_calls = True
                        for tc_delta in delta.tool_calls:
                            idx = tc_delta.index
                            if idx not in res.tool_calls_acc:
                                res.tool_calls_acc[idx] = {
                                    "id": None,
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                }
                            if tc_delta.id and not res.tool_calls_acc[idx]["id"]:
                                res.tool_calls_acc[idx]["id"] = call_ids.claim(
                                    tc_delta.id
                                )
                            if tc_delta.function:
                                fn = tc_delta.function
                                if fn.name:
                                    res.tool_calls_acc[idx]["function"]["name"] = (
                                        fn.name
                                    )
                                if fn.arguments:
                                    res.tool_calls_acc[idx]["function"][
                                        "arguments"
                                    ] += fn.arguments

                        # Surface each call as a "pending" step as soon as its
                        # name and id are known — argument JSON for many parallel
                        # calls can take tens of seconds to generate, and the
                        # stream is otherwise silent for that whole window.
                        if mcp_tools_active and emit_pending:
                            for idx, acc in res.tool_calls_acc.items():
                                if idx in pending_emitted:
                                    continue
                                call_id = acc["id"]
                                name = acc["function"]["name"]
                                if (
                                    not call_id
                                    or not name
                                    or name not in _allowed_tool_names()
                                ):
                                    continue
                                server_name, tool_name, title = _resolve_tool_names(
                                    name
                                )
                                pending_emitted.add(idx)
                                yield Completion(
                                    response_type=ResponseType.TOOL_CALL,
                                    tool_calls_metadata=[
                                        ToolCallMetadata(
                                            server_name=server_name,
                                            tool_name=tool_name,
                                            title=title,
                                            arguments=None,
                                            tool_call_id=call_id,
                                            result_status="pending",
                                            mcp_tool_name=name,
                                            purpose=_tool_purpose(name),
                                            is_internal=_tool_is_internal(name),
                                            is_bundled=_tool_is_bundled(name),
                                        )
                                    ],
                                )

                        # Forward the arguments of announced calls as they are
                        # written, so a client can show them before the call runs.
                        for idx in sorted(
                            {tc_delta.index for tc_delta in delta.tool_calls}
                            & pending_emitted
                        ):
                            acc = res.tool_calls_acc[idx]
                            piece = argument_deltas.next(
                                idx, acc["function"]["arguments"]
                            )
                            if piece:
                                yield Completion(
                                    response_type=ResponseType.TOOL_CALL_DELTA,
                                    tool_call_id=acc["id"],
                                    arguments_delta=piece,
                                )

                    # Handle text content with thinking-block stripping
                    content = delta.content

                    if content is not None:
                        raw_bytes = content.encode("utf-8")
                        res.raw_text_bytes = (res.raw_text_bytes or 0) + len(raw_bytes)
                        res.raw_text_hasher.update(raw_bytes)
                    if content:
                        res.assistant_content.append(content)
                        buffer += content

                        if "<think>" in buffer and not inside_thinking:
                            inside_thinking = True
                            pre_think = buffer.split("<think>")[0]
                            if pre_think.strip():
                                yield Completion(text=res.answer_rounds.join(pre_think))
                            buffer = buffer[buffer.index("<think>") :]

                        if inside_thinking and "</think>" in buffer:
                            inside_thinking = False
                            thinking_stripped = True
                            post_think = buffer.split("</think>", 1)[1].lstrip()
                            buffer = post_think
                            if buffer:
                                yield Completion(text=res.answer_rounds.join(buffer))
                                buffer = ""

                        if not inside_thinking and buffer and not thinking_stripped:
                            yield Completion(text=res.answer_rounds.join(buffer))
                            buffer = ""
                        elif not inside_thinking and buffer and thinking_stripped:
                            yield Completion(text=res.answer_rounds.join(buffer))
                            buffer = ""

                    # Handle final chunk (flush buffer but don't yield stop yet)
                    if finish_reason:
                        if buffer and not inside_thinking:
                            cleaned = self._strip_thinking_content(buffer)
                            if cleaned:
                                yield Completion(text=res.answer_rounds.join(cleaned))
                        buffer = ""

                res.usage = (
                    self._combine_usage(res.usage, request_usage)
                    if res.drained_a_stream
                    else request_usage
                )
                res.drained_a_stream = True
                if provider_reported_prompt_tokens:
                    res.cumulative_input_tokens += request_prompt_tokens
                    res.context_input_token_estimate = None
                elif request_messages is not None:
                    measurement = measure_provider_input_tokens(
                        request_messages,
                        provider_tools or [],
                        self.litellm_model,
                    )
                    request_prompt_tokens = measurement.tokens
                    res.cumulative_input_tokens += measurement.tokens
                    res.used_input_estimate = True
                    res.context_input_token_estimate = measurement.tokens

                if provider_reported_completion_tokens:
                    res.cumulative_output_tokens += request_completion_tokens
                    res.context_output_token_estimate = None
                else:
                    tool_call_payload = (
                        json.dumps(
                            list(res.tool_calls_acc.values()),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        if res.tool_calls_acc
                        else ""
                    )
                    request_output_tokens = self._estimate_request_output_tokens(
                        content="".join(res.assistant_content) or None,
                        reasoning_content="".join(res.reasoning_content) or None,
                        tool_call_payload=tool_call_payload,
                    )
                    request_completion_tokens = request_output_tokens
                    res.cumulative_output_tokens += request_output_tokens
                    res.used_output_estimate = True
                    res.context_output_token_estimate = request_output_tokens
                finish_widget_model_call(
                    s, request_prompt_tokens, request_completion_tokens
                )
                for idx in sorted(pending_emitted):
                    acc = res.tool_calls_acc[idx]
                    piece = argument_deltas.next(
                        idx, acc["function"]["arguments"], flush=True
                    )
                    if piece:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL_DELTA,
                            tool_call_id=acc["id"],
                            arguments_delta=piece,
                        )

                if current_execution_budget() is not None:
                    # Keep completed model-round usage before a child blocks in
                    # a tool or approval. Cancellation must not erase that work.
                    yield res.usage_completion(stop=False)

            # --- Drain initial stream ---
            async for comp in _drain_stream(
                source_stream,
                result,
                request_messages=list(prepared.messages) if prepared else None,
                provider_tools=cast(
                    "list[dict[str, Any]]",
                    prepared.kwargs.get("tools") or [],
                )
                if prepared
                else None,
            ):
                yield comp

            # --- Built-in activation and MCP tool call loop ---
            max_rounds = get_settings().max_tool_rounds
            tool_round = 0
            # Set once a limit ended tool use and a final answer was forced.
            turn_limit: _TurnLimit | None = None
            if (
                result.has_tool_calls
                and prepared
                and prepared.has_tools
                and (
                    mcp_proxy
                    or activation_available
                    or questions_available
                    or delegation
                )
            ):
                messages = prepared.messages
                litellm_kwargs = prepared.kwargs
                eneo_tools: list[dict[str, Any]] = prepared.eneo_tools

                result_budget = _ToolResultBudget(
                    token_limit=self.get_token_limit_of_model(),
                    litellm_model=self.litellm_model,
                )
                call_budget = _ToolCallBudget.from_settings()

                turn_limits = _TurnLimits(
                    max_rounds=max_rounds,
                    call_budget=call_budget,
                    result_budget=result_budget,
                )

                async def next_tool_response() -> AsyncIterator[_LiteLLMStreamChunk]:
                    request_kwargs = turn_limits.follow_up_kwargs(
                        tool_round, litellm_kwargs
                    )
                    return cast(
                        AsyncIterator[_LiteLLMStreamChunk],
                        await self._request_completion(
                            phase="stream_iteration",
                            model=self.litellm_model,
                            messages=messages,
                            stream=True,
                            drop_params=True,
                            stream_options={"include_usage": True},
                            **self._prepare_dispatch_kwargs(messages, request_kwargs),
                        ),
                    )

                while result.has_tool_calls and not turn_limits.reached(tool_round):
                    tool_round += 1
                    logger.info(f"[MCP] Tool round {tool_round}")

                    # Reconstruct tool calls from accumulator
                    tool_calls: list[_AccumulatedToolCall] = [
                        result.tool_calls_acc[idx]
                        for idx in sorted(result.tool_calls_acc.keys())
                    ]
                    if any(
                        not tool_call["id"] or not tool_call["function"]["name"]
                        for tool_call in tool_calls
                    ):
                        raise OpenAIException(
                            "The model produced an invalid tool call.",
                            code="invalid_tool_call",
                        )

                    # Every call of the round: a consultation is answered under
                    # the request that names them all.
                    requested_calls = tool_calls
                    internal_round = self._close_internal_tool_calls(
                        skill_runtime=skill_runtime,
                        calls=tool_calls,
                        messages=messages,
                        provider_id_for=call_ids.provider_id_for,
                        provider_tools=cast(
                            "list[dict[str, object]]",
                            litellm_kwargs.get("tools") or [],
                        ),
                        assistant_content="".join(result.assistant_content) or None,
                        resolve_tool_names=_resolve_tool_names,
                        tool_purpose=_tool_purpose,
                        tool_is_internal=_tool_is_internal,
                        tool_is_bundled=_tool_is_bundled,
                    )
                    activation = internal_round.activation
                    tool_calls = internal_round.tool_calls
                    if internal_round.metadata:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=internal_round.metadata,
                        )
                    if internal_round.ends_turn:
                        # The person answers the question in their next
                        # message: the turn ends with it as its last step.
                        result.has_tool_calls = False
                        break
                    request_appended = bool(
                        activation and activation.assistant_message_appended
                    )
                    consultation_calls = _consultation_calls(delegation, tool_calls)
                    if delegation is not None and consultation_calls:
                        async for event in self._consult_specialists(
                            delegation=delegation,
                            calls=consultation_calls,
                            requested_calls=(
                                [] if request_appended else requested_calls
                            ),
                            assistant_content="".join(result.assistant_content) or None,
                            messages=messages,
                            result_budget=result_budget,
                        ):
                            yield event
                        request_appended = True
                        tool_calls = [
                            tc for tc in tool_calls if tc not in consultation_calls
                        ]
                    if tool_calls and mcp_proxy is None:
                        break

                    if not tool_calls:
                        if activation and activation.deferred_calls:
                            deferred_metadata: list[ToolCallMetadata] = []
                            for call in activation.deferred_calls:
                                server_name, tool_name, title = _resolve_tool_names(
                                    call.name
                                )
                                deferred_metadata.append(
                                    ToolCallMetadata(
                                        server_name=server_name,
                                        tool_name=tool_name,
                                        title=title,
                                        tool_call_id=call.call_id,
                                        result_status="deferred",
                                        upload_free_reference_ids=_upload_free_reference_ids(
                                            mcp_proxy
                                        ),
                                        purpose=_tool_purpose(call.name),
                                        is_internal=_tool_is_internal(call.name),
                                        is_bundled=_tool_is_bundled(call.name),
                                        result=json.dumps(
                                            {
                                                "deferred": True,
                                                "reason": "skill_context_updated",
                                                "retryable": True,
                                            }
                                        ),
                                        mcp_tool_name=call.name,
                                    )
                                )
                            yield Completion(
                                response_type=ResponseType.TOOL_CALL,
                                tool_calls_metadata=deferred_metadata,
                            )
                        follow_up = await next_tool_response()
                        active_provider_stream = follow_up
                        async for comp in _drain_stream(
                            follow_up,
                            result,
                            request_messages=list(messages),
                            provider_tools=cast(
                                "list[dict[str, Any]]",
                                litellm_kwargs.get("tools") or [],
                            ),
                        ):
                            yield comp
                        continue

                    # Security validation
                    assert mcp_proxy is not None
                    allowed_tools = _allowed_tool_names()
                    for tc in tool_calls:
                        name = tc["function"]["name"]
                        if name not in allowed_tools:
                            raise OpenAIException(
                                "The model requested an unauthorized tool.",
                                code="unauthorized_tool",
                            )

                    # Build tool metadata for frontend
                    tool_metadata: list[ToolCallMetadata] = []
                    for tc in tool_calls:
                        name = tc["function"]["name"]
                        args = self._try_parse_tool_arguments(
                            tc["function"]["arguments"]
                        )
                        sname, tname, title = _tool_names(mcp_proxy, name)
                        tool_metadata.append(
                            ToolCallMetadata(
                                server_name=sname,
                                tool_name=tname,
                                title=title,
                                arguments=args,
                                tool_call_id=tc["id"],
                                mcp_tool_name=name,
                                # A call that never runs produced no sources.
                                upload_free_reference_ids=_upload_free_reference_ids(
                                    mcp_proxy
                                ),
                                purpose=mcp_proxy.get_tool_purpose(name),
                                is_internal=mcp_proxy.is_internal_tool(name),
                                is_bundled=mcp_proxy.is_bundled_tool(name),
                            )
                        )
                    # A provider can reuse a call ID within a round. Keep the
                    # parsed metadata beside the call all the way to its result.
                    round_calls: list[_RoundCall] = list(
                        zip(tool_calls, tool_metadata, strict=True)
                    )

                    # Offer only calls that could all run if the person approves.
                    # Unattended turns remove calls requiring confirmation before
                    # applying the limit, so those denials leave capacity available.
                    round_approval_manager = (
                        approval_manager
                        if require_tool_approval or approval_context is not None
                        else None
                    )
                    can_ask = round_approval_manager is not None
                    # Where nobody can be asked, only a confirmation is a
                    # decision this turn; the person's approval is not sought.
                    asks_approval = require_tool_approval and can_ask
                    # A reused id under which a call needs a decision is
                    # withheld whole, before the window, so it takes no place.
                    round_calls, withheld_calls = _split_withheld_calls(
                        mcp_proxy,
                        round_calls,
                        tool_call=lambda call: (
                            call[0]["function"]["name"],
                            _tool_metadata_arguments(call[1]),
                        ),
                        call_id=lambda call: call[0]["id"],
                        needs_decision=lambda call: _needs_decision(
                            mcp_proxy, call[1], require_tool_approval=asks_approval
                        ),
                    )
                    replies: _Replies = {}
                    # The withheld calls are decided now, so their denials
                    # reach the reader before another call of the round can
                    # end the turn with an error. Their replies wait for the
                    # order of the calls.
                    withheld_metadata = _answer_withheld_calls(
                        mcp_proxy,
                        withheld_calls,
                        can_ask=can_ask,
                        replies=replies,
                    )
                    if withheld_metadata:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=withheld_metadata,
                        )
                    window = call_budget.available if can_ask else len(tool_calls)
                    # The calls cut here are never decided: each ends as an
                    # over-limit record.
                    decision_calls = round_calls[:window]
                    over_limit_calls = round_calls[window:]
                    decision_metadata = [metadata for _, metadata in decision_calls]

                    # Approval flow: who decides each call (_approval_round).
                    auto_approved_ids, confirmation_call_ids, approval_metadata = (
                        _approval_round(
                            mcp_proxy,
                            decision_metadata,
                            require_tool_approval=require_tool_approval,
                        )
                    )
                    decision_map: dict[str, tuple[bool, str | None]] = {
                        call_id: (True, None) for call_id in auto_approved_ids
                    }
                    timed_out = False
                    # Calls refused because nobody can be asked in this turn.
                    unasked_call_ids: set[str] = set()
                    if round_approval_manager is not None and approval_metadata:
                        if approval_context is None:
                            raise OpenAIException(
                                "Missing approval context for tool approval flow"
                            )

                        approval_id = str(uuid.uuid4())
                        tool_call_ids = [
                            tm.tool_call_id
                            for tm in approval_metadata
                            if tm.tool_call_id is not None
                        ]
                        if pending_approval_ids is not None:
                            pending_approval_ids.add(approval_id)

                        await round_approval_manager.request_approval(
                            approval_id=approval_id,
                            tool_call_ids=tool_call_ids,
                            tenant_id=approval_context["tenant_id"],
                            user_id=approval_context["user_id"],
                            session_id=approval_context["session_id"],
                            assistant_id=approval_context.get("assistant_id"),
                        )

                        yield Completion(
                            response_type=ResponseType.TOOL_APPROVAL_REQUIRED,
                            tool_calls_metadata=approval_metadata,
                            approval_id=approval_id,
                        )

                        # Waiting on the user is not execution time: an
                        # orchestrated turn's deadlines pause meanwhile.
                        approval_budget = current_execution_budget()
                        async with (
                            approval_budget.pause()
                            if approval_budget is not None
                            else nullcontext()
                        ):
                            wait_result = (
                                await round_approval_manager.wait_for_approval(
                                    approval_id
                                )
                            )
                        if pending_approval_ids is not None:
                            pending_approval_ids.discard(approval_id)
                        timed_out = wait_result.timed_out
                        decision_map.update(
                            {
                                d.tool_call_id: (d.approved, d.reason)
                                for d in wait_result.decisions
                            }
                        )

                        if timed_out:
                            yield Completion(
                                response_type=ResponseType.TOOL_APPROVAL_TIMEOUT,
                                approval_id=approval_id,
                                tool_calls_metadata=[
                                    replace(
                                        tm,
                                        approved=False,
                                        result_status="timeout_denied",
                                    )
                                    for tm in approval_metadata
                                ],
                            )

                        decisions: list[ToolCallMetadata] = []
                        for tc, metadata in decision_calls:
                            approved, _ = decision_map.get(
                                tc["id"] or "", (False, None)
                            )
                            if approved:
                                status = "approved"
                            else:
                                status = "timeout_denied" if timed_out else "denied"
                            decisions.append(
                                replace(
                                    metadata, approved=approved, result_status=status
                                )
                            )
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=decisions,
                        )

                        approved_ids = {
                            call_id
                            for call_id, (approved, _) in decision_map.items()
                            if approved
                        }
                    else:
                        # Nobody can be asked in this turn: a call that needs
                        # the person's decision is refused and never runs.
                        unasked_call_ids = confirmation_call_ids
                        # Nothing to show when the whole round was withheld.
                        if decision_metadata:
                            yield Completion(
                                response_type=ResponseType.TOOL_CALL,
                                tool_calls_metadata=_unasked_round(
                                    decision_metadata, unasked_call_ids
                                ),
                            )
                        approved_ids = {
                            tc["id"]
                            for tc, _ in decision_calls
                            if tc["id"] is not None and tc["id"] not in unasked_call_ids
                        }

                    approved_calls = [
                        call for call in decision_calls if call[0]["id"] in approved_ids
                    ]
                    denied_calls = [
                        call
                        for call in decision_calls
                        if call[0]["id"] not in approved_ids
                    ]
                    # A call the budget cuts here was shown approved; it ends as
                    # a failed over-limit record.
                    approved_calls, excess = call_budget.split(approved_calls)
                    over_limit_calls.extend(excess)

                    # Add assistant message with tool calls to conversation
                    if not request_appended:
                        messages.append(
                            {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": tc["id"],
                                        "type": "function",
                                        "function": {
                                            "name": tc["function"]["name"],
                                            "arguments": tc["function"]["arguments"],
                                        },
                                    }
                                    for tc in tool_calls
                                ],
                            }
                        )

                    # Execute approved tools
                    if approved_calls:
                        proxy_calls: list[tuple[str, dict[str, Any]]] = [
                            (
                                tc["function"]["name"],
                                self._parse_tool_arguments(tc["function"]["arguments"]),
                            )
                            for tc, _ in approved_calls
                        ]
                        results = await mcp_proxy.call_tools_parallel(proxy_calls)
                        execution_metadata: list[ToolCallMetadata] = []
                        captured_refs: list[McpToolReference] = []
                        shared_budget = current_execution_budget()
                        seen_prefixes = (
                            shared_budget.reference_prefixes
                            if shared_budget
                            else set[str]()
                        )
                        for (tc, metadata), res in zip(
                            approved_calls, results, strict=True
                        ):
                            result_data = res
                            content_list = cast(
                                list[dict[str, Any]], result_data.get("content") or []
                            )
                            (
                                llm_text,
                                display_text,
                                refs_for_call,
                                images_for_call,
                            ) = _build_tool_result_with_references(
                                content_list=content_list,
                                tool_call_id=tc["id"],
                                mcp_tool_name=tc["function"]["name"],
                                existing_prefixes=seen_prefixes,
                            )
                            keeps_structured = not result_data.get("is_error") and (
                                mcp_proxy.is_internal_tool(tc["function"]["name"])
                                or await _has_app_view(
                                    mcp_proxy, tc["function"]["name"]
                                )
                            )
                            captured_refs.extend(refs_for_call)
                            # Generated files ride their own chunks so the
                            # ask path can persist each as a file before the
                            # tool-call metadata that references it arrives.
                            # Once saved, a chunk carries the file's reference
                            # URL. Only its stable handle reaches the model so it
                            # can pass the file to another tool in this turn.
                            generated = _GeneratedFileChunks(images_for_call)
                            for chunk in generated.chunks:
                                yield chunk
                            result_status = "succeeded"
                            if result_data.get("is_error"):
                                error_payload = json.dumps(
                                    {"error": llm_text or "Tool execution failed"}
                                )
                                llm_text = error_payload
                                display_text = error_payload
                                result_status = "failed"
                            else:
                                llm_text = generated.append_references(llm_text)
                            llm_text = mcp_proxy.model_result_text(llm_text)
                            replies[id(tc)] = {
                                "role": "tool",
                                "tool_call_id": tc["id"],
                                "content": result_budget.admit(llm_text),
                            }
                            execution_metadata.append(
                                replace(
                                    metadata,
                                    approved=True,
                                    result_status=result_status,
                                    result=display_text,
                                    meta=result_data.get("meta") or None,
                                    upload_free_reference_ids=_upload_free_reference_ids(
                                        mcp_proxy, refs_for_call
                                    ),
                                    structured_content=(
                                        result_data.get("structured_content")
                                        if keeps_structured
                                        else None
                                    ),
                                )
                            )

                        if execution_metadata:
                            yield Completion(
                                response_type=ResponseType.TOOL_CALL,
                                tool_calls_metadata=execution_metadata,
                                mcp_tool_references=(
                                    captured_refs if captured_refs else None
                                ),
                            )

                    # Answer the calls that did not run: denied, or over a limit.
                    denied_metadata = _answer_calls_not_run(
                        replies=replies,
                        denied=denied_calls,
                        over_limit=over_limit_calls,
                        decisions=decision_map,
                        unasked_call_ids=unasked_call_ids,
                        confirmation_call_ids=confirmation_call_ids,
                        timed_out=timed_out,
                    )
                    if denied_metadata:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=denied_metadata,
                        )
                    # The replies follow the calls of the assistant message,
                    # whatever became of each; every call has one.
                    messages.extend(replies[id(tc)] for tc in tool_calls)

                    # Re-fetch tools in case a tool we just ran (e.g. load_tools
                    # on a progressive-discovery server) activated new tools via
                    # notifications/tools/list_changed; the follow-up below then
                    # advertises them.
                    await self._refresh_mcp_tools_after_round(
                        mcp_proxy=mcp_proxy,
                        eneo_tools=eneo_tools,
                        tool_names=[tc["function"]["name"] for tc in tool_calls],
                        litellm_kwargs=litellm_kwargs,
                        skill_runtime=skill_runtime,
                        messages=cast("list[dict[str, object]]", messages),
                    )

                    self._note_tool_rounds_left(
                        messages, rounds_left=max_rounds - tool_round
                    )
                    follow_up = await next_tool_response()
                    active_provider_stream = follow_up
                    async for comp in _drain_stream(
                        follow_up,
                        result,
                        request_messages=list(messages),
                        provider_tools=cast(
                            "list[dict[str, Any]]",
                            litellm_kwargs.get("tools") or [],
                        ),
                    ):
                        yield comp

                turn_limit = turn_limits.reached(tool_round)
                if result.has_tool_calls and turn_limit is not None:
                    # A turn limit is reached: refuse the pending calls and
                    # force a final answer from the gathered context instead
                    # of failing the whole message.
                    logger.warning(
                        f"[MCP] Reached {turn_limit.reached}; forcing a final "
                        "answer without tools"
                    )
                    pending_calls = [
                        result.tool_calls_acc[idx]
                        for idx in sorted(result.tool_calls_acc.keys())
                    ]
                    refused = self._append_tool_round_limit_refusal(
                        messages,
                        refusal=turn_limit.refusal,
                        assistant_content="".join(result.assistant_content) or None,
                        mcp_proxy=mcp_proxy,
                        known_tool_names=_known_tool_names(
                            _allowed_tool_names(),
                            activation=activation_available,
                            questions=questions_available,
                            consultation=delegation is not None,
                        ),
                        calls=[
                            ProviderToolCall(
                                call_id=tool_call["id"] or "",
                                name=tool_call["function"]["name"],
                                arguments=tool_call["function"]["arguments"],
                            )
                            for tool_call in pending_calls
                        ],
                    )
                    if refused:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=refused,
                        )
                    follow_up = await next_tool_response()
                    active_provider_stream = follow_up
                    async for comp in _drain_stream(
                        follow_up,
                        result,
                        request_messages=list(messages),
                        provider_tools=cast(
                            "list[dict[str, Any]]",
                            litellm_kwargs.get("tools") or [],
                        ),
                        emit_pending=False,
                    ):
                        yield comp
                    if result.has_tool_calls:
                        logger.warning(
                            "[MCP] Model attempted tool calls after tools were "
                            "disabled; failing the turn"
                        )

            # Final stop — attach accumulated usage. If any request lacked
            # provider prompt usage, keep that field unset and expose the
            # cumulative request-payload estimate separately.
            final_usage = result.usage
            if result.used_input_estimate and final_usage is not None:
                final_usage = final_usage.model_copy(update={"prompt_tokens": None})
            if result.used_output_estimate and final_usage is not None:
                final_usage = final_usage.model_copy(update={"completion_tokens": None})
            if result.has_tool_calls and turn_limit is not None:
                yield Completion(
                    text="",
                    stop=True,
                    error=(
                        "The model could not finish after reaching the tool "
                        "round limit."
                    ),
                    error_code=500,
                    response_type=ResponseType.ERROR,
                    usage=final_usage,
                    input_token_estimate=(
                        result.cumulative_input_tokens
                        if result.used_input_estimate
                        else None
                    ),
                    context_input_token_estimate=result.context_input_token_estimate,
                    output_token_estimate=(
                        result.cumulative_output_tokens
                        if result.used_output_estimate
                        else None
                    ),
                    context_output_token_estimate=result.context_output_token_estimate,
                )
                return
            yield Completion(
                text="",
                stop=True,
                finish_reason=result.finish_reason,
                raw_text_bytes=result.raw_text_bytes,
                raw_text_sha256=(
                    result.raw_text_hasher.hexdigest()
                    if result.raw_text_bytes is not None
                    else None
                ),
                raw_text=(
                    "".join(result.assistant_content)
                    if result.finish_reason == "length"
                    and result.raw_text_bytes is not None
                    else None
                ),
                usage=final_usage,
                input_token_estimate=(
                    result.cumulative_input_tokens
                    if result.used_input_estimate
                    else None
                ),
                context_input_token_estimate=result.context_input_token_estimate,
                output_token_estimate=(
                    result.cumulative_output_tokens
                    if result.used_output_estimate
                    else None
                ),
                context_output_token_estimate=result.context_output_token_estimate,
            )

            logger.info(
                f"[TenantModelAdapter] {self.litellm_model}: Stream iteration completed"
            )

        except TypedIOValidationException:
            raise
        except Exception as exc:
            yield self._stream_error(exc)
        finally:
            # A finished stream is already exhausted; an aborted one still holds
            # the provider's HTTP response until it is closed.
            await close_provider_stream(active_provider_stream)

    def _stream_error(self, exc: Exception) -> Completion:
        if isinstance(exc, (ExecutionLimitReached, UnauthorizedException)):
            raise exc
        # Mid-stream errors: yield error event instead of raising
        error_reason: str | None
        if isinstance(exc, ContextWindowExceededError):
            error = str(exc)
            error_code = 413
            error_reason = None
        elif isinstance(exc, UnknownModelCapacityError):
            error = str(exc)
            error_code = 422
            error_reason = None
        else:
            failure = litellm_transport.classify_stream_failure(exc)
            if failure is not None and failure.unavailable:
                self._record_provider_unavailable(
                    phase="stream_iteration", exc=exc, failure=failure
                )
            else:
                log_error(
                    logger,
                    logging.ERROR,
                    "[TenantModelAdapter] %s: Error during stream iteration",
                    self.litellm_model,
                    error=exc,
                    extra={
                        "provider_type": self.provider_type,
                        "model": self.litellm_model,
                        "operation": "stream_iteration",
                        "error_code": failure.code if failure is not None else None,
                        # Eneo's own refusals (an unauthorized tool, invalid
                        # tool arguments) carry their reason here.
                        "raised_code": _raised_code(exc),
                    },
                )
            error = (
                failure.message
                if failure is not None
                else litellm_transport.STREAM_ERROR_MESSAGE
            )
            error_code = failure.status if failure is not None else 500
            error_reason = (
                failure.code
                if failure is not None
                else litellm_transport.STREAM_ERROR_CODE
            )

        return Completion(
            text="",
            error=error,
            error_code=error_code,
            error_reason=error_reason,
            response_type=ResponseType.ERROR,
            stop=True,
        )

    @override
    def get_model_route(self) -> str:
        return self.litellm_model

    @override
    def get_token_limit_of_model(self) -> int:
        """Reserve at least one output token when packing runtime input."""
        return ModelCapacity(self.model.token_limit, None).input_allowance(
            output_reserve_tokens=1, safety_tokens=0
        )

    @override
    def get_logging_details(
        self,
        context: "Context",
        model_kwargs: ModelKwargs | dict[str, Any] | None,
        *,
        prepared_request: CompletionRequestPackage | None = None,
    ) -> LoggingDetails:
        """
        Build logging details for extended logging.

        Args:
            context: Conversation context
            model_kwargs: Model parameters

        Returns:
            LoggingDetails with context, model_kwargs, and json_body
        """
        import json

        messages = (
            prepared_request.messages
            if prepared_request is not None
            else self._create_messages_from_context(context)
        )

        # Convert model_kwargs to a plain dict
        if isinstance(model_kwargs, dict):
            kwargs_dict = dict(model_kwargs)
        else:
            kwargs_dict = (
                model_kwargs.model_dump(exclude_none=True)
                if model_kwargs is not None
                else {}
            )

        if prepared_request is not None:
            kwargs_dict.pop("response_format", None)
            if prepared_request.response_format is not None:
                kwargs_dict["response_format"] = prepared_request.response_format
        return LoggingDetails(
            model_kwargs=kwargs_dict,
            json_body=json.dumps(messages),
        )
