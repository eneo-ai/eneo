from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timezone
from functools import partial
from time import monotonic
from types import SimpleNamespace
from typing import TYPE_CHECKING, Literal, cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import litellm
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    Context,
    McpToolReference,
    ResponseType,
    ToolCallMetadata,
)
from eneo.assistants import assistant_service, delegation
from eneo.assistants.api.assistant_protocol import (
    to_conversation_response,
    to_response,
)
from eneo.assistants.assistant import AssistantSpecialist
from eneo.assistants.assistant_service import AssistantCompletionFileInputs
from eneo.assistants.delegation import (
    CONSULT_ASSISTANT_TOOL,
    READ_SPECIALIST_SOURCE_TOOL,
    AssistantCandidate,
    AssistantDelegation,
    AssistantDelegationPlan,
    ConsultationRequest,
    current_assistant_delegation,
)
from eneo.assistants.specialist_evidence import SPECIALIST_INSTRUCTION
from eneo.completion_models.domain.execution_budget import (
    ExecutionBudget,
    ExecutionLimitReached,
    ExecutionLimits,
    current_execution_budget,
)
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    _acompletion_call as dispatch_completion,
)
from eneo.files.attachment_budget import assert_prompt_and_files_fit_context
from eneo.files.file_content_loader import FileContentMissingError
from eneo.files.file_models import File, FileMetadata, FileType
from eneo.main.exceptions import (
    APIKeyNotConfiguredException,
    BadRequestException,
    MCPClientError,
    NotFoundException,
    PydanticParseError,
    QueryException,
    SecurityClassificationMismatchException,
    UnauthorizedException,
)
from eneo.mcp_servers.domain.entities.mcp_server import MCPServer, MCPServerTool
from eneo.model_providers.infrastructure.litellm_transport import (
    PROVIDER_RATE_LIMITED,
    PROVIDER_REJECTED_REQUEST,
    PROVIDER_UNREACHABLE,
)
from eneo.object_content.content import (
    ContentTooLargeError,
    ObjectContentUnavailableError,
)
from eneo.questions.question import ConsultationInfo, Question
from eneo.questions.question_protocol import to_question_public
from eneo.server.exception_handlers import add_exception_handlers
from eneo.sessions.session_service import SessionService
from eneo.users.user import UserState
from tests.log_capture import SENTINEL, chained_error, emitted, logged_errors
from tests.unit.test_mcp_proxy_session_resilience import _FakeMCPClient

if TYPE_CHECKING:
    from eneo.assistants.api.assistant_models import AssistantResponse
    from eneo.assistants.assistant import Assistant
    from tests.unit.assistants.test_assistant_turn_preparation import TurnFixture

pytest_plugins = ["tests.unit.assistants.test_assistant_turn_preparation"]


LetTimePass = Callable[[float], Awaitable[None]]


@pytest.fixture
async def let_time_pass(monkeypatch: pytest.MonkeyPatch) -> LetTimePass:
    """``asyncio.sleep`` that takes no time: the clocks move instead.

    Both the budget and the event loop's deadlines see the time pass. A limit
    of many seconds then expires where the test says so, never because the
    machine was slow. Create the budget before the first call: its start is
    read from the real clock.
    """
    loop = asyncio.get_running_loop()
    passed = 0.0

    def clock() -> float:
        return monotonic() + passed

    monkeypatch.setattr(loop, "time", clock)
    monkeypatch.setattr(
        "eneo.completion_models.domain.execution_budget.monotonic", clock
    )

    def move_clocks(seconds: float) -> None:
        nonlocal passed
        passed += seconds

    async def sleep(seconds: float) -> None:
        # Runs once the sleep is waiting, so deadlines before its end fire first.
        loop.call_soon(move_clocks, seconds)
        await asyncio.sleep(seconds)

    return sleep


def response(
    text: str = "",
    *,
    tool: str | None = None,
    arguments: str = "{}",
    stream: bool = False,
):
    if stream:

        async def chunks():
            yield SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(
                            content=text,
                            reasoning_content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id="call_reused_across_rounds",
                                    function=SimpleNamespace(
                                        name=tool, arguments=arguments
                                    ),
                                )
                            ]
                            if tool
                            else None,
                        ),
                        finish_reason="tool_calls" if tool else "stop",
                    )
                ],
                usage=litellm.Usage(
                    prompt_tokens=20, completion_tokens=7, total_tokens=27
                ),
            )

        return chunks()
    message: dict[str, object] = {"role": "assistant", "content": text}
    if tool:
        message["tool_calls"] = [
            {
                "id": "call_reused_across_rounds",
                "type": "function",
                "function": {"name": tool, "arguments": arguments},
            }
        ]
    return litellm.ModelResponse(
        choices=[
            {"message": message, "finish_reason": "tool_calls" if tool else "stop"}
        ],
        usage={"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27},
    )


@pytest.mark.parametrize(
    "stream, conversation, approved",
    [
        (False, None, None),
        (True, None, None),
        (True, "new", True),
        (True, "new", False),
        (True, "restored_draft", True),
        (True, "restored_draft", False),
    ],
)
async def test_configured_specialists_and_nested_mcp_share_the_parent_loop(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
    conversation: Literal["new", "restored_draft"] | None,
    approved: bool | None,
):
    procurement = copy.deepcopy(turn.assistant)
    procurement.id = uuid4()
    it = copy.deepcopy(turn.assistant)
    it.id = uuid4()
    it.name = "IT"
    assert it.prompt is not None
    it.prompt.text = "Use the IT inventory."
    assert turn.assistant.prompt is not None
    turn.assistant.prompt.text = "Coordinate the specialists."
    turn.space.assistants.extend([procurement, it])
    server = MCPServer(
        id=uuid4(),
        tenant_id=turn.user.tenant_id,
        name="inventory",
        http_url="http://localhost:8080/mcp",
        security_classification=turn.space.security_classification,
        tools=[],
    )
    server.tools = [
        MCPServerTool(
            mcp_server_id=server.id,
            name="lookup",
            description="Read IT requirements",
            input_schema={"type": "object", "properties": {}},
            is_enabled_by_default=True,
        )
    ]
    it.mcp_servers = [server]
    turn.space.mcp_servers = [server]
    tool_calls: list[str] = []

    class InventoryClient(_FakeMCPClient):
        async def call_tool(self, name: str, arguments: dict[str, object]):
            assert not turn.service.repo.session.in_transaction()
            tool_calls.append(name)
            return {
                "content": [
                    {"type": "text", "text": "Inventory requires SSO and an exit plan."}
                ],
                "is_error": False,
            }

    monkeypatch.setattr(
        "eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session.MCPClient",
        InventoryClient,
    )
    parent_requests = 0
    child_tool_offers: list[set[str]] = []

    async def provider(**kwargs: object):
        nonlocal parent_requests
        assert not turn.service.repo.session.in_transaction()
        respond = partial(response, stream=bool(kwargs.get("stream")))
        messages = cast(list[dict[str, object]], kwargs["messages"])
        prompt = str(messages[0]["content"])
        offered = cast(list[dict[str, dict[str, object]]], kwargs.get("tools", []))
        names = {str(tool["function"]["name"]) for tool in offered}
        if "Coordinate the specialists." in prompt:
            parent_requests += 1
            assert CONSULT_ASSISTANT_TOOL in names
            if parent_requests <= 3:
                specialist = procurement if parent_requests == 1 else it
                question = (
                    "Purchase requirements"
                    if parent_requests == 1
                    else (
                        "IT requirements"
                        if parent_requests == 2
                        else "Clarify the IT exit plan"
                    )
                )
                return respond(
                    tool=CONSULT_ASSISTANT_TOOL,
                    arguments=json.dumps(
                        {
                            "assistant_id": str(specialist.id),
                            "question": question,
                            "attachment_ids": [],
                        }
                    ),
                )
            results = [
                str(item["content"]) for item in messages if item["role"] == "tool"
            ]
            assert len(results) == 3
            if approved is False:
                assert "denied" in results[1].lower()
                return respond("Review required; IT evidence is unavailable.")
            assert "SSO and an exit plan" in results[1]
            return respond("Procurement and IT require a review, SSO and an exit plan.")
        child_tool_offers.append(names)
        assert current_assistant_delegation() is None
        assert CONSULT_ASSISTANT_TOOL not in names
        assert READ_SPECIALIST_SOURCE_TOOL not in names
        # A specialist's question comes from the coordinating assistant, not
        # from a person: it is told the date, and no time of sending.
        assert "[Local time: " not in str(messages)
        assert "Current date: " in prompt
        if "Use the IT inventory." in prompt:
            if messages[-1]["role"] != "tool":
                return respond(
                    tool=next(name for name in names if name.endswith("__lookup"))
                )
            return respond(str(messages[-1]["content"]))
        return respond("Procurement requires a review.")

    monkeypatch.setattr(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        dispatch_completion,
    )
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    executed: list[UUID] = []

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        executed.append(request.assistant_id)
        prepared = await turn.service._prepare_turn(
            question=request.question,
            assistant_id=request.assistant_id,
            file_ids=request.attachment_ids,
        )
        result, _ = await turn.service._execute_turn(
            prepared,
            turn.session,
            AssistantCompletionFileInputs([], []),
            stream=stream,
            version=2,
            require_tool_approval=False,
        )
        if isinstance(result.completion, Completion):
            yield result.completion
        else:
            async for chunk in cast(
                AsyncGenerator[Completion, None], result.completion
            ):
                yield chunk

    async def authorize(assistant_id: UUID) -> frozenset[UUID]:
        actor = turn.service.actor_manager.get_space_actor_from_space(turn.space)
        assistant = turn.space.get_assistant(assistant_id)
        if not actor.can_read_assistant(assistant):
            raise UnauthorizedException()
        turn.space.can_ask_assistant(assistant)
        return frozenset({procurement.id, it.id})

    budget = ExecutionBudget()
    runtime = AssistantDelegation(
        parent_assistant_id=turn.assistant.id,
        candidates=tuple(
            AssistantCandidate(a.id, a.name, a.name) for a in (procurement, it)
        ),
        attachment_ids=frozenset(),
        budget=budget,
        execute=execute,
        authorize=authorize,
    )
    if conversation:
        from eneo.mcp_servers.infrastructure.tool_approval import (
            ToolApprovalDecision,
            ToolApprovalWaitResult,
        )

        approval = Mock()
        approval.request_approval = AsyncMock()
        awaiting_decision = asyncio.Event()
        decision = asyncio.Event()
        assert approved is not None

        async def wait_for_approval(approval_id: str) -> ToolApprovalWaitResult:
            awaiting_decision.set()
            await decision.wait()
            return ToolApprovalWaitResult(
                decisions=[
                    ToolApprovalDecision(
                        tool_call_id="call_reused_across_rounds", approved=approved
                    )
                ]
            )

        approval.wait_for_approval = wait_for_approval
        approval.cancel_approval = AsyncMock()
        monkeypatch.setattr(
            "eneo.completion_models.infrastructure.completion_service.get_approval_manager",
            lambda **kwargs: approval,
        )
        turn.service.completion_service.tenant = turn.user.tenant
        if conversation == "restored_draft":
            procurement.published = it.published = False
            turn.session.test_draft_specialists = True
        give_specialists(turn, procurement, it)
        turn.history.record_consultations = AsyncMock()
        monkeypatch.setattr(
            "eneo.assistants.assistant_service.UsersRepository.get_user_by_id_and_tenant_id",
            AsyncMock(return_value=turn.user),
        )
        create = turn.service._create_delegation

        async def capture(**kwargs):
            nonlocal runtime, budget
            runtime = await create(**kwargs)
            budget = runtime.budget
            return runtime

        monkeypatch.setattr(turn.service, "_create_delegation", capture)
        async with turn.service.repo.session.begin():
            # No plan is passed: the assistant orchestrates because it has
            # specialists and a tool-capable model.
            answer_response = await turn.service.ask(
                question="What is required for this purchase?",
                assistant_id=turn.assistant.id,
                stream=True,
                version=2,
                require_tool_approval=True,
                session_id=turn.session.id
                if conversation == "restored_draft"
                else None,
            )
            assert parent_requests == 0
        assert not isinstance(answer_response.answer, str)

        async def read_answer():
            return [event async for event in answer_response.answer]

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            reader = group.create_task(read_answer())
            await awaiting_decision.wait()
            assert not tool_calls
            assert not reader.done()
            decision.set()
        events = reader.result()
        answer = "".join(event.text or "" for event in events).strip()
        assert not [
            event for event in events if event.response_type == ResponseType.ERROR
        ]
        saved = turn.history.complete_question_with_answer.call_args.kwargs
        assert [c.status for c in saved["consultations"]] == ["complete"] * 3
        assert saved["consultations"][1].tool_calls[0].tool_name == "lookup"
        assert len(saved["consultations"][1].tool_calls) == 1
        assert saved["consultations"][1].tool_calls[0].approved is approved
        assert approval.request_approval.await_count == 2
        assert all(
            call.kwargs["session_id"] == turn.session.id
            for call in approval.request_approval.call_args_list
        )
        assert any(
            event.consultations and event.consultations[0].status == "awaiting_approval"
            for event in events
        )
        assert saved["consultations"][1].completion_model_id == it.completion_model.id
        assert saved["num_tokens_question"] == 80  # Parent's four model rounds only.
        usage_event = next(
            event for event in events if event.response_type == ResponseType.TOKEN_USAGE
        )
        assert usage_event.usage.prompt_tokens == 180  # Parent + five child rounds.
        if conversation == "restored_draft":
            turn.history.get_session_by_uuid.assert_awaited_once_with(
                id=turn.session.id, assistant_id=turn.assistant.id
            )
            turn.history.create_session_with_question_placeholder.assert_not_awaited()
            turn.history.create_question_placeholder.assert_awaited_once()
        else:
            turn.history.create_session_with_question_placeholder.assert_awaited_once()
        assert turn.history.complete_question_with_answer.await_count == 1
        executed = [item.assistant_id for item in runtime.consultations]
    else:
        prepared = await turn.service._prepare_turn(
            question="What is required for this purchase?",
            assistant_id=turn.assistant.id,
        )
        with runtime.bind():
            result, _ = await turn.service._execute_turn(
                prepared,
                turn.session,
                AssistantCompletionFileInputs([], []),
                stream=stream,
                version=2,
                require_tool_approval=False,
            )
            if isinstance(result.completion, Completion):
                answer = result.completion.text
            else:
                events = [
                    event
                    async for event in cast(
                        AsyncGenerator[Completion, None], result.completion
                    )
                ]
                answer = "".join(event.text or "" for event in events).strip()
                assert any(
                    event.consultations
                    and event.consultations[0].status == "running"
                    and event.consultations[0].tool_calls
                    for event in events
                )
    assert answer == (
        "Review required; IT evidence is unavailable."
        if approved is False
        else "Procurement and IT require a review, SSO and an exit plan."
    )
    assert executed == [procurement.id, it.id, it.id]
    assert budget.consultations == 3
    assert budget.model_requests == 9
    assert budget.tool_calls == (3 if approved is False else 5)
    assert tool_calls == ([] if approved is False else ["lookup", "lookup"])
    assert [step.ordinal for step in runtime.consultations] == [1, 2, 3]
    assert len({step.id for step in runtime.consultations}) == 3
    assert runtime.consultations[1].tool_calls[0].tool_name == "lookup"
    assert runtime.consultations[2].question == "Clarify the IT exit plan"
    assert current_execution_budget() is None
    if not conversation:
        turn.history.create_session_with_question_placeholder.assert_not_awaited()
        turn.history.complete_question_with_answer.assert_not_awaited()


async def test_model_limit_prevents_another_outbound_request(
    monkeypatch: pytest.MonkeyPatch,
):
    provider = AsyncMock(return_value=response("First answer"))
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    budget = ExecutionBudget(
        ExecutionLimits(model_requests=1, reserved_model_requests=0)
    )
    with budget.bind():
        await dispatch_completion(
            model="test", messages=[{"role": "user", "content": "First"}]
        )
        with pytest.raises(ExecutionLimitReached):
            await dispatch_completion(
                model="test", messages=[{"role": "user", "content": "Second"}]
            )
    assert provider.await_count == 1


@pytest.mark.parametrize("revoke_child", [True, False])
@pytest.mark.parametrize("timeout", [True, False])
async def test_revoked_package_member_cannot_release_specialist_evidence(
    revoke_child, timeout
):
    parent, child = uuid4(), uuid4()
    revoked = False

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        nonlocal revoked
        yield Completion(text="Protected evidence", response_type=ResponseType.TEXT)
        revoked = True
        if timeout:
            raise TimeoutError()

    async def authorize(assistant_id: UUID) -> frozenset[UUID]:
        if assistant_id == (child if revoke_child else parent) and revoked:
            raise UnauthorizedException()
        return frozenset({child})

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT requirements"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=authorize,
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="one",
                arguments=json.dumps(
                    {
                        "assistant_id": str(child),
                        "question": "Check",
                        "attachment_ids": [],
                    }
                ),
            )
        ]
    denied = events[-1].consultations[0]
    assert denied.status == "denied"
    assert denied.answer == denied.question == ""
    assert not denied.tool_calls and not denied.references
    assert runtime.consultations == [denied]
    stored = ConsultationInfo.from_execution(denied)
    assert stored.public().answer == stored.storage_record()["question"] == ""
    assert "Protected evidence" not in json.dumps(stored.storage_record())
    assert "Protected evidence" not in runtime.result_for("one")


