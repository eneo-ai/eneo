from datetime import date, datetime, timezone
from unittest.mock import ANY, AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from eneo.actors import SpaceActor
from eneo.ai_models.completion_models.completion_model import (
    CompletionModel,
)
from eneo.analysis import analysis_service as service_module
from eneo.analysis.analysis import (
    AnalysisJobStatus,
    AnalysisProcessingMode,
    MessageFeedbackCounts,
)
from eneo.analysis.analysis_job import AnalysisJob
from eneo.analysis.analysis_job_manager import AnalysisJobManager
from eneo.analysis.analysis_router import get_conversation_insight_job
from eneo.analysis.analysis_service import (
    ASYNC_AUTO_QUESTION_THRESHOLD,
    NO_QUESTIONS_ANSWER,
    AnalysisService,
)
from eneo.data_retention.derivations import DerivedSourceRemovedError
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.questions.questions_repo import QuestionSessionPartner
from eneo.roles.permissions import Permission
from eneo.sessions.sessions_repo import SessionOwnership
from tests.fixtures import TEST_UUID
from tests.log_capture import chained_error, emitted, logged_errors


def _make_completion_model() -> CompletionModel:
    """Create a minimal valid CompletionModel for tests."""
    return CompletionModel(
        id=uuid4(),
        name="test-model",
        nickname="test",
        family="openai",
        max_input_tokens=128000,
        max_output_tokens=4096,
        is_deprecated=False,
        stability="stable",
        hosting="usa",
        vision=False,
        reasoning=False,
    )


@pytest.fixture(name="user")
def user():
    return MagicMock(tenant_id=TEST_UUID)


@pytest.fixture(name="mock_actor")
def mock_actor():
    actor = MagicMock(spec=SpaceActor)
    actor.can_access_insight_assistant.return_value = True
    actor.can_access_insight_group_chat.return_value = True
    return actor


@pytest.fixture(name="mock_space_service")
def mock_space_service(mock_actor):
    """Create a properly configured mock space service."""
    service = AsyncMock()

    # Configure actor manager
    service.actor_manager = MagicMock()
    service.actor_manager.get_space_actor_from_space.return_value = mock_actor

    # Configure space
    mock_space = MagicMock()
    service.get_space_by_assistant.return_value = mock_space
    service.get_space_by_group_chat.return_value = mock_space
    service.get_space.return_value = mock_space

    return service


@pytest.fixture(name="service")
def analysis_service(user, mock_space_service):
    """Create the analysis service with proper mocks."""
    assistant_service = AsyncMock()
    repo = AsyncMock()
    repo.get_assistant_question_texts_since.return_value = []
    repo.get_group_chat_question_texts_since.return_value = []
    repo.count_assistant_questions_since.return_value = 0
    repo.count_group_chat_questions_since.return_value = 0
    repo.get_message_feedback_counts.return_value = MessageFeedbackCounts(
        positive=0, negative=0
    )

    # Configure assistant for insight checks
    mock_assistant = AsyncMock()
    mock_assistant.insight_enabled = True

    # Configure group_chat_service
    group_chat_service = AsyncMock()
    mock_group_chat = MagicMock()
    mock_group_chat.insight_enabled = True
    group_chat_service.get_group_chat.return_value = (mock_group_chat, MagicMock())

    # Configure assistant_service
    assistant_service.get_assistant.return_value = (mock_assistant, MagicMock())

    return AnalysisService(
        user=user,
        repo=repo,
        assistant_service=assistant_service,
        question_repo=AsyncMock(),
        session_repo=AsyncMock(),
        space_service=mock_space_service,
        session_service=AsyncMock(),
        group_chat_service=group_chat_service,
        completion_service=AsyncMock(),
    )


@pytest.mark.parametrize("target", ["assistant", "group_chat"])
@pytest.mark.parametrize("has_access", [True, False])
@pytest.mark.parametrize("removed_copy", [True, False])
async def test_unreadable_insight_session_is_explained_only_after_authorization(
    service: AnalysisService,
    mock_actor: SpaceActor,
    target: str,
    has_access: bool,
    removed_copy: bool,
):
    target_id = uuid4()
    service.session_repo.get_ownership.return_value = SessionOwnership(
        user_id=TEST_UUID,
        api_key_id=None,
        widget_id=None,
        visitor_id=None,
        assistant_id=target_id if target == "assistant" else None,
        group_chat_id=target_id if target == "group_chat" else None,
    )
    service.session_repo.get.return_value = None
    service.session_repo.is_removed_copy.return_value = removed_copy
    mock_actor.can_access_insight_assistant.return_value = has_access
    mock_actor.can_access_insight_group_chat.return_value = has_access

    expected_error = (
        UnauthorizedException
        if not has_access
        else DerivedSourceRemovedError
        if removed_copy
        else NotFoundException
    )
    with pytest.raises(expected_error):
        await service.get_insight_session(uuid4())


