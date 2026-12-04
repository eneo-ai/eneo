from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from eneo.questions.answer_content import (
    PARTS_FORMAT,
    AnswerCitation,
    AnswerText,
    AnswerWriter,
)
from eneo.questions.question import (
    McpToolReferencePublic,
    Message,
    MessageFeedback,
    Question,
    ToolCallInfo,
)
from eneo.questions.question_protocol import to_question_public
from eneo.sessions.session import SessionInDB, SessionMetadataPublic
from eneo.sessions.session_protocol import (
    conversation_history,
    to_session_metadata_paginated_response,
    to_session_public,
)
from eneo.skills.domain.skill import (
    SkillActivationEvidenceV1,
    SkillExecutionReference,
    SkillTurnEffectiveMode,
)


def test_no_limit():
    base_datetime = datetime.now()
    test_sessions = [
        SessionMetadataPublic(
            id=uuid4(),
            name=f"test-{i}",
            created_at=base_datetime - timedelta(days=i),
        )
        for i in range(10)
    ]
    response = to_session_metadata_paginated_response(
        sessions=test_sessions, total_count=len(test_sessions)
    )
    assert len(response.items) == len(test_sessions)


def test_pagination_forward_limit():
    base_datetime = datetime.now()
    test_sessions = [
        SessionMetadataPublic(
            id=uuid4(),
            name=f"test-{i}",
            created_at=base_datetime - timedelta(days=i),
        )
        for i in range(6)
    ]
    limit = 5
    response = to_session_metadata_paginated_response(
        sessions=test_sessions,
        limit=limit,
        total_count=len(test_sessions),
    )
    assert len(response.items) == limit
    assert response.next_cursor == test_sessions[limit].created_at
    assert response.previous_cursor is None


def test_pagination_backward_limit():
    base_datetime = datetime.now()
    test_sessions = [
        SessionMetadataPublic(
            id=uuid4(),
            name=f"test-{i}",
            created_at=base_datetime - timedelta(days=i),
        )
        for i in range(6)
    ]

    limit = 5
    response = to_session_metadata_paginated_response(
        sessions=test_sessions,
        total_count=len(test_sessions),
        limit=limit,
        previous=True,
    )
    assert len(response.items) == limit
    assert (
        response.previous_cursor == test_sessions[len(test_sessions) - limit].created_at
    )
    assert response.next_cursor is None


def test_limit_matches_session_count():
    base_datetime = datetime.now()
    test_sessions = [
        SessionMetadataPublic(
            id=uuid4(),
            name=f"test-{i}",
            created_at=base_datetime - timedelta(days=i),
        )
        for i in range(10)
    ]

    limit = len(test_sessions)
    response = to_session_metadata_paginated_response(
        sessions=test_sessions,
        total_count=len(test_sessions),
        limit=limit,
    )
    assert len(response.items) == limit
    assert response.next_cursor is None


def test_metadata_pagination_forward_limit():
    base_datetime = datetime.now()
    test_sessions = [
        SessionMetadataPublic(
            id=uuid4(),
            name=f"test-{i}",
            created_at=base_datetime - timedelta(days=i),
            updated_at=base_datetime - timedelta(days=i),
        )
        for i in range(6)
    ]
    limit = 5
    response = to_session_metadata_paginated_response(
        sessions=test_sessions,
        limit=limit,
        total_count=len(test_sessions),
    )
    assert len(response.items) == limit
    assert response.next_cursor == test_sessions[limit].created_at


def test_question_public_omits_persisted_tool_result():
    now = datetime.now(timezone.utc)
    skill_reference = SkillExecutionReference(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        revision_number=2,
        content_digest="a" * 64,
        position=0,
    )
    question = Question(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        question="Question",
        answer="Answer",
        num_tokens_question=1,
        num_tokens_answer=1,
        context_prompt_tokens=21,
        context_completion_tokens=3,
        skill_context_tokens=5,
        tenant_id=uuid4(),
        session_id=uuid4(),
        tool_calls=[
            ToolCallInfo(
                server_name="server",
                tool_name="tool",
                tool_call_id="call_1",
                result="large upstream payload",
                mcp_tool_name="server__tool",
            )
        ],
        skill_provenance=[skill_reference],
        skill_activation=SkillActivationEvidenceV1(
            effective_mode=SkillTurnEffectiveMode.EAGER,
            available=(),
            blocked=(),
            initially_active=(),
            selected_model_id=uuid4(),
            selected_model_route="gpt-4o",
            skill_context_tokens=0,
            skill_context_token_limit=12_800,
            token_count_source="litellm",
        ),
    )

    public = to_question_public(question)

    assert len(public.tool_calls) == 1
    assert public.tool_calls[0].result is None
    assert question.tool_calls is not None
    assert question.tool_calls[0].result == "large upstream payload"
    assert public.skill_provenance == [skill_reference]
    assert public.context_prompt_tokens == 21
    assert public.context_completion_tokens == 3
    assert public.skill_context_tokens == 5
    assert "skill_activation" not in public.model_dump()


