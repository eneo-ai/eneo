"""The group chat's own model in preflight and in conversation titles.

A group chat routes, answers clarifications and names conversations with the
first member's model that is set. Preflight and titles use the same rule as
sending, through the real group chat service.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModel,
)
from eneo.completion_models.infrastructure.context_builder import count_tokens
from eneo.completion_models.infrastructure.static_prompts import (
    SET_TITLE_OF_CONVERSATION_PROMPT,
)
from eneo.conversations.application.conversation_service import ConversationService
from eneo.group_chat.application.group_chat_service import GroupChatService
from eneo.group_chat.domain.entities.group_chat import GroupChat, GroupChatAssistant
from eneo.main.exceptions import BadRequestException


def _model(name: str, token_limit: int = 32000) -> CompletionModel:
    return CompletionModel(
        id=uuid4(),
        name=name,
        max_input_tokens=token_limit,
        max_output_tokens=2048,
        vision=False,
        reasoning=False,
        is_deprecated=False,
    )


def _member(name: str, completion_model: CompletionModel | None) -> GroupChatAssistant:
    assistant = SimpleNamespace(
        id=uuid4(),
        name=name,
        description=f"Answers {name} questions",
        completion_model=completion_model,
    )
    return GroupChatAssistant(assistant=assistant, user_description=None)


def _group_chat(members: list[GroupChatAssistant]) -> GroupChat:
    return GroupChat(
        id=uuid4(),
        created_at=None,
        updated_at=None,
        user_id=uuid4(),
        space_id=uuid4(),
        name="Group",
        assistants=members,
        allow_mentions=False,
        show_response_label=False,
        published=False,
    )


def _group_chat_service(group_chat: GroupChat) -> GroupChatService:
    service = GroupChatService(
        user=MagicMock(),
        space_service=MagicMock(),
        space_repo=MagicMock(),
        group_chat_repo=AsyncMock(),
        actor_manager=MagicMock(),
        assistant_service=MagicMock(),
        session_service=MagicMock(),
        completion_service=MagicMock(),
        icon_repo=MagicMock(),
    )
    service.get_group_chat = AsyncMock(return_value=group_chat)
    return service


def _session(*, group_chat_id=None, assistant=None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        group_chat_id=group_chat_id,
        assistant=assistant,
        history_revision=4,
    )


def _conversation_service(
    group_chat_service,
    *,
    session: SimpleNamespace | None = None,
    space_service=None,
) -> ConversationService:
    session_service = AsyncMock()
    session_service.get_session_by_uuid = AsyncMock(return_value=session)
    completion_service = MagicMock()
    completion_service.get_response = AsyncMock(
        return_value=SimpleNamespace(completion=Completion(text="Budget questions"))
    )
    return ConversationService(
        assistant_service=AsyncMock(),
        group_chat_service=group_chat_service,
        session_service=session_service,
        completion_service=completion_service,
        space_service=space_service or MagicMock(),
        file_service=AsyncMock(),
    )


# --- preflight ---------------------------------------------------------------


async def test_preflight_counts_the_selector_prompt_with_the_first_member_model_set():
    second_model = _model("second-model")
    members = [_member("Knowledge", None), _member("Reasoning", second_model)]
    group_chat_service = _group_chat_service(_group_chat(members))
    service = _conversation_service(group_chat_service)

    result = await service.preflight_tokens(
        question="hello", file_ids=[], group_chat_id=uuid4()
    )

    selection_prompt = group_chat_service.create_assistant_selection_prompt(
        "hello", members
    )
    assert result.input_tokens == count_tokens("hello", "second-model") + count_tokens(
        selection_prompt, "second-model"
    )
    assert result.model_name == "second-model"


async def test_preflight_checks_the_selector_route_even_if_another_model_has_a_smaller_window():
    selector = _model("selector")
    selector.litellm_model_name = "bedrock_mantle/eusc-de-east-1/example"
    members = [_member("Router", selector), _member("Small", _model("other", 4096))]
    service = _conversation_service(_group_chat_service(_group_chat(members)))

    with pytest.raises(BadRequestException) as error:
        await service.preflight_tokens(
            question="hello", file_ids=[], group_chat_id=uuid4()
        )
    assert error.value.code == "unsupported_bedrock_region"


async def test_preflight_refuses_a_group_chat_where_no_member_has_a_model():
    members = [_member("Knowledge", None), _member("Reasoning", None)]
    service = _conversation_service(_group_chat_service(_group_chat(members)))

    with pytest.raises(BadRequestException, match="No completion model configured"):
        await service.preflight_tokens(
            question="hello", file_ids=[], group_chat_id=uuid4()
        )


# --- conversation title ------------------------------------------------------


async def test_group_chat_conversation_is_titled_with_the_first_member_model_set():
    second_model = _model("second-model")
    group_chat = _group_chat(
        [_member("Knowledge", None), _member("Reasoning", second_model)]
    )
    group_chat_service = _group_chat_service(group_chat)
    session = _session(group_chat_id=group_chat.id)
    service = _conversation_service(group_chat_service, session=session)
    titled = SimpleNamespace(id=session.id, name="Budget questions")
    service.session_service.update_session = AsyncMock(return_value=titled)

    result = await service.set_title_of_conversation(session.id)

    assert result is titled
    group_chat_service.get_group_chat.assert_awaited_once_with(group_chat.id)
    title_request = service.completion_service.get_response.call_args
    assert title_request.kwargs["model"] is second_model
    assert title_request.kwargs["prompt"] == SET_TITLE_OF_CONVERSATION_PROMPT
    update = service.session_service.update_session.call_args
    assert update.args[0].name == "Budget questions"
    assert update.kwargs["title_from_turns_at"] == 4
    service.space_service.get_space_by_assistant.assert_not_called()


async def test_group_chat_conversation_without_any_model_keeps_its_name():
    group_chat = _group_chat([_member("Knowledge", None), _member("Reasoning", None)])
    session = _session(group_chat_id=group_chat.id)
    service = _conversation_service(_group_chat_service(group_chat), session=session)

    result = await service.set_title_of_conversation(session.id)

    assert result is session
    service.completion_service.get_response.assert_not_awaited()
    service.session_service.update_session.assert_not_awaited()


def _assistant_space_service(completion_model) -> tuple[SimpleNamespace, MagicMock]:
    assistant = SimpleNamespace(id=uuid4(), completion_model=completion_model)
    space = MagicMock()
    space.get_assistant.return_value = assistant
    space_service = MagicMock()
    space_service.get_space_by_assistant = AsyncMock(return_value=space)
    return assistant, space_service


async def test_assistant_conversation_is_titled_with_the_assistant_model():
    model = _model("assistant-model")
    assistant, space_service = _assistant_space_service(model)
    session = _session(assistant=SimpleNamespace(id=assistant.id))
    group_chat_service = AsyncMock()
    service = _conversation_service(
        group_chat_service, session=session, space_service=space_service
    )

    await service.set_title_of_conversation(session.id)

    assert service.completion_service.get_response.call_args.kwargs["model"] is model
    service.session_service.update_session.assert_awaited_once()
    group_chat_service.get_group_chat.assert_not_awaited()


async def test_assistant_conversation_without_a_model_keeps_its_name():
    assistant, space_service = _assistant_space_service(None)
    session = _session(assistant=SimpleNamespace(id=assistant.id))
    service = _conversation_service(
        AsyncMock(), session=session, space_service=space_service
    )

    result = await service.set_title_of_conversation(session.id)

    assert result is session
    service.completion_service.get_response.assert_not_awaited()
    service.session_service.update_session.assert_not_awaited()