async def test_draft_tests_are_excluded_from_insight_session_reads(
    service: AnalysisService,
):
    service.session_repo.get_ownership.return_value = SessionOwnership(
        TEST_UUID, None, None, None, uuid4(), None, test_draft_specialists=True
    )
    with pytest.raises(NotFoundException):
        await service.get_insight_session(uuid4())
    service.session_repo.get.assert_not_awaited()


@pytest.mark.parametrize("target", ["assistant", "group_chat"])
async def test_insight_job_poll_rechecks_access_after_revocation(
    service: AnalysisService,
    mock_actor: SpaceActor,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
):
    target_id = uuid4()
    job_id = uuid4()
    now = datetime.now(timezone.utc)
    job = AnalysisJob(
        job_id=job_id,
        tenant_id=TEST_UUID,
        status=AnalysisJobStatus.COMPLETED,
        question="What happened?",
        assistant_id=target_id if target == "assistant" else None,
        group_chat_id=target_id if target == "group_chat" else None,
        answer="Private insight answer",
        created_at=now,
        updated_at=now,
    )
    get_job = AsyncMock(return_value=job)
    monkeypatch.setattr(AnalysisJobManager, "get_job", get_job)
    container = MagicMock()
    container.user.return_value = service.user
    container.analysis_service.return_value = service

    response = await get_conversation_insight_job(job_id=job_id, container=container)
    assert response.answer == "Private insight answer"
    get_job.assert_awaited_with(tenant_id=TEST_UUID, job_id=job_id)

    if target == "assistant":
        mock_actor.can_access_insight_assistant.return_value = False
    else:
        mock_actor.can_access_insight_group_chat.return_value = False

    with pytest.raises(UnauthorizedException):
        await get_conversation_insight_job(job_id=job_id, container=container)


@pytest.mark.parametrize("invalid_target", ["missing", "ambiguous", "other_tenant"])
async def test_insight_job_poll_rejects_invalid_persisted_access_target(
    service: AnalysisService,
    mock_actor: SpaceActor,
    invalid_target: str,
):
    now = datetime.now(timezone.utc)
    job = AnalysisJob(
        job_id=uuid4(),
        tenant_id=uuid4() if invalid_target == "other_tenant" else TEST_UUID,
        status=AnalysisJobStatus.COMPLETED,
        question="What happened?",
        assistant_id=None if invalid_target == "missing" else uuid4(),
        group_chat_id=uuid4() if invalid_target == "ambiguous" else None,
        answer="Private insight answer",
        created_at=now,
        updated_at=now,
    )

    with pytest.raises(NotFoundException, match="Insights analysis job not found"):
        await service.authorize_insight_job(job)

    mock_actor.can_access_insight_assistant.assert_not_called()
    mock_actor.can_access_insight_group_chat.assert_not_called()


async def test_get_message_for_insights_authorizes_assistant_before_hydration(
    service: AnalysisService,
    mock_actor,
):
    message_id = uuid4()
    assistant_id = uuid4()
    question = MagicMock()
    service.user.permissions = [Permission.INSIGHTS]
    service.question_repo.get_session_partner.return_value = QuestionSessionPartner(
        assistant_id=assistant_id,
        group_chat_id=None,
    )
    service.question_repo.get_for_tenant.return_value = question

    result = await service.get_message_for_insights(message_id=message_id)

    assert result is question
    mock_actor.can_access_insight_assistant.assert_called_once()
    service.question_repo.get_for_tenant.assert_awaited_once_with(
        id=message_id,
        tenant_id=service.user.tenant_id,
    )


async def test_get_message_for_insights_authorizes_group_chat_before_hydration(
    service: AnalysisService,
    mock_actor,
):
    message_id = uuid4()
    group_chat_id = uuid4()
    question = MagicMock()
    service.user.permissions = [Permission.INSIGHTS]
    service.question_repo.get_session_partner.return_value = QuestionSessionPartner(
        assistant_id=None,
        group_chat_id=group_chat_id,
    )
    service.question_repo.get_for_tenant.return_value = question

    result = await service.get_message_for_insights(message_id=message_id)

    assert result is question
    mock_actor.can_access_insight_group_chat.assert_called_once()
    service.question_repo.get_for_tenant.assert_awaited_once_with(
        id=message_id,
        tenant_id=service.user.tenant_id,
    )