@pytest.mark.parametrize("stream", [False, True])
async def test_parent_can_verify_a_detail_without_resending_large_sources(
    turn: TurnFixture, stream: bool
):
    """Measure the handoff the provider actually receives in both tool loops."""
    child_id = uuid4()
    source_id = uuid4()
    prefix = source_id.hex[:8]
    tag = f'<inref id="{prefix}"/>'
    document = "Background. " * 12_000 + "Control code DX-308." + " Annex." * 10_000
    source = McpToolReference(
        id=source_id,
        tool_call_id=None,
        mcp_tool_name=None,
        uri="eneo://synthetic",
        mime_type="text/plain",
        content=document,
        meta={},
        order=0,
    )
    final = f"Approved with control code DX-308. {tag}"

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        assert current_assistant_delegation() is None
        yield Completion(text=f"Approved. {tag}", mcp_tool_references=[source])

    async def authorize(assistant_id: UUID) -> frozenset[UUID]:
        assert assistant_id in (child_id, turn.assistant.id)
        return frozenset({child_id})

    runtime = AssistantDelegation(
        parent_assistant_id=turn.assistant.id,
        candidates=(AssistantCandidate(child_id, "Reviewer", "Check proposals"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=authorize,
    )

    async def provider(**kwargs: object):
        respond = partial(response, stream=stream)
        messages = cast(list[dict[str, object]], kwargs["messages"])
        results = [str(m["content"]) for m in messages if m["role"] == "tool"]
        if not results:
            return respond(
                tool=CONSULT_ASSISTANT_TOOL,
                arguments=json.dumps(
                    {"assistant_id": str(child_id), "question": "Approved?"}
                ),
            )
        assert len(results[0]) < 2000
        assert "DX-308" not in results[0]
        manifest, _ = json.JSONDecoder().raw_decode(results[0])
        assert manifest["answer"] == f"Approved. {tag}"
        assert manifest["sources"][0]["source_id"] == prefix
        if len(results) == 1:
            offered = cast(list[dict[str, dict[str, object]]], kwargs["tools"])
            assert "eneo_read_specialist_source" in {
                t["function"]["name"] for t in offered
            }
            return respond(
                tool="eneo_read_specialist_source",
                arguments=json.dumps(
                    {
                        "consultation_id": manifest["consultation_id"],
                        "source_id": prefix,
                        "query": "control code",
                        "offset": 0,
                    }
                ),
            )
        assert len(results) == 2
        excerpt, _ = json.JSONDecoder().raw_decode(results[1])
        assert "Control code DX-308." in excerpt["content"]
        assert excerpt["source_id"] == prefix
        assert excerpt["consultation_id"] == manifest["consultation_id"]
        assert len(results[1]) < 6000
        return respond(final)

    turn.provider.side_effect = provider
    adapter = await turn.service.completion_service._get_adapter(
        turn.assistant.completion_model
    )
    context = Context(input="Verify the decision and code.")
    with runtime.bind():
        if stream:
            prepared = await adapter.prepare_streaming(context)
            events = [e async for e in adapter.iterate_stream(prepared, context)]
            text = "".join(e.text or "" for e in events)
            refs = [ref for e in events for ref in e.mcp_tool_references or []]
        else:
            result = await adapter.get_response(context, None)
            text = result.text
            refs = result.mcp_tool_references
    assert text == final
    assert refs == [source]
    assert runtime.consultations[0].references[0].content == document
    assert runtime.budget.consultations == 1
    assert runtime.budget.tool_calls == 2
    assert len(runtime.consultations) == 1


async def test_parent_cancellation_cleans_up_active_child():
    parent, child = uuid4(), uuid4()
    started, cleaned = asyncio.Event(), asyncio.Event()

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        try:
            started.set()
            await asyncio.Event().wait()
            yield Completion(text="unreachable")
        finally:
            cleaned.set()

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT requirements"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )

    async def consume() -> None:
        with runtime.bind():
            async for _ in runtime.call(
                call_id="one",
                arguments=json.dumps(
                    {
                        "assistant_id": str(child),
                        "question": "Check",
                        "attachment_ids": [],
                    }
                ),
            ):
                pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()
    assert runtime.consultations[0].status == "cancelled"


def give_specialists(turn: TurnFixture, *specialists, description: str = "Specialist"):
    """Make the fixture assistant orchestrate the given assistants."""
    for specialist in specialists:
        if specialist not in turn.space.assistants:
            turn.space.assistants.append(specialist)
    turn.assistant.specialists = [
        AssistantSpecialist(
            id=specialist.id,
            name=specialist.name,
            default_description=specialist.description,
            user_description=description,
        )
        for specialist in specialists
    ]
    turn.service.space_repo.get_space_by_assistant = AsyncMock(return_value=turn.space)


def specialist_plan(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, *specialists: Assistant
) -> AssistantDelegationPlan:
    give_specialists(turn, *specialists)
    turn.history.record_consultations = AsyncMock()
    monkeypatch.setattr(
        "eneo.assistants.assistant_service.UsersRepository.get_user_by_id_and_tenant_id",
        AsyncMock(return_value=turn.user),
    )
    return AssistantDelegationPlan(
        turn.space.id,
        turn.assistant.id,
        tuple(AssistantCandidate(s.id, s.name, "Specialist") for s in specialists),
    )


async def prepare_delegation(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, *specialists: Assistant
) -> AssistantDelegation:
    plan = specialist_plan(turn, monkeypatch, *specialists)
    async with turn.service.repo.session.begin():
        prepared = await turn.service._prepare_turn(
            question="Review", assistant_id=turn.assistant.id
        )
        return await turn.service._create_delegation(
            plan=plan,
            prepared=prepared,
            session=turn.session,
            version=2,
            require_tool_approval=False,
            disabled_mcp_server_ids=None,
            disabled_capabilities=None,
        )


@pytest.mark.parametrize(
    "change",
    [
        "disabled_user",
        "unlink_current",
        "parent_prompt",
        "current_prompt",
        "unpublish_earlier",
        "revise_earlier",
        "unpublish_current",
    ],
)
@pytest.mark.parametrize("earlier_replies", [1, 2])
async def test_comparison_releases_only_evidence_still_available_at_handoff(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    earlier_replies: int,
):
    earlier, current = copy.deepcopy(turn.assistant), copy.deepcopy(turn.assistant)
    earlier.id, current.id = uuid4(), uuid4()
    runtime = await prepare_delegation(turn, monkeypatch, earlier, current)

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        marker = "Earlier" if request.assistant_id == earlier.id else "Protected"
        source = McpToolReference(
            id=uuid4(),
            tool_call_id=None,
            mcp_tool_name=None,
            uri="eneo://synthetic",
            mime_type="text/plain",
            content=f"{marker} source",
            meta={},
            order=0,
        )
        yield Completion(
            text=f'{marker} reply. <inref id="{source.id.hex[:8]}"/>',
            mcp_tool_references=[source],
        )

    runtime.execute = execute
    for index in range(earlier_replies):
        async for _ in runtime.call(
            call_id=str(index),
            arguments=json.dumps(
                {"assistant_id": str(earlier.id), "question": "First?"}
            ),
        ):
            pass

    # Mutate the live Space during either the previous source check or the
    # final parent check. The service makes all authorization decisions.
    authorize = runtime.authorize

    async def change_during_read(assistant_id: UUID) -> frozenset[UUID]:
        if assistant_id == turn.assistant.id:
            if change == "unpublish_earlier":
                earlier.published = False
            elif change == "revise_earlier":
                earlier.updated_at = datetime.now(timezone.utc)
            elif change == "unpublish_current":
                current.published = False
        elif assistant_id == earlier.id:
            if change == "disabled_user":
                turn.user.state = UserState.INACTIVE
            elif change == "unlink_current":
                turn.assistant.specialists = [
                    s for s in turn.assistant.specialists if s.id != current.id
                ]
            elif change in ("current_prompt", "parent_prompt"):
                target = current if change == "current_prompt" else turn.assistant
                assert target.prompt is not None
                target.prompt.text = "Updated instructions"
                target.updated_at = datetime.now(timezone.utc)
        return await authorize(assistant_id)

    runtime.authorize = change_during_read
    events = [
        event
        async for event in runtime.call(
            call_id="current",
            arguments=json.dumps(
                {"assistant_id": str(current.id), "question": "Next?"}
            ),
        )
    ]
    final = events[-1].consultations[0]
    if change in ("unpublish_earlier", "revise_earlier"):
        assert final.status == "complete"
        result = json.loads(runtime.result_for("current"))
        assert "Earlier" not in runtime.result_for("current")
        outcomes = [row["outcome"] for row in result["verification"]]
        assert outcomes == ["denied"] * earlier_replies + ["excerpt"]
        assert result["verification"][-1]["content"] == "Protected source"
        assert runtime.budget.tool_calls == earlier_replies + 2
        return
    assert final.status == "denied"
    assert final.answer == final.question == ""
    assert not final.references
    stored = ConsultationInfo.from_execution(runtime.consultations[-1])
    assert stored.storage_record()["answer"] == ""
    assert not stored.references
    assert json.loads(runtime.result_for("current")) == {"outcome": "denied"}
    assert not runtime.references_for("current")
    assert runtime.budget.tool_calls == earlier_replies + 1


async def test_group_member_answers_in_the_group_session_without_delegating(
    turn: TurnFixture,
):
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    give_specialists(turn, specialist)
    group_id = uuid4()
    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Review", assistant_id=turn.assistant.id, group_chat_id=group_id
        )
    assert reply.answer == "Check the policy."
    assert not turn.requests[0].get("tools")
    assert (
        turn.history.create_session_with_question_placeholder.call_args.kwargs[
            "group_chat_id"
        ]
        == group_id
    )


async def test_specialist_configuration_is_projected_for_each_reader(turn: TurnFixture):
    from eneo.spaces.api.space_models import SpaceRoleValue

    hidden = copy.deepcopy(turn.assistant)
    hidden.id = uuid4()
    hidden.published = False
    give_specialists(turn, hidden)
    member = turn.space.members[turn.user.id]
    member.role = SpaceRoleValue.VIEWER
    viewed, _, _ = await turn.service.get_assistant_with_effective_config(
        turn.assistant.id
    )
    assert viewed.specialists == []
    member.role = SpaceRoleValue.EDITOR
    edited, _, _ = await turn.service.get_assistant_with_effective_config(
        turn.assistant.id
    )
    assert [link.id for link in edited.specialists] == [hidden.id]


async def test_package_preflight_uses_one_space_for_multiple_specialists(
    turn: TurnFixture,
):
    first, second = copy.deepcopy(turn.assistant), copy.deepcopy(turn.assistant)
    first.id, second.id = uuid4(), uuid4()
    give_specialists(turn, first, second)
    prepared = await turn.service._prepare_turn(
        question="", assistant_id=turn.assistant.id
    )
    plan = AssistantDelegationPlan(
        turn.space.id,
        turn.assistant.id,
        tuple(
            AssistantCandidate(child.id, child.name, "Review")
            for child in (first, second)
        ),
    )
    resolved = await turn.service._resolve_delegation_candidates(
        prepared=prepared,
        plan=plan,
        disabled_mcp_server_ids=None,
        disabled_capabilities=None,
    )
    assert [candidate.id for candidate in resolved.plan.candidates] == [
        first.id,
        second.id,
    ]
    assert turn.service.space_repo.get_space_by_assistant.await_count == 1


@pytest.mark.parametrize("role", ["viewer", "editor"])
async def test_normal_package_uses_only_published_specialists(
    turn: TurnFixture, role: str
):
    from eneo.main.exceptions import BadRequestException
    from eneo.spaces.api.space_models import SpaceRoleValue

    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    specialist.published = False
    give_specialists(turn, specialist)
    turn.space.members[turn.user.id].role = SpaceRoleValue(role)
    async with turn.service.repo.session.begin():
        with pytest.raises(BadRequestException) as unavailable:
            await turn.service.ask(question="Review", assistant_id=turn.assistant.id)
    assert unavailable.value.code == "no_available_specialists"
    turn.history.create_session_with_question_placeholder.assert_not_awaited()

    specialist.published = True
    prepared = await turn.service._prepare_turn(
        question="", assistant_id=turn.assistant.id
    )
    plan = AssistantDelegationPlan(
        turn.space.id,
        turn.assistant.id,
        (AssistantCandidate(specialist.id, specialist.name, "Review"),),
    )
    resolved = await turn.service._resolve_delegation_candidates(
        prepared=prepared,
        plan=plan,
        disabled_mcp_server_ids=None,
        disabled_capabilities=None,
    )
    assert [candidate.id for candidate in resolved.plan.candidates] == [specialist.id]


async def test_personal_owner_can_consult_their_unpublished_specialist(
    turn: TurnFixture,
):
    turn.space.user_id = turn.user.id
    turn.space.members = {}
    turn.assistant.published = False
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    give_specialists(turn, specialist)
    prepared = await turn.service._prepare_turn(
        question="", assistant_id=turn.assistant.id
    )
    plan = AssistantDelegationPlan(
        turn.space.id,
        turn.assistant.id,
        (AssistantCandidate(specialist.id, specialist.name, "Review"),),
    )
    resolved = await turn.service._resolve_delegation_candidates(
        prepared=prepared,
        plan=plan,
        disabled_mcp_server_ids=None,
        disabled_capabilities=None,
    )
    assert [candidate.id for candidate in resolved.plan.candidates] == [specialist.id]


@pytest.mark.parametrize("linked", [True, False])
async def test_draft_test_requires_effective_orchestration(
    turn: TurnFixture, linked: bool
):
    if linked:
        specialist = copy.deepcopy(turn.assistant)
        specialist.id = uuid4()
        give_specialists(turn, specialist)
        turn.assistant.completion_model.supports_tool_calling = False
    async with turn.service.repo.session.begin():
        with pytest.raises(BadRequestException) as refusal:
            await turn.service.ask(
                question="Test",
                assistant_id=turn.assistant.id,
                test_draft_specialists=True,
            )
    assert refusal.value.code == "draft_test_requires_orchestration"
    turn.history.create_session_with_question_placeholder.assert_not_awaited()


async def test_only_editor_can_start_and_continue_a_draft_test(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch
):
    from eneo.spaces.api.space_models import SpaceRoleValue

    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    specialist.published = False
    specialist_plan(turn, monkeypatch, specialist)
    turn.provider.side_effect = lambda **kwargs: response("Reviewed", stream=True)
    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Test",
            assistant_id=turn.assistant.id,
            test_draft_specialists=True,
            stream=True,
        )
    events = [event async for event in reply.answer]
    assert not [event for event in events if event.response_type == ResponseType.ERROR]
    assert turn.history.create_session_with_question_placeholder.call_args.kwargs[
        "test_draft_specialists"
    ]
    turn.space.members[turn.user.id].role = SpaceRoleValue.VIEWER
    turn.history.get_session_by_uuid.return_value.test_draft_specialists = True
    for target in ({"test_draft_specialists": True}, {"session_id": reply.session.id}):
        async with turn.service.repo.session.begin():
            with pytest.raises(UnauthorizedException):
                await turn.service.ask(
                    question="Test", assistant_id=turn.assistant.id, **target
                )
    turn.history.create_question_placeholder.assert_not_awaited()


