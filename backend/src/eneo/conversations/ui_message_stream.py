"""AI SDK UI Message Stream emitter (conversation stream version=3).

Maps the internal Completion chunk stream onto the Vercel AI SDK UI Message
Stream protocol (https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol): data-only
SSE events whose JSON carries a `type` discriminator, terminated by
`data: [DONE]`, with the `x-vercel-ai-ui-message-stream: v1` marker header.
version=1/2 framing (assistant_protocol.to_conversation_response) is untouched.

Custom data parts (consumed by the web-next chat UI):
- `data-session`: session id, completion model and uploaded files, replacing
  v2's first_chunk metadata.
- `data-mcp-tool-references`: MCP resource citations emitted by tool calls.
- `data-token-usage`: transient prompt/completion/turn token counts.
- `data-tool-approval`: MCP tool approval requests; reconciled in place by
  part id (the approval_id), so the decision (approved / denied) or a timeout
  (timeout_denied) updates the pending part. The Redis-backed approval
  manager and POST /conversations/approve-tools/ are reused unchanged; the
  stream stays open while approval is pending.

The wire contract (ids, ordering, terminal states, fixtures) is documented in
frontend/apps/web-next/src/lib/chat/CONTRACT.md; the fixtures under
backend/tests/fixtures/ui_message_stream/ are asserted by both test suites.
"""

import json
import time
from typing import TYPE_CHECKING, Any, AsyncGenerator, Optional
from uuid import uuid4

from sse_starlette import EventSourceResponse, ServerSentEvent

from eneo.ai_models.completion_models.completion_model import (
    CompletionModelPublic,
    ResponseType,
)
from eneo.assistants.api.assistant_protocol import conversation_chunks
from eneo.authentication.signed_urls import generate_signed_token
from eneo.completion_models.domain.completion_model import CompletionModel
from eneo.files.file_models import ContentDisposition, FilePublic
from eneo.info_blobs.info_blob import InfoBlobAskAssistantPublic, InfoBlobMetadata
from eneo.main.logging import get_logger
from eneo.questions.answer_content import CitationEvent, PartsFormat
from eneo.questions.question import ConsultationInfo
from eneo.questions.question_protocol import consultation_parts
from eneo.server.protocol.sse import ClosingEventSourceResponse, closing

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import ToolCallMetadata
    from eneo.assistants.api.assistant_models import AssistantResponse

logger = get_logger(__name__)

UI_MESSAGE_STREAM_HEADERS = {"x-vercel-ai-ui-message-stream": "v1"}

_GENERATED_FILE_URL_TTL_SECONDS = 60 * 60 * 24

# result_status values that mean the tool finished unsuccessfully (mapped to
# tool-output-error); "succeeded" maps to tool-output-available, anything else
# is still in the input phase.
_TOOL_ERROR_STATUSES = {"failed", "denied", "timeout_denied"}

# result_status values a tool call carries once its approval request has been
# decided (by the user or by the approval timeout).
_APPROVAL_DECIDED_STATUSES = {"approved", "denied", "timeout_denied"}


def _event(chunk: dict[str, Any]) -> ServerSentEvent:
    return ServerSentEvent(json.dumps(chunk))


def _model_public(
    model: "CompletionModel | CompletionModelPublic | None",
) -> Optional[CompletionModelPublic]:
    if model is None or isinstance(model, CompletionModelPublic):
        return model
    return CompletionModelPublic.from_domain(model)


def _source_document_chunk(blob: Any) -> dict[str, Any]:
    public = InfoBlobAskAssistantPublic(
        **blob.model_dump(),
        metadata=InfoBlobMetadata(**blob.model_dump()),
    )
    return {
        "type": "source-document",
        "sourceId": str(public.id),
        "mediaType": "text/plain",
        "title": public.metadata.title or "",
        "providerMetadata": {
            "eneo": json.loads(public.model_dump_json()),
        },
    }