@pytest.mark.parametrize(
    "partner",
    [
        None,
        QuestionSessionPartner(assistant_id=None, group_chat_id=None),
        QuestionSessionPartner(assistant_id=uuid4(), group_chat_id=uuid4()),
    ],
)
async def test_get_message_for_insights_hides_missing_or_malformed_session(
    service: AnalysisService,
    partner: QuestionSessionPartner | None,
):
    service.user.permissions = [Permission.INSIGHTS]
    service.question_repo.get_session_partner.return_value = partner

    with pytest.raises(NotFoundException, match="Message not found"):
        await service.get_message_for_insights(message_id=uuid4())

    service.question_repo.get_for_tenant.assert_not_awaited()


async def test_get_message_for_insights_hides_denied_actor_before_hydration(
    service: AnalysisService,
    mock_actor,
):
    service.user.permissions = [Permission.INSIGHTS]
    service.question_repo.get_session_partner.return_value = QuestionSessionPartner(
        assistant_id=uuid4(),
        group_chat_id=None,
    )
    mock_actor.can_access_insight_assistant.return_value = False

    with pytest.raises(NotFoundException, match="Message not found"):
        await service.get_message_for_insights(message_id=uuid4())

    service.question_repo.get_for_tenant.assert_not_awaited()


async def test_get_message_for_insights_requires_permission_before_projection(
    service: AnalysisService,
):
    service.user.permissions = []

    with pytest.raises(UnauthorizedException):
        await service.get_message_for_insights(message_id=uuid4())

    service.question_repo.get_session_partner.assert_not_awaited()
    service.question_repo.get_for_tenant.assert_not_awaited()


async def test_ask_question_not_in_space(service: AnalysisService):
    service.assistant_service.get_assistant.return_value = (
        AsyncMock(
            space_id=None, user=service.user, completion_model=_make_completion_model()
        ),
        MagicMock(),
    )

    from_date = date.today()
    to_date = from_date
    await service.ask_question_on_questions(
        question="Test",
        stream=False,
        assistant_id=uuid4(),
        from_date=from_date,
        to_date=to_date,
    )


async def test_ask_question_personal_space_no_access(service: AnalysisService):
    service.space_service.get_space.return_value = MagicMock(user_id=uuid4())
    service.assistant_service.get_assistant.return_value = (
        MagicMock(space_id=uuid4(), user=service.user),
        MagicMock(),
    )
    with pytest.raises(UnauthorizedException):
        from_date = date.today()
        to_date = from_date
        await service.ask_question_on_questions(
            question="Test",
            stream=False,
            assistant_id=uuid4(),
            from_date=from_date,
            to_date=to_date,
        )


async def test_ask_question_personal_space_with_access(service: AnalysisService):
    user = MagicMock(tenant_id=TEST_UUID, permissions=[Permission.INSIGHTS])

    service.space_service.get_space.return_value = MagicMock(user_id=uuid4())
    service.user = user
    service.assistant_service.get_assistant.return_value = (
        AsyncMock(
            space_id=uuid4(),
            user=service.user,
            completion_model=_make_completion_model(),
        ),
        MagicMock(),
    )

    from_date = date.today()
    to_date = from_date
    await service.ask_question_on_questions(
        question="Test",
        stream=False,
        assistant_id=uuid4(),
        from_date=from_date,
        to_date=to_date,
    )
    service.space_service.actor_manager.get_space_actor_from_space.assert_not_called()


