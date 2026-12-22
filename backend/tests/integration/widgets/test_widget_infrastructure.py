"""Persistence contracts: real transactions, cascades and concurrent writers."""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.database import sessionmanager
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.base_class import Base
from eneo.database.tables.questions_table import Questions
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.tenant_table import Tenants
from eneo.database.tables.widgets_table import Widgets
from eneo.main.config import get_settings
from eneo.main.exceptions import BadRequestException
from eneo.questions.question import QuestionAdd
from eneo.widgets.application.visitor_token_service import VisitorTokenService
from eneo.widgets.application.visitor_user import build_visitor_user
from eneo.widgets.application.widget_limits import BudgetReservation, WidgetBudget
from eneo.widgets.application.widget_retention import purge_expired_widget_sessions
from eneo.widgets.domain.exceptions import (
    VisitorTokenInvalidError,
    VisitorTokenStaleError,
    WidgetBudgetExhaustedError,
    WidgetRevisionConflictError,
    WidgetTemplateConflictError,
)
from eneo.widgets.domain.widget import (
    Widget,
    WidgetStatus,
    WidgetUpdate,
    generate_public_id,
)
from eneo.widgets.domain.widget_template import WidgetTemplate
from eneo.widgets.infrastructure.widget_overview_repo_impl import WidgetOverviewRepoImpl
from eneo.widgets.infrastructure.widget_repo_impl import WidgetRepoImpl
from eneo.widgets.infrastructure.widget_usage_repo_impl import WidgetUsageRepoImpl
from tests.integration.fixtures.locks import wait_until_blocked
from tests.integration.flows.statement_capture_support import (
    capture_queries,
    without_copy_source_probe,
)


async def _load_widget(widget_id: str):
    async with sessionmanager.session() as session, session.begin():
        widget = await WidgetRepoImpl(session).get(UUID(widget_id))
        assert widget is not None
        return widget


async def test_history_metadata_is_scoped_to_widget_and_visitor(
    db_container, admin_user, active_widget
):
    widget = await _load_widget(active_widget["id"])
    async with db_container(user=admin_user) as container:
        other_widget = (
            await container.widget_service().create_widget(
                space_id=widget.space_id,
                target_id=widget.target_id,
                name="Another widget for the same assistant",
            )
        ).widget
        image = await container.file_service().save_image_from_bytes(
            b"\x89PNG" + b"history image" * 8,
            name="history.png",
            mimetype="image/png",
        )

    # A visitor UUID can equal a real user's UUID. Neither that coincidence,
    # another visitor nor another widget grants access to their conversations.
    owner = build_visitor_user(widget, admin_user.id, admin_user.tenant)
    other_visitor = build_visitor_user(widget, uuid4(), admin_user.tenant)
    other_widget_visitor = build_visitor_user(other_widget, owner.id, admin_user.tenant)
    conversations: list[UUID] = []
    for user, name in (
        (owner, "owned first"),
        (owner, "owned second"),
        (other_visitor, "another visitor"),
        (other_widget_visitor, "another widget"),
        (admin_user, "signed-in app conversation"),
    ):
        async with db_container(user=user) as container:
            conversation = await container.session_service().create_session(
                name=name, assistant_id=widget.target_id
            )
            conversations.append(conversation.id)
            if name == "owned first":
                await container.question_repo().add(
                    QuestionAdd(
                        question="Question content must not be listed",
                        answer="Answer content must not be listed",
                        num_tokens_question=1,
                        num_tokens_answer=1,
                        tenant_id=widget.tenant_id,
                        session_id=conversation.id,
                        assistant_id=widget.target_id,
                    ),
                    files=[image],
                )

    for user, expected_ids in (
        (owner, set(conversations[:2])),
        (other_visitor, {conversations[2]}),
        (other_widget_visitor, {conversations[3]}),
        (admin_user, {conversations[4]}),
    ):
        async with db_container(user=user) as container:
            bind = container.session().sync_session.bind
            assert bind is not None
            with capture_queries(bind) as queries:
                (
                    metadata,
                    total,
                ) = await container.session_service().get_sessions_by_assistant(
                    assistant_id=widget.target_id
                )

        assert {item.id for item in metadata} == expected_ids
        assert total == len(expected_ids)
        assert all(
            set(item.model_dump()) == {"id", "name", "created_at", "updated_at"}
            for item in metadata
        )
        assert not [
            query.sql
            for query in queries
            if any(
                table in without_copy_source_probe(query.sql)
                for table in (
                    "FROM questions",
                    "JOIN questions",
                    "FROM files",
                    "JOIN files",
                    "FROM info_blobs",
                    "JOIN info_blobs",
                )
            )
        ]