def _visit_package(turn: TurnFixture) -> None:
    from eneo.actors import ActorFactory, ActorManager
    from eneo.widgets.application.visitor_user import build_visitor_user
    from eneo.widgets.domain.widget import Widget, WidgetStatus

    widget = Widget.create(
        tenant_id=turn.user.tenant_id,
        space_id=turn.space.id,
        target_id=turn.assistant.id,
        name="Procurement widget",
    ).model_copy(
        update={
            "id": uuid4(),
            "status": WidgetStatus.ACTIVE,
        }
    )
    visitor = build_visitor_user(widget, uuid4(), turn.user.tenant)
    turn.service.user = visitor
    turn.service.actor_manager = ActorManager(user=visitor, factory=ActorFactory())
    turn.space.members.clear()


@pytest.mark.parametrize(
    "failure", [FileContentMissingError, ObjectContentUnavailableError]
)
async def test_widget_checks_actual_inline_content_per_owner_before_history(
    turn: TurnFixture, failure
):
    healthy, damaged = copy.deepcopy(turn.assistant), copy.deepcopy(turn.assistant)
    healthy.id, damaged.id = uuid4(), uuid4()
    give_specialists(turn, healthy, damaged)
    _visit_package(turn)
    metadata = FileMetadata(
        id=uuid4(),
        created_at=turn.session.created_at,
        updated_at=turn.session.updated_at,
        name="policy.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
        user_id=turn.user.id,
        tenant_id=turn.user.tenant_id,
    )
    damaged.deferred_attachment_metadata = (metadata,)
    storage = AsyncMock(side_effect=failure("Attachment cannot be read"))
    turn.service.space_repo.load_assistant_attachments = storage
    # The administrative projection must distinguish an unreadable file from
    # a file known to exceed the budget.
    with pytest.raises(failure):
        await turn.service.widget_prompt_tokens(damaged)

    prepared = await turn.service._prepare_turn(
        question="", assistant_id=turn.assistant.id
    )
    plan = AssistantDelegationPlan(
        turn.space.id,
        turn.assistant.id,
        tuple(
            AssistantCandidate(child.id, child.name, "Review")
            for child in (damaged, healthy)
        ),
    )
    resolved = await turn.service._resolve_delegation_candidates(
        prepared=prepared,
        plan=plan,
        disabled_mcp_server_ids=None,
        disabled_capabilities=None,
    )
    assert [candidate.id for candidate in resolved.plan.candidates] == [healthy.id]
    assert resolved.unavailable_candidates == 1
    turn.service.space_repo.get_widget_package_space.assert_awaited_once_with(
        turn.space.id, turn.assistant.id
    )

    turn.assistant.deferred_attachment_metadata = (metadata,)
    async with turn.service.repo.session.begin():
        with pytest.raises(failure):
            await turn.service.ask(question="Policy?", assistant_id=turn.assistant.id)
    turn.history.create_session_with_question_placeholder.assert_not_awaited()

    storage.side_effect = None
    content = File(**metadata.model_dump(), text="Policy", size=6, checksum="checksum")
    storage.return_value = [content]
    assert await turn.service.widget_prompt_tokens(damaged) is not None
    content.text = " Policy" * 12000
    assert await turn.service.widget_prompt_tokens(damaged) is None