@pytest.mark.parametrize(
    ("method_name", "repository_method", "extra_arguments"),
    [
        ("get_questions_since", "get_assistant_sessions_since", {}),
        (
            "get_assistant_feedback_counts",
            "get_message_feedback_counts",
            {"include_followups": False},
        ),
        (
            "get_assistant_question_history_page",
            "get_assistant_question_history_page",
            {"include_followups": False, "limit": 20},
        ),
        (
            "ask_question_on_questions",
            "get_assistant_question_texts_since",
            {"question": "What was asked?", "stream": False},
        ),
    ],
)
async def test_shared_assistant_question_access_is_checked_before_query(
    service: AnalysisService,
    mock_actor: SpaceActor,
    method_name: str,
    repository_method: str,
    extra_arguments: dict[str, object],
):
    assistant_id = uuid4()
    space_id = uuid4()
    assistant = MagicMock(id=assistant_id, space_id=space_id)
    space = MagicMock()
    space.is_personal.return_value = False
    space.get_assistant.return_value = assistant
    service.assistant_service.get_assistant.return_value = (assistant, [])
    service.space_service.get_space.return_value = space
    mock_actor.can_access_insight_assistant.return_value = False

    with pytest.raises(UnauthorizedException, match="Insights are not enabled"):
        await getattr(service, method_name)(
            assistant_id=assistant_id,
            from_date=datetime(2026, 2, 1),
            to_date=datetime(2026, 2, 11),
            **extra_arguments,
        )

    service.space_service.get_space.assert_awaited_once_with(space_id)
    space.get_assistant.assert_called_once_with(assistant_id=assistant_id)
    mock_actor.can_access_insight_assistant.assert_called_once_with(assistant=assistant)
    getattr(service.repo, repository_method).assert_not_awaited()


async def test_shared_assistant_question_access_allows_insight_reader(
    service: AnalysisService,
    mock_actor: SpaceActor,
):
    assistant_id = uuid4()
    assistant = MagicMock(id=assistant_id, space_id=uuid4())
    space = MagicMock()
    space.is_personal.return_value = False
    space.get_assistant.return_value = assistant
    service.assistant_service.get_assistant.return_value = (assistant, [])
    service.space_service.get_space.return_value = space
    service.repo.get_assistant_sessions_since.return_value = []
    mock_actor.can_access_insight_assistant.return_value = True

    questions = await service.get_questions_since(
        assistant_id=assistant_id,
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
    )

    assert questions == []
    mock_actor.can_access_insight_assistant.assert_called_once_with(assistant=assistant)
    service.repo.get_assistant_sessions_since.assert_awaited_once()


async def test_get_questions_since_passes_tenant_id(service: AnalysisService):
    assistant_id = uuid4()
    from_date = date.today()
    to_date = from_date

    service.assistant_service.get_assistant.return_value = (
        AsyncMock(space_id=None, user=service.user),
        MagicMock(),
    )
    service.repo.get_assistant_sessions_since = AsyncMock(return_value=[])

    await service.get_questions_since(
        assistant_id=assistant_id,
        from_date=from_date,
        to_date=to_date,
    )

    service.repo.get_assistant_sessions_since.assert_awaited_once_with(
        assistant_id=assistant_id,
        from_date=from_date,
        to_date=to_date,
        tenant_id=service.user.tenant_id,
    )


async def test_get_questions_from_group_chat_passes_tenant_id(
    service: AnalysisService,
):
    group_chat_id = uuid4()
    from_date = date.today()
    to_date = from_date

    service.repo.get_group_chat_sessions_since = AsyncMock(return_value=[])

    await service.get_questions_from_group_chat(
        group_chat_id=group_chat_id,
        from_date=from_date,
        to_date=to_date,
    )

    service.repo.get_group_chat_sessions_since.assert_awaited_once_with(
        group_chat_id=group_chat_id,
        from_date=from_date,
        to_date=to_date,
        tenant_id=service.user.tenant_id,
    )


async def test_get_conversation_stats_no_id(service: AnalysisService):
    """Test that an exception is raised when neither assistant_id nor group_chat_id is provided."""
    user = MagicMock(tenant_id=TEST_UUID, permissions=[Permission.INSIGHTS])
    service.user = user

    with pytest.raises(BadRequestException):
        await service.get_conversation_stats(
            assistant_id=None,
            group_chat_id=None,
        )


async def test_get_conversation_stats_both_ids(service: AnalysisService):
    """Test that an exception is raised when both assistant_id and group_chat_id are provided."""
    user = MagicMock(tenant_id=TEST_UUID, permissions=[Permission.INSIGHTS])
    service.user = user

    with pytest.raises(BadRequestException):
        await service.get_conversation_stats(
            assistant_id=uuid4(),
            group_chat_id=uuid4(),
        )


