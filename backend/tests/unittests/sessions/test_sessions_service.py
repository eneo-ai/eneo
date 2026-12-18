from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

import eneo.sessions.session_service as session_service_module
from eneo.assistants.api.assistant_models import AssistantSparse
from eneo.authentication.auth_models import ApiKeyOwnership
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.questions.question import MessageFeedback
from eneo.sessions.session import SessionInDB, SessionUpdate
from eneo.sessions.session_service import SessionService
from eneo.sessions.sessions_repo import OwnedChatPartner, SessionOwnership
from eneo.skills.domain.skill import (
    SkillActivationEvidenceV1,
    SkillExecutionReference,
    SkillTurnEffectiveMode,
)
from tests.fixtures import TEST_USER, TEST_UUID

TEST_ASSISTANT = AssistantSparse(
    name="test_assistant",
    id=TEST_UUID,
    user_id=TEST_UUID,
    type="assistant",
)


@pytest.fixture
async def service():
    session_repo = AsyncMock()
    question_repo = AsyncMock()

    service = SessionService(
        session_repo=session_repo,
        question_repo=question_repo,
        user=TEST_USER,
        actor_manager=MagicMock(),
        space_repo=AsyncMock(),
        include_user_uploads=True,
    )

    return service


async def test_get_error_when_session_does_not_exist(service: SessionService):
    service.session_repo.get.return_value = None

    with pytest.raises(NotFoundException, match="not found"):
        await service.get_session_by_uuid(1)


async def test_get_error_when_user_not_owner_of_session(service: SessionService):
    service.session_repo.get.return_value = SessionInDB(
        user_id=uuid4(),
        name="test_session",
        id=TEST_UUID,
    )

    with pytest.raises(UnauthorizedException, match="belongs to other principal"):
        await service.get_session_by_uuid(1)


async def test_get_error_when_session_does_not_belong_to_assistant(
    service: SessionService,
):
    service.session_repo.get.return_value = SessionInDB(
        user_id=TEST_USER.id,
        name="test_session",
        id=TEST_UUID,
        assistant=TEST_ASSISTANT,
    )

    with pytest.raises(NotFoundException, match="belongs to another assistant"):
        await service.get_session_by_uuid(TEST_UUID, assistant_id=uuid4())


async def test_succeeds_with_assistant_id(service: SessionService):
    session = SessionInDB(
        user_id=TEST_USER.id,
        name="test_session",
        assistant=TEST_ASSISTANT,
        id=TEST_UUID,
    )
    service.session_repo.get.return_value = session

    session_in_db = await service.get_session_by_uuid(
        TEST_UUID, assistant_id=TEST_ASSISTANT.id
    )

    assert session_in_db == session


async def test_update_error_when_session_does_not_exist(service: SessionService):
    service.session_repo.get_ownership.return_value = None
    service.session_repo.update.return_value = None
    session_upsert = SessionUpdate(name="new_test_name", id=TEST_UUID)

    with pytest.raises(NotFoundException, match="not found"):
        await service.update_session(session_upsert)


async def test_a_title_dropped_for_a_removed_turn_returns_the_session_as_it_is(
    service: SessionService,
):
    current = SessionInDB(user_id=TEST_USER.id, name="", id=TEST_UUID)
    service.session_repo.get_ownership.return_value = SessionOwnership(
        TEST_USER.id, None, None, None, None, None
    )
    service.session_repo.update.return_value = None
    service.session_repo.get.return_value = current

    assert (
        await service.update_session(
            SessionUpdate(name="Generated title", id=TEST_UUID), title_from_turns_at=3
        )
        == current
    )
    service.session_repo.update.assert_awaited_once_with(
        SessionUpdate(name="Generated title", id=TEST_UUID), title_from_turns_at=3
    )


async def test_update_error_when_user_is_not_owner_of_session(service: SessionService):
    service.session_repo.update.return_value = SessionInDB(
        user_id=uuid4(),
        name="test_session",
        id=TEST_UUID,
    )
    session_upsert = SessionUpdate(name="new_test_name", id=TEST_UUID)

    with pytest.raises(UnauthorizedException, match="belongs to other principal"):
        await service.update_session(session_upsert)


async def test_delete_error_when_session_does_not_exist(service: SessionService):
    service.session_repo.get_ownership.return_value = None

    with pytest.raises(NotFoundException, match="not found"):
        await service.delete(1)


