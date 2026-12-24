from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, NoReturn, Optional, Protocol, cast

from fastapi import HTTPException
from sse_starlette import EventSourceResponse, ServerSentEvent

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModelPublic,
    McpToolReference,
    ResponseType,
)
from eneo.completion_models.domain.completion_model import CompletionModel
from eneo.files.file_models import File, FilePublic
from eneo.info_blobs.info_blob import (
    InfoBlobAskAssistantPublic,
    InfoBlobMetadata,
)
from eneo.main.exceptions import OpenAIException
from eneo.main.logging import get_logger
from eneo.questions.question import (
    ConsultationInfo,
    McpToolReferencePublic,
    UseTools,
)
from eneo.server.protocol.sse import ClosingEventSourceResponse, closing
from eneo.sessions.session import (
    AskChatResponse,
    AskResponse,
    SessionInDB,
    SSEConsultation,
    SSEError,
    SSEFiles,
    SSEFirstChunk,
    SSEReasoning,
    SSEText,
    SSETokenUsage,
    SSEToolApprovalRequired,
    SSEToolApprovalTimeout,
    SSEToolCall,
    SSEToolCallDelta,
    SSEWidgetSpecialistAnswer,
    TokenUsageEvent,
    ToolCallInfo,
)

if TYPE_CHECKING:
    from uuid import UUID

    from eneo.assistants.api.assistant_models import AssistantResponse

logger = get_logger(__name__)


class _SupportsModelDump(Protocol):
    def model_dump(self) -> dict[str, Any]: ...


class _SupportsToolCallMetadata(Protocol):
    server_name: str
    tool_name: str
    title: str | None
    arguments: dict[str, object] | None
    tool_call_id: str | None
    approved: bool | None
    result_status: str | None
    result: str | None
    mcp_tool_name: str | None
    meta: dict[str, Any] | None
    purpose: str | None
    is_internal: bool | None
    is_bundled: bool | None
    app_view: dict[str, Any] | None


def _require_approval_id(chunk: Completion) -> str:
    if chunk.approval_id is None:
        raise ValueError("Expected approval_id for tool approval SSE event")
    return chunk.approval_id


def to_ask_response(
    question: str,
    files: Sequence[File],
    session: SessionInDB,
    answer: str,
    info_blobs: Sequence[_SupportsModelDump],
    tools: "UseTools",
    completion_model: CompletionModel | CompletionModelPublic | None = None,
    show_pricing: bool = True,
    mcp_tool_references: Sequence[McpToolReference] = (),
    generated_files: Sequence[File] = (),
) -> AskResponse:
    if completion_model is None:
        public_model = None
    elif isinstance(completion_model, CompletionModelPublic):
        public_model = (
            completion_model
            if show_pricing
            else completion_model.model_copy(
                update={"input_cost_per_token": None, "output_cost_per_token": None}
            )
        )
    else:
        public_model = CompletionModelPublic.from_domain(
            completion_model, show_pricing=show_pricing
        )
    return AskResponse(
        question=question,
        files=[FilePublic(**file.model_dump()) for file in files],
        generated_files=[FilePublic(**file.model_dump()) for file in generated_files],
        session_id=session.id,
        answer=answer,
        references=[
            InfoBlobAskAssistantPublic(
                **blob.model_dump(),
                metadata=InfoBlobMetadata(**blob.model_dump()),
            )
            for blob in info_blobs
        ],
        model=public_model,
        tools=tools,
        mcp_tool_references=[
            McpToolReferencePublic(
                id=ref.id,
                uri=ref.uri,
                mime_type=ref.mime_type,
                content=ref.content,
                meta=ref.meta,
                tool_call_id=ref.tool_call_id,
                mcp_tool_name=ref.mcp_tool_name,
            )
            for ref in mcp_tool_references
        ],
    )