async def test_get_conversation_stats_assistant(service: AnalysisService):
    """Test getting conversation stats for an assistant."""
    user = MagicMock(tenant_id=TEST_UUID, permissions=[Permission.INSIGHTS])
    service.user = user

    assistant_id = uuid4()

    # Mock assistant service response
    service.assistant_service.get_assistant.return_value = (
        AsyncMock(space_id=None, user=service.user),
        MagicMock(),
    )

    # Mock repository response - now using optimized count method
    service.repo.get_assistant_conversation_counts.return_value = (2, 3)
    service.repo.get_message_feedback_counts.return_value = MessageFeedbackCounts(
        positive=5, negative=1
    )

    # Call the service method
    result = await service.get_conversation_stats(
        assistant_id=assistant_id,
    )

    # Verify results
    assert result.total_conversations == 2
    assert result.total_questions == 3
    assert result.feedback == MessageFeedbackCounts(positive=5, negative=1)
    service.repo.get_assistant_conversation_counts.assert_called_once_with(
        assistant_id=assistant_id,
        from_date=ANY,
        to_date=ANY,
        tenant_id=service.user.tenant_id,
    )
    # Every answer in the window counts, follow-ups included, like the totals.
    service.repo.get_message_feedback_counts.assert_awaited_once_with(
        tenant_id=service.user.tenant_id,
        assistant_id=assistant_id,
        group_chat_id=None,
        from_date=ANY,
        to_date=ANY,
    )


async def test_get_conversation_stats_group_chat(service: AnalysisService):
    """Test getting conversation stats for a group chat."""
    user = MagicMock(tenant_id=TEST_UUID, permissions=[Permission.INSIGHTS])
    service.user = user

    group_chat_id = uuid4()

    # Mock repository response - now using optimized count method
    service.repo.get_group_chat_conversation_counts.return_value = (3, 4)
    service.repo.get_message_feedback_counts.return_value = MessageFeedbackCounts(
        positive=0, negative=2
    )

    # Call the service method
    result = await service.get_conversation_stats(
        group_chat_id=group_chat_id,
    )

    # Verify results
    assert result.total_conversations == 3
    assert result.total_questions == 4
    assert result.feedback == MessageFeedbackCounts(positive=0, negative=2)
    service.repo.get_message_feedback_counts.assert_awaited_once_with(
        tenant_id=service.user.tenant_id,
        assistant_id=None,
        group_chat_id=group_chat_id,
        from_date=ANY,
        to_date=ANY,
    )


async def test_get_assistant_question_history_page_passes_tenant_and_cursor(
    service: AnalysisService,
):
    assistant_id = uuid4()
    cursor = "2026-02-10T12:30:00+00:00|3fa85f64-5717-4562-b3fc-2c963f66afa6"
    service.assistant_service.get_assistant.return_value = (
        AsyncMock(space_id=None, user=service.user),
        MagicMock(),
    )
    row = MagicMock(
        id=uuid4(),
        question="test question",
        created_at=datetime(2026, 2, 11, 11, 0, 0),
        session_id=uuid4(),
        feedback_value=None,
        feedback_text=None,
    )
    service.repo.get_assistant_question_history_page = AsyncMock(
        return_value=([row], 123, True)
    )

    items, total_count, next_cursor = await service.get_assistant_question_history_page(
        assistant_id=assistant_id,
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
        include_followups=False,
        limit=100,
        query="foo",
        cursor=cursor,
    )

    assert total_count == 123
    assert len(items) == 1
    assert items[0].question == "test question"
    assert next_cursor is not None

    service.repo.get_assistant_question_history_page.assert_awaited_once_with(
        assistant_id=assistant_id,
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
        include_followups=False,
        tenant_id=service.user.tenant_id,
        limit=100,
        query="foo",
        cursor_created_at=datetime(2026, 2, 10, 12, 30, 0, tzinfo=timezone.utc),
        cursor_id=UUID("3fa85f64-5717-4562-b3fc-2c963f66afa6"),
    )


async def test_get_assistant_question_history_page_carries_answer_ratings(
    service: AnalysisService,
):
    service.assistant_service.get_assistant.return_value = (
        AsyncMock(space_id=None, user=service.user),
        MagicMock(),
    )
    rated = MagicMock(
        id=uuid4(),
        question="Rated",
        created_at=datetime(2026, 2, 11, 11, 0, 0),
        session_id=uuid4(),
        feedback_value=-1,
        feedback_text="Missade LOU-gränsen",
    )
    unrated = MagicMock(
        id=uuid4(),
        question="Unrated",
        created_at=datetime(2026, 2, 11, 10, 0, 0),
        session_id=uuid4(),
        feedback_value=None,
        feedback_text=None,
    )
    service.repo.get_assistant_question_history_page = AsyncMock(
        return_value=([rated, unrated], 2, False)
    )

    items, _, _ = await service.get_assistant_question_history_page(
        assistant_id=uuid4(),
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
        include_followups=True,
        limit=100,
    )

    assert items[0].feedback is not None
    assert items[0].feedback.value == -1
    assert items[0].feedback.text == "Missade LOU-gränsen"
    assert items[1].feedback is None