def _budget(reservation: int = 8_000) -> WidgetBudget:
    settings = get_settings().model_copy(
        update={"widget_budget_reservation_tokens": reservation}
    )
    return WidgetBudget(settings)


async def test_usage_tracks_reservations_release_and_new_budget_day(
    active_widget, client, admin_token, monkeypatch
):
    widget = await _load_widget(active_widget["id"])
    budget = _budget(widget.limits.daily_token_budget)
    tomorrow = budget.today() + timedelta(days=1)
    headers = {"Authorization": f"Bearer {admin_token}"}

    async def usage():
        response = await client.get(
            f"/api/v1/widgets/{widget.id}/usage/", headers=headers
        )
        assert response.status_code == 200, response.text
        return response.json()

    receipt = await budget.reserve(widget, preview=False)
    current = await usage()
    assert current["reserved_today"] == current["daily_token_budget"]
    assert current["budget_allows_question"] is False
    await budget.release(receipt)
    released = await usage()
    assert released["reserved_today"] == 0 and released["budget_allows_question"]
    receipt = await budget.reserve(widget, preview=False)
    monkeypatch.setattr(WidgetBudget, "today", lambda self: tomorrow)
    next_day = await usage()
    assert next_day["budget_used_today"] == 0 and next_day["budget_allows_question"]
    await budget.release(receipt)


async def test_concurrent_budget_admission_and_exactly_once_completion(active_widget):
    widget = await _load_widget(active_widget["id"])
    widget.limits.daily_token_budget = 10_000
    budget = _budget()
    results = await asyncio.gather(
        budget.reserve(widget, preview=False),
        budget.reserve(widget, preview=False),
        return_exceptions=True,
    )
    receipts = [result for result in results if isinstance(result, BudgetReservation)]
    assert len(receipts) == 1
    assert (
        sum(isinstance(result, WidgetBudgetExhaustedError) for result in results) == 1
    )
    assert await budget.used_today(widget) == 8_000

    await asyncio.gather(
        budget.settle(receipts[0], 2_000, 500), budget.settle(receipts[0], 2_000, 500)
    )
    await budget.release(receipts[0])  # a late cleanup must not refund settled use
    # Fresh service instance: no Redis state is required for recovery.
    assert await WidgetBudget().used_today(widget) == 2_500
    async with sessionmanager.session() as session, session.begin():
        days = await WidgetUsageRepoImpl(session).list_days(
            widget.id, days=1, today=budget.today()
        )
    assert days[0].questions == 1
    assert (days[0].input_tokens, days[0].output_tokens) == (2_000, 500)


async def test_concurrent_token_replacements_have_one_winner(
    db_container, active_widget
):
    """Real Redis arbitrates rotation after both callers passed their read."""
    widget = await _load_widget(active_widget["id"])
    tokens = VisitorTokenService()
    token, _ = tokens.mint(widget, uuid4())
    claims = tokens.verify(token, widget)
    async with db_container() as container:
        revocations = container.widget_token_revocations()
        await asyncio.gather(
            revocations.ensure_current(widget, claims),
            revocations.ensure_current(widget, claims),
        )
        results = await asyncio.gather(
            revocations.consume_for_rotation(widget, claims, grace_seconds=900),
            revocations.consume_for_rotation(widget, claims, grace_seconds=900),
            return_exceptions=True,
        )
    assert sum(result is None for result in results) == 1
    assert sum(isinstance(result, VisitorTokenInvalidError) for result in results) == 1