def _tool_chunks(
    tools: "list[ToolCallMetadata]", fallback_ids: dict[int, str]
) -> list[dict[str, Any]]:
    """Maps eneo tool-call metadata onto dynamic-tool chunks.

    A call announced before its arguments are written (`arguments` is None
    and the call has not finished) yields `tool-input-start`: the client
    shows it in the `input-streaming` state and the argument deltas that
    follow fill in its input. Otherwise the call yields
    `tool-input-available` first: the AI SDK rejects an output for a tool
    call it has not seen, and a denied approval reaches the client as a
    terminal status without any earlier snapshot. A terminal result_status
    then adds the output chunk. The caller drops the repeats (and a start
    after the input is known), so a snapshot that only repeats a phase emits
    nothing new.

    The backend streams status snapshots (not tool outputs), so the output
    payload carries the execution status. Tool calls without a tool_call_id
    get a stable generated id per list position.
    """
    chunks: list[dict[str, Any]] = []
    for index, tool in enumerate(tools):
        tool_call_id = tool.tool_call_id or fallback_ids.setdefault(index, str(uuid4()))
        base = {
            "toolCallId": tool_call_id,
            "dynamic": True,
            "providerMetadata": {"eneo": _tool_metadata(tool)},
        }
        status = tool.result_status
        finished = status == "succeeded" or status in _TOOL_ERROR_STATUSES
        if tool.arguments is None and not finished:
            chunks.append(
                {"type": "tool-input-start", "toolName": tool.tool_name, **base}
            )
            continue
        chunks.append(
            {
                "type": "tool-input-available",
                "toolName": tool.tool_name,
                "input": tool.arguments or {},
                **base,
            }
        )
        if status == "succeeded":
            chunks.append(
                {"type": "tool-output-available", "output": {"status": status}, **base}
            )
        elif status in _TOOL_ERROR_STATUSES:
            chunks.append({"type": "tool-output-error", "errorText": status, **base})
    return chunks


def _tool_metadata(tool: "ToolCallMetadata") -> dict[str, Any]:
    """The `providerMetadata.eneo` object of every tool chunk."""
    return {
        "server_name": tool.server_name,
        "title": tool.title,
        "purpose": tool.purpose,
        # Stamped by the server the call was routed to; clients never infer
        # it from the display name.
        "is_internal": tool.is_internal,
        "is_bundled": tool.is_bundled,
        # The approved MCP App view, known from the announcement on, so a
        # client can open the view while the arguments are still written.
        "app_view": tool.app_view,
        "approved": tool.approved,
        "result_status": tool.result_status,
    }


def _approval_decision_chunks(
    pending_approvals: dict[str, list[str]], tools: "list[ToolCallMetadata]"
) -> list[dict[str, Any]]:
    """Resolves pending approval parts from a decided tool-call snapshot.

    The adapter answers a decided approval with one TOOL_CALL snapshot whose
    calls carry `approved` and a decided result_status. That snapshot updates
    the pending `data-tool-approval` part in place: `approved` when at least
    one call may run, `denied` when none may (per-call `approved` flags stay
    authoritative), `timeout_denied` when the timeout decided it.
    """
    decided = {
        tool.tool_call_id: tool
        for tool in tools
        if tool.tool_call_id and tool.result_status in _APPROVAL_DECIDED_STATUSES
    }
    chunks: list[dict[str, Any]] = []
    for approval_id, tool_call_ids in list(pending_approvals.items()):
        if not tool_call_ids or any(
            call_id not in decided for call_id in tool_call_ids
        ):
            continue
        del pending_approvals[approval_id]
        decided_tools = [decided[call_id] for call_id in tool_call_ids]
        if any(tool.approved for tool in decided_tools):
            status = "approved"
        elif all(tool.result_status == "timeout_denied" for tool in decided_tools):
            status = "timeout_denied"
        else:
            status = "denied"
        chunks.append(_tool_approval_chunk(approval_id, decided_tools, status))
    return chunks


