from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from eneo.group_chat.domain.entities.group_chat import GroupChat, GroupChatAssistant
from eneo.group_chat.presentation.assemblers.group_chat_assembler import (
    GroupChatAssembler,
)
from eneo.group_chat.presentation.models import GroupChatPublic


def test_a_member_without_any_description_still_serialises():
    """A member's assistant can lose its description after it joined; the
    group chat must stay readable so the member can be described again."""
    undescribed = SimpleNamespace(id=uuid4(), name="Knowledge", description=None)
    now = datetime.now(timezone.utc)
    group_chat = GroupChat(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        user_id=uuid4(),
        space_id=uuid4(),
        name="Group",
        assistants=[GroupChatAssistant(assistant=undescribed, user_description=None)],
        allow_mentions=False,
        show_response_label=False,
        published=False,
    )

    public = GroupChatAssembler.from_domain_to_model(group_chat)
    payload = public.model_dump(mode="json")

    assert payload["tools"]["assistants"] == [
        {
            "id": str(undescribed.id),
            "handle": "Knowledge",
            "default_description": None,
            "user_description": None,
        }
    ]
    assert GroupChatPublic.model_validate(payload) == public