async def test_budget_admission_is_capped_by_the_tenant_policy_as_it_stands(
    active_widget,
):
    widget = await _load_widget(active_widget["id"])
    assert widget.limits.daily_token_budget == 500_000
    # Tightened after the widget was saved; nobody re-saves the widget.
    async with sessionmanager.session() as session, session.begin():
        await session.execute(
            sa.update(Tenants)
            .where(Tenants.id == widget.tenant_id)
            .values(widget_policy={"max_daily_token_budget": 10_000})
        )

    budget = _budget()
    await budget.reserve(widget, preview=False)
    with pytest.raises(WidgetBudgetExhaustedError):
        await budget.reserve(widget, preview=False)

    async with sessionmanager.session() as session, session.begin():
        served = await WidgetRepoImpl(session).get_by_public_id(widget.public_id)
        stored = await WidgetRepoImpl(session).get(widget.id)
    assert served is not None and stored is not None
    assert served.limits.daily_token_budget == 10_000
    assert stored.limits.daily_token_budget == 500_000


async def test_a_budget_below_the_reservation_still_admits_one_answer(active_widget):
    widget = await _load_widget(active_widget["id"])
    widget.limits.daily_token_budget = 5_000
    budget = _budget()

    receipt = await budget.reserve(widget, preview=False)
    assert receipt.reserved_tokens == 5_000
    with pytest.raises(WidgetBudgetExhaustedError):
        await budget.reserve(widget, preview=False)
    await budget.settle(receipt, 2_000, 400)
    # The settled answer closes the day for a budget this small.
    with pytest.raises(WidgetBudgetExhaustedError):
        await budget.reserve(widget, preview=False)
    assert await budget.used_today(widget) == 2_400


async def test_release_is_idempotent_and_old_days_do_not_charge_today(active_widget):
    widget = await _load_widget(active_widget["id"])
    budget = _budget()
    receipt = await budget.reserve(widget, preview=False)
    await asyncio.gather(budget.release(receipt), budget.release(receipt))
    await budget.settle(receipt, 5_000, 2_000)
    assert await budget.used_today(widget) == 0

    yesterday = budget.today() - timedelta(days=1)
    previous_id = uuid4()
    async with sessionmanager.session() as session, session.begin():
        assert await WidgetUsageRepoImpl(session).reserve(
            previous_id, widget.id, yesterday, tokens=8_000, limit=10_000
        )
    await budget.settle(
        BudgetReservation(previous_id, widget.id, yesterday, 8_000, preview=False),
        100,
        50,
    )
    assert await budget.used_today(widget) == 0


async def test_stale_writer_cannot_undo_pause_or_revive_tokens(active_widget):
    widget_id = UUID(active_widget["id"])
    async with sessionmanager.session() as first, sessionmanager.session() as second:
        async with first.begin():
            stale = await WidgetRepoImpl(first).get(widget_id)
            assert stale is not None
            async with second.begin():
                paused = await WidgetRepoImpl(second).get(widget_id)
                assert paused is not None
                paused.pause(by_admin=False)
                await WidgetRepoImpl(second).update(paused)
            stale.apply_update({"name": "Stale edit"})
            with pytest.raises(WidgetRevisionConflictError):
                await WidgetRepoImpl(first).update(stale)
    saved = await _load_widget(active_widget["id"])
    assert saved.status == WidgetStatus.PAUSED
    assert saved.token_generation == active_widget["token_generation"] + 1
    assert saved.name != "Stale edit"


async def _pause_via_service(db_container, widget_id: UUID) -> Widget:
    async with db_container() as container:
        return (await container.widget_service().pause_widget(widget_id)).widget