async def test_get_assistant_feedback_counts_checks_access_and_passes_filters(
    service: AnalysisService,
):
    assistant_id = uuid4()
    space_id = uuid4()
    service.assistant_service.get_assistant.return_value = (
        MagicMock(space_id=space_id),
        MagicMock(),
    )
    service.repo.get_message_feedback_counts.return_value = MessageFeedbackCounts(
        positive=4, negative=1
    )
    space = service.space_service.get_space.return_value
    space.is_personal.return_value = False

    counts = await service.get_assistant_feedback_counts(
        assistant_id=assistant_id,
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
        include_followups=False,
    )

    assert counts == MessageFeedbackCounts(positive=4, negative=1)
    service.assistant_service.get_assistant.assert_awaited_once_with(assistant_id)
    service.space_service.get_space.assert_awaited_once_with(space_id)
    service.repo.get_message_feedback_counts.assert_awaited_once_with(
        tenant_id=service.user.tenant_id,
        assistant_id=assistant_id,
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
        include_followups=False,
    )


@pytest.mark.parametrize(
    "permissions, allowed", [([], False), ([Permission.INSIGHTS], True)]
)
async def test_personal_assistant_feedback_requires_insights_permission(
    service: AnalysisService, permissions: list[Permission], allowed: bool
):
    service.user.permissions = permissions
    service.assistant_service.get_assistant.return_value = (
        MagicMock(space_id=uuid4()),
        [],
    )
    service.space_service.get_space.return_value.is_personal.return_value = True
    arguments = dict(
        assistant_id=uuid4(),
        from_date=datetime(2026, 2, 1),
        to_date=datetime(2026, 2, 11),
        include_followups=True,
    )
    if allowed:
        assert await service.get_assistant_feedback_counts(
            **arguments
        ) == MessageFeedbackCounts(positive=0, negative=0)
    else:
        with pytest.raises(UnauthorizedException, match="Need permission"):
            await service.get_assistant_feedback_counts(**arguments)
        service.repo.get_message_feedback_counts.assert_not_awaited()


async def test_get_assistant_feedback_counts_denied_without_assistant_access(
    service: AnalysisService,
):
    service.assistant_service.get_assistant.side_effect = UnauthorizedException(
        "no access"
    )

    with pytest.raises(UnauthorizedException):
        await service.get_assistant_feedback_counts(
            assistant_id=uuid4(),
            from_date=datetime(2026, 2, 1),
            to_date=datetime(2026, 2, 11),
            include_followups=True,
        )
    service.repo.get_message_feedback_counts.assert_not_awaited()


async def test_get_assistant_question_history_page_invalid_cursor_raises(
    service: AnalysisService,
):
    service.assistant_service.get_assistant.return_value = (
        AsyncMock(space_id=None, user=service.user),
        MagicMock(),
    )

    with pytest.raises(BadRequestException):
        await service.get_assistant_question_history_page(
            assistant_id=uuid4(),
            from_date=datetime(2026, 2, 1),
            to_date=datetime(2026, 2, 11),
            include_followups=False,
            limit=50,
            cursor="not-a-valid-cursor",
        )


async def test_get_conversation_stats_with_date_range(service: AnalysisService):
    """Test getting conversation stats with date range filters."""
    user = MagicMock(tenant_id=TEST_UUID, permissions=[Permission.INSIGHTS])
    service.user = user

    group_chat_id = uuid4()
    start_time = datetime(2023, 1, 1, 0, 0)
    end_time = datetime(2023, 1, 31, 23, 59)

    # Mock repository response - now using optimized count method
    service.repo.get_group_chat_conversation_counts.return_value = (1, 1)

    # Call the service method
    result = await service.get_conversation_stats(
        group_chat_id=group_chat_id,
        start_time=start_time,
        end_time=end_time,
    )

    # Verify results
    assert result.total_conversations == 1
    assert result.total_questions == 1
    service.repo.get_group_chat_conversation_counts.assert_called_once_with(
        group_chat_id=group_chat_id,
        from_date=start_time,
        to_date=end_time,
        tenant_id=service.user.tenant_id,
    )


async def test_get_assistant_insight_sessions_passes_tenant_id(
    service: AnalysisService,
):
    assistant_id = uuid4()
    service.session_repo.get_metadata_by_assistant = AsyncMock(return_value=([], 0))

    await service.get_assistant_insight_sessions(assistant_id=assistant_id)

    service.session_repo.get_metadata_by_assistant.assert_awaited_once_with(
        assistant_id=assistant_id,
        limit=ANY,
        cursor=ANY,
        previous=ANY,
        name_filter=ANY,
        start_date=ANY,
        end_date=ANY,
        tenant_id=service.user.tenant_id,
    )


