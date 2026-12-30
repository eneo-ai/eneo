"""Minimal adapter for tenant models using LiteLLM."""

import base64
import binascii
import copy
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import aclosing, nullcontext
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
    TypedDict,
    cast,
)
from urllib.parse import urlsplit, urlunsplit

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from typing_extensions import override

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    GeneratedFile,
    McpToolReference,
    ModelKwargs,
    ResponseType,
    StreamFinishReason,
    TokenUsage,
    ToolCallMetadata,
    function_definition_to_tool,
)
from eneo.assistants.delegation import (
    DELEGATION_TOOLS,
    AssistantDelegation,
    current_assistant_delegation,
)
from eneo.assistants.reference_tags import mint_reference_id
from eneo.assistants.specialist_evidence import ANSWER_PAGE, SPECIALIST_INSTRUCTION
from eneo.authentication.signed_urls import redact_reference_tokens_in_json
from eneo.completion_models.domain.execution_budget import (
    ExecutionLimitReached,
    current_execution_budget,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    resolve_supported_model_kwargs,
)
from eneo.completion_models.domain.skill_activation import (
    SKILL_ACTIVATION_TOOL_NAME,
    InvalidSkillToolCallError,
    ProviderToolCall,
    SkillActivationRuntime,
    SkillPromptOwnershipError,
    SkillToolCallApplication,
)
from eneo.completion_models.infrastructure.adapters.base_adapter import (
    CompletionModelAdapter,
    ProviderInput,
)
from eneo.completion_models.infrastructure.context_builder import (
    MIN_PERCENTAGE_KNOWLEDGE,
)
from eneo.completion_models.infrastructure.message_payload import (
    TurnToolCallIds,
    build_content,
    build_turn_messages,
)
from eneo.completion_models.infrastructure.static_prompts import (
    MCP_TOOL_REFERENCES_INSTRUCTION,
)
from eneo.files.model_file_references import file_handle
from eneo.logging.logging import LoggingDetails
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    APIKeyNotConfiguredException,
    OpenAIException,
    ProviderRejectedRequestException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.main.stream_lifecycle import (
    close_provider_stream,
    separate_finalization_budget,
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
from eneo.tokens.token_utils import count_tokens, measure_provider_input_tokens
from eneo.widgets.application.widget_question_tokens import (
    current_widget_question_tokens,
    finish_widget_model_call,
)

logger = get_logger(__name__)


# Regex to match Qwen3 thinking blocks: <think>...</think>
THINKING_BLOCK_PATTERN = re.compile(r"<think>.*?</think>\s*", re.DOTALL)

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

# Raised with what the caller is to be told. Any other failure of a provider call
# is classified first: its message can quote the provider.
_OWN_FAILURES = (OpenAIException, APIKeyNotConfiguredException)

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
            ref_id = mint_reference_id(existing_prefixes)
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
                    id=mint_reference_id(existing_prefixes),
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
    return litellm_transport.get_supported_openai_params(model)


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
    # Only an orchestrated widget turn has both scopes.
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
    try:
        response = await litellm_transport.acompletion(**kwargs)
    except Exception as exc:
        if litellm_transport.classify_provider_failure(exc).status == 400:
            # Refused before the model began, so nothing of it was used.
            call.finish(0, 0)
        raise
    call.response = response
    return response


# Eneo's own reasons to stop a turn: neither told nor logged as the provider's.
_STOPPED_BY_ENEO = (ExecutionLimitReached, UnauthorizedException)


def _refusal(exc: Exception) -> ProviderRejectedRequestException | None:
    """What ``exc`` is to the rest of Eneo when the provider refused the request."""
    failure = litellm_transport.classify_stream_failure(exc)
    refusal = failure.to_exception() if failure is not None else None
    if not isinstance(refusal, ProviderRejectedRequestException):
        return None
    refusal.__cause__ = exc
    return refusal


def _is_blocked(response: _LiteLLMResponse) -> bool:
    """Whether the answer is empty because the provider refused the request.

    Gemini answers a question that it blocks without an error. Only the reason
    why the answer ended tells.
    """
    if not response.choices:
        return False
    choice = response.choices[0]
    return choice.finish_reason == "content_filter" and not (
        choice.message.content
        or getattr(choice.message, "reasoning_content", None)
        or choice.message.tool_calls
    )


def _log_level(exc: Exception) -> int:
    """How serious a failure is before the model has answered anything. A refused
    question can still be answered: it is sent again with less in it."""
    return logging.ERROR if _refusal(exc) is None else logging.WARNING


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

    def admit_specialist(self, delegation: AssistantDelegation, call_id: str) -> str:
        """Fit a complete JSON page and leave room for later replies.

        A small answer uses only its actual cost. Under pressure progressively
        shorten the page, keeping its source IDs and continuation intact.
        """
        remaining = self._remaining
        if remaining <= 0:
            return TOOL_RESULT_BUDGET_NOTICE
        pending = (
            delegation.budget.limits.consultations - delegation.budget.consultations
        )
        # A compact result needs room for its envelope, a few IDs and a claim.
        # This is soft headroom, never a fixed allocation to each specialist.
        target = remaining - min(remaining // 2, 128 * pending)
        characters = ANSWER_PAGE
        minimum_page = 256
        while True:
            page = delegation.result_for(call_id, characters=characters)
            tokens = count_tokens(page, self._litellm_model)
            if tokens <= target or (characters == minimum_page and tokens <= remaining):
                self._remaining -= tokens
                return page
            if characters == minimum_page:
                return TOOL_RESULT_BUDGET_NOTICE
            characters = max(minimum_page, characters // 2)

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


async def _run_delegation_tools(
    delegation: AssistantDelegation,
    calls: Sequence[ProviderToolCall],
    messages: list[dict[str, object]],
    result_budget: _ToolResultBudget,
) -> AsyncGenerator[Completion, None]:
    """Use one handoff, source publication and admission path for both tool loops."""
    for call in calls:
        if call.name not in DELEGATION_TOOLS:
            continue
        async with aclosing(
            delegation.call(
                call_id=call.call_id, arguments=call.arguments, name=call.name
            )
        ) as events:
            async for event in events:
                yield event
        if refs := delegation.references_for(call.call_id):
            yield Completion(
                response_type=ResponseType.TOOL_CALL, mcp_tool_references=refs
            )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call.call_id,
                "content": result_budget.admit_specialist(delegation, call.call_id),
            }
        )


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
        CompletionModel,
        Context,
    )
    from eneo.mcp_servers.infrastructure.proxy import MCPProxySession
    from eneo.mcp_servers.infrastructure.tool_approval import ToolApprovalManager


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
        model: "CompletionModel",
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

        super().__init__(model)
        self.credential_resolver = credential_resolver

        self.litellm_model = model.get_model_route(provider_type=provider_type)
        self.provider_type = provider_type
        self.outbound_headers = outbound_headers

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
        except Exception as exc:
            # Don't fail the request if we can't check params
            log_error(
                logger,
                logging.DEBUG,
                "Could not check supported params for %s",
                self.litellm_model,
                error=exc,
            )
            return set()

    def _get_effective_params(
        self, litellm_kwargs: dict[str, Any], dropped: set[str]
    ) -> dict[str, Any]:
        """Return params dict with dropped params removed and API key masked."""
        effective = {k: v for k, v in litellm_kwargs.items() if k not in dropped}
        return self._mask_sensitive_params(effective)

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
                tool_call_id=f"skill-always-{key}",
                approved=True,
                result_status="completed",
                result=json.dumps({"activated": True, "mode": "always"}),
                mcp_tool_name=SKILL_ACTIVATION_TOOL_NAME,
                is_internal=True,
            )
            for key, display_name in runtime.initially_active_skills()
        ]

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
        )

    def _accumulate_usage(
        self, existing: TokenUsage | None, new: TokenUsage | None
    ) -> TokenUsage:
        """Accumulate token usage from a follow-up LiteLLM response."""
        if not existing:
            return new or TokenUsage()
        if not new:
            return existing.model_copy(
                update={
                    "context_prompt_tokens": None,
                    "context_completion_tokens": None,
                }
            )

        def _add(a: int | None, b: int | None) -> int | None:
            if a is None and b is None:
                return None
            return (a or 0) + (b or 0)

        return TokenUsage(
            prompt_tokens=_add(existing.prompt_tokens, new.prompt_tokens),
            completion_tokens=_add(existing.completion_tokens, new.completion_tokens),
            reasoning_tokens=_add(existing.reasoning_tokens, new.reasoning_tokens),
            context_prompt_tokens=new.context_prompt_tokens,
            context_completion_tokens=new.context_completion_tokens,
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
        assistant_content: str | None,
        calls: list[ProviderToolCall],
    ) -> bool:
        """Refuse pending tool calls once the round budget is exhausted.

        Appends the assistant's pending tool-call message and one refusal
        result per call so the transcript stays well-formed for the forced
        toolless follow-up. Returns False without touching ``messages`` when
        any call lacks an id or name — an incomplete exchange would be
        rejected by the provider, and the follow-up works from the prior
        messages alone.
        """
        if not calls or any(not call.call_id or not call.name for call in calls):
            return False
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
        refusal = json.dumps({"error": self.TOOL_ROUND_LIMIT_MESSAGE})
        for call in calls:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "content": refusal,
                }
            )
        return True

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
                *(
                    function_definition_to_tool(tool)
                    for tool in delegation.tool_definitions
                ),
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
                    or tool["function"].get("name") == SKILL_ACTIVATION_TOOL_NAME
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
            log_error(logger, logging.WARNING, "[MCP] Tool refresh failed", error=exc)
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

        prompt = context.prompt
        budget = current_execution_budget()
        if budget is not None and budget.child_active:
            prompt += SPECIALIST_INSTRUCTION
        if prompt:
            messages.append({"role": "system", "content": prompt})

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
        if effort in (None, ""):
            return {}

        # Snapshots are authoritative even when LiteLLM cannot recognize an
        # opaque deployment name. Resolution also applies the model's flags.
        if getattr(self.model, "model_kwargs_capabilities", None) is not None:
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

        supported_params = _get_supported_openai_params(self.litellm_model) or []
        if "reasoning_effort" not in supported_params:
            return {}
        if effort == "none":
            try:
                if (
                    litellm_transport.get_model_info(self.litellm_model).get(
                        "supports_none_reasoning_effort"
                    )
                    is not True
                ):
                    return {}
            except Exception as exc:
                # Legacy models without a snapshot need explicit confirmation
                # before sending literal `none` instead of provider defaults.
                log_error(
                    logger,
                    logging.DEBUG,
                    "Could not confirm literal none reasoning support",
                    error=exc,
                    extra={"model_route": self.litellm_model},
                )
                return {}
        return {"reasoning_effort": effort}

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

            if "reasoning_effort" in model_kwargs_dict:
                reasoning_effort = model_kwargs_dict.pop("reasoning_effort")
                model_kwargs_dict.update(
                    self._prepare_reasoning_effort(reasoning_effort)
                )

            # Ensure max_tokens is set - some APIs (e.g., vLLM, OpenAI-compatible)
            # require it explicitly or return empty responses
            if (
                "max_tokens" not in model_kwargs_dict
                and "max_completion_tokens" not in model_kwargs_dict
            ):
                model_kwargs_dict["max_tokens"] = self.model.max_output_tokens
                logger.debug(f"Added default max_tokens={self.model.max_output_tokens}")

            kwargs.update(model_kwargs_dict)

        # Remove non-serializable params that must not reach litellm
        for key in ("mcp_proxy", "require_tool_approval", "approval_manager"):
            additional_kwargs.pop(key, None)

        # Merge with additional kwargs
        kwargs.update(additional_kwargs)

        # Last, so the destination check sees the final api_base. Every
        # _acompletion_call site spreads these kwargs, tool rounds included.
        apply_outbound_headers(kwargs, self.outbound_headers)

        return kwargs

    @override
    async def get_response(
        self,
        context: "Context",
        model_kwargs: ModelKwargs | dict[str, Any] | None,
        mcp_proxy: "MCPProxySession | None" = None,
        skill_runtime: SkillActivationRuntime | None = None,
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
        # Prepare LiteLLM kwargs with credentials and provider-specific handling
        litellm_kwargs = self._prepare_kwargs(model_kwargs=model_kwargs, **kwargs)

        provider_input = self.prepare_provider_input(
            context,
            mcp_proxy=mcp_proxy,
            skill_runtime=skill_runtime,
        )
        messages = provider_input.messages
        delegation = current_assistant_delegation()
        if provider_input.tools:
            litellm_kwargs["tools"] = provider_input.tools

        # Check which params will be dropped and log effective params
        dropped = self._get_dropped_params(litellm_kwargs)

        logger.info(
            f"[TenantModelAdapter] Making completion request to {self.litellm_model} "
            f"with {len(messages)} messages, params: {self._get_effective_params(litellm_kwargs, dropped)}"
        )

        answered = False
        try:
            cumulative_input_tokens = 0
            used_input_estimate = False
            context_input_token_estimate: int | None = None
            cumulative_output_tokens = 0
            used_output_estimate = False
            context_output_token_estimate: int | None = None
            # Call LiteLLM with drop_params=True to handle unsupported params gracefully
            response = cast(
                _LiteLLMResponse,
                await _acompletion_call(
                    model=self.litellm_model,
                    messages=messages,
                    stream=False,
                    drop_params=True,
                    **litellm_kwargs,
                ),
            )
            answered = not _is_blocked(response)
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
            if not answered:
                raise litellm_transport.PROVIDER_REJECTED_REQUEST.to_exception()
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
                    token_limit=self.model.token_limit,
                    litellm_model=self.litellm_model,
                )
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
                    nonlocal cumulative_input_tokens, used_input_estimate
                    nonlocal context_input_token_estimate
                    nonlocal cumulative_output_tokens, used_output_estimate
                    nonlocal context_output_token_estimate
                    response = cast(
                        _LiteLLMResponse,
                        await _acompletion_call(
                            model=self.litellm_model,
                            messages=messages,
                            stream=False,
                            drop_params=True,
                            **litellm_kwargs,
                        ),
                    )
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
                    usage = self._accumulate_usage(usage, self._extract_usage(response))
                    if not response.choices:
                        return False
                    choice = response.choices[0]
                    msg = choice.message
                    _keep_round(msg)
                    return True

                while msg.tool_calls and (
                    mcp_proxy or activation_available or delegation
                ):
                    if tool_round >= max_rounds:
                        if forced_final:
                            # The provider ignored tool_choice="none" and asked
                            # for tools again; end with what we have.
                            logger.warning(
                                "[MCP] Model attempted tool calls after tools "
                                "were disabled; ending the turn"
                            )
                            break
                        forced_final = True
                        logger.warning(
                            f"[MCP] Reached max tool rounds "
                            f"({max_rounds}); forcing a final answer "
                            "without tools"
                        )
                        self._append_tool_round_limit_refusal(
                            messages,
                            assistant_content=msg.content,
                            calls=[
                                ProviderToolCall(
                                    call_id=call_ids.claim(tc.id),
                                    name=tc.function.name,
                                    arguments=tc.function.arguments,
                                )
                                for tc in msg.tool_calls
                            ],
                        )
                        litellm_kwargs = {**litellm_kwargs, "tool_choice": "none"}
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
                        async with aclosing(
                            _run_delegation_tools(
                                delegation, external_calls, messages, result_budget
                            )
                        ) as events:
                            async for event in events:
                                if event.response_type == ResponseType.TOOL_CALL:
                                    captured_refs.extend(
                                        event.mcp_tool_references or []
                                    )
                        external_calls = tuple(
                            call
                            for call in external_calls
                            if call.name not in DELEGATION_TOOLS
                        )
                    if external_calls and mcp_proxy is None:
                        break

                    results: list[dict[str, Any]] = []
                    proxy_calls: list[tuple[str, dict[str, Any]]] = []
                    if external_calls:
                        assert mcp_proxy is not None
                        allowed_tools = mcp_proxy.get_allowed_tool_names()
                        for call in external_calls:
                            if call.name not in allowed_tools:
                                raise OpenAIException(
                                    "The model requested an unauthorized tool.",
                                    code="unauthorized_tool",
                                )
                        proxy_calls = [
                            (
                                call.name,
                                self._parse_tool_arguments(call.arguments),
                            )
                            for call in external_calls
                        ]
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
                        external_calls, proxy_calls, results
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
                        has_app_view = not result.get(
                            "is_error"
                        ) and await _has_app_view(mcp_proxy, call.name)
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
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.call_id,
                                "content": result_budget.admit(llm_text),
                            }
                        )
                        assert mcp_proxy is not None
                        tool_info = mcp_proxy.get_tool_info(call.name)
                        if tool_info:
                            server_name, tool_name, title = tool_info
                        elif "__" in call.name:
                            server_name, tool_name = call.name.split("__", 1)
                            title = None
                        else:
                            server_name, tool_name, title = "", call.name, None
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
                                    if has_app_view
                                    else None
                                ),
                            )
                        )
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

                if choice.finish_reason == "content_filter" and not (
                    answer_text or captured_images
                ):
                    # Blocked after a tool has run, or while the model reasoned.
                    raise litellm_transport.PROVIDER_REJECTED_REQUEST.to_exception()
                if captured_refs:
                    completion.mcp_tool_references = captured_refs
                if captured_images:
                    completion.generated_images = captured_images
                if collected_tool_metadata:
                    completion.tool_calls_metadata = collected_tool_metadata
                completion.text = answer_text
                completion.reasoning_content = reasoning_text
                completion.stop = choice.finish_reason == "stop"
                if delegation is not None:
                    completion.consultations = copy.deepcopy(delegation.consultations)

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

        except _STOPPED_BY_ENEO:
            raise
        except Exception as exc:
            # A provider's error can echo the prompt: log its kinds, not its text.
            log_error(
                logger,
                logging.ERROR if answered else _log_level(exc),
                "[TenantModelAdapter] Unexpected error for %s",
                self.litellm_model,
                error=exc,
                extra={
                    "provider_type": self.provider_type,
                    "model": self.litellm_model,
                    "operation": "completion",
                },
            )
            try:
                litellm_transport.raise_public_litellm_error(
                    exc,
                    provider_type=self.provider_type,
                    is_unavailable=_is_provider_unavailable_error,
                    raise_unavailable=lambda error: self._raise_provider_unavailable(
                        phase="completion", exc=error
                    ),
                )
            except ProviderRejectedRequestException as refusal:
                refusal.turn_started = answered
                raise

    @override
    async def prepare_streaming(
        self,
        context: "Context",
        model_kwargs: ModelKwargs | dict[str, Any] | None = None,
        mcp_proxy: "MCPProxySession | None" = None,
        skill_runtime: SkillActivationRuntime | None = None,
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
        # Prepare LiteLLM kwargs with credentials and provider-specific handling
        litellm_kwargs = self._prepare_kwargs(model_kwargs=model_kwargs, **kwargs)

        provider_input = self.prepare_provider_input(
            context,
            mcp_proxy=mcp_proxy,
            skill_runtime=skill_runtime,
        )
        messages = provider_input.messages
        if provider_input.tools:
            litellm_kwargs["tools"] = provider_input.tools

        # Check which params will be dropped and log effective params
        dropped = self._get_dropped_params(litellm_kwargs)

        logger.info(
            f"[TenantModelAdapter] Creating streaming connection to {self.litellm_model} "
            f"with {len(messages)} messages, params: {self._get_effective_params(litellm_kwargs, dropped)}"
        )

        try:
            # Create stream with drop_params=True to handle unsupported params gracefully
            # Request usage info on the final chunk (providers that don't support it
            # will silently ignore this thanks to drop_params=True)
            stream = cast(
                AsyncIterator[_LiteLLMStreamChunk],
                await _acompletion_call(
                    model=self.litellm_model,
                    messages=messages,
                    stream=True,
                    drop_params=True,
                    stream_options={"include_usage": True},
                    **litellm_kwargs,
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

        except _STOPPED_BY_ENEO:
            raise
        except Exception as exc:
            log_error(
                logger,
                _log_level(exc),
                "[TenantModelAdapter] Unexpected error creating stream for %s",
                self.litellm_model,
                error=exc,
                extra={
                    "provider_type": self.provider_type,
                    "model": self.litellm_model,
                    "operation": "stream_preparation",
                },
            )
            if isinstance(exc, _OWN_FAILURES):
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
        ask_again: Callable[
            [ProviderRejectedRequestException], Awaitable[PreparedModelStream]
        ]
        | None = None,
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
            require_tool_approval: Whether MCP tool calls need user approval
            approval_manager: Manager for tool approval flow
            approval_context: Context map with tenant_id, user_id, session_id, assistant_id
            pending_approval_ids: Mutable set to track approvals for disconnect cleanup
            ask_again: Opens another stream when the provider refuses the request
                first when its stream is read. Raises when there is no use

        Yields:
            Completion: Chunks of completion (yields error events for mid-stream failures)
        """
        # The provider stream currently being read. Each tool round replaces
        # it; whichever one is active when the loop ends is closed below.
        active_provider_stream: AsyncIterator[_LiteLLMStreamChunk] | None = None
        last_usage: Completion | None = None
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
                info = mcp_proxy.get_tool_info(name) if mcp_proxy else None
                if info:
                    return info
                if "__" in name:
                    server_name, tool_name = name.split("__", 1)
                    return server_name, tool_name, None
                return "", name, None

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
                    self.finish_reason: StreamFinishReason = "unknown"
                    self.has_tool_calls: bool = False
                    self.tool_calls_acc: dict[int, _AccumulatedToolCall] = {}
                    self.assistant_content: list[str] = []
                    self.usage: TokenUsage | None = None
                    self.cumulative_input_tokens = 0
                    self.used_input_estimate = False
                    self.context_input_token_estimate: int | None = None
                    self.reasoning_content: list[str] = []
                    self.cumulative_output_tokens = 0
                    self.used_output_estimate = False
                    self.context_output_token_estimate: int | None = None
                    self.answer_rounds = _RoundJoiner()
                    self.reasoning_rounds = _RoundJoiner()
                    # Across all rounds. Reasoning and tool calls prevent a
                    # restart, but neither gives the person an answer.
                    self.has_answer = False

                def answer_chunk(self, text: str) -> Completion:
                    self.has_answer = True
                    return Completion(text=self.answer_rounds.join(text))

                @property
                def has_begun(self) -> bool:
                    """Whether the model has given anything in this round."""
                    return bool(
                        self.assistant_content
                        or self.reasoning_content
                        or self.has_tool_calls
                    )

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
                nonlocal last_usage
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
                res.finish_reason = "unknown"
                res.has_tool_calls = False
                res.tool_calls_acc = {}
                res.assistant_content = []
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

                chunks = aiter(s)
                while True:
                    try:
                        chunk = await anext(chunks)
                    except StopAsyncIteration:
                        break
                    except Exception as exc:
                        if res.has_begun:
                            # The latest request used the model, but its final
                            # usage is unknown. A previous total is incomplete.
                            last_usage = None
                        if not res.has_begun and _refusal(exc) is not None:
                            # Nothing of the model was used.
                            finish_widget_model_call(s, 0, 0)
                        raise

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
                    content = delta.content or ""

                    if content:
                        res.assistant_content.append(content)
                        buffer += content

                        if "<think>" in buffer and not inside_thinking:
                            inside_thinking = True
                            pre_think = buffer.split("<think>")[0]
                            if pre_think.strip():
                                yield res.answer_chunk(pre_think)
                            buffer = buffer[buffer.index("<think>") :]

                        if inside_thinking and "</think>" in buffer:
                            inside_thinking = False
                            thinking_stripped = True
                            post_think = buffer.split("</think>", 1)[1].lstrip()
                            buffer = post_think
                            if buffer:
                                yield res.answer_chunk(buffer)
                                buffer = ""

                        if not inside_thinking and buffer and not thinking_stripped:
                            yield res.answer_chunk(buffer)
                            buffer = ""
                        elif not inside_thinking and buffer and thinking_stripped:
                            yield res.answer_chunk(buffer)
                            buffer = ""

                    # Handle final chunk (flush buffer but don't yield stop yet)
                    if finish_reason:
                        if finish_reason in ("stop", "length", "content_filter"):
                            res.finish_reason = finish_reason
                        if buffer and not inside_thinking:
                            cleaned = self._strip_thinking_content(buffer)
                            if cleaned:
                                yield res.answer_chunk(cleaned)
                        buffer = ""

                if request_usage is not None or res.usage is not None:
                    res.usage = self._accumulate_usage(res.usage, request_usage)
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

                # Check every round, including follow-ups after a tool and
                # the final request without tools. Only the initial request
                # can be retried. Opening a stream is not evidence that the
                # model ran, so keep known usage until a round has finished.
                last_usage = res.usage_completion(stop=True)
                if res.finish_reason == "content_filter" and not res.has_answer:
                    raise litellm_transport.PROVIDER_REJECTED_REQUEST.to_exception()
                if current_execution_budget() is not None:
                    # Keep completed model-round usage before a child blocks in
                    # a tool or approval. Cancellation must not erase that work.
                    yield res.usage_completion(stop=False)

            # --- Drain initial stream ---
            # Some providers refuse a request first when its stream is read. As
            # long as the model has not begun, it can be sent again.
            while True:
                try:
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
                    break
                except Exception as exc:
                    refusal = None if result.has_begun else _refusal(exc)
                    if refusal is None or ask_again is None:
                        raise
                with separate_finalization_budget():
                    await close_provider_stream(source_stream)
                active_provider_stream = None
                prepared = await ask_again(refusal)
                source_stream = active_provider_stream = prepared.stream

            # --- Built-in activation and MCP tool call loop ---
            if (
                result.has_tool_calls
                and prepared
                and prepared.has_tools
                and (mcp_proxy or activation_available or delegation)
            ):
                messages = prepared.messages
                litellm_kwargs = prepared.kwargs
                eneo_tools: list[dict[str, Any]] = prepared.eneo_tools

                max_rounds = get_settings().max_tool_rounds
                tool_round = 0
                result_budget = _ToolResultBudget(
                    token_limit=self.model.token_limit,
                    litellm_model=self.litellm_model,
                )

                while result.has_tool_calls and tool_round < max_rounds:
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

                    provider_calls = tuple(
                        ProviderToolCall(
                            call_id=cast(str, tool_call["id"]),
                            provider_id=call_ids.provider_id_for(
                                cast(str, tool_call["id"])
                            ),
                            name=tool_call["function"]["name"],
                            arguments=tool_call["function"]["arguments"],
                        )
                        for tool_call in tool_calls
                    )
                    activation = self._apply_skill_activation_tool_calls(
                        runtime=skill_runtime,
                        calls=provider_calls,
                        messages=cast("list[dict[str, object]]", messages),
                        provider_tools=cast(
                            "list[dict[str, object]]",
                            litellm_kwargs.get("tools") or [],
                        ),
                        assistant_content="".join(result.assistant_content) or None,
                    )
                    external_calls = (
                        activation.external_calls
                        if activation is not None
                        else provider_calls
                    )
                    request_appended = bool(
                        activation and activation.assistant_message_appended
                    )
                    if delegation is not None and any(
                        call.name in DELEGATION_TOOLS for call in external_calls
                    ):
                        if not request_appended:
                            messages.append(
                                _tool_request_message(
                                    provider_calls,
                                    "".join(result.assistant_content) or None,
                                )
                            )
                            request_appended = True
                        async with aclosing(
                            _run_delegation_tools(
                                delegation, external_calls, messages, result_budget
                            )
                        ) as events:
                            async for event in events:
                                yield event
                        external_calls = tuple(
                            call
                            for call in external_calls
                            if call.name not in DELEGATION_TOOLS
                        )
                    external_call_ids = {call.call_id for call in external_calls}
                    tool_calls = [
                        tool_call
                        for tool_call in tool_calls
                        if tool_call["id"] in external_call_ids
                    ]
                    activation_metadata = self._skill_activation_metadata(activation)
                    if activation_metadata:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=activation_metadata,
                        )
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
                        follow_up = cast(
                            AsyncIterator[_LiteLLMStreamChunk],
                            await _acompletion_call(
                                model=self.litellm_model,
                                messages=messages,
                                stream=True,
                                drop_params=True,
                                stream_options={"include_usage": True},
                                **litellm_kwargs,
                            ),
                        )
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
                        try:
                            args = self._parse_tool_arguments(
                                tc["function"]["arguments"]
                            )
                        except OpenAIException:
                            args = None
                        sname, tname, title = _resolve_tool_names(name)
                        tool_metadata.append(
                            ToolCallMetadata(
                                server_name=sname,
                                tool_name=tname,
                                title=title,
                                arguments=args,
                                tool_call_id=tc["id"],
                                mcp_tool_name=name,
                                purpose=mcp_proxy.get_tool_purpose(name),
                                is_internal=mcp_proxy.is_internal_tool(name),
                                is_bundled=mcp_proxy.is_bundled_tool(name),
                            )
                        )
                    # A provider can reuse a call ID within a round. Keep the
                    # parsed metadata beside the call all the way to its result.
                    round_calls = list(zip(tool_calls, tool_metadata, strict=True))

                    # Approval flow. Tools of Eneo's own loopback servers
                    # (knowledge, files, built-in providers) are core
                    # capabilities: approval controls apply only to external
                    # MCP servers, even when both kinds are called in one
                    # round. Internal is a property of the server entity, not
                    # of its name, so an external server named like an
                    # internal one still goes through approval.
                    internal_call_ids = {
                        tm.tool_call_id
                        for tm in tool_metadata
                        if tm.tool_call_id is not None
                        and tm.mcp_tool_name is not None
                        and mcp_proxy.is_internal_tool(tm.mcp_tool_name)
                    }
                    approval_metadata = [
                        tm
                        for tm in tool_metadata
                        if tm.tool_call_id not in internal_call_ids
                    ]
                    decision_map: dict[str, tuple[bool, str | None]] = {
                        call_id: (True, None) for call_id in internal_call_ids
                    }
                    timed_out = False
                    if require_tool_approval and approval_manager and approval_metadata:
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

                        await approval_manager.request_approval(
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
                            wait_result = await approval_manager.wait_for_approval(
                                approval_id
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

                        approved_calls: list[
                            tuple[_AccumulatedToolCall, ToolCallMetadata]
                        ] = []
                        denied_calls: list[
                            tuple[_AccumulatedToolCall, ToolCallMetadata]
                        ] = []
                        decisions: list[ToolCallMetadata] = []
                        for tc, metadata in round_calls:
                            approved, _ = decision_map.get(
                                tc["id"] or "", (False, None)
                            )
                            if approved:
                                approved_calls.append((tc, metadata))
                                status = "approved"
                            else:
                                denied_calls.append((tc, metadata))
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
                    else:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=[
                                replace(tm, result_status="approved")
                                for tm in tool_metadata
                            ],
                        )
                        approved_calls = round_calls
                        denied_calls = []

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
                            has_app_view = not result_data.get(
                                "is_error"
                            ) and await _has_app_view(mcp_proxy, tc["function"]["name"])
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
                                # The consumer can decline a file (for example
                                # for a widget visitor). Only a saved file counts.
                                if chunk.generated_file is not None:
                                    result.has_answer = True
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
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc["id"],
                                    "content": result_budget.admit(llm_text),
                                }
                            )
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
                                        if has_app_view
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

                    # Add denied tool results
                    denied_metadata: list[ToolCallMetadata] = []
                    for tc, metadata in denied_calls:
                        denial_reason = decision_map.get(tc["id"] or "", (False, None))[
                            1
                        ]
                        denial_payload: dict[str, Any] = {"denied": True}
                        if denial_reason:
                            denial_payload["user_reason"] = denial_reason
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc["id"],
                                "content": json.dumps(denial_payload),
                            }
                        )
                        denied_metadata.append(
                            replace(
                                metadata,
                                approved=False,
                                result_status=(
                                    "timeout_denied" if timed_out else "denied"
                                ),
                                result=json.dumps(denial_payload),
                                upload_free_reference_ids=_upload_free_reference_ids(
                                    mcp_proxy
                                ),
                            )
                        )

                    if denied_metadata:
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=denied_metadata,
                        )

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
                    # Follow-up streaming request (keep tools for next round)
                    follow_up = cast(
                        AsyncIterator[_LiteLLMStreamChunk],
                        await _acompletion_call(
                            model=self.litellm_model,
                            messages=messages,
                            stream=True,
                            drop_params=True,
                            stream_options={"include_usage": True},
                            **litellm_kwargs,
                        ),
                    )

                    # Drain follow-up stream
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

                if result.has_tool_calls and tool_round >= max_rounds:
                    # Round budget exhausted: refuse the pending calls and force
                    # a final answer from the gathered context instead of
                    # failing the whole message.
                    logger.warning(
                        f"[MCP] Reached max tool rounds ({max_rounds}); "
                        "forcing a final answer without tools"
                    )
                    pending_calls = [
                        result.tool_calls_acc[idx]
                        for idx in sorted(result.tool_calls_acc.keys())
                    ]
                    refused = self._append_tool_round_limit_refusal(
                        messages,
                        assistant_content="".join(result.assistant_content) or None,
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
                        refusal_payload = json.dumps(
                            {"error": self.TOOL_ROUND_LIMIT_MESSAGE}
                        )
                        refused_metadata: list[ToolCallMetadata] = []
                        for tool_call in pending_calls:
                            name = tool_call["function"]["name"]
                            try:
                                args = self._parse_tool_arguments(
                                    tool_call["function"]["arguments"]
                                )
                            except OpenAIException:
                                args = None
                            registered = name in _allowed_tool_names() or (
                                name == SKILL_ACTIVATION_TOOL_NAME
                                and activation_available
                            )
                            display_name = name if registered else "unknown_tool"
                            server_name, tool_name, title = (
                                _resolve_tool_names(name)
                                if registered
                                else ("", display_name, None)
                            )
                            refused_metadata.append(
                                ToolCallMetadata(
                                    server_name=server_name,
                                    tool_name=tool_name,
                                    title=title,
                                    arguments=args,
                                    tool_call_id=tool_call["id"],
                                    result_status="failed",
                                    result=refusal_payload,
                                    upload_free_reference_ids=_upload_free_reference_ids(
                                        mcp_proxy
                                    ),
                                    mcp_tool_name=display_name,
                                    purpose=_tool_purpose(name),
                                    is_internal=_tool_is_internal(name),
                                    is_bundled=_tool_is_bundled(name),
                                )
                            )
                        yield Completion(
                            response_type=ResponseType.TOOL_CALL,
                            tool_calls_metadata=refused_metadata,
                        )
                    litellm_kwargs = {**litellm_kwargs, "tool_choice": "none"}
                    follow_up = cast(
                        AsyncIterator[_LiteLLMStreamChunk],
                        await _acompletion_call(
                            model=self.litellm_model,
                            messages=messages,
                            stream=True,
                            drop_params=True,
                            stream_options={"include_usage": True},
                            **litellm_kwargs,
                        ),
                    )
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
                        # The provider ignored tool_choice="none"; drop the
                        # calls and end with whatever text streamed.
                        logger.warning(
                            "[MCP] Model attempted tool calls after tools were "
                            "disabled; ending the turn"
                        )

            # Final stop — attach accumulated usage. If any request lacked
            # provider prompt usage, keep that field unset and expose the
            # cumulative request-payload estimate separately.
            yield result.usage_completion(stop=True)

            logger.info(
                f"[TenantModelAdapter] {self.litellm_model}: Stream iteration completed"
            )

        except Exception as exc:
            # A refusal before the model started adds no usage to the last
            # completed round, whether it was blocked or called a tool.
            used = last_usage if last_usage and _refusal(exc) else Completion()
            yield self._stream_error(exc, used)
        finally:
            # A finished stream is already exhausted; an aborted one still holds
            # the provider's HTTP response until it is closed.
            await close_provider_stream(active_provider_stream)

    def _stream_error(self, exc: Exception, used: Completion) -> Completion:
        if isinstance(exc, _STOPPED_BY_ENEO):
            raise exc
        # Mid-stream errors: yield error event instead of raising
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
                },
            )

        return replace(
            used,
            text="",
            error=(
                failure.message
                if failure is not None
                else litellm_transport.STREAM_ERROR_MESSAGE
            ),
            error_code=failure.status if failure is not None else 500,
            error_reason=(
                failure.code
                if failure is not None
                else litellm_transport.STREAM_ERROR_CODE
            ),
            error_cause=self._answer_without_streaming(exc, failure),
            response_type=ResponseType.ERROR,
            stop=True,
        )

    def _answer_without_streaming(
        self, exc: Exception, failure: litellm_transport.ProviderFailure | None
    ) -> Exception | None:
        """What a client that does not stream is answered with when a stream
        fails: the same as when `get_response` does. None for a fault in Eneo,
        which the event's own status answers."""
        if isinstance(exc, _OWN_FAILURES):
            return exc
        refused = litellm_transport.refused_credentials(
            exc, provider_type=self.provider_type
        )
        if refused is not None:
            return refused
        return failure.to_exception() if failure is not None else None

    @override
    def get_model_route(self) -> str:
        return self.litellm_model

    @override
    def get_token_limit_of_model(self) -> int:
        """
        Get token limit for tenant model.

        Returns max_input_tokens directly, as admins configure this value
        to represent the actual input budget at model setup time.

        Returns:
            int: Maximum tokens available for input context
        """
        return self.model.max_input_tokens

    @override
    def get_logging_details(
        self,
        context: "Context",
        model_kwargs: ModelKwargs | dict[str, Any] | None,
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

        messages = self._create_messages_from_context(context)

        # Convert model_kwargs to a plain dict
        if isinstance(model_kwargs, dict):
            kwargs_dict = model_kwargs
        else:
            kwargs_dict = (
                model_kwargs.model_dump(exclude_none=True)
                if model_kwargs is not None
                else {}
            )

        return LoggingDetails(
            model_kwargs=kwargs_dict,
            json_body=json.dumps(messages),
        )