async def test_pause_revokes_tokens_minted_after_a_concurrent_rules_change(
    db_container, active_widget
):
    # A rules save commits while the pause is in flight. The pause must bump
    # the generation that save left, not write the same one back, or the
    # visitor tokens minted after the save would survive the pause and be
    # accepted again once the widget is resumed.
    widget_id = UUID(active_widget["id"])
    tokens = VisitorTokenService()
    async with db_container() as editor:
        edited = (
            await editor.widget_service().update_widget(
                widget_id,
                WidgetUpdate(
                    revision=active_widget["revision"],
                    allowed_origins=["https://www.kommun.se", "https://e.kommun.se"],
                ),
            )
        ).widget
        assert edited.token_generation == active_widget["token_generation"] + 1
        visitor_token, _ = tokens.mint(edited, uuid4())
        pause = asyncio.create_task(_pause_via_service(db_container, widget_id))
        await wait_until_blocked(editor.session(), pause)
        assert not pause.done()
    paused = await pause
    assert paused.status == WidgetStatus.PAUSED_BY_ADMIN
    assert paused.token_generation == edited.token_generation + 1

    async with db_container() as admin:
        review = (await admin.widget_service().get_widget(widget_id)).access_review
        assert review is not None
        resumed = (
            await admin.widget_service().activate_widget(
                widget_id,
                revision=paused.revision,
                access_fingerprint=review.fingerprint,
            )
        ).widget
    assert resumed.token_generation == paused.token_generation
    with pytest.raises(VisitorTokenStaleError):
        tokens.verify(visitor_token, resumed)


async def test_pause_cannot_overwrite_a_committed_archive(db_container, active_widget):
    widget_id = UUID(active_widget["id"])
    async with db_container() as admin:
        archived = (await admin.widget_service().archive_widget(widget_id)).widget
        pause = asyncio.create_task(_pause_via_service(db_container, widget_id))
        await wait_until_blocked(admin.session(), pause)
        assert not pause.done()
    # The pause sees the archive once it gets the row and refuses it.
    with pytest.raises(BadRequestException):
        await pause
    saved = await _load_widget(active_widget["id"])
    assert saved.status == WidgetStatus.ARCHIVED
    assert saved.token_generation == archived.token_generation


async def test_pause_and_archive_do_not_wait_for_a_zero_retention_stream(
    db_container, active_widget
):
    """A zero-retention answer keeps its conversation row in the request
    transaction while it streams; that row's ``widget_id`` holds ``KEY SHARE``
    on the widget until the stream ends. The kill switch must not queue
    behind it."""
    widget_id = UUID(active_widget["id"])
    async with sessionmanager.session() as stream:
        async with stream.begin():
            # What inserting ``sessions.widget_id`` takes on the widget row.
            await stream.execute(
                sa.select(Widgets.id)
                .where(Widgets.id == widget_id)
                .with_for_update(read=True, key_share=True)
            )
            paused = await asyncio.wait_for(
                _pause_via_service(db_container, widget_id), timeout=5
            )
            assert paused.status == WidgetStatus.PAUSED_BY_ADMIN
            async with db_container() as admin:
                archived = await asyncio.wait_for(
                    admin.widget_service().archive_widget(widget_id), timeout=5
                )
            assert archived.widget.status == WidgetStatus.ARCHIVED
    saved = await _load_widget(active_widget["id"])
    assert saved.status == WidgetStatus.ARCHIVED


async def test_publication_rechecks_the_draft_after_waiting_for_a_concurrent_save(
    db_container, active_widget
):
    async with db_container() as first:
        service = first.widget_template_service()
        original = await service.create_template(name="Kommunblå")
        tid = original.id
        assert tid is not None
        published = (
            await service.publish_template(
                tid, publication_fingerprint=original.publication_fingerprint([])
            )
        ).template
        widget_id = UUID(active_widget["id"])
        linked = await first.widget_service().link_template(
            widget_id, tid, revision=active_widget["revision"]
        )
        reviewed = await service.update_template(
            tid,
            {"theme": published.theme.model_copy(update={"primary_color": "#123456"})},
        )
        fingerprint = reviewed.publication_fingerprint([widget_id])

    async def publish_reviewed():
        async with db_container() as reviewer:
            return await reviewer.widget_template_service().publish_template(
                tid, publication_fingerprint=fingerprint
            )

    async with db_container() as second:
        await second.widget_template_service().update_template(
            tid,
            {"theme": reviewed.theme.model_copy(update={"primary_color": "#654321"})},
        )
        pending = asyncio.create_task(publish_reviewed())
        await wait_until_blocked(second.session(), pending)
    with pytest.raises(WidgetTemplateConflictError):
        await pending
    async with db_container() as reader:
        current = await reader.widget_template_service().get_template(tid)
        assert current.theme.primary_color == "#654321"
        assert current.published == published.published
        follower = await reader.widget_repo().get(widget_id)
        assert follower is not None and follower.revision == linked.widget.revision
        assert follower.theme == linked.widget.theme


