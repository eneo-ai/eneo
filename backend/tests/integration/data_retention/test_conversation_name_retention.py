"""A conversation's name and feedback text are removed on their own time.

A name is the first question, a title made from the turns or one the user set,
and feedback text can quote the turns. Each keeps the time it was last
written; once that time is older than the conversation's period, conversation
history replaces the name with an empty one and removes the feedback text,
whether or not the conversation's questions are still there.
"""

from __future__ import annotations

import itertools
from datetime import datetime, time, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.data_retention.application.conversation_history_retention_task import (
    CONVERSATION_HISTORY_TASK,
    ConversationHistoryRetentionTask,
)
from eneo.data_retention.application.conversation_retention import (
    conversation_page_allocation,
)
from eneo.data_retention.application.retention_health import (
    RetentionHealthStatus,
    load_retention_health,
)
from eneo.data_retention.domain.retention import RetentionOverdue
from eneo.data_retention.infrastructure.conversation_name_repo import (
    ConversationNameRepository,
)
from eneo.data_retention.infrastructure.retention_job_run_repo import (
    RetentionJobRunRepository,
)
from eneo.database.database import sessionmanager
from eneo.database.tables.app_table import AppRuns, Apps
from eneo.database.tables.assistant_table import Assistants, AssistantSpecialists
from eneo.database.tables.audit_log_table import AuditLog
from eneo.database.tables.group_chats_table import (
    GroupChatsAssistantsMapping,
    GroupChatsTable,
)
from eneo.database.tables.questions_table import Questions
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.widgets_table import Widgets
from eneo.main.config import get_settings
from eneo.main.retention_tasks import retention_task_registrations
from eneo.sessions.session import SessionFeedback, SessionUpdate
from eneo.sessions.sessions_repo import SessionRepository
from eneo.widgets.domain.widget import generate_public_id
from tests.integration.data_retention.retention_support import run_registered_retention

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

STEP = "names_and_feedback"