async def test_get_group_chat_insight_sessions_passes_tenant_id(
    service: AnalysisService,
):
    group_chat_id = uuid4()
    service.session_repo.get_metadata_by_group_chat = AsyncMock(return_value=([], 0))

    await service.get_group_chat_insight_sessions(group_chat_id=group_chat_id)

    service.session_repo.get_metadata_by_group_chat.assert_awaited_once_with(
        group_chat_id=group_chat_id,
        limit=ANY,
        cursor=ANY,
        previous=ANY,
        name_filter=ANY,
        start_date=ANY,
        end_date=ANY,
        tenant_id=service.user.tenant_id,
    )


async def test_should_queue_unified_analysis_job_auto(service: AnalysisService):
    assistant_id = uuid4()
    service.repo.count_assistant_questions_since.return_value = (
        ASYNC_AUTO_QUESTION_THRESHOLD + 10
    )

    should_queue = await service.should_queue_unified_analysis_job(
        assistant_id=assistant_id,
        group_chat_id=None,
        from_date=datetime(2026, 1, 1, 0, 0),
        to_date=datetime(2026, 1, 31, 23, 59),
        mode=AnalysisProcessingMode.AUTO,
    )

    assert should_queue is True


async def test_should_queue_unified_analysis_job_sync(service: AnalysisService):
    should_queue = await service.should_queue_unified_analysis_job(
        assistant_id=uuid4(),
        group_chat_id=None,
        from_date=datetime(2026, 1, 1, 0, 0),
        to_date=datetime(2026, 1, 31, 23, 59),
        mode=AnalysisProcessingMode.SYNC,
    )

    assert should_queue is False


async def test_no_data_short_circuit_non_stream(service: AnalysisService):
    """When no questions exist, returns NO_QUESTIONS_ANSWER without calling the model."""
    assistant_id = uuid4()
    mock_assistant = AsyncMock(space_id=None, user=service.user)
    mock_assistant.completion_model = _make_completion_model()
    mock_assistant.get_response = AsyncMock()
    service.assistant_service.get_assistant.return_value = (mock_assistant, MagicMock())
    service.repo.get_assistant_question_texts_since.return_value = []

    response = await service.ask_question_on_questions(
        question="What are the trends?",
        stream=False,
        assistant_id=assistant_id,
        from_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        to_date=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )

    assert response.completion.text == NO_QUESTIONS_ANSWER
    assert response.total_token_count == 0
    mock_assistant.get_response.assert_not_awaited()


async def test_no_data_short_circuit_stream(service: AnalysisService):
    """When no questions exist and stream=True, yields one Completion then stops."""
    assistant_id = uuid4()
    mock_assistant = AsyncMock(space_id=None, user=service.user)
    mock_assistant.completion_model = _make_completion_model()
    mock_assistant.get_response = AsyncMock()
    service.assistant_service.get_assistant.return_value = (mock_assistant, MagicMock())
    service.repo.get_assistant_question_texts_since.return_value = []

    response = await service.ask_question_on_questions(
        question="What are the trends?",
        stream=True,
        assistant_id=assistant_id,
        from_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        to_date=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )

    chunks = [chunk async for chunk in response.completion]
    assert len(chunks) == 1
    assert chunks[0].text == NO_QUESTIONS_ANSWER
    assert chunks[0].stop is True
    mock_assistant.get_response.assert_not_awaited()


def test_deduplicate_questions():
    """Identical questions are collapsed with frequency counts, ordered by frequency."""
    result = AnalysisService._deduplicate_questions(["a", "a", "a", "b", "c", "c"])
    assert result == ["[x3] a", "[x2] c", "b"]


def test_deduplicate_questions_all_unique():
    """All unique questions are returned as-is without counts."""
    result = AnalysisService._deduplicate_questions(["x", "y", "z"])
    assert result == ["x", "y", "z"]