async def test_draft_save_cannot_roll_back_a_concurrent_publication(db_container):
    async with db_container() as container:
        template = await container.widget_template_service().create_template(
            name="Kommunblå"
        )
    assert template.id is not None

    async def save_draft():
        async with db_container() as container:
            return await container.widget_template_service().update_template(
                template.id, {"description": "Färger för kommunens sajter"}
            )

    async with db_container() as publisher:
        published = (
            await publisher.widget_template_service().publish_template(
                template.id,
                publication_fingerprint=template.publication_fingerprint([]),
            )
        ).template
        save = asyncio.create_task(save_draft())
        await wait_until_blocked(publisher.session(), save)
        assert not save.done()
    saved = await save
    assert saved.description == "Färger för kommunens sajter"
    assert saved.published == published.published
    assert saved.published_at is not None

    async with db_container() as reader:
        stored = await reader.widget_template_service().get_template(template.id)
    assert stored.published == published.published
    assert stored.description == saved.description


@pytest.mark.parametrize("how", ["create", "update"])
async def test_concurrent_default_templates_leave_exactly_one_default(
    db_container, how
):
    async with db_container() as container:
        templates = container.widget_template_service()
        first = await templates.create_template(name="Kommunblå")
        second = await templates.create_template(name="Kommungrön")
    assert first.id is not None and second.id is not None
    second_id = second.id

    async def make_default() -> WidgetTemplate:
        async with db_container() as container:
            service = container.widget_template_service()
            if how == "create":
                return await service.create_template(name="Kommunröd", is_default=True)
            return await service.update_template(second_id, {"is_default": True})

    async with db_container() as holder:
        await holder.widget_template_service().update_template(
            first.id, {"is_default": True}
        )
        racer = asyncio.create_task(make_default())
        await wait_until_blocked(holder.session(), racer)
        assert not racer.done()
    # The later one wins instead of colliding with the default committed
    # meanwhile on the one-default-per-tenant index.
    winner = await racer
    assert winner.is_default is True
    async with db_container() as reader:
        listed = await reader.widget_template_service().list_templates()
    assert [t.id for t in listed if t.is_default] == [winner.id]


@pytest.mark.parametrize("how", ["link", "create"])
async def test_following_a_template_during_its_publication_takes_that_release(
    db_container, active_widget, how
):
    async with db_container() as container:
        templates = container.widget_template_service()
        template = await templates.create_template(name="Kommunblå")
        template = (
            await templates.publish_template(
                template.id,
                publication_fingerprint=template.publication_fingerprint([]),
            )
        ).template
    assert template.id is not None
    template_id = template.id

    async def follow() -> Widget:
        async with db_container() as container:
            service = container.widget_service()
            if how == "link":
                view = await service.link_template(
                    UUID(active_widget["id"]),
                    template_id,
                    revision=active_widget["revision"],
                )
            else:
                view = await service.create_widget(
                    space_id=UUID(active_widget["space_id"]),
                    target_id=UUID(active_widget["target_id"]),
                    name="Ny webbchatt",
                    template_id=template_id,
                )
            return view.widget

    async with db_container() as publisher:
        service = publisher.widget_template_service()
        draft = await service.update_template(
            template_id,
            {"texts": template.texts.model_copy(update={"title": "Fråga kommunen"})},
        )
        release = (
            await service.publish_template(
                template_id, publication_fingerprint=draft.publication_fingerprint([])
            )
        ).template.published
        follower = asyncio.create_task(follow())
        await wait_until_blocked(publisher.session(), follower)
        assert not follower.done()
    widget = await follower
    assert release is not None
    assert widget.template_id == template_id
    assert widget.texts.title == "Fråga kommunen"
    assert widget.texts.subtitle == release.texts.subtitle
    assert widget.theme == release.theme