def _ago(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


async def _space(
    session: AsyncSession, *, tenant_id: UUID, days: int | None = None
) -> Spaces:
    # A shared space under the organisation's: a user has one personal space.
    organisation_space = await session.scalar(
        sa.select(Spaces.id).where(
            Spaces.tenant_id == tenant_id,
            Spaces.user_id.is_(None),
            Spaces.tenant_space_id.is_(None),
        )
    )
    space = Spaces(
        name=f"Name retention space {uuid4()}",
        tenant_id=tenant_id,
        user_id=None,
        tenant_space_id=organisation_space,
        data_retention_days=days,
    )
    session.add(space)
    await session.flush()
    return space


async def _assistant(
    session: AsyncSession,
    model_id: UUID,
    *,
    space: Spaces,
    user_id: UUID,
    days: int | None,
) -> Assistants:
    assistant = Assistants(
        name=f"Name retention assistant {uuid4()}",
        user_id=user_id,
        space_id=space.id,
        completion_model_id=model_id,
        completion_model_kwargs={},
        logging_enabled=True,
        is_default=False,
        published=True,
        data_retention_days=days,
    )
    session.add(assistant)
    await session.flush()
    return assistant


async def _conversation(
    session: AsyncSession,
    *,
    user_id: UUID | None,
    created_days_ago: int,
    named_days_ago: int,
    feedback_days_ago: int | None = None,
    assistant_id: UUID | None = None,
    group_chat_id: UUID | None = None,
    widget_id: UUID | None = None,
) -> tuple[UUID, str, str]:
    name = f"Name {uuid4()}"
    feedback = f"Feedback {uuid4()}"
    created_at = _ago(created_days_ago)
    row = Sessions(
        user_id=user_id,
        widget_id=widget_id,
        visitor_id=uuid4() if widget_id is not None else None,
        assistant_id=assistant_id,
        group_chat_id=group_chat_id,
        name=name,
        name_set_at=_ago(named_days_ago),
        feedback_value=1,
        feedback_text=feedback,
        feedback_set_at=_ago(
            created_days_ago if feedback_days_ago is None else feedback_days_ago
        ),
        created_at=created_at,
        updated_at=created_at,
    )
    session.add(row)
    await session.flush()
    return row.id, name, feedback


async def _texts(
    session: AsyncSession, identifier: UUID
) -> tuple[str, int | None, str | None]:
    row = (
        await session.execute(
            sa.select(
                Sessions.name, Sessions.feedback_value, Sessions.feedback_text
            ).where(Sessions.id == identifier)
        )
    ).one()
    return row.name, row.feedback_value, row.feedback_text


async def _revision(session: AsyncSession, identifier: UUID) -> int:
    return (
        await session.execute(
            sa.select(Sessions.history_revision).where(Sessions.id == identifier)
        )
    ).scalar_one()


async def _changed_at(session: AsyncSession, identifier: UUID) -> datetime:
    return (
        await session.execute(
            sa.select(Sessions.updated_at).where(Sessions.id == identifier)
        )
    ).scalar_one()


async def _audit_text(session: AsyncSession) -> str:
    rows = (await session.scalars(sa.select(AuditLog))).all()
    return "\n".join(f"{row.description} {row.log_metadata}" for row in rows)


async def test_a_name_and_feedback_text_go_when_their_own_time_has_passed(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """Mutants: the step compares the conversation's creation instead of the
    name's own time, so a name set later goes early; a name or feedback text is
    kept past its time; the feedback vote goes with the text; the audit event
    carries the removed name."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    # A model's title written when the conversation began, past its time.
    titled, title, old_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=59,
    )
    # A name the user set later, still inside its time; feedback past its time.
    renamed, own_name, renamed_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=29,
        feedback_days_ago=31,
    )
    # A title and feedback just inside their time.
    recent, recent_title, recent_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=29,
        named_days_ago=29,
    )

    report = await run_registered_retention(retention_session)

    assert await _texts(retention_session, titled) == ("", 1, None)
    assert await _texts(retention_session, renamed) == (own_name, 1, None)
    assert await _texts(retention_session, recent) == (
        recent_title,
        1,
        recent_feedback,
    )
    assert report.counts[f"{STEP}.names_cleared"] == 1
    assert report.counts[f"{STEP}.feedback_texts_cleared"] == 2
    audited = await _audit_text(retention_session)
    for removed in (title, old_feedback, renamed_feedback):
        assert removed not in audited


async def test_a_conversation_with_both_texts_due_is_written_once(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """The step charges one write for each conversation it writes, so a
    conversation whose name and feedback text are both due is written once.
    Mutant: one statement per text writes the row twice for one charge."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    both, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=60,
    )
    await retention_session.commit()
    await retention_session.begin()
    session_writes: list[int] = []

    def count_session_writes(
        conn, cursor, statement: str, parameters, context, executemany
    ) -> None:
        if "UPDATE sessions SET" in statement:
            session_writes.append(cursor.rowcount)

    engine = retention_session.bind.sync_engine
    sa.event.listen(engine, "after_cursor_execute", count_session_writes)
    try:
        report = await run_registered_retention(retention_session)
    finally:
        sa.event.remove(engine, "after_cursor_execute", count_session_writes)

    assert await _texts(retention_session, both) == ("", 1, None)
    assert report.counts[f"{STEP}.names_cleared"] == 1
    assert report.counts[f"{STEP}.feedback_texts_cleared"] == 1
    assert session_writes == [1]


async def test_a_name_outside_any_period_or_in_a_widget_stays(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """Mutants: a conversation without a chosen period loses its name; a widget
    conversation, which widget retention owns, loses its name here."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    unchosen_space = await _space(retention_session, tenant_id=test_tenant.id)
    unchosen = await _assistant(
        retention_session,
        model_id,
        space=unchosen_space,
        user_id=admin_user.id,
        days=None,
    )
    kept, kept_name, kept_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=unchosen.id,
        created_days_ago=400,
        named_days_ago=400,
    )
    widget_space = await _space(retention_session, tenant_id=test_tenant.id)
    widget_assistant = await _assistant(
        retention_session,
        model_id,
        space=widget_space,
        user_id=admin_user.id,
        days=1,
    )
    widget = Widgets(
        public_id=generate_public_id(),
        tenant_id=test_tenant.id,
        space_id=widget_space.id,
        target_type="assistant",
        target_id=widget_assistant.id,
        name="Widget",
        privacy={"retention_days": 365},
    )
    retention_session.add(widget)
    await retention_session.flush()
    in_widget, widget_name, widget_feedback = await _conversation(
        retention_session,
        user_id=None,
        widget_id=widget.id,
        assistant_id=widget_assistant.id,
        created_days_ago=30,
        named_days_ago=30,
    )

    await run_registered_retention(retention_session)

    assert await _texts(retention_session, kept) == (kept_name, 1, kept_feedback)
    assert await _texts(retention_session, in_widget) == (
        widget_name,
        1,
        widget_feedback,
    )


async def test_a_group_chat_name_follows_its_shortest_assistant_period(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """Mutant: a group chat's name follows its space, or its longest assistant
    period, and outlives questions an assistant with a shorter period lost."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id, days=20)
    # One assistant keeps 90 days; the other has none of its own, so the
    # space's 20 days apply to its questions.
    long_kept = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=90,
    )
    space_kept = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=None,
    )
    group_chat = GroupChatsTable(
        name="Name retention group chat", space_id=space.id, user_id=admin_user.id
    )
    retention_session.add(group_chat)
    await retention_session.flush()
    for assistant in (long_kept, space_kept):
        retention_session.add(
            GroupChatsAssistantsMapping(
                group_chat_id=group_chat.id, assistant_id=assistant.id
            )
        )
    gone, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        group_chat_id=group_chat.id,
        created_days_ago=21,
        named_days_ago=21,
    )
    kept, kept_name, kept_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        group_chat_id=group_chat.id,
        created_days_ago=19,
        named_days_ago=19,
    )

    await run_registered_retention(retention_session)

    assert await _texts(retention_session, gone) == ("", 1, None)
    assert await _texts(retention_session, kept) == (kept_name, 1, kept_feedback)