async def test_hydrating_existing_bindings_preserves_their_modes_after_upload_limits_change(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
):
    from eneo.files.file_models import FileWithoutContent
    from eneo.main.config import get_settings

    file = File(
        id=uuid4(),
        created_at=turn.session.created_at,
        updated_at=turn.session.updated_at,
        name="policy.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
        user_id=turn.user.id,
        tenant_id=turn.user.tenant_id,
        text="Policy",
        size=6,
        checksum="checksum",
    )
    facts = FileWithoutContent(**file.model_dump(exclude={"text"}))
    turn.assistant.attachments = [facts]
    turn.assistant.set_attachment_inline_text({facts.id: False})
    turn.service.space_repo.load_assistant_attachments = AsyncMock(return_value=[file])
    monkeypatch.setattr(get_settings(), "attachment_max_size_bytes", 1)
    with pytest.raises(BadRequestException, match="maximum total size"):
        turn.assistant.attachments = [file]

    hydrated = await turn.service._with_attachment_content(turn.assistant)
    assert hydrated.attachments == [file]
    assert hydrated.attachment_inline_text == {file.id: False}
    assert turn.assistant.attachments == [facts]
    with pytest.raises(ValueError, match="must match"):
        turn.assistant.with_attachment_content(
            [file.model_copy(update={"id": uuid4()})]
        )


async def test_widget_counts_inline_document_and_rendered_pages_against_one_window(
    turn: TurnFixture,
):
    from io import BytesIO

    from PIL import Image

    metadata = FileMetadata(
        id=uuid4(),
        created_at=turn.session.created_at,
        updated_at=turn.session.updated_at,
        name="policy.pdf",
        mimetype="application/pdf",
        file_type=FileType.TEXT,
        user_id=turn.user.id,
        tenant_id=turn.user.tenant_id,
    )
    text = File(**metadata.model_dump(), text="Policy", size=6, checksum="checksum")
    buffer = BytesIO()
    Image.new("RGB", (1024, 1024)).save(buffer, format="PNG")
    blob = buffer.getvalue()
    page = File(
        **metadata.model_copy(
            update={
                "id": uuid4(),
                "parent_file_id": text.id,
                "mimetype": "image/png",
                "file_type": FileType.IMAGE,
            }
        ).model_dump(),
        blob=blob,
        size=len(blob),
        checksum="image",
    )
    turn.assistant.deferred_attachment_metadata = (metadata,)
    turn.service.space_repo.load_assistant_attachments = AsyncMock(return_value=[text])
    turn.service.file_service.with_derived_images = AsyncMock(return_value=[text, page])
    model = turn.assistant.completion_model
    model.max_input_tokens = 2300  # 300 tokens after the normal question reserve
    assert await turn.service.widget_prompt_tokens(turn.assistant) is not None
    model.vision = True
    assert await turn.service.widget_prompt_tokens(turn.assistant) is None
    model.max_input_tokens = 128000
    assert await turn.service.widget_prompt_tokens(turn.assistant) is not None


async def test_widget_uses_the_visitors_active_skill_budget_without_attachments(
    turn: TurnFixture,
):
    from eneo.skills.domain.skill import (
        ResolvedSkillBinding,
        SkillActivationMode,
        SkillBindingSource,
        SkillRuntimeResolution,
    )

    _visit_package(turn)
    turn.assistant.completion_model.max_input_tokens = 2300
    revision = uuid4()
    skill = ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=revision,
        current_revision_id=revision,
        skill_space_id=turn.space.id,
        slug="policy",
        revision_number=1,
        current_revision_number=1,
        display_name="Policy",
        description="Apply the policy",
        instructions=" Apply the policy." * 1000,
        content_digest="a" * 64,
        position=0,
        source=SkillBindingSource.SPACE,
        activation_mode=SkillActivationMode.ALWAYS,
    )
    bindings = turn.service.skill_service.resolve_assistant_bindings_for_runtime
    bindings.return_value = SkillRuntimeResolution(eligible=(skill,), blocked=())
    assert await turn.service.widget_prompt_tokens(turn.assistant) is None
    async with turn.service.repo.session.begin():
        with pytest.raises(BadRequestException, match="context window"):
            await turn.service.ask(question="Policy?", assistant_id=turn.assistant.id)
    turn.history.create_session_with_question_placeholder.assert_not_awaited()

    bindings.return_value = SkillRuntimeResolution(
        eligible=(dataclasses.replace(skill, instructions="Follow the policy."),),
        blocked=(),
    )
    assert await turn.service.widget_prompt_tokens(turn.assistant) is not None
    await turn.service._prepare_turn(question="Policy?", assistant_id=turn.assistant.id)


async def test_widget_loses_its_last_published_specialist_before_persisting_a_question(
    turn: TurnFixture,
):
    child = copy.deepcopy(turn.assistant)
    child.id = uuid4()
    give_specialists(turn, child)
    child.published = False
    _visit_package(turn)
    async with turn.service.repo.session.begin():
        with pytest.raises(BadRequestException) as unavailable:
            await turn.service.ask(question="Policy?", assistant_id=turn.assistant.id)
    assert unavailable.value.code == "no_available_specialists"
    turn.history.create_session_with_question_placeholder.assert_not_awaited()


async def test_widget_with_unapproved_specialist_uses_only_the_main_assistant(
    turn: TurnFixture,
):
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    give_specialists(turn, specialist)
    turn.user.tenant.widget_policy = {"require_access_approval": True}
    _visit_package(turn)
    offered: list[object] = []

    async def answer(**kwargs: object):
        offered.append(kwargs.get("tools"))
        return response("Check the policy.", stream=True)

    turn.provider.side_effect = answer

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Which policy applies?",
            assistant_id=turn.assistant.id,
            stream=True,
            version=2,
        )
    events = [event async for event in reply.answer]

    assert [
        event.response_type
        for event in events
        if event.response_type in (ResponseType.ERROR, ResponseType.CONSULTATION)
    ] == []
    assert "".join(event.text or "" for event in events) == "Check the policy."
    assert offered == [None]


async def test_closing_after_injected_sources_releases_the_unread_specialist_stream(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
):
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    runtime = await prepare_delegation(turn, monkeypatch, specialist)

    source_id = uuid4()
    public_url = "https://example.org/hours"
    provider = AsyncMock()
    source = SimpleNamespace(id=source_id, title="Hours", url=public_url)
    chunk = SimpleNamespace(info_blob_id=source_id, text="Open today")
    monkeypatch.setattr(
        turn.service,
        "_execute_turn",
        AsyncMock(
            return_value=(
                SimpleNamespace(completion=provider),
                SimpleNamespace(chunks=[chunk], info_blobs=[source]),
            )
        ),
    )
    stream = runtime.execute(
        ConsultationRequest(assistant_id=specialist.id, question="Hours?")
    )
    assert (await anext(stream)).execution_model_id == specialist.completion_model.id
    evidence = await anext(stream)
    assert evidence.mcp_tool_references[0].meta["url"] == public_url
    await stream.aclose()
    provider.aclose.assert_awaited_once()


@pytest.mark.parametrize(
    "change",
    ["membership", "disabled_user", "classification", "prompt", "skill_policy"],
)
async def test_changed_authorization_or_policy_prevents_next_handoff(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, change: str
):
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    runtime = await prepare_delegation(turn, monkeypatch, specialist)
    await runtime.authorize(specialist.id)
    if change == "membership":
        turn.assistant.specialists = []
    elif change == "disabled_user":
        turn.user.state = UserState.INACTIVE
    elif change == "classification":
        turn.space.security_classification = copy.deepcopy(
            turn.space.security_classification
        )
        turn.space.security_classification.security_level += 1
    elif change == "prompt":
        specialist.prompt.text = "Changed instructions"
    else:
        from dataclasses import replace

        original = turn.service.skill_service.create_turn_plan.side_effect

        async def changed_policy(**kwargs):
            plan = await original(**kwargs)
            return replace(
                plan, policy=replace(plan.policy, max_activations_per_turn=1)
            )

        turn.service.skill_service.create_turn_plan.side_effect = changed_policy
    with pytest.raises(
        (UnauthorizedException, SecurityClassificationMismatchException)
    ):
        await runtime.authorize(specialist.id)
    assert not turn.service.repo.session.in_transaction()
    turn.provider.assert_not_awaited()


@pytest.mark.parametrize("forgery", ["assistant", "attachment", "space"])
async def test_model_cannot_expand_delegation_scope(forgery: str):
    parent, child = uuid4(), uuid4()
    executed = False

    async def execute(request):
        nonlocal executed
        executed = True
        yield Completion(text="Forbidden")

    authorize = AsyncMock()
    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=authorize,
    )
    arguments = {"assistant_id": str(child), "question": "Check", "attachment_ids": []}
    if forgery == "assistant":
        arguments["assistant_id"] = str(parent)
    elif forgery == "attachment":
        arguments["attachment_ids"] = [str(uuid4())]
    else:
        arguments["space_id"] = str(uuid4())
    with runtime.bind():
        assert [
            event
            async for event in runtime.call(
                call_id="forged", arguments=json.dumps(arguments)
            )
        ] == []
    assert not executed
    authorize.assert_not_awaited()
    assert json.loads(runtime.result_for("forged"))["outcome"] == "denied"


@pytest.mark.parametrize("tokens", [0, 100])
async def test_text_only_consultation_publishes_one_reply_and_marks_empty_incomplete(
    tokens,
):
    parent, child = uuid4(), uuid4()

    async def execute(request):
        for _ in range(tokens):
            yield Completion(response_type=ResponseType.TEXT, text="x")

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="reply",
                arguments=json.dumps(
                    {
                        "assistant_id": str(child),
                        "question": "Check",
                        "attachment_ids": [],
                    }
                ),
            )
        ]
    assert len(events) == 2  # Start and result, rather than a full snapshot per token.
    saved = events[-1].consultations[0]
    assert saved.answer == "x" * tokens
    assert saved.status == ("complete" if tokens else "incomplete")


