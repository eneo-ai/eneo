"""Tests for the group-chat selector contract.

Background — the original production crash:

    File ".../group_chat/application/group_chat_service.py", line 399, in ask_group_chat
        response_from_selector = selection_result.response_str
    AttributeError: 'NoneType' object has no attribute 'response_str'

`_is_match` did `re.search(r"(\\d+)", text)` with no bounds-check and accepted
any digit anywhere in the selector model's response. Out-of-range digits (a
year like "2024", a hallucinated index, a list marker) fell through a nested
if/else and returned None implicitly, crashing the caller.

The fix moves the selector to a strict sentinel contract: the model must
reply with exactly `ASSISTANT=<n>` to route. Anything else — bare digits,
prose containing numbers, out-of-range sentinels — is treated as
clarification text and surfaced to the user. This eliminates both the crash
class and the silent false-positive routing class.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from eneo.ai_models.completion_models.completion_model import Completion
from eneo.group_chat.application import group_chat_service as group_chat_module
from eneo.group_chat.application.group_chat_service import GroupChatService
from eneo.group_chat.domain.entities.group_chat import GroupChatAssistant
from eneo.main.exceptions import BadRequestException
from eneo.sessions import session_service as session_service_module


def _make_assistant(name: str, description: str) -> GroupChatAssistant:
    completion_model = SimpleNamespace(name="gpt-test")
    assistant = SimpleNamespace(
        id=f"assistant-{name}",
        name=name,
        description=description,
        completion_model=completion_model,
    )
    return GroupChatAssistant(assistant=assistant, user_description=None)


def _make_service(selector_text: str) -> GroupChatService:
    completion_response = SimpleNamespace(
        completion=Completion(text=selector_text),
    )
    completion_service = MagicMock()
    completion_service.get_response = AsyncMock(return_value=completion_response)

    return GroupChatService(
        user=MagicMock(),
        space_service=MagicMock(),
        group_chat_repo=AsyncMock(),
        space_repo=MagicMock(),
        actor_manager=MagicMock(),
        assistant_service=MagicMock(),
        session_service=MagicMock(),
        completion_service=completion_service,
        icon_repo=MagicMock(),
    )


def _two_assistants() -> list[GroupChatAssistant]:
    return [
        _make_assistant("Knowledge", "Looks up policy docs"),
        _make_assistant("Reasoning", "Performs multi-step reasoning"),
    ]


# --- routing happy path ---------------------------------------------------


@pytest.mark.asyncio
async def test_sentinel_routes_to_named_assistant():
    service = _make_service(selector_text="ASSISTANT=2")
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="Walk me through this proof",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is assistants[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selector_text",
    [
        "ASSISTANT=2",
        "assistant=2",
        "Assistant = 2",
        "  ASSISTANT=2  ",
        "ASSISTANT = 2\n",
    ],
)
async def test_sentinel_tolerates_whitespace_and_case(selector_text: str):
    service = _make_service(selector_text=selector_text)
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="…",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is assistants[1]


# --- regressions for the original crash class -----------------------------


@pytest.mark.asyncio
async def test_bare_out_of_range_digit_does_not_crash():
    """Original crash repro: model emits '3' with 2 assistants.

    Pre-fix: implicit None return → AttributeError in caller.
    Post-fix: no sentinel match → clarification, no crash.
    """
    service = _make_service(selector_text="3")
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="Who should answer this?",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is None


@pytest.mark.asyncio
async def test_stray_year_in_prose_does_not_crash():
    """`\\d+` used to grab '2024' from any clarification text.

    Pre-fix: out of range → implicit None → caller crash.
    Post-fix: no sentinel → clarification surfaced as-is.
    """
    service = _make_service(
        selector_text="Regarding your 2024 budget question, please clarify."
    )
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="Tell me about taxes",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is None
    assert "clarify" in result.response_str


@pytest.mark.asyncio
async def test_out_of_range_sentinel_falls_through_to_clarification():
    """Even with the right token, an out-of-range index must not route."""
    service = _make_service(selector_text="ASSISTANT=5")
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="…",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is None


# --- new in-range false-positive class (the sentinel's main win) ---------


@pytest.mark.asyncio
async def test_numbered_list_in_clarification_does_not_route():
    """Pre-sentinel, this routed to assistant 1 because `\\d+` matched '1)'.

    The user was being asked to clarify, but the parser silently picked an
    assistant and answered as if the question were unambiguous.
    """
    service = _make_service(
        selector_text="Could you specify if you mean 1) tax questions or 2) HR questions?"
    )
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="help",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is None
    assert "specify" in result.response_str


@pytest.mark.asyncio
async def test_bare_digit_without_sentinel_does_not_route():
    """Strict contract: a number alone is not a routing decision."""
    service = _make_service(selector_text="2")
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="…",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is None


# --- pure clarification path -----------------------------------------------


@pytest.mark.asyncio
async def test_clarification_text_with_no_digits():
    service = _make_service(
        selector_text="Could you be more specific about what you need?"
    )
    assistants = _two_assistants()

    result = await service._select_assistant_with_completion_model(
        question="help",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is None
    assert "specific" in result.response_str


# --- single-assistant shortcut (no model call) ----------------------------


@pytest.mark.asyncio
async def test_single_assistant_shortcut_bypasses_selector():
    service = _make_service(selector_text="<should not be read>")
    only = _make_assistant("Solo", "Handles everything")

    result = await service._select_assistant_with_completion_model(
        question="anything",
        assistants=[only],
    )

    assert result is not None
    assert result.assistant is only
    service.completion_service.get_response.assert_not_called()


# --- selector model ---------------------------------------------------------


async def test_selector_uses_the_first_member_model_that_is_set():
    service = _make_service(selector_text="ASSISTANT=1")
    assistants = _two_assistants()
    assistants[0].assistant.completion_model = None
    second_model = assistants[1].assistant.completion_model

    result = await service._select_assistant_with_completion_model(
        question="Who handles this?",
        assistants=assistants,
    )

    assert result is not None
    assert result.assistant is assistants[0]
    selector_call = service.completion_service.get_response.call_args
    assert selector_call.kwargs["model"] is second_model


async def test_selector_refuses_a_group_chat_where_no_member_has_a_model():
    service = _make_service(selector_text="ASSISTANT=1")
    assistants = _two_assistants()
    for member in assistants:
        member.assistant.completion_model = None

    with pytest.raises(BadRequestException, match="No completion model configured"):
        await service._select_assistant_with_completion_model(
            question="Who handles this?",
            assistants=assistants,
        )

    service.completion_service.get_response.assert_not_called()


async def test_clarification_reply_is_recorded_with_the_selector_model():
    service = _make_service(selector_text="Which of them do you mean?")
    assistants = _two_assistants()
    assistants[0].assistant.completion_model = None
    second_model = assistants[1].assistant.completion_model
    service.get_group_chat = AsyncMock(
        return_value=SimpleNamespace(assistants=assistants, allow_mentions=False)
    )
    service.session_service = AsyncMock()
    service.session_service.create_session_with_question_placeholder.return_value = (
        SimpleNamespace(id=uuid4()),
        uuid4(),
        None,
    )

    with patch.object(
        group_chat_module,
        "AssistantResponse",
        lambda **fields: SimpleNamespace(**fields),
    ):
        response = await service.ask_group_chat(question="help", group_chat_id=uuid4())

    placeholder = service.session_service.create_session_with_question_placeholder
    assert placeholder.call_args.kwargs["completion_model"] is second_model
    answer = service.session_service.complete_question_with_answer.call_args
    assert answer.kwargs["completion_model"] is second_model
    assert response.completion_model is second_model
    assert response.answer == "Which of them do you mean?"


# --- clarification echo -----------------------------------------------------

CLARIFICATION = "Jag vet inte vem som passar.\n\n- @Knowledge\n- @Reasoning"


def _without_echo_delay():
    return patch.object(
        group_chat_module, "asyncio", SimpleNamespace(sleep=AsyncMock())
    )


async def _clarification_echo(service: GroupChatService):
    return await service._handle_response(
        response=CLARIFICATION,
        question="help",
        completion_model=SimpleNamespace(name="gpt-4"),
        session=SimpleNamespace(id=uuid4()),
        stream=True,
        question_id=uuid4(),
    )


@pytest.mark.asyncio
async def test_clarification_echo_streams_the_reply_verbatim():
    service = _make_service(selector_text="")
    service.session_service = AsyncMock()

    with _without_echo_delay():
        chunks = [chunk async for chunk in await _clarification_echo(service)]

    assert len(chunks) > 1
    assert "".join(chunk.text for chunk in chunks) == CLARIFICATION
    persisted = service.session_service.complete_question_with_answer.call_args
    assert persisted.kwargs["answer"] == CLARIFICATION


@pytest.mark.asyncio
async def test_aborted_clarification_echo_persists_the_whole_reply():
    service = _make_service(selector_text="")
    service.session_service = AsyncMock()
    persist_calls: list[dict[str, object]] = []

    async def tracking_persist(**kwargs: object) -> None:
        persist_calls.append(kwargs)

    with (
        _without_echo_delay(),
        patch.object(
            session_service_module,
            "persist_partial_question_answer",
            tracking_persist,
        ),
    ):
        echo = await _clarification_echo(service)
        await echo.__anext__()
        await echo.aclose()
    await asyncio.sleep(0)

    assert [call["answer"] for call in persist_calls] == [CLARIFICATION]
    service.session_service.complete_question_with_answer.assert_not_called()