def to_ask_conversation_response(
    question: str,
    files: Sequence[File],
    session: SessionInDB,
    answer: str,
    info_blobs: Sequence[_SupportsModelDump],
    tools: "UseTools",
    completion_model: CompletionModel | CompletionModelPublic | None = None,
    show_pricing: bool = True,
    question_id: Optional["UUID"] = None,
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
    mcp_tool_references: Sequence[McpToolReference] = (),
    generated_files: Sequence[File] = (),
) -> AskChatResponse:
    if completion_model is None:
        public_model = None
    elif isinstance(completion_model, CompletionModelPublic):
        public_model = (
            completion_model
            if show_pricing
            else completion_model.model_copy(
                update={"input_cost_per_token": None, "output_cost_per_token": None}
            )
        )
    else:
        public_model = CompletionModelPublic.from_domain(
            completion_model, show_pricing=show_pricing
        )
    return AskChatResponse(
        created_at=created_at,
        updated_at=updated_at,
        session_id=session.id,
        id=question_id,
        completion_model=public_model,
        files=[FilePublic(**file.model_dump()) for file in files],
        generated_files=[FilePublic(**file.model_dump()) for file in generated_files],
        question=question,
        answer=answer,
        references=[
            InfoBlobAskAssistantPublic(
                **blob.model_dump(),
                metadata=InfoBlobMetadata(**blob.model_dump()),
            )
            for blob in info_blobs
        ],
        tools=tools,
        mcp_tool_references=[
            McpToolReferencePublic(
                id=ref.id,
                uri=ref.uri,
                mime_type=ref.mime_type,
                content=ref.content,
                meta=ref.meta,
                tool_call_id=ref.tool_call_id,
                mcp_tool_name=ref.mcp_tool_name,
            )
            for ref in mcp_tool_references
        ],
    )


