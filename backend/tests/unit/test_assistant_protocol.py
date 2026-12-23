import json
from collections.abc import AsyncGenerator
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from eneo.ai_models.completion_models.completion_model import (
    AssistantConsultation,
    Completion,
    McpToolReference,
    ResponseType,
    TokenUsage,
    ToolCallMetadata,
)
from eneo.assistants.api.assistant_models import AssistantResponse
from eneo.assistants.api.assistant_protocol import (
    to_ask_conversation_response,
    to_conversation_response,
    to_response,
    to_sse_response,
)
from eneo.files.file_models import File, FileType
from eneo.main.exceptions import ErrorCodes
from eneo.questions.question import UseTools
from eneo.server.exception_handlers import add_exception_handlers
from eneo.sessions.session import SessionInDB, TokenUsageEvent


def test_non_streaming_conversation_response_includes_mcp_references():
    question_id = uuid4()
    reference = McpToolReference(
        id=uuid4(),
        tool_call_id="call_1",
        mcp_tool_name="server__tool",
        uri="https://example.test/resource",
        mime_type="text/plain",
        content="resource content",
        meta={"title": "Resource"},
        order=0,
    )

    response = to_ask_conversation_response(
        question="Question",
        files=[],
        session=SessionInDB(id=uuid4(), user_id=uuid4(), name="Conversation"),
        answer="Answer",
        info_blobs=[],
        tools=UseTools(assistants=[]),
        question_id=question_id,
        mcp_tool_references=[reference],
    )

    assert len(response.mcp_tool_references) == 1
    assert response.id == question_id
    assert response.mcp_tool_references[0].id == reference.id
    assert response.mcp_tool_references[0].content == "resource content"


def test_non_streaming_conversation_response_carries_the_files_the_answer_made():
    """A complete answer lists its generated files, as the stream and history do."""
    made = File(
        id=uuid4(),
        name="Plan.md",
        checksum="a1",
        size=12,
        text="# Plan",
        mimetype="text/markdown",
        file_type=FileType.TEXT,
        user_id=uuid4(),
        tenant_id=uuid4(),
    )

    response = to_ask_conversation_response(
        question="Question",
        files=[],
        session=SessionInDB(id=uuid4(), user_id=uuid4(), name="Conversation"),
        answer="Answer",
        info_blobs=[],
        tools=UseTools(assistants=[]),
        generated_files=[made],
    )

    assert [file.id for file in response.generated_files] == [made.id]
    assert response.generated_files[0].mimetype == "text/markdown"
    assert "checksum" not in response.generated_files[0].model_dump()


def _specialist_turn(*chunks: Completion) -> AssistantResponse:
    """What asking an assistant with specialists gives: a stream, asked for or not."""

    async def answer() -> AsyncGenerator[Completion, None]:
        for chunk in chunks:
            yield chunk

    return AssistantResponse.model_construct(
        question="Question",
        files=[],
        session=SessionInDB(id=uuid4(), user_id=uuid4(), name="Conversation"),
        answer=answer(),
        info_blobs=[],
        completion_model=None,
        tools=UseTools(assistants=[]),
    )


# The assistant's own sessions endpoint and the conversations endpoint.
_ENDPOINTS = pytest.mark.parametrize(
    "respond",
    [to_response, to_conversation_response],
    ids=["assistants", "conversations"],
)


@_ENDPOINTS
async def test_a_turn_with_specialists_answers_a_client_that_does_not_stream(respond):
    source = McpToolReference(
        id=uuid4(),
        tool_call_id=None,
        mcp_tool_name=None,
        uri="eneo://info-blob/1",
        mime_type="text/plain",
        content="An exit plan is required.",
        meta={},
        order=0,
    )
    consultation = AssistantConsultation(
        id=uuid4(), ordinal=1, assistant_id=uuid4(), assistant_name="IT", question="?"
    )

    response = await respond(
        _specialist_turn(
            Completion(
                response_type=ResponseType.CONSULTATION, consultations=[consultation]
            ),
            Completion(
                response_type=ResponseType.CONSULTATION,
                consultations=[replace(consultation, status="failed")],
            ),
            Completion(response_type=ResponseType.TEXT, text="An exit plan "),
            Completion(
                response_type=ResponseType.TEXT,
                text="is needed.",
                mcp_tool_references=[source],
            ),
        ),
        stream=False,
    )

    assert response.answer == "An exit plan is needed."
    assert [(c.id, c.status) for c in response.consultations] == [
        (consultation.id, "failed")
    ]
    assert [reference.id for reference in response.mcp_tool_references] == [source.id]