def _tool_approval_chunk(
    approval_id: str, tools: "list[ToolCallMetadata]", status: str
) -> dict[str, Any]:
    return {
        "type": "data-tool-approval",
        "id": approval_id,
        "data": {
            "approval_id": approval_id,
            "status": status,
            "tools": [
                {
                    "server_name": tool.server_name,
                    "tool_name": tool.tool_name,
                    "arguments": tool.arguments,
                    "tool_call_id": tool.tool_call_id,
                    "approved": tool.approved,
                    "result_status": tool.result_status,
                    "is_internal": tool.is_internal,
                }
                for tool in tools
            ],
        },
    }


def _generated_file_chunk(
    file: Any, base_url: str, tool_call_id: Optional[str]
) -> dict[str, Any]:
    public = FilePublic(**file.model_dump())
    expires_at = int(time.time()) + _GENERATED_FILE_URL_TTL_SECONDS
    token = generate_signed_token(
        file_id=public.id,
        expires_at=expires_at,
        content_disposition=ContentDisposition.INLINE,
        tenant_id=file.tenant_id,
    )
    url = f"{base_url.rstrip('/')}/api/v1/files/{public.id}/download/?token={token}"
    return {
        "type": "file",
        "url": url,
        "mediaType": public.mimetype,
        "filename": public.name,
        "providerMetadata": {
            "eneo": {
                **json.loads(public.model_dump_json()),
                # The call that produced the file, so a client can show it
                # with that call (null when unknown).
                "tool_call_id": tool_call_id,
            }
        },
    }


def _part_delta(text: str | None, *, starts_later_part: bool) -> str:
    """The delta to append to a text or reasoning part.

    Parts render as separate blocks, so the boundary before a later part
    already divides it from the previous one; the paragraph break that opens
    a later model round's text or reasoning would only add a blank line.
    """
    delta = text or ""
    return delta.lstrip("\n") if starts_later_part else delta


def _mcp_tool_references_chunk(references: list[Any]) -> dict[str, Any] | None:
    if not references:
        return None
    return {
        "type": "data-mcp-tool-references",
        "data": {
            "mcp_tool_references": [
                {
                    "id": str(ref.id),
                    "uri": ref.uri,
                    "mime_type": ref.mime_type,
                    "content": ref.content,
                    "meta": ref.meta,
                    "tool_call_id": ref.tool_call_id,
                    "mcp_tool_name": ref.mcp_tool_name,
                }
                for ref in references
            ]
        },
    }