def to_sse_response(chunk: Completion, session_id: "UUID") -> ServerSentEvent:
    if chunk.response_type == ResponseType.WIDGET_SPECIALIST_ANSWER:
        data = SSEWidgetSpecialistAnswer(
            session_id=session_id,
            widget_specialist_answers=chunk.widget_specialist_answers or [],
        )
    elif chunk.response_type == ResponseType.CONSULTATION:
        data = SSEConsultation(
            session_id=session_id,
            consultations=[
                ConsultationInfo.from_execution(item).public()
                for item in chunk.consultations or []
            ],
        )
    elif chunk.response_type == ResponseType.TEXT:
        data = SSEText(
            session_id=session_id,
            answer=chunk.text or "",
            references=[
                InfoBlobAskAssistantPublic(
                    **blob.model_dump(),
                    metadata=InfoBlobMetadata(**blob.model_dump()),
                )
                for blob in (chunk.reference_chunks or [])
            ],
        )

    elif chunk.response_type == ResponseType.REASONING:
        data = SSEReasoning(
            session_id=session_id,
            reasoning=chunk.reasoning_content or "",
        )

    elif chunk.response_type == ResponseType.FILES:
        assert chunk.generated_file is not None
        data = SSEFiles(
            session_id=session_id,
            generated_files=[FilePublic(**chunk.generated_file.model_dump())],
            tool_call_id=chunk.image.tool_call_id if chunk.image else None,
        )

    elif chunk.response_type == ResponseType.TOOL_CALL:
        tool_calls = cast(
            Sequence[_SupportsToolCallMetadata], chunk.tool_calls_metadata or []
        )
        # `result` is intentionally omitted from the SSE payload because tool
        # outputs can be large. Conversation history likewise omits the raw
        # upstream result; API callers that need it can use the dedicated
        # tool-call-result endpoint.
        data = SSEToolCall(
            session_id=session_id,
            tools=[
                ToolCallInfo(
                    server_name=tc.server_name,
                    tool_name=tc.tool_name,
                    title=tc.title,
                    arguments=tc.arguments,
                    tool_call_id=tc.tool_call_id,
                    approved=tc.approved,
                    result_status=tc.result_status,
                    mcp_tool_name=tc.mcp_tool_name,
                    purpose=tc.purpose,
                    is_internal=tc.is_internal,
                    is_bundled=tc.is_bundled,
                    app_view=tc.app_view,
                    meta=tc.meta,
                )
                for tc in tool_calls
            ],
            mcp_tool_references=[
                McpToolReferencePublic(
                    id=ref.id,
                    uri=ref.uri,
                    mime_type=ref.mime_type,
                    content=ref.content,
                    meta=ref.meta,
                    tool_call_id=ref.tool_call_id,
                    mcp_tool_name=ref.mcp_tool_name,
                )
                for ref in (chunk.mcp_tool_references or [])
            ],
        )

    elif chunk.response_type == ResponseType.TOOL_CALL_DELTA:
        data = SSEToolCallDelta(
            session_id=session_id,
            tool_call_id=chunk.tool_call_id or "",
            arguments_delta=chunk.arguments_delta or "",
        )

    elif chunk.response_type == ResponseType.TOOL_APPROVAL_REQUIRED:
        tool_calls = cast(
            Sequence[_SupportsToolCallMetadata], chunk.tool_calls_metadata or []
        )
        data = SSEToolApprovalRequired(
            session_id=session_id,
            approval_id=_require_approval_id(chunk),
            tools=[
                ToolCallInfo(
                    server_name=tc.server_name,
                    tool_name=tc.tool_name,
                    title=tc.title,
                    arguments=tc.arguments,
                    tool_call_id=tc.tool_call_id,
                    approved=tc.approved,
                    result_status=tc.result_status,
                    purpose=tc.purpose,
                    is_internal=tc.is_internal,
                    is_bundled=tc.is_bundled,
                    app_view=tc.app_view,
                )
                for tc in tool_calls
            ],
        )

    elif chunk.response_type == ResponseType.TOOL_APPROVAL_TIMEOUT:
        tool_calls = cast(
            Sequence[_SupportsToolCallMetadata], chunk.tool_calls_metadata or []
        )
        data = SSEToolApprovalTimeout(
            session_id=session_id,
            approval_id=_require_approval_id(chunk),
            tools=[
                ToolCallInfo(
                    server_name=tc.server_name,
                    tool_name=tc.tool_name,
                    title=tc.title,
                    arguments=tc.arguments,
                    tool_call_id=tc.tool_call_id,
                    approved=tc.approved,
                    result_status=tc.result_status,
                    purpose=tc.purpose,
                    is_internal=tc.is_internal,
                    is_bundled=tc.is_bundled,
                    app_view=tc.app_view,
                )
                for tc in tool_calls
            ],
        )

    elif chunk.response_type == ResponseType.TOKEN_USAGE:
        prompt = chunk.usage.prompt_tokens or 0 if chunk.usage else 0
        completion = chunk.usage.completion_tokens or 0 if chunk.usage else 0
        context_prompt = (
            chunk.usage.context_prompt_tokens
            if chunk.usage and chunk.usage.context_prompt_tokens is not None
            else prompt
        )
        context_completion = (
            chunk.usage.context_completion_tokens
            if chunk.usage and chunk.usage.context_completion_tokens is not None
            else completion
        )
        data = SSETokenUsage(
            session_id=session_id,
            usage=TokenUsageEvent(
                prompt_tokens=prompt,
                completion_tokens=completion,
                turn_tokens=prompt + completion,
                context_prompt_tokens=context_prompt,
                context_completion_tokens=context_completion,
                skill_context_tokens=chunk.skill_context_tokens or 0,
            ),
        )

    elif chunk.response_type == ResponseType.ERROR:
        data = SSEError(
            session_id=session_id,
            error=chunk.error or "",
            error_code=chunk.error_code,
            code=chunk.error_reason,
        )

    else:
        logger.warning(
            "Unsupported SSE response type",
            extra={
                "response_type": chunk.response_type.value
                if chunk.response_type
                else None
            },
        )
        data = SSEError(
            session_id=session_id,
            error="Unsupported response type",
            error_code=500,
        )

    event_name = (
        chunk.response_type.value
        if chunk.response_type is not None
        else ResponseType.ERROR.value
    )
    return ServerSentEvent(data.model_dump_json(), event=event_name)


def _raise_failed_turn(chunk: Completion) -> NoReturn:
    """The stream's error event, for a client that does not stream.

    The exception behind it gets the answer it has everywhere else. Without one,
    the event's own status decides, and only a provider outage is reported as
    one: a client may try that again.
    """
    if chunk.error_cause is not None:
        raise chunk.error_cause
    message = chunk.error or "The assistant execution failed."
    code = chunk.error_reason or "assistant_execution_failed"
    if chunk.error_code in (None, 503):
        raise OpenAIException(message, code=code)
    raise HTTPException(chunk.error_code, {"code": code, "message": message})