async def test_consultation_history_preserves_repeated_steps_but_hides_raw_results():
    parent, child = uuid4(), uuid4()

    async def execute(request):
        yield Completion(
            response_type=ResponseType.REASONING,
            reasoning_content="Private deliberation",
        )
        for output in ("First result", "Second result"):
            for status in ("pending", "succeeded"):
                yield Completion(
                    response_type=ResponseType.TOOL_CALL,
                    tool_calls_metadata=[
                        ToolCallMetadata(
                            server_name="inventory",
                            tool_name="lookup",
                            tool_call_id="reused",
                            result_status=status,
                            result=output if status == "succeeded" else None,
                        )
                    ],
                )
        yield Completion(
            response_type=ResponseType.TEXT, text="Actual specialist answer"
        )

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="one",
                arguments=json.dumps({"assistant_id": str(child), "question": "Check"}),
            )
        ]
    stored = ConsultationInfo.from_execution(events[-1].consultations[0])
    restored = ConsultationInfo.model_validate_json(stored.model_dump_json())
    assert [step.result for step in restored.tool_calls] == [
        "First result",
        "Second result",
    ]
    assert len({step.step_id for step in restored.tool_calls}) == 2
    assert "Private deliberation" not in stored.model_dump_json()
    session_id, tenant_id = uuid4(), uuid4()
    question = Question(
        id=uuid4(),
        question="Parent question",
        answer="Synthesis",
        tenant_id=tenant_id,
        session_id=session_id,
        num_tokens_question=10,
        num_tokens_answer=5,
        consultations=[restored],
    )
    public = to_question_public(question)
    assert public.consultations[0].answer == "Actual specialist answer"
    assert all(step.result is None for step in public.consultations[0].tool_calls)
    from eneo.sessions.session import SessionInDB

    session = SessionInDB(
        id=session_id, user_id=uuid4(), name="Group", questions=[question]
    )
    # The route already authorizes the parent session before calling this reader.
    service = object.__new__(SessionService)
    for index, step in enumerate(restored.tool_calls):
        record = await service.get_tool_call_result(session, str(step.step_id))
        assert record.result == ["First result", "Second result"][index]
    assert await service.get_tool_call_result(session, "reused") is None


@pytest.mark.parametrize(
    "knowledge_mode, stop, parent_upload",
    [
        ("inject", None, False),
        ("tool", None, False),
        ("inject", None, True),
        ("tool", None, True),
        ("tool", "cancel", False),
        ("tool", "timeout", False),
    ],
)
async def test_specialist_keeps_skill_and_knowledge_in_existing_execution_path(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
    let_time_pass: LetTimePass,
    knowledge_mode: str,
    stop: str | None,
    parent_upload: bool,
):
    import re

    from eneo.assistants.api.assistant_models import KnowledgeMode
    from eneo.collections.domain.collection import Collection
    from eneo.completion_models.domain.skill_activation import (
        SKILL_ACTIVATION_TOOL_NAME,
    )
    from eneo.embedding_models.domain.embedding_model import EmbeddingModel
    from eneo.files.file_models import File, FileType
    from eneo.info_blobs.info_blob import (
        InfoBlobChunkInDBWithScore,
        InfoBlobInDBWithScore,
    )
    from eneo.services.service import DatastoreResult
    from eneo.skills.domain.skill import (
        ResolvedSkillBinding,
        SkillActivationMode,
        SkillBindingSource,
        SkillRuntimeResolution,
    )

    child = copy.deepcopy(turn.assistant)
    child.id = uuid4()
    child.name = "IT"
    child.prompt.text = "Use the IT evidence."
    child.knowledge_mode = KnowledgeMode(knowledge_mode)

    upload = File(
        id=uuid4(),
        user_id=turn.user.id,
        tenant_id=turn.user.tenant_id,
        name="request.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
        checksum="test",
        size=6,
        text="Review",
    )
    turn.service.file_service.get_files_by_ids.side_effect = (
        lambda file_ids: [upload] if upload.id in file_ids else []
    )
    embedding = EmbeddingModel(
        id=uuid4(),
        created_at=None,
        updated_at=None,
        user=turn.user,
        nickname=None,
        name="text-embedding-3-small",
        family="openai",
        hosting=None,
        org=None,
        stability=None,
        open_source=False,
        description=None,
        hf_link=None,
        is_deprecated=False,
        is_org_enabled=True,
        max_input=8192,
        dimensions=1536,
        security_classification=turn.space.security_classification,
    )
    collection = Collection.create(
        space_id=turn.space.id,
        user=turn.user,
        name="IT policy",
        embedding_model=embedding,
    )
    child.collections = [collection]
    turn.space.collections = [collection]
    turn.space.embedding_models = [embedding]
    plan = specialist_plan(turn, monkeypatch, child)
    skill = ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        current_revision_id=uuid4(),
        skill_space_id=turn.space.id,
        slug="it-review",
        revision_number=1,
        current_revision_number=1,
        display_name="IT review",
        description="Review IT requirements",
        instructions="Apply the configured IT checklist.",
        content_digest="a" * 64,
        position=0,
        source=SkillBindingSource.SPACE,
        activation_mode=SkillActivationMode.ON_DEMAND,
    )

    async def resolve(*, assistant_id):
        return SkillRuntimeResolution(
            eligible=(skill,) if assistant_id == child.id else (), blocked=()
        )

    turn.service.skill_service.resolve_assistant_bindings_for_runtime.side_effect = (
        resolve
    )
    turn.service.auth_service.create_scoped_mcp_token.return_value = "test-scoped-token"
    source_id = uuid4()
    evidence = "The IT policy requires SSO and a documented exit plan."
    blob = InfoBlobInDBWithScore(
        id=source_id,
        embedding_model_id=embedding.id,
        user_id=turn.user.id,
        tenant_id=turn.user.tenant_id,
        size=len(evidence),
        source_id=uuid4(),
        version_state="current",
        text=evidence,
        title="IT policy",
        url="https://example.org/it",
        score=1,
    )
    chunk = InfoBlobChunkInDBWithScore(
        id=uuid4(),
        text=evidence,
        chunk_no=0,
        info_blob_id=source_id,
        tenant_id=turn.user.tenant_id,
        info_blob_title="IT policy",
        score=1,
    )
    turn.service.references_service.get_references = AsyncMock(
        return_value=DatastoreResult(
            chunks=[chunk], no_duplicate_chunks=[chunk], info_blobs=[blob]
        )
    )
    called = []
    started = asyncio.Event()
    clients = []

    class KnowledgeClient(_FakeMCPClient):
        async def call_tool(self, name, arguments):
            called.append(name)
            clients.append(self)
            assert name == "search_knowledge"
            if stop == "timeout":
                await let_time_pass(31)
            elif stop == "cancel":
                started.set()
                await asyncio.Event().wait()
            return {
                "content": [
                    {
                        "type": "resource",
                        "uri": f"eneo://info-blob/{source_id}",
                        "mime_type": "text/plain",
                        "text": evidence,
                    }
                ],
                "is_error": False,
            }

    monkeypatch.setattr(
        "eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session.MCPClient",
        KnowledgeClient,
    )

    async def provider(**kwargs):
        messages = kwargs["messages"]
        system = str(messages[0]["content"])
        offered = {item["function"]["name"] for item in kwargs.get("tools", [])}
        if "Use the IT evidence." not in system:
            assert SPECIALIST_INSTRUCTION not in system
            if messages[-1]["role"] != "tool":
                return response(
                    tool=CONSULT_ASSISTANT_TOOL,
                    arguments=json.dumps(
                        {
                            "assistant_id": str(child.id),
                            "question": "Review IT requirements",
                        }
                    ),
                    stream=True,
                )
            handoff = json.loads(str(messages[-1]["content"]))
            assert evidence in handoff["answer"]
            assert "source_notes" not in handoff
            return response("SSO and an exit plan are required.", stream=True)
        assert SPECIALIST_INSTRUCTION in system
        assert "<source_notes>" not in system
        assert CONSULT_ASSISTANT_TOOL not in offered
        assert READ_SPECIALIST_SOURCE_TOOL not in offered
        if "Apply the configured IT checklist." not in system:
            assert SKILL_ACTIVATION_TOOL_NAME in offered
            return response(
                tool=SKILL_ACTIVATION_TOOL_NAME,
                arguments='{"skill_key":"skill-1"}',
                stream=True,
            )
        if knowledge_mode == "tool":
            assert "knowledge__search_knowledge" in offered
            if "source_id:" not in str(messages[-1]["content"]):
                return response(
                    tool="knowledge__search_knowledge",
                    arguments='{"query":"IT requirements"}',
                    stream=True,
                )
            citation = re.search(
                r"source_id: ([a-f0-9]{8})", str(messages[-1]["content"])
            ).group(1)
        else:
            assert evidence in str(messages)
            citation = str(source_id)[:8]
        return response(f'{evidence} <inref id="{citation}"/>', stream=True)

    monkeypatch.setattr(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        dispatch_completion,
    )
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    partial_save = AsyncMock()
    monkeypatch.setattr(
        "eneo.sessions.session_service.persist_partial_question_answer", partial_save
    )
    monkeypatch.setattr(
        "eneo.sessions.session_service.schedule_background_save",
        lambda pending: pending.close(),
    )
    if stop == "timeout":
        monkeypatch.setattr(
            "eneo.assistants.assistant_service.ExecutionBudget",
            lambda: ExecutionBudget(
                ExecutionLimits(duration_seconds=30, reserved_seconds=0)
            ),
        )
    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Review",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            file_ids=[upload.id] if parent_upload else [],
            stream=knowledge_mode == "tool",
            version=2,
        )
    if stop == "cancel":

        async def consume():
            return [event async for event in reply.answer]

        consumer = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), timeout=2)
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
        # The proxy closes its connections from any task; the connection the
        # consultation opened must still be released.
        assert clients[0].connect_task is not None
        assert clients[0].disconnect_task is not None
        saved = partial_save.call_args.kwargs["consultations"][0]
        assert saved.status == "cancelled"
        assert saved.answer == saved.question == ""
        assert not saved.references and not saved.tool_calls
        assert (saved.input_tokens, saved.output_tokens) == (40, 14)
        assert partial_save.call_args.kwargs["num_tokens_question"] == 20
        assert partial_save.call_args.kwargs["num_tokens_answer"] == 7
        turn.history.complete_question_with_answer.assert_not_awaited()
        return
    if knowledge_mode == "inject":
        from eneo.assistants.api.assistant_protocol import to_conversation_response

        public = await to_conversation_response(reply, stream=False)
        assert public.answer == "SSO and an exit plan are required."
        assert len(public.consultations) == 1
        assert all(step.result is None for step in public.consultations[0].tool_calls)
        events = []
    else:
        events = [event async for event in reply.answer]
    if stop == "timeout":
        assert events[-1].error_reason == "execution_limit_duration"
        # The proxy closes its connections from any task; the connection the
        # consultation opened must still be released.
        assert clients[0].connect_task is not None
        assert clients[0].disconnect_task is not None
        saved = partial_save.call_args.kwargs["consultations"][0]
        assert saved.status == "timeout"
        assert (saved.input_tokens, saved.output_tokens) == (40, 14)
        turn.history.complete_question_with_answer.assert_not_awaited()
        return
    assert not [event for event in events if event.response_type == ResponseType.ERROR]
    saved = turn.history.complete_question_with_answer.call_args.kwargs[
        "consultations"
    ][0]
    assert saved.status == "complete"
    assert evidence in saved.answer
    assert len(saved.references) == 1
    assert saved.references[0].content == evidence
    if knowledge_mode == "inject":
        assert saved.references[0].meta["url"] == "https://example.org/it"
    skill_step = next(step for step in saved.tool_calls if step.server_name == "skills")
    assert skill_step.upload_free_reference_ids == ()
    knowledge_step = next(
        step for step in saved.tool_calls if step.server_name == "knowledge"
    )
    projected = Question.model_construct(
        consultations=[ConsultationInfo.model_validate(saved.storage_record())]
    )
    projected.leave_out_user_uploads()
    restricted = projected.consultations[0]
    if parent_upload and knowledge_mode == "tool":
        assert knowledge_step.upload_free_reference_ids is None
        assert not restricted.references
        redacted = next(
            step for step in restricted.tool_calls if step.server_name == "knowledge"
        )
        assert not redacted.arguments and redacted.result is None
    else:
        assert knowledge_step.upload_free_reference_ids == (saved.references[0].id,)
        assert restricted.references == saved.references
    if knowledge_mode == "inject":
        # Reference rows are keyed by their own id: reusing the blob id made
        # the second question citing the same blob violate the primary key.
        assert knowledge_step.arguments == {"mode": "inject"}
        assert saved.references[0].id != source_id
        assert str(saved.references[0].id)[:8] == str(source_id)[:8]
    assert called == (["search_knowledge"] if knowledge_mode == "tool" else [])
    if knowledge_mode == "tool":
        turn.service.references_service.get_references.assert_not_awaited()
    else:
        turn.service.references_service.get_references.assert_awaited_once()