async def test_delete_error_when_user_not_owner_of_session(service: SessionService):
    service.session_repo.get_ownership.return_value = SessionOwnership(
        user_id=uuid4(),
        api_key_id=None,
        widget_id=None,
        visitor_id=None,
        assistant_id=None,
        group_chat_id=None,
    )

    with pytest.raises(UnauthorizedException, match="belongs to other principal"):
        await service.delete(1)


def _service_key_user(*, key_id, service_principal_id):
    return TEST_USER.model_copy(
        update={
            "active_api_key": SimpleNamespace(
                id=key_id,
                ownership=ApiKeyOwnership.SERVICE,
                service_principal_id=service_principal_id,
            )
        }
    )


async def test_a_service_principal_owns_only_its_own_conversations(
    service: SessionService,
):
    key_id, principal_id = uuid4(), uuid4()
    service.user = _service_key_user(key_id=key_id, service_principal_id=principal_id)
    own = SessionOwnership(
        user_id=None,
        service_principal_id=principal_id,
        api_key_id=key_id,
        widget_id=None,
        visitor_id=None,
        assistant_id=TEST_UUID,
        group_chat_id=None,
    )
    service.session_repo.get_ownership.return_value = own

    assert await service.get_session_ownership(TEST_UUID) == own

    for other in (
        own._replace(service_principal_id=uuid4()),
        own._replace(user_id=TEST_USER.id, service_principal_id=None, api_key_id=None),
    ):
        service.session_repo.get_ownership.return_value = other
        with pytest.raises(UnauthorizedException, match="belongs to other principal"):
            await service.get_session_ownership(TEST_UUID)


async def test_a_rotated_service_key_keeps_the_conversations_of_the_key_before_it(
    service: SessionService,
):
    old_key_id, new_key_id, principal_id = uuid4(), uuid4(), uuid4()
    started_with_the_old_key = SessionOwnership(
        user_id=None,
        service_principal_id=principal_id,
        api_key_id=old_key_id,
        widget_id=None,
        visitor_id=None,
        assistant_id=TEST_UUID,
        group_chat_id=None,
    )
    service.session_repo.get_ownership.return_value = started_with_the_old_key
    service.user = _service_key_user(
        key_id=new_key_id, service_principal_id=principal_id
    )

    assert await service.get_session_ownership(TEST_UUID) == started_with_the_old_key


async def test_a_conversation_whose_key_was_removed_still_belongs_to_its_principal(
    service: SessionService,
):
    principal_id = uuid4()
    key_removed = SessionOwnership(
        user_id=None,
        service_principal_id=principal_id,
        api_key_id=None,
        widget_id=None,
        visitor_id=None,
        assistant_id=TEST_UUID,
        group_chat_id=None,
    )
    service.session_repo.get_ownership.return_value = key_removed
    service.user = _service_key_user(key_id=uuid4(), service_principal_id=principal_id)

    assert await service.get_session_ownership(TEST_UUID) == key_removed


async def test_a_new_service_key_conversation_names_its_principal_and_its_key(
    service: SessionService,
):
    key_id, principal_id = uuid4(), uuid4()
    service.user = _service_key_user(key_id=key_id, service_principal_id=principal_id)

    principal = service._principal_columns()

    assert principal.service_principal_id == principal_id
    assert principal.api_key_id == key_id
    assert principal.user_id is None
    assert principal.widget_id is None


async def test_a_service_key_without_a_principal_owns_no_conversation(
    service: SessionService,
):
    service.user = _service_key_user(key_id=uuid4(), service_principal_id=None)

    with pytest.raises(UnauthorizedException):
        service._principal_columns()


async def test_the_ownership_read_refuses_as_the_full_read(service: SessionService):
    owned = SessionOwnership(
        user_id=TEST_USER.id,
        api_key_id=None,
        widget_id=None,
        visitor_id=None,
        assistant_id=TEST_UUID,
        group_chat_id=None,
    )
    service.session_repo.get_ownership.return_value = owned

    with pytest.raises(NotFoundException, match="belongs to another assistant"):
        await service.get_session_ownership(TEST_UUID, assistant_id=uuid4())

    service.session_repo.get_ownership.return_value = owned._replace(
        assistant_id=None, group_chat_id=uuid4()
    )
    with pytest.raises(BadRequestException, match="group chat session"):
        await service.get_session_ownership(TEST_UUID, assistant_id=TEST_UUID)
    with pytest.raises(NotFoundException, match="belongs to another group chat"):
        await service.get_session_ownership(TEST_UUID, group_chat_id=uuid4())