async def _drain_answer(
    response: "AssistantResponse",
) -> tuple[list[InfoBlobAskAssistantPublic], list[ConsultationInfo]]:
    """Run a turn with specialists to its end for a client that does not stream.

    Such a turn always answers as a stream. Its text, files and MCP references
    end up on `response`; the cited knowledge and the consultations are returned.
    A failure that the turn reports is raised once the stream has ended: the turn is
    saved after its last event.
    """
    if isinstance(response.answer, str):
        return [], []
    consultations: dict["UUID", ConsultationInfo] = {}
    references: dict["UUID", InfoBlobAskAssistantPublic] = {}
    answer_parts: list[str] = []
    failure: Completion | None = None
    async with closing(response.answer, "answer stream") as answer:
        async for chunk in answer:
            if chunk.response_type == ResponseType.ERROR and failure is None:
                failure = chunk
            if chunk.response_type == ResponseType.TEXT:
                answer_parts.append(chunk.text or "")
                for blob in chunk.reference_chunks or []:
                    public = InfoBlobAskAssistantPublic(
                        **blob.model_dump(),
                        metadata=InfoBlobMetadata(**blob.model_dump()),
                    )
                    references[public.id] = public
            if chunk.generated_file is not None:
                response.generated_files.append(chunk.generated_file)
            for reference in chunk.mcp_tool_references or []:
                if all(ref.id != reference.id for ref in response.mcp_tool_references):
                    response.mcp_tool_references.append(reference)
            for consultation in chunk.consultations or []:
                consultations[consultation.id] = ConsultationInfo.from_execution(
                    consultation
                ).public()
    if failure is not None:
        _raise_failed_turn(failure)
    response.answer = "".join(answer_parts)
    return list(references.values()), list(consultations.values())


async def to_response(
    response: "AssistantResponse",
    stream: bool,
    *,
    show_pricing: bool = True,
) -> EventSourceResponse | AskResponse:
    if stream:

        async def event_stream():
            assert not isinstance(response.answer, str)
            async with closing(response.answer, "answer stream") as answer:
                async for chunk in answer:
                    if chunk.response_type == ResponseType.TEXT:
                        yield to_ask_response(
                            question=response.question,
                            files=response.files,
                            session=response.session,
                            answer=chunk.text or "",
                            info_blobs=chunk.reference_chunks or [],
                            completion_model=response.completion_model,
                            show_pricing=show_pricing,
                            tools=response.tools,
                        ).model_dump_json()
                    elif chunk.response_type == ResponseType.ERROR:
                        # Read on to the end: the turn is saved after it.
                        yield to_sse_response(chunk, session_id=response.session.id)

        return ClosingEventSourceResponse(
            event_stream(), ping=15, closes=[response.answer]
        )

    references, consultations = await _drain_answer(response)
    assert isinstance(response.answer, str)
    public_response = to_ask_response(
        question=response.question,
        files=response.files,
        session=response.session,
        answer=response.answer,
        info_blobs=response.info_blobs,
        completion_model=response.completion_model,
        show_pricing=show_pricing,
        tools=response.tools,
        mcp_tool_references=response.mcp_tool_references,
        generated_files=response.generated_files,
    )
    public_response.consultations = consultations
    if references:
        public_response.references = references
    return public_response


async def to_conversation_response(
    response: "AssistantResponse",
    stream: bool,
    *,
    show_pricing: bool = True,
) -> EventSourceResponse | AskChatResponse:
    if stream:

        async def event_stream():
            data = SSEFirstChunk(
                **to_ask_conversation_response(
                    question=response.question,
                    files=response.files,
                    session=response.session,
                    answer="",
                    info_blobs=response.info_blobs,
                    tools=response.tools,
                    completion_model=response.completion_model,
                    show_pricing=show_pricing,
                    question_id=response.question_id,
                    created_at=response.created_at,
                    updated_at=response.updated_at,
                ).model_dump()
            )
            yield ServerSentEvent(
                data.model_dump_json(), event=ResponseType.FIRST_CHUNK.value
            )

            assert not isinstance(response.answer, str)
            async with closing(response.answer, "answer stream") as answer:
                async for chunk in answer:
                    yield to_sse_response(chunk=chunk, session_id=response.session.id)

        return ClosingEventSourceResponse(
            event_stream(), ping=15, closes=[response.answer]
        )

    references, consultations = await _drain_answer(response)
    assert isinstance(response.answer, str)
    public_response = to_ask_conversation_response(
        question=response.question,
        files=response.files,
        session=response.session,
        answer=response.answer,
        info_blobs=response.info_blobs,
        tools=response.tools,
        completion_model=response.completion_model,
        show_pricing=show_pricing,
        question_id=response.question_id,
        created_at=response.created_at,
        updated_at=response.updated_at,
        mcp_tool_references=response.mcp_tool_references,
        generated_files=response.generated_files,
    )
    public_response.consultations = consultations
    if references:
        public_response.references = references
    return public_response