async def test_stale_http_revision_is_rejected(client, admin_token, active_widget):
    url = f"/api/v1/widgets/{active_widget['id']}/"
    headers = {"Authorization": f"Bearer {admin_token}"}
    body = {"revision": active_widget["revision"], "name": "First"}
    assert (await client.patch(url, json=body, headers=headers)).status_code == 200
    response = await client.patch(url, json={**body, "name": "Second"}, headers=headers)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "widget_revision_conflict"
    assert (await client.get(url, headers=headers)).json()["name"] == "First"


@pytest.mark.parametrize("retention_days", [0, 30])
async def test_retention_deletes_owned_logs_and_preserves_other_content(
    active_widget, retention_days
):
    widget = await _load_widget(active_widget["id"])
    logs = Base.metadata.tables["logging"]
    expired_id, kept_id = uuid4(), uuid4()
    expired_log, kept_log = uuid4(), uuid4()
    # The kept conversation belongs to a different widget in the same space.
    async with sessionmanager.session() as session, session.begin():
        other = widget.model_copy(deep=True)
        other.public_id = generate_public_id()
        other = await WidgetRepoImpl(session).add(other)
        await session.execute(
            sa.update(Widgets)
            .where(Widgets.id == widget.id)
            .values(privacy={"retention_days": retention_days})
        )
        for session_id, owner, log_id in [
            (expired_id, widget.id, expired_log),
            (kept_id, other.id, kept_log),
        ]:
            await session.execute(
                sa.insert(Sessions).values(
                    id=session_id,
                    widget_id=owner,
                    widget_retention_days=30,
                    visitor_id=uuid4(),
                    name="Conversation",
                    assistant_id=widget.target_id,
                    created_at=datetime.now(timezone.utc)
                    - timedelta(days=31 if owner == widget.id else 0),
                )
            )
            await session.execute(
                sa.insert(logs).values(id=log_id, json_body='[{"content":"private"}]')
            )
            await session.execute(
                sa.insert(Questions).values(
                    session_id=session_id,
                    tenant_id=widget.tenant_id,
                    question="Question",
                    answer="Answer",
                    num_tokens_question=1,
                    num_tokens_answer=1,
                    logging_details_id=log_id,
                )
            )

    result = await purge_expired_widget_sessions()
    assert result["errors"] == 0
    async with sessionmanager.session() as session, session.begin():
        assert (
            await session.scalar(
                sa.select(Sessions.id).where(Sessions.id == expired_id)
            )
            is None
        )
        assert (
            await session.scalar(sa.select(logs.c.id).where(logs.c.id == expired_log))
            is None
        )
        assert (
            await session.scalar(sa.select(Sessions.id).where(Sessions.id == kept_id))
            == kept_id
        )
        assert (
            await session.scalar(sa.select(logs.c.id).where(logs.c.id == kept_log))
            == kept_log
        )


async def test_retention_visits_only_widgets_that_have_conversations(active_widget):
    widget = await _load_widget(active_widget["id"])
    async with sessionmanager.session() as session, session.begin():
        talked = widget.model_copy(deep=True)
        talked.public_id = generate_public_id()
        talked = await WidgetRepoImpl(session).add(talked)
        await session.execute(
            sa.insert(Sessions).values(
                widget_id=talked.id,
                widget_retention_days=talked.privacy.retention_days,
                visitor_id=uuid4(),
                name="Conversation",
                assistant_id=widget.target_id,
            )
        )

    async with sessionmanager.session() as session, session.begin():
        targets = await WidgetUsageRepoImpl(session).retention_targets()
    assert [target.widget_id for target in targets] == [talked.id]
    result = await purge_expired_widget_sessions()
    assert result == {"widgets_processed": 1, "sessions_deleted": 0, "errors": 0}