def test_tool_occurrences_keep_order_and_partial_approval_cannot_reuse_prior_evidence():
    from dataclasses import replace

    steps = []
    base = ToolCallMetadata(
        server_name="tools", tool_name="read", tool_call_id="reused"
    )
    first = replace(
        base,
        arguments={"key": "public"},
        result="A",
        result_status="succeeded",
        upload_free_reference_ids=(),
    )
    first.record(steps, ResponseType.TOOL_CALL)
    first.record(steps, ResponseType.TOOL_CALL)  # Redelivery of a terminal event.
    replace(base, tool_call_id="other", result="B", result_status="succeeded").record(
        steps, ResponseType.TOOL_CALL
    )
    replace(
        base, arguments={"key": "pending"}, title="Read", result_status="pending"
    ).record(steps, ResponseType.TOOL_CALL)
    base.record(steps, ResponseType.TOOL_APPROVAL_REQUIRED)
    base.record(steps, ResponseType.TOOL_APPROVAL_TIMEOUT)
    replace(base, approved=False, result_status="timeout_denied").record(
        steps, ResponseType.TOOL_CALL
    )
    assert [step.result for step in steps] == ["A", "B", None]
    assert steps[-1].arguments == {"key": "pending"}
    assert steps[-1].title == "Read"
    assert steps[-1].result_status == "timeout_denied"
    assert [step.upload_free_reference_ids for step in steps] == [(), None, None]
    replace(base, result_status="timeout_denied", result='{"denied": true}').record(
        steps, ResponseType.TOOL_CALL
    )
    assert [step.result for step in steps] == ["A", "B", '{"denied": true}']


def _consultation_arguments(child: UUID) -> str:
    return json.dumps(
        {"assistant_id": str(child), "question": "Check", "attachment_ids": []}
    )


async def test_specialists_cannot_spend_the_parent_reserve():
    limits = ExecutionLimits(
        model_requests=3,
        reserved_model_requests=2,
        output_characters=10,
        reserved_output_characters=4,
    )
    budget = ExecutionBudget(limits)
    with budget.child_scope():
        budget.reserve_model_request(1)
        with pytest.raises(ExecutionLimitReached) as model_refusal:
            budget.reserve_model_request(1)
        budget.record_output("abcdef")
        with pytest.raises(ExecutionLimitReached) as output_refusal:
            budget.record_output("g")
    assert model_refusal.value.limit == "model_requests"
    assert output_refusal.value.limit == "output_characters"
    # The orchestrator still owns its reserved synthesis round and output.
    budget.reserve_model_request(1)
    budget.record_output("ghij")
    assert (budget.model_requests, budget.output_characters) == (2, 10)


async def test_consultation_is_refused_rather_than_started_on_the_reserve():
    parent, child = uuid4(), uuid4()
    started = False

    async def execute(request):
        nonlocal started
        started = True
        yield Completion(text="unreachable")

    budget = ExecutionBudget(
        ExecutionLimits(model_requests=3, reserved_model_requests=2)
    )
    budget.reserve_model_request(1)
    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT"),),
        attachment_ids=frozenset(),
        budget=budget,
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="one", arguments=_consultation_arguments(child)
            )
        ]
    assert events == []
    assert not started
    assert runtime.consultations == []
    assert json.loads(runtime.result_for("one")) == {
        "outcome": "incomplete",
        "reason": "execution_limit_reached",
    }
    assert budget.consultations == 0
    # The reserve is intact for the parent's final answer.
    budget.reserve_model_request(1)
    budget.reserve_model_request(1)


async def test_request_size_is_an_admission_limit_not_a_cumulative_charge(
    monkeypatch: pytest.MonkeyPatch,
):
    provider = AsyncMock(return_value=response("Answer"))
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    budget = ExecutionBudget(ExecutionLimits(request_bytes=200, model_requests=5))
    with budget.bind():
        for _ in range(4):
            await dispatch_completion(
                model="test", messages=[{"role": "user", "content": "x" * 100}]
            )
        with pytest.raises(ExecutionLimitReached) as refusal:
            await dispatch_completion(
                model="test", messages=[{"role": "user", "content": "x" * 400}]
            )
    assert refusal.value.limit == "request_bytes"
    assert provider.await_count == 4
    assert budget.largest_request_bytes < 200


async def test_approval_wait_is_excluded_from_turn_and_consultation_deadlines(
    let_time_pass: LetTimePass,
):
    budget = ExecutionBudget(
        ExecutionLimits(
            duration_seconds=40,
            consultation_seconds=20,
            reserved_seconds=5,
        )
    )
    async with asyncio.timeout(budget.child_seconds) as deadline:
        with budget.deadline(deadline):
            before = deadline.when()
            assert before is not None
            async with budget.pause():
                await let_time_pass(25)
            after = deadline.when()
            assert after is not None
            assert after - before >= 25
            assert not deadline.expired()
            await let_time_pass(5)
    assert budget.paused_seconds >= 25
    assert budget.remaining_seconds > 25


async def test_awaiting_approval_names_only_the_calls_the_approval_decides():
    parent, child = uuid4(), uuid4()

    def step(call_id: str, status: str, internal: bool) -> ToolCallMetadata:
        return ToolCallMetadata(
            server_name="knowledge" if internal else "inventory",
            tool_name="search" if internal else "lookup",
            tool_call_id=call_id,
            result_status=status,
            is_internal=internal,
        )

    async def execute(request):
        yield Completion(
            response_type=ResponseType.TOOL_CALL,
            tool_calls_metadata=[
                step("internal", "pending", True),
                step("external", "pending", False),
            ],
        )
        yield Completion(
            response_type=ResponseType.TOOL_APPROVAL_REQUIRED,
            approval_id="approval-1",
            tool_calls_metadata=[step("external", "awaiting_approval", False)],
        )
        yield Completion(
            response_type=ResponseType.TOOL_CALL,
            tool_calls_metadata=[
                step("internal", "succeeded", True),
                step("external", "succeeded", False),
            ],
        )
        yield Completion(response_type=ResponseType.TEXT, text="Done")

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="one", arguments=_consultation_arguments(child)
            )
        ]
    snapshots = [event.consultations[0] for event in events if event.consultations]
    awaiting = next(item for item in snapshots if item.status == "awaiting_approval")
    assert awaiting.approval_id == "approval-1"
    assert awaiting.awaiting_tool_call_ids == ["external"]
    assert {step.tool_call_id for step in awaiting.tool_calls} == {
        "internal",
        "external",
    }
    assert snapshots[-1].status == "complete"
    assert snapshots[-1].awaiting_tool_call_ids == []
    assert snapshots[-1].approval_id is None
    stored = ConsultationInfo.from_execution(awaiting)
    assert stored.awaiting_tool_call_ids == ["external"]


@pytest.mark.parametrize("readable", ["one", "none"])
async def test_unreadable_specialists_are_excluded_before_history_writes(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, readable: str
):
    from eneo.main.exceptions import BadRequestException

    hidden = copy.deepcopy(turn.assistant)
    hidden.id = uuid4()
    hidden.name = "Hidden legal"
    visible = copy.deepcopy(turn.assistant)
    visible.id = uuid4()
    visible.name = "IT"
    plan = specialist_plan(turn, monkeypatch, visible)
    give_specialists(turn, visible, hidden)
    unreadable = {hidden.id} if readable == "one" else {hidden.id, visible.id}
    plan = AssistantDelegationPlan(
        plan.space_id,
        plan.orchestrator_id,
        (
            *plan.candidates,
            AssistantCandidate(hidden.id, hidden.name, "Legal"),
        ),
    )
    prepare = turn.service._prepare_turn

    async def prepare_or_refuse(**kwargs):
        if kwargs["assistant_id"] in unreadable:
            raise UnauthorizedException(
                "You do not have permission to use this assistant."
            )
        return await prepare(**kwargs)

    monkeypatch.setattr(turn.service, "_prepare_turn", prepare_or_refuse)
    created: list[AssistantDelegation] = []
    create = turn.service._create_delegation

    async def capture(**kwargs):
        created.append(await create(**kwargs))
        return created[-1]

    monkeypatch.setattr(turn.service, "_create_delegation", capture)

    async def answer_without_consulting(**kwargs: object):
        return response("No specialist was needed.", stream=True)

    turn.provider.side_effect = answer_without_consulting

    if readable == "none":
        with pytest.raises(BadRequestException) as refusal:
            async with turn.service.repo.session.begin():
                await turn.service.ask(
                    question="Review",
                    assistant_id=turn.assistant.id,
                    delegation_plan=plan,
                    stream=True,
                    version=2,
                )
        assert refusal.value.code == "no_available_specialists"
        turn.history.create_session_with_question_placeholder.assert_not_awaited()
        turn.history.create_question_placeholder.assert_not_awaited()
        assert created == []
        return

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Review",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )
    events = [event async for event in reply.answer]
    assert not [event for event in events if event.response_type == ResponseType.ERROR]
    assert turn.history.create_session_with_question_placeholder.await_count == 1
    (runtime,) = created
    assert set(runtime.candidates) == {visible.id}
    assert runtime.unavailable_candidates == 1
    description = runtime.tool_definition.description
    assert "Hidden legal" not in description
    assert "1 configured specialist(s) are not available" in description