async def _ui_message_chunks(
    response: "AssistantResponse",
    base_url: str,
    answer_format: PartsFormat | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    yield {"type": "start", "messageId": str(response.question_id or uuid4())}

    model = _model_public(response.completion_model)
    session_data: dict[str, Any] = {
        "type": "data-session",
        "data": {
            "session_id": str(response.session.id),
            "completion_model": (
                json.loads(model.model_dump_json()) if model else None
            ),
            "files": [
                json.loads(FilePublic(**file.model_dump()).model_dump_json())
                for file in response.files
            ],
            # Web search now arrives through capability MCP references.
            "web_search_references": [],
            "mcp_tool_references": [
                {
                    "id": str(ref.id),
                    "uri": ref.uri,
                    "mime_type": ref.mime_type,
                    "content": ref.content,
                    "meta": ref.meta,
                    "tool_call_id": ref.tool_call_id,
                    "mcp_tool_name": ref.mcp_tool_name,
                }
                for ref in response.mcp_tool_references
            ],
            # The assistant that answered, when the response names one.
            "answering_assistant": (
                {
                    "id": str(response.tools.assistants[0].id),
                    "handle": response.tools.assistants[0].handle,
                }
                if response.tools and response.tools.assistants
                else None
            ),
        },
    }
    # What this turn told the model about the present, for the reader to see.
    # Absent for a turn that stated nothing.
    if response.stated_context is not None:
        session_data["data"]["stated_context"] = dict(response.stated_context)
    if answer_format:
        session_data["data"]["answer_format"] = answer_format
    yield session_data

    # Pre-retrieved references (RAG happens before generation starts).
    seen_source_ids: set[str] = set()
    for blob in response.info_blobs:
        chunk_dict = _source_document_chunk(blob)
        if chunk_dict["sourceId"] not in seen_source_ids:
            seen_source_ids.add(chunk_dict["sourceId"])
            yield chunk_dict

    text_id: Optional[str] = None
    text_index = 0
    reasoning_id: Optional[str] = None
    reasoning_index = 0
    reasoning_open = False
    tool_fallback_ids: dict[int, str] = {}
    emitted_tool_chunks: set[str] = set()
    # Calls announced with tool-input-start whose input is still being written.
    streaming_inputs: set[str] = set()
    # approval_id -> tool_call_ids awaiting a decision (see _approval_decision_chunks).
    pending_approvals: dict[str, list[str]] = {}

    assert not isinstance(response.answer, str)
    async with closing(response.answer, "answer stream") as answer:
        async for completion in conversation_chunks(response, answer, answer_format):
            if isinstance(completion, CitationEvent):
                if text_id is not None:
                    yield {"type": "text-end", "id": text_id}
                    text_id = None
                if reasoning_open and reasoning_id is not None:
                    yield {"type": "reasoning-end", "id": reasoning_id}
                    reasoning_open = False
                yield {
                    "type": "data-citation",
                    "data": completion.model_dump(mode="json", exclude_none=True),
                }
                continue
            response_type = completion.response_type

            if response_type == ResponseType.REASONING:
                if text_id is not None:
                    yield {"type": "text-end", "id": text_id}
                    text_id = None
                delta = _part_delta(
                    completion.reasoning_content,
                    starts_later_part=not reasoning_open and reasoning_index > 0,
                )
                if delta:
                    if not reasoning_open:
                        reasoning_id = f"reasoning-{reasoning_index}"
                        reasoning_index += 1
                        reasoning_open = True
                        yield {"type": "reasoning-start", "id": reasoning_id}
                    yield {
                        "type": "reasoning-delta",
                        "id": reasoning_id,
                        "delta": delta,
                    }

            elif response_type == ResponseType.TEXT:
                # Reasoning always precedes the answer; close it before text opens.
                if reasoning_open and reasoning_id is not None:
                    yield {"type": "reasoning-end", "id": reasoning_id}
                    reasoning_open = False
                delta = _part_delta(
                    completion.text,
                    starts_later_part=answer_format is None
                    and text_id is None
                    and text_index > 0,
                )
                if delta:
                    if text_id is None:
                        text_id = f"text-{text_index}"
                        text_index += 1
                        yield {"type": "text-start", "id": text_id}
                    yield {"type": "text-delta", "id": text_id, "delta": delta}
                # Each text chunk lists every source cited so far; build a source
                # part only the first time.
                for blob in completion.reference_chunks or []:
                    if str(blob.id) in seen_source_ids:
                        continue
                    chunk_dict = _source_document_chunk(blob)
                    seen_source_ids.add(chunk_dict["sourceId"])
                    yield chunk_dict

            elif response_type == ResponseType.FILES:
                assert completion.generated_file is not None
                yield _generated_file_chunk(
                    completion.generated_file,
                    base_url,
                    tool_call_id=(
                        completion.image.tool_call_id if completion.image else None
                    ),
                )

            elif response_type == ResponseType.CONSULTATION:
                for consultation in completion.consultations or []:
                    public = ConsultationInfo.from_execution(consultation).public()
                    yield {
                        "type": "data-consultation",
                        "id": str(consultation.id),
                        "data": (
                            consultation_parts(public) if answer_format else public
                        ).model_dump(mode="json"),
                    }
            elif response_type == ResponseType.TOOL_CALL:
                tools = list(completion.tool_calls_metadata or [])
                # A decided approval resolves its pending part before the calls
                # it covers move on (run, or fail as denied).
                for chunk_dict in _approval_decision_chunks(pending_approvals, tools):
                    yield chunk_dict
                reference_chunk = _mcp_tool_references_chunk(
                    list(completion.mcp_tool_references or [])
                )
                if reference_chunk is not None:
                    yield reference_chunk
                for chunk_dict in _tool_chunks(tools, tool_fallback_ids):
                    # Tool snapshots repeat; emit each (id, phase) transition once.
                    call_id = chunk_dict["toolCallId"]
                    key = f"{call_id}:{chunk_dict['type']}"
                    if key in emitted_tool_chunks:
                        continue
                    if (
                        chunk_dict["type"] == "tool-input-start"
                        and f"{call_id}:tool-input-available" in emitted_tool_chunks
                    ):
                        # Restarting would send a known input back to streaming.
                        continue
                    emitted_tool_chunks.add(key)
                    if chunk_dict["type"] == "tool-input-start":
                        streaming_inputs.add(call_id)
                    elif chunk_dict["type"] == "tool-input-available":
                        streaming_inputs.discard(call_id)
                    yield chunk_dict

            elif response_type == ResponseType.TOOL_CALL_DELTA:
                # The argument text of an announced call as the model writes it.
                # Only a started call whose input is not yet known takes deltas:
                # the SDK rejects a delta for a call it has not seen start, and
                # the complete arguments of `tool-input-available` supersede them.
                if completion.tool_call_id in streaming_inputs and (
                    completion.arguments_delta
                ):
                    yield {
                        "type": "tool-input-delta",
                        "toolCallId": completion.tool_call_id,
                        "inputTextDelta": completion.arguments_delta,
                    }

            elif response_type == ResponseType.TOOL_APPROVAL_REQUIRED:
                assert completion.approval_id is not None
                tools = list(completion.tool_calls_metadata or [])
                pending_approvals[completion.approval_id] = [
                    tool.tool_call_id for tool in tools if tool.tool_call_id
                ]
                yield _tool_approval_chunk(
                    approval_id=completion.approval_id, tools=tools, status="pending"
                )

            elif response_type == ResponseType.TOOL_APPROVAL_TIMEOUT:
                assert completion.approval_id is not None
                pending_approvals.pop(completion.approval_id, None)
                yield _tool_approval_chunk(
                    approval_id=completion.approval_id,
                    tools=list(completion.tool_calls_metadata or []),
                    status="timeout_denied",
                )

            elif response_type == ResponseType.TOKEN_USAGE:
                prompt = completion.usage.prompt_tokens or 0 if completion.usage else 0
                generated = (
                    completion.usage.completion_tokens or 0 if completion.usage else 0
                )
                yield {
                    "type": "data-token-usage",
                    "data": {
                        "prompt_tokens": prompt,
                        "completion_tokens": generated,
                        "turn_tokens": prompt + generated,
                    },
                    "transient": True,
                }

            elif response_type == ResponseType.ERROR:
                yield {
                    "type": "data-error",
                    "data": {
                        "code": completion.error_code,
                        **(
                            {"reason": completion.error_reason}
                            if completion.error_reason
                            else {}
                        ),
                    },
                    "transient": True,
                }
                yield {"type": "error", "errorText": completion.error or ""}

            else:
                logger.warning(
                    "Unsupported response type in v3 stream",
                    extra={
                        "response_type": response_type.value if response_type else None
                    },
                )

    if reasoning_open and reasoning_id is not None:
        yield {"type": "reasoning-end", "id": reasoning_id}
    if text_id is not None:
        yield {"type": "text-end", "id": text_id}
    yield {"type": "finish"}


def to_ui_message_stream_response(
    response: "AssistantResponse",
    base_url: str,
    answer_format: PartsFormat | None = None,
) -> EventSourceResponse:
    """version=3 streaming response: AI SDK UI Message Stream over SSE."""

    async def event_stream():
        async with closing(
            _ui_message_chunks(response, base_url, answer_format), "ui message stream"
        ) as chunks:
            async for chunk in chunks:
                yield _event(chunk)
        yield ServerSentEvent("[DONE]")

    return ClosingEventSourceResponse(
        event_stream(),
        ping=15,
        headers=dict(UI_MESSAGE_STREAM_HEADERS),
        closes=[response.answer],
    )