async def test_adaptive_budget_direct_path(service: AnalysisService):
    """Small question set takes the direct path (single LLM call)."""
    assistant_id = uuid4()
    mock_assistant = AsyncMock(space_id=None, user=service.user)
    mock_assistant.completion_model = MagicMock()
    mock_response = MagicMock()
    mock_response.completion.text = "Analysis result"
    mock_assistant.get_response = AsyncMock(return_value=mock_response)
    service.assistant_service.get_assistant.return_value = (mock_assistant, MagicMock())

    rows = [MagicMock(question=f"Question {i}") for i in range(5)]
    service.repo.get_assistant_question_texts_since.return_value = rows

    response = await service.ask_question_on_questions(
        question="Summarize",
        stream=False,
        assistant_id=assistant_id,
        from_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        to_date=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )

    assert response.completion.text == "Analysis result"
    mock_assistant.get_response.assert_awaited_once()


@pytest.mark.parametrize(
    ("from_date", "to_date", "days"),
    [
        pytest.param(
            "2026-01-01T00:00:00Z",
            "2026-01-31T00:00:00Z",
            30,
            id="until midnight",
        ),
        pytest.param(
            "2026-01-01T00:00:00Z",
            "2026-01-30T23:59:59.999999Z",
            30,
            id="until the moment before midnight",
        ),
        pytest.param(
            "2026-03-01T00:00:00+01:00",
            "2026-03-31T00:00:00+02:00",
            30,
            id="with a day of 23 hours",
        ),
        pytest.param(
            "2026-10-01T00:00:00+02:00",
            "2026-10-31T00:00:00+01:00",
            30,
            id="with a day of 25 hours",
        ),
        pytest.param(
            "2026-01-01T08:00:00Z",
            "2026-01-01T09:00:00Z",
            1,
            id="less than a day",
        ),
    ],
)
async def test_the_model_is_told_how_many_days_the_period_has(
    service: AnalysisService, from_date: str, to_date: str, days: int
):
    assistant = AsyncMock(space_id=None, user=service.user)
    service.assistant_service.get_assistant.return_value = (assistant, MagicMock())
    service.repo.get_assistant_question_texts_since.return_value = [
        MagicMock(question="Question")
    ]

    await service.ask_question_on_questions(
        question="Summarize",
        stream=False,
        assistant_id=uuid4(),
        from_date=datetime.fromisoformat(from_date),
        to_date=datetime.fromisoformat(to_date),
    )

    prompt = assistant.get_response.await_args.kwargs["prompt"]
    assert f"over the last {days} days" in prompt


async def test_chunk_partial_failure(service: AnalysisService):
    """When one chunk fails, other chunks' summaries are still returned."""
    call_count = 0

    async def mock_get_response(*, question, completion_service, prompt, stream):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise TimeoutError("chunk timed out")
        result = MagicMock()
        result.completion.text = f"Summary {call_count}"
        return result

    mock_model = AsyncMock()
    mock_model.get_response = mock_get_response

    questions = [f"Question {i}" for i in range(200)]
    summaries = await service._summarize_question_chunks(
        model=mock_model, questions=questions, days=30
    )

    assert len(summaries) >= 1
    assert all("Summary" in s for s in summaries)


async def test_a_failed_chunk_logs_the_kind_of_error_not_its_text(
    service: AnalysisService,
):
    """A provider's error can echo the questions of the chunk. Mutant: the
    failed chunk is logged with the error's message."""

    async def failing_response(*, question, completion_service, prompt, stream):
        raise chained_error()

    model = AsyncMock()
    model.get_response = failing_response

    with emitted(service_module.logger) as records:
        summaries = await service._summarize_question_chunks(
            model=model, questions=["Question"], days=30
        )

    assert summaries == []
    assert logged_errors(records), [record.getMessage() for record in records]


@pytest.mark.parametrize("allowed", [True, False])
async def test_hourly_metadata_retains_insights_permission(
    service: AnalysisService, allowed: bool
):
    service.user.permissions = [Permission.INSIGHTS] if allowed else []
    readers = [
        service.repo.get_assistant_counts_by_hour_for_tenant,
        service.repo.get_session_counts_by_hour_for_tenant,
        service.repo.get_question_counts_by_hour_for_tenant,
    ]
    for reader in readers:
        reader.return_value = []
    start = datetime(2026, 4, 10, tzinfo=timezone.utc)
    end = datetime(2026, 4, 11, tzinfo=timezone.utc)
    if allowed:
        assert await service.get_metadata_statistics_aggregated(
            start, end, time_zone="Asia/Kolkata"
        ) == ([], [], [])
    else:
        with pytest.raises(UnauthorizedException, match="Need permission"):
            await service.get_metadata_statistics_aggregated(
                start, end, time_zone="Asia/Kolkata"
            )
        for reader in readers:
            reader.assert_not_awaited()