@pytest.mark.parametrize(
    "failure",
    [
        "ModelNotAvailableException",
        "NoModelSelectedException",
        "KnowledgeModelUnavailableException",
        "SecurityClassificationMismatchException",
        "unavailable_reranker",
    ],
)
async def test_specialists_with_unusable_configuration_are_left_out(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, failure: str
):
    """One member whose model or knowledge is unusable must not refuse the group."""
    from eneo.main import exceptions

    broken = copy.deepcopy(turn.assistant)
    broken.id = uuid4()
    broken.name = "Broken legal"
    visible = copy.deepcopy(turn.assistant)
    visible.id = uuid4()
    visible.name = "IT"
    plan = specialist_plan(turn, monkeypatch, visible)
    give_specialists(turn, visible, broken)
    plan = AssistantDelegationPlan(
        plan.space_id,
        plan.orchestrator_id,
        (
            *plan.candidates,
            AssistantCandidate(broken.id, broken.name, "Legal"),
        ),
    )
    prepare = turn.service._prepare_turn
    if failure == "unavailable_reranker":
        broken.rerank_model_id = uuid4()

    async def prepare_or_fail(**kwargs):
        if kwargs["assistant_id"] == broken.id and failure != "unavailable_reranker":
            raise getattr(exceptions, failure)(
                "The selected AI model is not available in this space."
            )
        return await prepare(**kwargs)

    monkeypatch.setattr(turn.service, "_prepare_turn", prepare_or_fail)
    created: list[AssistantDelegation] = []
    create = turn.service._create_delegation

    async def capture(**kwargs):
        created.append(await create(**kwargs))
        return created[-1]

    monkeypatch.setattr(turn.service, "_create_delegation", capture)

    async def answer_without_consulting(**kwargs: object):
        return response("No specialist was needed.", stream=True)

    turn.provider.side_effect = answer_without_consulting

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Review",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )
    events = [event async for event in reply.answer]
    assert not [event for event in events if event.response_type == ResponseType.ERROR]
    (runtime,) = created
    assert set(runtime.candidates) == {visible.id}
    assert runtime.unavailable_candidates == 1
    assert "Broken legal" not in runtime.tool_definition.description


async def _failing_turn(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> AssistantResponse:
    """A turn with a specialist whose execution raises `failure` when it is read."""
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    specialist.name = "IT"
    plan = specialist_plan(turn, monkeypatch, specialist)

    async def explode(*args: object, **kwargs: object):
        raise failure

    monkeypatch.setattr(turn.service, "_execute_turn", explode)

    async with turn.service.repo.session.begin():
        return await turn.service.ask(
            question="Review",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )


@pytest.mark.parametrize(
    ("failure", "status", "reason", "message"),
    [
        pytest.param(
            RuntimeError(SENTINEL),
            500,
            "assistant_execution_failed",
            "The assistant execution failed.",
            id="bug",
        ),
        pytest.param(
            PydanticParseError(SENTINEL),
            500,
            "assistant_execution_failed",
            "The assistant execution failed.",
            id="mapped-as-500",
        ),
        pytest.param(
            BadRequestException(
                "Attachments do not fit.", code="attachments_too_large"
            ),
            400,
            "attachments_too_large",
            "Attachments do not fit.",
            id="refusal",
        ),
        pytest.param(
            PROVIDER_REJECTED_REQUEST.to_exception(),
            400,
            "provider_rejected_request",
            PROVIDER_REJECTED_REQUEST.message,
            id="provider-rejected",
        ),
        pytest.param(
            PROVIDER_UNREACHABLE.to_exception(),
            503,
            "provider_unreachable",
            PROVIDER_UNREACHABLE.message,
            id="provider-unreachable",
        ),
        pytest.param(
            QueryException(tokens_used=9000, token_limit=8000),
            400,
            "assistant_execution_failed",
            str(QueryException(tokens_used=9000, token_limit=8000)),
            id="too-long",
        ),
        # The map has a sentence of its own for these.
        pytest.param(
            NotFoundException(SENTINEL),
            404,
            "assistant_execution_failed",
            "Not found",
            id="not-found",
        ),
        pytest.param(
            MCPClientError(SENTINEL),
            502,
            "assistant_execution_failed",
            "MCP upstream service unavailable.",
            id="mcp",
        ),
        # These have their own meaning inside a turn, whatever the map says.
        pytest.param(
            UnauthorizedException(SENTINEL),
            403,
            "assistant_access_changed",
            "Access or assistant configuration changed. Start a new turn.",
            id="access",
        ),
        pytest.param(
            ExecutionLimitReached("model_requests"),
            422,
            "execution_limit_model_requests",
            "This turn reached its execution limit. Available results are incomplete.",
            id="limit",
        ),
    ],
)
async def test_execution_failures_end_the_orchestrated_stream_with_an_error_event(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    status: int,
    reason: str,
    message: str,
):
    """Headers are already sent when execution starts: no raw exception may escape."""
    reply = await _failing_turn(turn, monkeypatch, failure)

    with emitted(assistant_service.logger) as records:
        events = [event async for event in reply.answer]

    (error,) = events
    assert error.response_type == ResponseType.ERROR
    assert (error.error_code, error.error_reason) == (status, reason)
    assert error.error == message
    assert error.stop is True
    # A limit and lost access are outcomes of a turn, not failures.
    outcome = isinstance(failure, (UnauthorizedException, ExecutionLimitReached))
    assert [
        record.levelno for record in logged_errors(records, type(failure).__name__)
    ] == ([] if outcome else [logging.ERROR if status >= 500 else logging.WARNING])


@pytest.mark.parametrize(
    "respond",
    [to_response, to_conversation_response],
    ids=["assistants", "conversations"],
)
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(PROVIDER_REJECTED_REQUEST.to_exception(), id="provider-rejected"),
        pytest.param(PROVIDER_RATE_LIMITED.to_exception(), id="provider-rate-limited"),
        pytest.param(QueryException(tokens_used=9000, token_limit=8000), id="too-long"),
        pytest.param(
            APIKeyNotConfiguredException("No credentials for the provider."), id="key"
        ),
        pytest.param(NotFoundException("The model row is gone."), id="not-found"),
        pytest.param(MCPClientError("upstream said no"), id="mcp"),
        # The server has an answer of its own for these.
        pytest.param(ObjectContentUnavailableError("No storage."), id="storage"),
        pytest.param(ContentTooLargeError(1024), id="file-too-large"),
    ],
)
async def test_a_failed_turn_is_answered_as_an_assistant_without_specialists_would(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, respond, failure: Exception
):
    """A client that does not stream branches on the status, the category and
    whether to try again, so the specialists must not change them."""
    reply = await _failing_turn(turn, monkeypatch, failure)
    app = FastAPI()
    add_exception_handlers(app)

    @app.get("/with-specialists")
    async def drained() -> None:
        await respond(reply, stream=False)

    @app.get("/without")
    async def raised() -> None:
        raise failure

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        answered = await client.get("/with-specialists")
        expected = await client.get("/without")

    assert answered.status_code == expected.status_code
    assert answered.json() == expected.json()


@pytest.mark.parametrize(
    ("failure", "status", "reason", "told"),
    [
        (
            litellm.ContextWindowExceededError,
            400,
            "provider_context_window_exceeded",
            "longer than the AI model can take in",
        ),
        (
            litellm.ServiceUnavailableError,
            503,
            "provider_unavailable",
            "temporarily unavailable",
        ),
    ],
    ids=["too long", "unavailable"],
)
async def test_a_turn_with_specialists_says_why_the_provider_did_not_answer(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
    failure: type[Exception],
    status: int,
    reason: str,
    told: str,
):
    """As a turn without specialists does: the person can shorten the question,
    and a client can tell an outage from a request that it must change."""
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    specialist.name = "IT"
    plan = specialist_plan(turn, monkeypatch, specialist)
    turn.provider.side_effect = failure(
        message="Internal provider text", model="test-model", llm_provider="openai"
    )

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Review",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )
    (error,) = [event async for event in reply.answer]
    assert error.response_type == ResponseType.ERROR
    assert (error.error_code, error.error_reason) == (status, reason)
    assert told in (error.error or "")
    assert "Internal provider text" not in (error.error or "")


async def test_context_bindings_survive_finalization_in_another_context():
    """sse-starlette leaves the body iterator to the asyncgen GC hook on disconnect."""
    import contextvars

    budget = ExecutionBudget()
    runtime = AssistantDelegation(
        parent_assistant_id=uuid4(),
        candidates=(AssistantCandidate(uuid4(), "IT", "IT"),),
        attachment_ids=frozenset(),
        budget=budget,
        execute=AsyncMock(),
        authorize=AsyncMock(return_value=frozenset()),
    )

    async def stream() -> AsyncGenerator[int, None]:
        with runtime.bind():
            yield 1
            yield 2

    generator = stream()
    assert await generator.__anext__() == 1
    # Closing in a fresh context is what the finalizer does; the finally
    # blocks must run to completion there without a ValueError, and leave
    # that context clean. (The owning context is the finished request's.)
    finalizer = contextvars.Context()
    await asyncio.create_task(generator.aclose(), context=finalizer)
    assert generator.ag_frame is None
    assert finalizer.run(current_execution_budget) is None
    assert finalizer.run(current_assistant_delegation) is None


async def test_refused_consultation_costs_no_budget():
    parent, child = uuid4(), uuid4()

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        raise AssertionError("a refused specialist never executes")
        yield  # pragma: no cover

    async def authorize(assistant_id: UUID) -> frozenset[UUID]:
        if assistant_id == child:
            raise UnauthorizedException()
        return frozenset()

    budget = ExecutionBudget()
    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT requirements"),),
        attachment_ids=frozenset(),
        budget=budget,
        execute=execute,
        authorize=authorize,
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="one", arguments=_consultation_arguments(child)
            )
        ]
    assert events == []
    assert json.loads(runtime.result_for("one")) == {"outcome": "denied"}
    assert (budget.consultations, budget.tool_calls) == (0, 0)


@pytest.mark.parametrize(
    ("too_large", "status", "result", "line"),
    [
        (
            True,
            "failed",
            {"outcome": "failed", "reason": "context_too_large_for_specialist"},
            "Prompt and files do not fit the specialist's model: "
            "ContextTooLargeException at ",
        ),
        (
            False,
            "denied",
            {"outcome": "denied"},
            "Specialist consultation withheld: BadRequestException at ",
        ),
    ],
)
async def test_a_context_that_does_not_fit_is_not_a_refused_access(
    too_large: bool, status: str, result: dict[str, str], line: str
):
    """The model learns why, so its answer can say it; the log tells them apart."""
    parent, child = uuid4(), uuid4()

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        if too_large:
            assert_prompt_and_files_fit_context(
                max_input_tokens=10,
                model_name="gpt-4",
                prompt_text="Review the attached plan.",
                files=[],
            )
        raise BadRequestException("Completion model Small is not in space.")
        yield  # pragma: no cover

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT requirements"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind(), emitted(delegation.logger) as records:
        events = [
            event
            async for event in runtime.call(
                call_id="one", arguments=_consultation_arguments(child)
            )
        ]

    assert [event.consultations[0].status for event in events] == ["running", status]
    told = json.loads(runtime.result_for("one"))
    assert {key: told[key] for key in ("outcome", "reason") if key in told} == result
    (logged,) = [r for r in records if r.name == delegation.logger.name]
    assert logged.getMessage().startswith(line)
    assert logged.levelno == logging.INFO
    assert logged.__dict__["consultation_id"] == str(events[0].consultations[0].id)


async def test_a_failed_consultation_is_logged_without_what_the_error_quotes():
    parent, child = uuid4(), uuid4()

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        raise chained_error()
        yield  # pragma: no cover

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT requirements"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind(), emitted(delegation.logger) as records:
        events = [
            event
            async for event in runtime.call(
                call_id="one", arguments=_consultation_arguments(child)
            )
        ]

    assert events[-1].consultations[0].status == "failed"
    (logged,) = logged_errors(records)
    assert logged.levelno == logging.ERROR
    assert logged.getMessage().startswith("Specialist consultation failed: ")