@pytest.mark.parametrize(
    "metadata", [None, {"migrated_from_group_chat": "not-a-boolean"}]
)
async def test_an_assistant_name_follows_its_own_period_with_specialists(
    retention_session: AsyncSession,
    test_tenant,
    admin_user,
    completion_model_factory,
    metadata: dict[str, object] | None,
):
    """Consultations belong to the orchestrator's conversation; a specialist's
    own retention period must not replace the conversation's period."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id, days=20)
    orchestrator = await _assistant(
        retention_session, model_id, space=space, user_id=admin_user.id, days=None
    )
    orchestrator.metadata_json = metadata
    specialist = await _assistant(
        retention_session, model_id, space=space, user_id=admin_user.id, days=5
    )
    retention_session.add(
        AssistantSpecialists(assistant_id=orchestrator.id, specialist_id=specialist.id)
    )
    gone, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=orchestrator.id,
        created_days_ago=21,
        named_days_ago=21,
    )
    kept, kept_name, kept_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=orchestrator.id,
        created_days_ago=19,
        named_days_ago=19,
    )

    await run_registered_retention(retention_session)

    assert await _texts(retention_session, gone) == ("", 1, None)
    assert await _texts(retention_session, kept) == (kept_name, 1, kept_feedback)


@pytest.mark.parametrize(
    ("own_days", "member_days", "space_days", "expected_days"),
    [(None, 5, None, 5), (None, 90, 20, 90), (None, None, 20, 20), (3, 5, 20, 3)],
)
async def test_former_group_text_keeps_the_shortest_effective_member_period(
    retention_session: AsyncSession,
    test_tenant,
    admin_user,
    completion_model_factory,
    own_days: int | None,
    member_days: int | None,
    space_days: int | None,
    expected_days: int,
):
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id, days=space_days)
    migrated = await _assistant(
        retention_session, model_id, space=space, user_id=admin_user.id, days=own_days
    )
    migrated.metadata_json = {"migrated_from_group_chat": True}
    for days in (member_days, 120):
        member = await _assistant(
            retention_session, model_id, space=space, user_id=admin_user.id, days=days
        )
        retention_session.add(
            AssistantSpecialists(assistant_id=migrated.id, specialist_id=member.id)
        )
    gone, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=migrated.id,
        created_days_ago=expected_days + 1,
        named_days_ago=expected_days + 1,
    )
    kept, name, feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=migrated.id,
        created_days_ago=expected_days - 1,
        named_days_ago=expected_days - 1,
    )
    await retention_session.flush()
    now = datetime.now(timezone.utc)
    await ConversationNameRepository(retention_session, now=now).clear_due([gone, kept])
    assert await _texts(retention_session, gone) == ("", 1, None)
    assert await _texts(retention_session, kept) == (name, 1, feedback)


async def test_editing_assistant_metadata_preserves_its_migrated_retention_policy(
    client, db_container, admin_user, patch_auth_service_jwt
):
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin_user)
    headers = {"Authorization": f"Bearer {token}"}
    space = await client.post(
        "/api/v1/spaces/", headers=headers, json={"name": f"Retention-{uuid4()}"}
    )
    assert space.status_code == 201, space.text
    assistant = await client.post(
        "/api/v1/assistants/",
        headers=headers,
        json={"name": "Policy", "space_id": space.json()["id"]},
    )
    assert assistant.status_code == 200, assistant.text
    assistant_id = UUID(assistant.json()["id"])
    url = f"/api/v1/assistants/{assistant_id}/"
    marker = {"migrated_from_group_chat": True}

    attempted = await client.post(
        url, headers=headers, json={"metadata_json": {**marker, "label": "new"}}
    )
    assert attempted.status_code == 200, attempted.text
    assert attempted.json()["metadata_json"] == {"label": "new"}

    async with db_container() as container:
        await container.session().execute(
            sa.update(Assistants)
            .where(Assistants.id == assistant_id)
            .values(metadata_json=marker)
        )
    for replacement, expected in [
        ({"label": "changed"}, {**marker, "label": "changed"}),
        (None, marker),
        ({"migrated_from_group_chat": False}, marker),
    ]:
        updated = await client.post(
            url, headers=headers, json={"metadata_json": replacement}
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["metadata_json"] == expected


async def test_former_group_inherits_current_settings_without_restarting_old_text(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    migrated = await _assistant(
        retention_session, model_id, space=space, user_id=admin_user.id, days=None
    )
    migrated.metadata_json = {"migrated_from_group_chat": True}
    member = await _assistant(
        retention_session, model_id, space=space, user_id=admin_user.id, days=None
    )
    retention_session.add(
        AssistantSpecialists(assistant_id=migrated.id, specialist_id=member.id)
    )
    identifier, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=migrated.id,
        created_days_ago=60,
        named_days_ago=60,
    )
    repository = ConversationNameRepository(
        retention_session, now=datetime.now(timezone.utc)
    )
    assert await repository.count_due([identifier]) == 0
    space.data_retention_days = 30
    await retention_session.flush()
    assert await repository.count_due([identifier]) == 1
    member.data_retention_days = 90
    await retention_session.flush()
    assert await repository.count_due([identifier]) == 0
    member.data_retention_days = None
    await retention_session.flush()
    assert await repository.count_due([identifier]) == 1
    await repository.clear_due([identifier])
    assert await _texts(retention_session, identifier) == ("", 1, None)


async def test_writing_a_name_or_feedback_text_starts_its_time_again(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """Mutants: renaming (the model's title or the user's own name) keeps the
    old time; feedback with a new text keeps the old time; a vote that leaves
    the stored text in place restarts that text's time."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    renamed, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=60,
    )
    voted, voted_name, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=10,
        named_days_ago=10,
        feedback_days_ago=40,
    )
    repository = SessionRepository(retention_session, include_user_uploads=False)
    await repository.update(SessionUpdate(id=renamed, name="New name"))
    await repository.add_feedback(
        SessionFeedback(value=-1, text="New feedback"), renamed
    )
    await repository.add_feedback(
        SessionFeedback(value=-1), voted, keep_existing_text=True
    )

    await run_registered_retention(retention_session)

    assert await _texts(retention_session, renamed) == (
        "New name",
        -1,
        "New feedback",
    )
    assert await _texts(retention_session, voted) == (voted_name, -1, None)