async def test_question_placeholder_persists_selected_skill_revision(
    service: SessionService,
    monkeypatch: pytest.MonkeyPatch,
):
    reference = SkillExecutionReference(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        revision_number=2,
        content_digest="a" * 64,
        position=0,
    )
    activation = SkillActivationEvidenceV1(
        effective_mode=SkillTurnEffectiveMode.EAGER,
        available=(),
        blocked=(),
        initially_active=(),
        selected_model_id=uuid4(),
        selected_model_route="gpt-4o",
        skill_context_tokens=0,
        skill_context_token_limit=12_800,
        token_count_source="litellm",
    )
    question_id = uuid4()
    fresh_session = MagicMock()
    fresh_question_repo = AsyncMock()
    fresh_question_repo.add.return_value = MagicMock(id=question_id)

    @asynccontextmanager
    async def _fresh_session_scope():
        yield fresh_session

    @asynccontextmanager
    async def _begin():
        yield

    fresh_session.begin.return_value = _begin()
    monkeypatch.setattr(
        session_service_module.sessionmanager,
        "session",
        _fresh_session_scope,
    )
    question_repo_factory = MagicMock(return_value=fresh_question_repo)
    monkeypatch.setattr(
        session_service_module,
        "QuestionRepository",
        question_repo_factory,
    )
    session = SessionInDB(
        user_id=TEST_USER.id,
        name="test_session",
        id=TEST_UUID,
    )

    result, _created_at = await service.create_question_placeholder(
        question="Question",
        session=session,
        skill_provenance=(reference,),
        skill_activation=activation,
    )

    question_repo_factory.assert_called_once_with(
        fresh_session, None, include_user_uploads=True
    )
    question_add = fresh_question_repo.add.await_args.args[0]
    assert question_add.skill_provenance == [reference]
    assert question_add.skill_activation == activation
    assert result == question_id


async def test_message_partner_hides_whether_a_foreign_message_exists(
    service: SessionService,
):
    service.session_repo.get_owned_message_partner.return_value = None

    with pytest.raises(NotFoundException, match="Message not found"):
        await service.get_message_partner(session_id=uuid4(), message_id=uuid4())


async def test_message_partner_is_resolved_for_the_request_principal(
    service: SessionService,
):
    session_id, message_id = uuid4(), uuid4()
    partner = OwnedChatPartner(assistant_id=uuid4(), group_chat_id=None)
    service.session_repo.get_owned_message_partner.return_value = partner

    resolved = await service.get_message_partner(
        session_id=session_id, message_id=message_id
    )

    assert resolved == partner
    service.session_repo.get_owned_message_partner.assert_awaited_once_with(
        session_id=session_id,
        message_id=message_id,
        tenant_id=TEST_USER.tenant_id,
        user_id=TEST_USER.id,
        service_principal_id=None,
    )


async def test_set_message_feedback_records_who_rated(service: SessionService):
    session_id, message_id = uuid4(), uuid4()
    feedback = MessageFeedback(value=1, text="Tydligt")
    service.session_repo.set_message_feedback.return_value = feedback

    stored = await service.set_message_feedback(
        session_id=session_id, message_id=message_id, feedback=feedback
    )

    assert stored == feedback
    service.session_repo.set_message_feedback.assert_awaited_once_with(
        session_id=session_id,
        message_id=message_id,
        tenant_id=TEST_USER.tenant_id,
        user_id=TEST_USER.id,
        service_principal_id=None,
        api_key_id=None,
        feedback=feedback,
    )
    # The conversation-level rating is a separate record and stays untouched.
    service.session_repo.add_feedback.assert_not_awaited()


async def test_set_message_feedback_on_a_foreign_message_is_not_found(
    service: SessionService,
):
    service.session_repo.set_message_feedback.return_value = None

    with pytest.raises(NotFoundException, match="Message not found"):
        await service.set_message_feedback(
            session_id=uuid4(),
            message_id=uuid4(),
            feedback=MessageFeedback(value=-1),
        )


async def test_clear_message_feedback_is_scoped_to_the_principal(
    service: SessionService,
):
    session_id, message_id = uuid4(), uuid4()

    await service.clear_message_feedback(session_id=session_id, message_id=message_id)

    service.session_repo.delete_message_feedback.assert_awaited_once_with(
        session_id=session_id,
        message_id=message_id,
        tenant_id=TEST_USER.tenant_id,
        user_id=TEST_USER.id,
        service_principal_id=None,
    )