async def test_a_file_too_large_for_the_specialist_is_explained_to_the_parent(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch
):
    """The parent's model has room for the file, the specialist's does not."""
    from eneo.assistants.api.assistant_protocol import to_conversation_response

    child = copy.deepcopy(turn.assistant)
    child.id = uuid4()
    child.completion_model.id = uuid4()
    child.completion_model.max_input_tokens = 2500
    assert child.prompt is not None
    child.prompt.text = "Use the IT evidence."
    turn.space.completion_models.append(child.completion_model)
    upload = File(
        id=uuid4(),
        user_id=turn.user.id,
        tenant_id=turn.user.tenant_id,
        name="plan.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
        checksum="test",
        size=5000,
        text="plan " * 1000,
    )
    turn.service.file_service.get_files_by_ids.side_effect = lambda file_ids: [
        file for file in [upload] if file.id in file_ids
    ]
    plan = specialist_plan(turn, monkeypatch, child)
    requests: list[list[dict[str, object]]] = []

    async def provider(**kwargs):
        requests.append(kwargs["messages"])
        if kwargs["messages"][-1]["role"] != "tool":
            return response(
                tool=CONSULT_ASSISTANT_TOOL,
                arguments=json.dumps(
                    {
                        "assistant_id": str(child.id),
                        "question": "Review the plan",
                        "attachment_ids": [str(upload.id)],
                    }
                ),
                stream=True,
            )
        return response("The plan is too long for the IT specialist.", stream=True)

    monkeypatch.setattr(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        provider,
    )
    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Review",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            file_ids=[upload.id],
            version=2,
        )
    public = await to_conversation_response(reply, stream=False)

    assert public.answer == "The plan is too long for the IT specialist."
    asked, answered = requests
    assert "plan plan" in str(asked)
    assert "Use the IT evidence." not in str(requests)
    told = json.loads(str(answered[-1]["content"]))
    assert told["outcome"] == "failed"
    assert told["reason"] == "context_too_large_for_specialist"
    saved = turn.history.complete_question_with_answer.call_args.kwargs["consultations"]
    assert [consultation.status for consultation in saved] == ["failed"]


async def test_specialist_answering_after_an_approval_timeout_completes():
    parent, child = uuid4(), uuid4()

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        step = ToolCallMetadata(
            server_name="inventory",
            tool_name="lookup",
            tool_call_id="external",
            result_status="pending",
            is_internal=False,
        )
        yield Completion(
            response_type=ResponseType.TOOL_APPROVAL_REQUIRED,
            tool_calls_metadata=[step],
            approval_id="approval-1",
        )
        yield Completion(
            response_type=ResponseType.TOOL_APPROVAL_TIMEOUT,
            tool_calls_metadata=[dataclasses.replace(step, result_status="timeout")],
        )
        yield Completion(
            text="Without the lookup: 25 days.", response_type=ResponseType.TEXT
        )

    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "HR", "HR"),),
        attachment_ids=frozenset(),
        budget=ExecutionBudget(),
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind():
        events = [
            event
            async for event in runtime.call(
                call_id="one", arguments=_consultation_arguments(child)
            )
        ]
    final = events[-1].consultations[0]
    assert final.status == "complete"
    assert final.answer == "Without the lookup: 25 days."
    assert final.approval_id is None
    assert json.loads(runtime.result_for("one"))["outcome"] == "complete"


async def test_child_deadline_expiring_while_the_parent_is_busy_times_out_the_consultation():
    """The parent consumes slowly (persisting, writing the response); the child
    deadline must still end only the consultation, as a timeout, not the turn."""
    parent, child = uuid4(), uuid4()
    cleaned = asyncio.Event()

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        try:
            yield Completion(text="Partial ", response_type=ResponseType.TEXT)
            await asyncio.sleep(10)
            yield Completion(text="never", response_type=ResponseType.TEXT)
        finally:
            cleaned.set()

    budget = ExecutionBudget(
        ExecutionLimits(
            duration_seconds=5, consultation_seconds=0.05, reserved_seconds=0
        )
    )
    runtime = AssistantDelegation(
        parent_assistant_id=parent,
        candidates=(AssistantCandidate(child, "IT", "IT requirements"),),
        attachment_ids=frozenset(),
        budget=budget,
        execute=execute,
        authorize=AsyncMock(return_value=frozenset({child})),
    )
    with runtime.bind():
        events = []
        async for event in runtime.call(
            call_id="one", arguments=_consultation_arguments(child)
        ):
            events.append(event)
            # Away from the generator for longer than the child deadline.
            await asyncio.sleep(0.2)
    final = events[-1].consultations[0]
    assert final.status == "timeout"
    assert final.answer == "Partial "
    assert cleaned.is_set()
    assert json.loads(runtime.result_for("one"))["outcome"] == "timeout"
    assert budget.remaining_seconds > 1


async def test_nested_pauses_account_the_waited_time_once(let_time_pass: LetTimePass):
    budget = ExecutionBudget(
        ExecutionLimits(
            duration_seconds=500, consultation_seconds=100, reserved_seconds=0
        )
    )
    async with asyncio.timeout(budget.child_seconds) as deadline:
        with budget.deadline(deadline):
            before = deadline.when()
            assert before is not None
            async with budget.pause():
                async with budget.pause():
                    await let_time_pass(10)
                # Still suspended: only the outermost pause resumes the clock.
                assert deadline.when() is None
                await let_time_pass(5)
            after = deadline.when()
            assert after is not None
            assert 15 <= after - before < 25
    assert 15 <= budget.paused_seconds < 25


async def _streamed(*parts: str, broken_off_by: Exception | None = None):
    for index, part in enumerate(parts):
        await asyncio.sleep(0.01)
        ends = index == len(parts) - 1 and broken_off_by is None
        yield SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content=part, reasoning_content=None, tool_calls=None
                    ),
                    finish_reason="stop" if ends else None,
                )
            ],
            usage=litellm.Usage(prompt_tokens=20, completion_tokens=7, total_tokens=27),
        )
    if broken_off_by is not None:
        raise broken_off_by


async def test_turn_deadline_is_suspended_while_the_response_writer_holds_control(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, let_time_pass: LetTimePass
):
    """Time spent by the consumer between chunks is not the turn's execution time."""
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    specialist.name = "IT"
    plan = specialist_plan(turn, monkeypatch, specialist)
    monkeypatch.setattr(
        "eneo.assistants.assistant_service.ExecutionBudget",
        lambda: ExecutionBudget(
            ExecutionLimits(duration_seconds=30, reserved_seconds=0)
        ),
    )

    async def answer_in_parts(**kwargs: object):
        return _streamed("One ", "two ", "three.")

    turn.provider.side_effect = answer_in_parts

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="Count",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )
    texts: list[str] = []
    async for event in reply.answer:
        assert event.response_type != ResponseType.ERROR, event.error_reason
        if event.text:
            texts.append(event.text)
        # Slow writer: three waits exceed the whole 30 s turn deadline.
        await let_time_pass(20)
    assert "".join(texts) == "One two three."
    turn.history.complete_question_with_answer.assert_awaited_once()


@pytest.mark.parametrize(
    ("breaks_off", "slow"),
    [
        (False, "close"),
        (False, "save"),
        (True, "close"),
        (True, "save"),
        (True, "second save"),
    ],
)
async def test_what_is_left_when_an_answer_has_ended_does_not_count(
    turn: TurnFixture,
    monkeypatch: pytest.MonkeyPatch,
    let_time_pass: LetTimePass,
    breaks_off: bool,
    slow: Literal["close", "save", "second save"],
):
    """A complete answer cannot run out of time, and one that broke off is told
    with its own reason."""
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    plan = specialist_plan(turn, monkeypatch, specialist)
    monkeypatch.setattr(
        assistant_service,
        "ExecutionBudget",
        lambda: ExecutionBudget(
            ExecutionLimits(duration_seconds=30, reserved_seconds=0)
        ),
    )
    lost = litellm.exceptions.APIConnectionError(
        message="gone", llm_provider="openai", model="gpt-4o-mini"
    )

    async def answer(**kwargs: object):
        return _streamed("Ten ", "days.", broken_off_by=lost if breaks_off else None)

    saved: list[object] = []

    async def take(step: str) -> None:
        if step == slow:
            # Longer than the whole turn may take.
            await let_time_pass(31)

    async def close(*args: object) -> None:
        await take("close")

    async def save(**kwargs: object) -> tuple[()]:
        if slow == "second save":
            raise RuntimeError("The database is gone.")
        await take("save")
        saved.append(kwargs["answer"])
        return ()

    async def save_again(**kwargs: object) -> None:
        await take("second save")
        saved.append(kwargs["answer"])

    turn.provider.side_effect = answer
    turn.history.complete_question_with_answer.side_effect = save
    turn.history.wait_for_partial_save = lambda task: asyncio.wait({task})
    monkeypatch.setattr(
        "eneo.sessions.session_service.persist_partial_question_answer", save_again
    )
    monkeypatch.setattr(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.close_provider_stream",
        close,
    )

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="How long?",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )
    events = [event async for event in reply.answer]

    assert "".join(event.text or "" for event in events) == "Ten days."
    assert [
        event.error_reason
        for event in events
        if event.response_type == ResponseType.ERROR
    ] == (["provider_unavailable"] if breaks_off else [])
    assert saved == ["Ten days."]


async def test_a_turn_can_run_out_of_time_after_a_specialist_has_answered(
    turn: TurnFixture, monkeypatch: pytest.MonkeyPatch, let_time_pass: LetTimePass
):
    """The specialist's answer has ended, but not the answer to the question."""
    specialist = copy.deepcopy(turn.assistant)
    specialist.id = uuid4()
    plan = specialist_plan(turn, monkeypatch, specialist)
    monkeypatch.setattr(
        assistant_service,
        "ExecutionBudget",
        lambda: ExecutionBudget(
            ExecutionLimits(duration_seconds=30, reserved_seconds=0)
        ),
    )

    async def answer(**kwargs: object):
        messages = cast(list[dict[str, object]], kwargs["messages"])
        if SPECIALIST_INSTRUCTION in str(messages[0]["content"]):
            return _streamed("Ten ", "days.")
        if messages[-1]["role"] != "tool":
            return response(
                tool=CONSULT_ASSISTANT_TOOL,
                arguments=_consultation_arguments(specialist.id),
                stream=True,
            )
        await let_time_pass(31)

    turn.provider.side_effect = answer
    turn.history.wait_for_partial_save = lambda task: asyncio.wait({task})
    monkeypatch.setattr(
        "eneo.sessions.session_service.persist_partial_question_answer", AsyncMock()
    )

    async with turn.service.repo.session.begin():
        reply = await turn.service.ask(
            question="How long?",
            assistant_id=turn.assistant.id,
            delegation_plan=plan,
            stream=True,
            version=2,
        )
    events = [event async for event in reply.answer]

    [consulted] = [event for event in events if event.consultations][-1].consultations
    assert (consulted.status, consulted.answer) == ("complete", "Ten days.")
    assert events[-1].error_reason == "execution_limit_duration"


async def test_widget_without_orchestration_keeps_its_configured_output_limit(
    monkeypatch,
):
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    provider = AsyncMock(return_value=response("Hello"))
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    tokens = WidgetQuestionTokens(1000)
    with tokens.bind():
        await dispatch_completion(
            model="gpt-4",
            messages=[{"role": "user", "content": "Hello"}],
            max_tokens=2000,
        )
    assert provider.await_args.kwargs["max_tokens"] == 2000
    assert tokens.calls == []