async def test_only_a_persons_change_moves_when_a_conversation_changed(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """Mutants: the nightly run stamps a conversation when it clears its name
    or removes an old question, so history lists it under the day of the run;
    renaming a conversation no longer stamps it."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    kept, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=60,
    )
    renamed, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=10,
        named_days_ago=10,
    )
    for days in (60, 5):
        retention_session.add(
            Questions(
                question="Question",
                answer="Answer",
                num_tokens_question=1,
                num_tokens_answer=1,
                tenant_id=test_tenant.id,
                assistant_id=assistant.id,
                session_id=kept,
                created_at=_ago(days),
                updated_at=_ago(days),
            )
        )
    await retention_session.flush()
    before = await _changed_at(retention_session, kept)
    revision = await _revision(retention_session, kept)
    earlier = await _changed_at(retention_session, renamed)

    await run_registered_retention(retention_session)
    repository = SessionRepository(retention_session, include_user_uploads=False)
    await repository.update(SessionUpdate(id=renamed, name="New name"))

    assert await _revision(retention_session, kept) > revision
    assert (await _texts(retention_session, kept))[0] == ""
    assert await _changed_at(retention_session, kept) == before
    assert await _changed_at(retention_session, renamed) > earlier


async def test_a_title_made_late_from_the_turns_goes_with_their_oldest_question(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """A title can quote any turn it was made from, so it keeps the time of
    the oldest question still there, however late it is made. A name the
    user sets starts its own time."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    titled, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=31,
        named_days_ago=31,
    )
    renamed, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=31,
        named_days_ago=31,
    )
    for conversation, days in ((titled, 31), (titled, 5), (renamed, 31), (renamed, 5)):
        retention_session.add(
            Questions(
                question="Question",
                answer="Answer",
                num_tokens_question=1,
                num_tokens_answer=1,
                tenant_id=test_tenant.id,
                assistant_id=assistant.id,
                session_id=conversation,
                created_at=_ago(days),
                updated_at=_ago(days),
            )
        )
    await retention_session.flush()
    repository = SessionRepository(retention_session, include_user_uploads=False)
    await repository.update(
        SessionUpdate(id=titled, name="Title made today"),
        title_from_turns_at=await _revision(retention_session, titled),
    )
    await repository.update(SessionUpdate(id=renamed, name="Name set today"))

    await run_registered_retention(retention_session)

    assert (await _texts(retention_session, titled))[0] == ""
    assert (await _texts(retention_session, renamed))[0] == "Name set today"