def test_message_schema_documents_legacy_and_cumulative_context_usage():
    properties = Message.model_json_schema()["properties"]

    assert (
        "Cumulative prompt tokens" in properties["num_tokens_question"]["description"]
    )
    assert (
        "Null for rows saved before"
        in properties["context_prompt_tokens"]["description"]
    )
    assert "do not add it" in properties["skill_context_tokens"]["description"]


def _question(**overrides: object) -> Question:
    now = datetime.now(timezone.utc)
    values: dict[str, object] = {
        "id": uuid4(),
        "created_at": now,
        "updated_at": now,
        "question": "Question",
        "answer": "Answer",
        "num_tokens_question": 1,
        "num_tokens_answer": 1,
        "tenant_id": uuid4(),
        "session_id": uuid4(),
    }
    values.update(overrides)
    return Question.model_validate(values)


def test_conversation_payload_carries_each_answers_rating_beside_the_session_rating():
    rated = _question(feedback=MessageFeedback(value=-1, text="Fel paragraf"))
    unrated = _question()
    session = SessionInDB(
        id=uuid4(),
        name="Samtal",
        user_id=uuid4(),
        feedback_value=1,
        questions=[rated, unrated],
    )

    public = to_session_public(session)

    assert public.messages[0].feedback == MessageFeedback(value=-1, text="Fel paragraf")
    assert public.messages[1].feedback is None
    # The conversation-level rating is reported separately and unchanged.
    assert public.feedback is not None
    assert public.feedback.value == 1


def test_question_public_omits_the_rater():
    question = _question(feedback=MessageFeedback(value=1))

    dumped = to_question_public(question).model_dump()

    assert dumped["feedback"] == {"value": 1, "text": None}


def test_history_renders_wrapped_claims_using_only_saved_sources():
    ref = McpToolReferencePublic(
        id=UUID("abcde123-0000-4000-8000-000000000001"),
        uri="https://example.test/policy",
    )
    alias = str(ref.id)[:8]
    raw = f'<inref id="{alias}">Known.</inref> <inref id="ffffffff">Lost.</inref>'
    question = Question(
        id=uuid4(),
        question="Policy?",
        answer=raw,
        num_tokens_question=1,
        num_tokens_answer=1,
        session_id=uuid4(),
        tenant_id=uuid4(),
        mcp_tool_references=[ref],
    )
    restored = to_question_public(question)
    assert restored.answer == f'Known.<inref id="{alias}"/> Lost.'
    assert restored.mcp_tool_references == [ref]
    assert question.answer == raw


def test_legacy_history_never_creates_a_marker_or_rebinds_one_after_filtering():
    first = McpToolReferencePublic(
        id=UUID("aaaabbbb-0000-4000-8000-000000000001"), uri="doc:a"
    )
    second = McpToolReferencePublic(
        id=UUID("aaaabbbb-0000-4000-8000-000000000002"), uri="doc:b"
    )
    writer = AnswerWriter()
    writer.sources.knowledge(first.id, "A")
    writer.sources.knowledge(second.id, "B", alias="ccccdddd")
    writer.feed('Bilagan.<inref id="ccccdddd"/>')
    writer.finish()
    stored = writer.snapshot()
    question = _question(feedback=None)
    question.answer_parts = stored
    question.answer = writer.sources.legacy(stored)
    question.mcp_tool_references = [second]
    assert to_question_public(question).answer == question.answer == "Bilagan."
    session = SessionInDB(id=question.session_id, name="Test", questions=[question])
    assert (
        conversation_history(session, PARTS_FORMAT).messages[0].answer_content.parts
        == stored
    )

    # A formerly visible source A must never become B just because B is visible now.
    question.answer = 'Bilagan.<inref id="aaaabbbb"/>'
    question.answer_parts = [
        AnswerText(text="Bilagan."),
        AnswerCitation(source_id=first.id),
    ]
    assert to_question_public(question).answer == "Bilagan."