async def test_overview_includes_durable_inflight_budget_without_per_widget_reads(
    active_widget,
):
    widget = await _load_widget(active_widget["id"])
    budget = _budget()
    await budget.reserve(widget, preview=False)
    async with sessionmanager.session() as session, session.begin():
        foreign_tenant = uuid4()
        await session.execute(
            sa.insert(Tenants).values(
                id=foreign_tenant,
                name=f"Other-{foreign_tenant}",
                quota_limit=0,
            )
        )
        foreign_space = await session.scalar(
            sa.insert(Spaces)
            .values(tenant_id=foreign_tenant, name="Other space")
            .returning(Spaces.id)
        )
        assert foreign_space is not None
        foreign = Widget.create(
            tenant_id=foreign_tenant,
            space_id=foreign_space,
            target_id=uuid4(),
            name="Other widget",
        )
        foreign = await WidgetRepoImpl(session).add(foreign)
        await WidgetUsageRepoImpl(session).record(
            foreign.id,
            budget.today(),
            questions=999,
            input_tokens=999_999,
        )
        statements: list[str] = []

        def record_statement(
            connection, cursor, statement, parameters, context, executemany
        ):
            statements.append(statement)

        connection = await session.connection()
        sa.event.listen(
            connection.sync_connection, "before_cursor_execute", record_statement
        )
        rows = await WidgetOverviewRepoImpl(session).list_tenant(
            widget.tenant_id, today=budget.today()
        )
        sa.event.remove(
            connection.sync_connection, "before_cursor_execute", record_statement
        )
        assert len(statements) == 1
    [row] = rows
    assert row.widget.id == widget.id
    assert row.budget_used_today == 8_000
    assert row.questions_30d == 0
    assert row.last_activity is None


async def test_creating_a_widget_during_an_assistant_transfer_does_not_deadlock(
    db_container, active_widget
):
    """Moving an assistant locks its spaces and then the assistant. A widget
    being created must queue on the space first; holding the assistant while
    waiting for the space would deadlock the two."""
    space_id = UUID(active_widget["space_id"])
    target_id = UUID(active_widget["target_id"])

    async def create() -> Widget:
        async with db_container() as container:
            view = await container.widget_service().create_widget(
                space_id=space_id, target_id=target_id, name="Under flytt"
            )
            return view.widget

    async with db_container() as mover:
        await mover.space_repo().lock(space_id)
        racer = asyncio.create_task(create())
        await wait_until_blocked(mover.session(), racer)
        # The transfer takes the assistant next; the creation must not hold it yet.
        await mover.session().execute(
            sa.select(Assistants.id).where(Assistants.id == target_id).with_for_update()
        )
        assert not racer.done()
    widget = await racer
    assert (widget.space_id, widget.status) == (space_id, WidgetStatus.DRAFT)


async def test_reapplying_a_release_during_its_publication_does_not_deadlock(
    db_container, active_widget
):
    """A publication holds the template and then its followers. A follower
    reapplying that release must queue on the template first; holding its
    own row while waiting for the template would deadlock the two."""
    async with db_container() as container:
        templates = container.widget_template_service()
        created = await templates.create_template(name="Kommunblå")
        template = (
            await templates.publish_template(
                created.id, publication_fingerprint=created.publication_fingerprint([])
            )
        ).template
        assert template.id is not None
        linked = await container.widget_service().link_template(
            UUID(active_widget["id"]), template.id, revision=active_widget["revision"]
        )
    template_id = template.id
    widget_id = UUID(active_widget["id"])
    revision = linked.widget.revision

    async def reapply() -> Widget | None:
        async with db_container() as container:
            try:
                view = await container.widget_service().link_template(
                    widget_id, template_id, revision=revision
                )
            except WidgetRevisionConflictError:
                # Publication wrote onto the follower first; the editor reloads.
                return None
            return view.widget

    async with db_container() as publisher:
        # Hold the template as a publication does, let the reapply line up
        # behind it, then publish onto the follower rows.
        repo = publisher.widget_template_repo()
        assert await repo.get(template_id, for_update=True) is not None
        racer = asyncio.create_task(reapply())
        await wait_until_blocked(publisher.session(), racer)
        service = publisher.widget_template_service()
        draft = await service.update_template(
            template_id,
            {"texts": template.texts.model_copy(update={"title": "Fråga kommunen"})},
        )
        await service.publish_template(
            template_id,
            publication_fingerprint=draft.publication_fingerprint([widget_id]),
        )
        assert not racer.done()
    await racer

    async with db_container() as reader:
        widget = await reader.widget_repo().get(widget_id)
    assert widget is not None
    assert widget.template_id == template_id
    assert widget.texts.title == "Fråga kommunen"
