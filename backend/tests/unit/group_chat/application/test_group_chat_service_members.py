"""Member descriptions when a group chat's members are edited.

The selector routes questions by each member's description, so a member that
is added, or whose own description changes, must end up with one. A stored
member sent back unchanged never blocks the save.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.group_chat.application.group_chat_service import GroupChatService
from eneo.group_chat.domain.entities.group_chat import (
    GroupChat,
    GroupChatAssistant,
    GroupChatAssistantData,
)
from eneo.main.exceptions import BadRequestException


def _assistant(name: str, description: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(), name=name, description=description, completion_model=None
    )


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


def _service(
    group_chat: GroupChat, assistants: list[SimpleNamespace]
) -> GroupChatService:
    by_id = {assistant.id: assistant for assistant in assistants}
    space = MagicMock()
    space.get_group_chat.return_value = group_chat
    space.get_assistant.side_effect = lambda assistant_id: by_id[assistant_id]

    space_service = MagicMock()
    space_service.get_space_by_group_chat = AsyncMock(return_value=space)
    space_service.get_space = AsyncMock(return_value=space)

    actor = MagicMock()
    actor.can_edit_group_chats.return_value = True
    actor_manager = MagicMock()
    actor_manager.get_space_actor_from_space.return_value = actor

    return GroupChatService(
        user=MagicMock(),
        space_service=space_service,
        space_repo=MagicMock(),
        group_chat_repo=AsyncMock(),
        actor_manager=actor_manager,
        assistant_service=MagicMock(),
        session_service=MagicMock(),
        completion_service=MagicMock(),
        icon_repo=AsyncMock(),
    )


def _saved_members(service: GroupChatService) -> dict[object, str | None]:
    update = service.group_chat_repo.update
    update.assert_awaited_once()
    return update.call_args.kwargs["members"]


@pytest.mark.parametrize("user_description", [None, "", "   "])
async def test_adding_a_member_without_any_description_is_refused(
    user_description: str | None,
):
    undescribed = _assistant("Knowledge", description=None)
    group_chat = _group_chat(members=[])
    service = _service(group_chat, [undescribed])

    with pytest.raises(BadRequestException, match='"Knowledge"'):
        await service.update_group_chat(
            id=group_chat.id,
            current_assistants=[
                GroupChatAssistantData(
                    id=undescribed.id, user_description=user_description
                )
            ],
        )

    service.group_chat_repo.update.assert_not_awaited()


@pytest.mark.parametrize(
    ("assistant_description", "user_description"),
    [("Looks up policy documents", None), (None, "Answers HR questions")],
)
async def test_adding_a_member_with_a_description_is_saved(
    assistant_description: str | None, user_description: str | None
):
    assistant = _assistant("Knowledge", description=assistant_description)
    group_chat = _group_chat(members=[])
    service = _service(group_chat, [assistant])

    await service.update_group_chat(
        id=group_chat.id,
        current_assistants=[
            GroupChatAssistantData(id=assistant.id, user_description=user_description)
        ],
    )

    assert _saved_members(service) == {assistant.id: user_description}


async def test_a_stored_member_sent_back_unchanged_does_not_block_the_save():
    undescribed = _assistant("Knowledge", description=None)
    group_chat = _group_chat(
        members=[GroupChatAssistant(assistant=undescribed, user_description=None)]
    )
    service = _service(group_chat, [undescribed])

    await service.update_group_chat(
        id=group_chat.id,
        name="Renamed",
        current_assistants=[
            GroupChatAssistantData(id=undescribed.id, user_description=None)
        ],
    )

    assert _saved_members(service) == {undescribed.id: None}
    assert service.group_chat_repo.update.call_args.kwargs["name"] == "Renamed"


async def test_clearing_the_only_description_of_a_stored_member_is_refused():
    undescribed = _assistant("Knowledge", description=None)
    group_chat = _group_chat(
        members=[
            GroupChatAssistant(
                assistant=undescribed, user_description="Looks up policy documents"
            )
        ]
    )
    service = _service(group_chat, [undescribed])

    with pytest.raises(BadRequestException, match='"Knowledge"'):
        await service.update_group_chat(
            id=group_chat.id,
            current_assistants=[
                GroupChatAssistantData(id=undescribed.id, user_description=None)
            ],
        )

    service.group_chat_repo.update.assert_not_awaited()