@_ENDPOINTS
@pytest.mark.parametrize(
    ("turn_status", "reason", "http_status", "category"),
    [
        (422, "execution_limit_duration", 422, ErrorCodes.BAD_REQUEST),
        (403, "assistant_access_changed", 403, ErrorCodes.UNAUTHORIZED),
        (500, "assistant_execution_failed", 500, ErrorCodes.INTERNAL_SERVER_ERROR),
        (503, "provider_unavailable", 503, ErrorCodes.OPENAI_ERROR),
        (None, None, 503, ErrorCodes.OPENAI_ERROR),
    ],
)
async def test_a_failed_turn_with_specialists_keeps_its_status_without_streaming(
    respond, turn_status, reason, http_status, category
):
    app = FastAPI()
    add_exception_handlers(app)

    @app.get("/")
    async def ask() -> None:
        await respond(
            _specialist_turn(
                Completion(response_type=ResponseType.TEXT, text="An exit "),
                Completion(
                    response_type=ResponseType.ERROR,
                    error="The turn ended.",
                    error_code=turn_status,
                    error_reason=reason,
                ),
            ),
            stream=False,
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/")

    assert response.status_code == http_status
    body = response.json()
    assert body["message"] == "The turn ended."
    assert body["code"] == (reason or "assistant_execution_failed")
    assert body["eneo_error_code"] == category


async def _streamed(*chunks: Completion) -> tuple[list[dict[str, str]], UUID, bool]:
    """The frames the assistants endpoint streams, the conversation they belong
    to, and whether the turn was read to its end."""
    finished = False

    async def answer() -> AsyncGenerator[Completion, None]:
        nonlocal finished
        for chunk in chunks:
            yield chunk
        # Where the service saves the answer, after its last event.
        finished = True

    turn = _specialist_turn()
    turn.answer = answer()
    app = FastAPI()

    @app.get("/")
    async def ask():
        return await to_response(turn, stream=True)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        body = (await client.get("/")).text
    frames = [
        dict(line.split(": ", 1) for line in frame.splitlines())
        for frame in body.replace("\r\n", "\n").strip().split("\n\n")
    ]
    return frames, turn.session.id, finished


async def test_the_assistants_endpoint_tells_a_failed_answer_from_a_finished_one():
    text = Completion(response_type=ResponseType.TEXT, text="An exit ")
    error = Completion(
        response_type=ResponseType.ERROR,
        error="The connection to the AI provider was interrupted.",
        error_code=503,
        error_reason="provider_connection_lost",
        stop=True,
    )

    whole, _, _ = await _streamed(text)
    cut_off, session_id, finished = await _streamed(text, error)
    failed_first, _, _ = await _streamed(error)

    # An answer's own frames have no event name, as before.
    assert [set(frame) for frame in whole] == [{"data"}]
    assert json.loads(whole[0]["data"])["answer"] == "An exit "
    assert json.loads(cut_off[0]["data"])["answer"] == "An exit "
    assert [frame.get("event") for frame in cut_off] == [None, "error"]
    assert json.loads(cut_off[1]["data"]) == {
        "session_id": str(session_id),
        "error": "The connection to the AI provider was interrupted.",
        "error_code": 503,
        "code": "provider_connection_lost",
    }
    assert finished
    assert [frame.get("event") for frame in failed_first] == ["error"]


def test_tool_call_sse_preserves_null_tool_call_id():
    event = to_sse_response(
        Completion(
            response_type=ResponseType.TOOL_CALL,
            tool_calls_metadata=[
                ToolCallMetadata(
                    server_name="mcp",
                    tool_name="search",
                    tool_call_id=None,
                )
            ],
        ),
        uuid4(),
    )

    payload = json.loads(event.data)

    assert payload["tools"][0]["tool_call_id"] is None


def test_tool_call_delta_sse_carries_the_call_and_its_next_arguments():
    event = to_sse_response(
        Completion(
            response_type=ResponseType.TOOL_CALL_DELTA,
            tool_call_id="call_1",
            arguments_delta='{"title":"Pl',
        ),
        uuid4(),
    )

    assert event.event == "tool_call_delta"
    payload = json.loads(event.data)
    assert payload["tool_call_id"] == "call_1"
    assert payload["arguments_delta"] == '{"title":"Pl'


def test_tool_call_sse_carries_the_capability_purpose():
    """A capability provider's call is rendered by purpose, so the purpose
    must reach the client alongside the provider's name."""
    event = to_sse_response(
        Completion(
            response_type=ResponseType.TOOL_CALL,
            tool_calls_metadata=[
                ToolCallMetadata(
                    server_name="GDM Safe Search",
                    tool_name="search",
                    tool_call_id="call-1",
                    purpose="web_search",
                ),
                ToolCallMetadata(server_name="general", tool_name="tool"),
            ],
        ),
        uuid4(),
    )

    tools = json.loads(event.data)["tools"]

    assert tools[0]["purpose"] == "web_search"
    assert tools[0]["server_name"] == "GDM Safe Search"
    assert tools[1]["purpose"] is None


def test_tool_call_sse_names_the_view_of_a_pending_call():
    """A client shows a tool's view from the moment the call is announced, so
    the view must reach it on the first event, before the call has run."""
    view = {"view_id": str(uuid4()), "ui": {"prefersBorder": True}}
    event = to_sse_response(
        Completion(
            response_type=ResponseType.TOOL_CALL,
            tool_calls_metadata=[
                ToolCallMetadata(
                    server_name="weather",
                    tool_name="get_weather",
                    tool_call_id="call-1",
                    result_status="pending",
                    app_view=view,
                ),
                ToolCallMetadata(server_name="general", tool_name="tool"),
            ],
        ),
        uuid4(),
    )

    tools = json.loads(event.data)["tools"]

    assert tools[0]["app_view"] == view
    assert tools[1]["app_view"] is None


@pytest.mark.parametrize(
    "response_type",
    [ResponseType.TOOL_CALL, ResponseType.TOOL_APPROVAL_REQUIRED],
)
def test_tool_sse_tells_the_client_which_server_is_eneos_own(response_type):
    """An admin can name an external server "files", so the client cannot tell
    Eneo's own tools from the name. The flag reaches it on tool calls and on
    the approval request the user is asked to decide."""
    event = to_sse_response(
        Completion(
            response_type=response_type,
            approval_id=str(uuid4()),
            tool_calls_metadata=[
                ToolCallMetadata(
                    server_name="files", tool_name="read_file", is_internal=True
                ),
                ToolCallMetadata(
                    server_name="files", tool_name="echo", is_internal=False
                ),
                ToolCallMetadata(
                    server_name="Ask a file",
                    tool_name="query_table",
                    is_internal=False,
                    is_bundled=True,
                ),
            ],
        ),
        uuid4(),
    )

    tools = json.loads(event.data)["tools"]

    assert [tool["is_internal"] for tool in tools] == [True, False, False]
    assert [tool["is_bundled"] for tool in tools] == [None, None, True]


def test_token_usage_sse_separates_turn_cost_from_context_headroom():
    event = to_sse_response(
        Completion(
            response_type=ResponseType.TOKEN_USAGE,
            skill_context_tokens=37,
            usage=TokenUsage(
                prompt_tokens=1020,
                completion_tokens=60,
                context_prompt_tokens=520,
                context_completion_tokens=40,
            ),
        ),
        uuid4(),
    )

    usage = json.loads(event.data)["usage"]

    assert usage == {
        "prompt_tokens": 1020,
        "completion_tokens": 60,
        "turn_tokens": 1080,
        "context_prompt_tokens": 520,
        "context_completion_tokens": 40,
        "skill_context_tokens": 37,
    }


def test_token_usage_schema_documents_non_additive_context_semantics():
    properties = TokenUsageEvent.model_json_schema()["properties"]

    assert "Cumulative prompt tokens" in properties["prompt_tokens"]["description"]
    assert (
        "final provider request only"
        in properties["context_prompt_tokens"]["description"]
    )
    assert "do not add it" in properties["skill_context_tokens"]["description"]


def test_tool_approval_sse_requires_real_approval_id():
    with pytest.raises(ValueError, match="approval_id"):
        to_sse_response(
            Completion(
                response_type=ResponseType.TOOL_APPROVAL_REQUIRED,
                approval_id=None,
                tool_calls_metadata=[],
            ),
            uuid4(),
        )


def test_error_sse_says_why_the_answer_failed():
    event = to_sse_response(
        Completion(
            response_type=ResponseType.ERROR,
            error="The AI provider could not be reached. Please try again later.",
            error_code=503,
            error_reason="provider_unreachable",
            stop=True,
        ),
        uuid4(),
    )

    data = json.loads(event.data)
    assert event.event == "error"
    assert data["error_code"] == 503
    assert data["code"] == "provider_unreachable"