async def test_a_title_made_while_a_turn_it_read_is_removed_is_not_stored(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """The model may quote any turn it was given. A turn removed while it
    runs raises the conversation's history revision, and a title made from
    the earlier revision is dropped instead of bringing the turn back."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    titled, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=31,
        named_days_ago=31,
    )
    for days in (31, 5):
        retention_session.add(
            Questions(
                question="Question",
                answer="Answer",
                num_tokens_question=1,
                num_tokens_answer=1,
                tenant_id=test_tenant.id,
                assistant_id=assistant.id,
                session_id=titled,
                created_at=_ago(days),
                updated_at=_ago(days),
            )
        )
    await retention_session.flush()
    read_at = await _revision(retention_session, titled)

    await run_registered_retention(retention_session)
    stored = await SessionRepository(
        retention_session, include_user_uploads=False
    ).update(
        SessionUpdate(id=titled, name="Title quoting the removed turn"),
        title_from_turns_at=read_at,
    )

    assert stored is None
    assert (await _texts(retention_session, titled))[0] == ""


async def test_a_held_conversation_keeps_its_name_and_is_reported(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """Mutant: the step waits for, or silently passes, a conversation another
    transaction holds, so the readback cannot see a name still due."""
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    held, held_name, held_feedback = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=60,
    )
    await retention_session.commit()
    await retention_session.begin()

    async with sessionmanager.session() as holder, holder.begin():
        await holder.execute(
            sa.select(Sessions.id).where(Sessions.id == held).with_for_update()
        )
        report = await run_registered_retention(retention_session)

    assert await _texts(retention_session, held) == (held_name, 1, held_feedback)
    assert report.blocked[f"{STEP}.root_locked"] == 1


async def test_a_held_name_or_feedback_text_past_its_time_is_reported_overdue(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """A name or feedback text still stored past its time and the overdue
    window is overdue work, like a question, so health degrades on it.

    Mutants: the overdue snapshot reads only questions and App runs; it counts
    each text instead of each conversation; its oldest deadline reads a field's
    time when that field has nothing to remove (a cleared name keeps its time);
    a read capped below what is overdue reads only the cap, or calls itself
    complete.
    """
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    # Both texts past their time; the name is the older of the two.
    both, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=60,
        named_days_ago=60,
        feedback_days_ago=45,
    )
    # A name already removed long ago keeps its time; only the feedback is due.
    feedback_only, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=90,
        named_days_ago=90,
        feedback_days_ago=40,
    )
    await retention_session.execute(
        sa.update(Sessions).where(Sessions.id == feedback_only).values(name="")
    )
    # A new question: the conversation is in use and no question is due.
    retention_session.add(
        Questions(
            question="Question",
            answer="Answer",
            num_tokens_question=1,
            num_tokens_answer=1,
            tenant_id=test_tenant.id,
            assistant_id=assistant.id,
            session_id=both,
        )
    )
    await retention_session.flush()
    name_set_at = await retention_session.scalar(
        sa.select(Sessions.name_set_at).where(Sessions.id == both)
    )
    await retention_session.commit()
    await retention_session.begin()

    async with sessionmanager.session() as holder, holder.begin():
        await holder.execute(
            sa.select(Sessions.id)
            .where(Sessions.id.in_((both, feedback_only)))
            .with_for_update()
        )
        report = await run_registered_retention(retention_session)

    assert report.blocked[f"{STEP}.root_locked"] == 2
    snapshot = await RetentionJobRunRepository(retention_session).latest_overdue(
        "conversations.history"
    )
    assert snapshot is not None
    assert snapshot.overdue == RetentionOverdue(
        count=2, complete=True, oldest_due_at=name_set_at + timedelta(days=30)
    )
    # A cap below what is overdue counts up to it and says it is incomplete.
    capped = await ConversationNameRepository(
        retention_session, now=datetime.now(timezone.utc)
    ).overdue(window=timedelta(days=1), limit=1)
    assert (capped.count, capped.complete) == (1, False)
    assert capped.oldest_due_at is not None


async def test_a_names_read_stopped_by_the_statement_timeout_is_not_healthy(
    retention_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    """The names read has no page bound; the statement timeout stops it.
    The questions and App runs it follows are kept, the snapshot says it is
    incomplete, and health does not read healthy.

    Mutant: the timeout loses the whole snapshot, so health keeps reading the
    older complete one as healthy.
    """
    jobs = RetentionJobRunRepository(retention_session)
    await run_registered_retention(retention_session)
    before = await jobs.latest_overdue(CONVERSATION_HISTORY_TASK)
    assert before is not None
    assert before.overdue == RetentionOverdue(count=0, complete=True)

    async def past_the_statement_timeout(
        self: ConversationNameRepository, *, window: timedelta, limit: int
    ) -> RetentionOverdue:
        await self.session.execute(
            sa.text("SELECT set_config('statement_timeout', '10ms', true)")
        )
        await self.session.execute(sa.text("SELECT pg_sleep(1)"))
        raise AssertionError("The statement timeout did not stop the read.")

    monkeypatch.setattr(
        ConversationNameRepository, "overdue", past_the_statement_timeout
    )
    await run_registered_retention(retention_session)

    after = await jobs.latest_overdue(CONVERSATION_HISTORY_TASK)
    assert after is not None
    assert after.observed_at > before.observed_at
    assert after.overdue.complete is False
    health = await load_retention_health(
        jobs,
        [
            task
            for task in retention_task_registrations(get_settings())
            if task.name == CONVERSATION_HISTORY_TASK
        ],
        now=datetime.now(timezone.utc),
        lease_stale_after=timedelta(hours=1),
    )
    assert health.status is not RetentionHealthStatus.HEALTHY


async def test_the_names_read_gets_only_the_cap_the_questions_left(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """The overdue row cap is shared: one overdue question and two overdue
    names under a cap of two count two, incomplete.

    Mutant: the names read gets the whole cap instead of what is left.
    """
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session,
        model_id,
        space=space,
        user_id=admin_user.id,
        days=30,
    )
    conversations = [
        (
            await _conversation(
                retention_session,
                user_id=admin_user.id,
                assistant_id=assistant.id,
                created_days_ago=60,
                named_days_ago=60,
            )
        )[0]
        for _ in range(2)
    ]
    retention_session.add(
        Questions(
            question="Question",
            answer="Answer",
            num_tokens_question=1,
            num_tokens_answer=1,
            tenant_id=test_tenant.id,
            assistant_id=assistant.id,
            session_id=conversations[0],
            created_at=_ago(60),
            updated_at=_ago(60),
        )
    )
    await retention_session.flush()
    task = ConversationHistoryRetentionTask(
        retention_session,
        allocation=conversation_page_allocation(
            unit_rows=4,
            chunk_rows=30,
            execution_rows=1000,
            execution_files=10,
            family_rows=5,
        ),
        now=datetime.now(timezone.utc),
        overdue_window=timedelta(days=1),
        overdue_rows=2,
        overdue_owner_rows=1000,
        gather_seconds=1.0,
    )

    overdue = await task.overdue()

    assert (overdue.count, overdue.complete) == (2, False)


async def test_names_and_feedback_are_cleared_under_a_standing_backlog(
    retention_session: AsyncSession, test_tenant, admin_user, completion_model_factory
):
    """A backlog of due questions and App runs outlasts the time budget of
    every execution, so the step that goes first spends it. Over consecutive
    dates names and feedback texts still get cleared, and both streams still
    make progress.

    Mutant: the names step always runs after the two streams.
    """
    model_id = (await completion_model_factory(retention_session, "gpt-4")).id
    space = await _space(retention_session, tenant_id=test_tenant.id)
    assistant = await _assistant(
        retention_session, model_id, space=space, user_id=admin_user.id, days=30
    )
    app = Apps(
        name=f"Name retention app {uuid4()}",
        tenant_id=test_tenant.id,
        user_id=admin_user.id,
        space_id=space.id,
        completion_model_id=model_id,
        completion_model_kwargs={},
        data_retention_days=30,
        published=False,
    )
    retention_session.add(app)
    await retention_session.flush()
    named, _, _ = await _conversation(
        retention_session,
        user_id=admin_user.id,
        assistant_id=assistant.id,
        created_days_ago=61,
        named_days_ago=61,
    )
    backlog = 8
    for _ in range(backlog):
        chat = Sessions(
            user_id=admin_user.id,
            assistant_id=assistant.id,
            name="Backlog",
            name_set_at=datetime.now(timezone.utc),
            created_at=_ago(60),
            updated_at=_ago(60),
        )
        retention_session.add(chat)
        await retention_session.flush()
        retention_session.add_all(
            [
                Questions(
                    question="Question",
                    answer="Answer",
                    num_tokens_question=1,
                    num_tokens_answer=1,
                    tenant_id=test_tenant.id,
                    assistant_id=assistant.id,
                    session_id=chat.id,
                    created_at=_ago(60),
                    updated_at=_ago(60),
                ),
                AppRuns(
                    tenant_id=test_tenant.id,
                    app_id=app.id,
                    user_id=admin_user.id,
                    completion_model_id=model_id,
                    input_text="Input",
                    output_text="Output",
                    created_at=_ago(60),
                    updated_at=_ago(60),
                ),
            ]
        )
    await retention_session.flush()
    # Each chunk spends one second of three: two chunks per execution.
    settings = get_settings().model_copy(update={"retention_max_seconds_per_run": 3})
    day = datetime.now(timezone.utc).date() + timedelta(days=1)

    async def left() -> tuple[str, int, int]:
        name = (await _texts(retention_session, named))[0]
        questions = await retention_session.scalar(
            sa.select(sa.func.count())
            .select_from(Questions)
            .where(Questions.assistant_id == assistant.id)
        )
        app_runs = await retention_session.scalar(
            sa.select(sa.func.count())
            .select_from(AppRuns)
            .where(AppRuns.app_id == app.id)
        )
        return name, int(questions or 0), int(app_runs or 0)

    seen: list[tuple[str, int, int]] = []
    for offset in range(3):
        report = await run_registered_retention(
            retention_session,
            settings=settings,
            now=datetime.combine(
                day + timedelta(days=offset), time(12), tzinfo=timezone.utc
            ),
            clock=itertools.count().__next__,
        )
        # Saturated: the budget ran out before some step was reached.
        assert None in report.steps.values(), report.steps
        seen.append(await left())

    name, questions, app_runs = seen[-1]
    assert name == "", seen
    assert (await _texts(retention_session, named))[2] is None
    assert questions < backlog and app_runs < backlog, seen
