"""Two migrations at the same moment, each in its own database session.

The first has moved its references but not committed. The second starts from the
state before it, and has to end as if it had been asked for afterwards."""

import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.apps.apps.api.app_models import InputField, InputFieldType
from eneo.completion_models.infrastructure.model_cleanup_worker import (
    cleanup_orphaned_models,
)
from eneo.completion_models.presentation.completion_model_models import MigrationResult
from eneo.database.tables.ai_models_table import CompletionModels, TranscriptionModels
from eneo.database.tables.app_table import Apps
from eneo.database.tables.completion_model_migration_history_table import (
    CompletionModelMigrationHistory,
)
from eneo.database.tables.spaces_table import (
    SpacesCompletionModels,
    SpacesTranscriptionModels,
    SpacesUsers,
)
from eneo.database.tables.transcription_model_migration_history_table import (
    TranscriptionModelMigrationHistory,
)
from eneo.main.exceptions import BadRequestException, ValidationException
from eneo.transcription_models.infrastructure.transcription_model_cleanup_worker import (
    cleanup_orphaned_transcription_models,
)
from tests.integration.fixtures.locks import settle, waits_for

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@dataclass
class Models:
    """Models A, B and C of one type. An app uses A, and a space offers it."""

    table: Any
    history: Any
    column: str
    app_id: UUID
    space_id: UUID
    a: UUID
    b: UUID
    c: UUID

    def service(self, container):
        return (
            container.completion_model_migration_service()
            if self.table is CompletionModels
            else container.transcription_model_migration_service()
        )

    async def migrate(
        self, container, user, source: UUID, target: UUID, types=None
    ) -> MigrationResult:
        return await self.service(container).migrate_model_usage(
            from_model_id=source,
            to_model_id=target,
            entity_types=types,
            user=user,
            confirm_migration=True,
        )

    async def retire_target(self, container, destination: UUID) -> None:
        """Reproduce B's retirement while an older A → B was still open."""
        session = container.session()
        await session.execute(
            sa.update(self.table)
            .where(self.table.id == self.b)
            .values(migrated_to_model_id=destination)
        )
        await session.execute(
            sa.update(Apps)
            .where(Apps.id == self.app_id)
            .values({self.column: destination})
        )

    def partial_move(self, user, source: UUID, target: UUID):
        return self.history(
            migration_id=uuid4(),
            tenant_id=user.tenant_id,
            from_model_id=source,
            to_model_id=target,
            status="completed",
            initiated_by=user.id,
            entity_types=["apps"],
            affected_count=1,
            migrated_count=1,
        )

    async def outcome(self, db_container) -> dict[str, Any]:
        """Where the app, the space, the markers and the history say it went."""
        names = {self.a: "A", self.b: "B", self.c: "C", None: None}
        link = (
            SpacesCompletionModels
            if self.table is CompletionModels
            else SpacesTranscriptionModels
        )
        async with db_container() as container:
            session = container.session()
            offered = await session.scalars(
                sa.select(getattr(link, self.column)).where(
                    link.space_id == self.space_id
                )
            )
            markers = await session.execute(
                sa.select(self.table.id, self.table.migrated_to_model_id).where(
                    self.table.id.in_([self.a, self.b, self.c])
                )
            )
            history = await session.execute(
                sa.select(
                    self.history.from_model_id,
                    self.history.to_model_id,
                    self.history.status,
                ).order_by(self.history.started_at)
            )
            return {
                "app": names[
                    await session.scalar(
                        sa.select(getattr(Apps, self.column)).where(
                            Apps.id == self.app_id
                        )
                    )
                ],
                "space": [names[model] for model in offered],
                "moved": {
                    names[model]: names[target]
                    for model, target in markers
                    if target is not None
                },
                "history": [
                    (names[source], names[target], status)
                    for source, target, status in history
                ],
            }


@pytest.fixture(params=["completion", "transcription"])
async def models(
    request,
    db_container,
    completion_model_factory,
    transcription_model_factory,
    app_factory,
    space_factory,
) -> Models:
    completion = request.param == "completion"
    factory = completion_model_factory if completion else transcription_model_factory
    column = f"{request.param}_model_id"
    async with db_container() as container:
        session = container.session()
        a, b, c = [(await factory(session, name)).id for name in ("a", "b", "c")]
        space = await space_factory(session, "Space")
        link = SpacesCompletionModels if completion else SpacesTranscriptionModels
        session.add(link(space_id=space.id, **{column: a}))
        uses = {"completion_model_id": None, column: a}
        app = await app_factory(session, "App", space_id=space.id, **uses)
        return Models(
            table=CompletionModels if completion else TranscriptionModels,
            history=(
                CompletionModelMigrationHistory
                if completion
                else TranscriptionModelMigrationHistory
            ),
            column=column,
            app_id=app.id,
            space_id=space.id,
            a=a,
            b=b,
            c=c,
        )


class _RollBack(Exception):
    pass


async def _both(
    db_container, models: Models, user, first, second, *, undo_first: bool = False
) -> None:
    """Run `second` in a session of its own once `first` has moved its references,
    and commit `first`, or undo it, when `second` waits for it or has ended."""
    pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def migrate_second() -> None:
        async with db_container() as container:
            session = container.session()
            # The session can have read the model before it is asked to move it.
            read_before = await session.get(models.table, second[0])
            pid.set_result(await session.scalar(sa.text("SELECT pg_backend_pid()")))
            await models.migrate(container, user, *second)
            assert read_before is not None

    racer: asyncio.Task[None] | None = None
    try:
        async with db_container() as container:
            await models.migrate(container, user, *first)
            racer = asyncio.create_task(migrate_second())
            await waits_for(container.session(), racer, pid)
            if undo_first:
                raise _RollBack
    except _RollBack:
        pass
    finally:
        if racer is not None:
            await settle(racer)
    await racer


@pytest.mark.parametrize(
    ("first_types", "second_types", "refusal", "outcome"),
    [
        pytest.param(
            None,
            None,
            "has already been migrated",
            {"app": "B", "space": ["B"], "moved": {"A": "B"}},
            id="everything",
        ),
        # Neither touches a row that the other one moves.
        pytest.param(
            ["apps"],
            ["spaces"],
            "different target",
            {"app": "B", "space": ["A"], "moved": {}},
            id="a-part-each",
        ),
    ],
)
async def test_a_model_is_not_migrated_to_two_targets(
    db_container, models, admin_user, first_types, second_types, refusal, outcome
):
    with pytest.raises(ValidationException, match=refusal):
        await _both(
            db_container,
            models,
            admin_user,
            (models.a, models.b, first_types),
            (models.a, models.c, second_types),
        )

    assert await models.outcome(db_container) == {
        **outcome,
        "history": [("A", "B", "completed")],
    }


@pytest.mark.parametrize("source", ["b", "c"], ids=["back-again", "from-another"])
async def test_a_model_that_is_migrated_meanwhile_is_no_target(
    db_container, models, admin_user, source
):
    """Nothing can use it any more, so what was moved to it would stop working."""
    with pytest.raises(
        ValidationException, match="Target model 'a' has already been migrated"
    ):
        await _both(
            db_container,
            models,
            admin_user,
            (models.a, models.b),
            (getattr(models, source), models.a),
        )

    assert await models.outcome(db_container) == {
        "app": "B",
        "space": ["B"],
        "moved": {"A": "B"},
        "history": [("A", "B", "completed")],
    }


async def test_a_target_that_is_migrated_meanwhile_takes_along_what_it_was_given(
    db_container, models, admin_user
):
    await _both(
        db_container, models, admin_user, (models.a, models.b), (models.b, models.c)
    )

    assert await models.outcome(db_container) == {
        "app": "C",
        "space": ["C"],
        "moved": {"A": "B", "B": "C"},
        "history": [("A", "B", "completed"), ("B", "C", "completed")],
    }


@pytest.mark.parametrize("choose_source", [False, True], ids=["rename", "reselect"])
@pytest.mark.parametrize("spaces_only", [False, True], ids=["full", "spaces-only"])
async def test_an_app_edit_cannot_put_a_migrated_model_back(
    db_container, models, admin_user, choose_source, spaces_only
):
    """A rename preserves the binding left by the migration. Explicitly
    resubmitting A fails once it leaves the space, even before retirement."""
    async with db_container() as setup:
        setup.session().add(
            SpacesUsers(space_id=models.space_id, user_id=admin_user.id, role="admin")
        )
    pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def edit():
        async with db_container() as editor:
            pid.set_result(
                await editor.session().scalar(sa.text("SELECT pg_backend_pid()"))
            )
            selection = {models.column: models.a} if choose_source else {}
            await editor.app_service().update_app(
                app_id=models.app_id, name="Renamed", **selection
            )

    racer = None
    try:
        async with db_container() as mover:
            await models.migrate(
                mover,
                admin_user,
                models.a,
                models.b,
                ["spaces"] if spaces_only else None,
            )
            racer = asyncio.create_task(edit())
            await waits_for(mover.session(), racer, pid)
    finally:
        if racer is not None:
            await settle(racer)
    if choose_source:
        with pytest.raises(BadRequestException, match="no longer available"):
            await racer
    else:
        await racer
    async with db_container() as reader:
        app = await reader.session().get(Apps, models.app_id)
        assert app.name == ("App" if choose_source else "Renamed")
        assert getattr(app, models.column) == (models.a if spaces_only else models.b)
    outcome = await models.outcome(db_container)
    assert outcome["space"] == ["B"]
    assert outcome["moved"] == ({} if spaces_only else {"A": "B"})


@pytest.mark.parametrize("models", ["transcription"], indirect=True)
@pytest.mark.parametrize(
    "migration_first", [True, False], ids=["migration-first", "edit-first"]
)
async def test_enabling_audio_cannot_bind_an_app_to_a_retired_model(
    db_container, models, admin_user, migration_first
):
    async with db_container() as setup:
        setup.session().add(
            SpacesUsers(space_id=models.space_id, user_id=admin_user.id, role="admin")
        )
        app = await setup.session().get(Apps, models.app_id)
        app.transcription_model_id = None

    async def enable_audio(container):
        await container.app_service().update_app(
            app_id=models.app_id,
            input_fields=[InputField(type=InputFieldType.AUDIO_UPLOAD)],
        )

    async def migrate(container):
        await models.migrate(container, admin_user, models.a, models.b)

    first, second = (
        (migrate, enable_audio) if migration_first else (enable_audio, migrate)
    )
    pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def race():
        async with db_container() as other:
            pid.set_result(
                await other.session().scalar(sa.text("SELECT pg_backend_pid()"))
            )
            await second(other)

    racer = None
    try:
        async with db_container() as holder:
            await first(holder)
            racer = asyncio.create_task(race())
            blocked = await waits_for(holder.session(), racer, pid)
    finally:
        if racer is not None:
            await settle(racer)
    await racer
    assert blocked
    async with db_container() as reader:
        saved = await reader.app_repo().get(models.app_id)
        assert saved.takes_audio
        if migration_first:
            assert saved.transcription_model is None
        else:
            assert saved.transcription_model.id == models.b


@pytest.mark.parametrize("next_target", ["a", "c"])
async def test_finish_a_partial_move_before_retiring_its_target(
    db_container, models, admin_user, next_target
):
    """The second request sees the first commit even if it started earlier."""
    a, b, c = models.a, models.b, models.c
    target = getattr(models, next_target)
    with pytest.raises(ValidationException, match="unfinished migration"):
        await _both(db_container, models, admin_user, (a, b, ["apps"]), (b, target))
    async with db_container() as reader:
        service = models.service(reader)
        with pytest.raises(ValidationException, match="unfinished migration"):
            await service.validate_migration(b, target, admin_user.tenant_id)
    with pytest.raises(ValidationException, match="unfinished migration"):
        async with db_container() as mover:
            await models.migrate(mover, admin_user, b, target, ["apps"])
    assert await models.outcome(db_container) == {
        "app": "B",
        "space": ["A"],
        "moved": {},
        "history": [("A", "B", "completed")],
    }
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, b, ["spaces"])
    async with db_container() as mover:
        await models.migrate(mover, admin_user, b, c)
    assert await models.outcome(db_container) == {
        "app": "C",
        "space": ["C"],
        "moved": {"A": "B", "B": "C"},
        "history": [
            ("A", "B", "completed"),
            ("A", "B", "completed"),
            ("B", "C", "completed"),
        ],
    }


async def test_empty_partial_attempt_does_not_reserve_either_model(
    db_container, models, admin_user
):
    a, b, c = models.a, models.b, models.c
    async with db_container() as setup:
        await setup.session().execute(
            sa.update(Apps).where(Apps.id == models.app_id).values({models.column: b})
        )
    async with db_container() as mover:
        result = await models.migrate(mover, admin_user, a, b, ["apps"])
        assert result.migrated_count == 0
    async with db_container() as mover:
        await models.migrate(mover, admin_user, b, c)
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, c)
    state = await models.outcome(db_container)
    assert state["app"] == "C"
    assert state["space"] == ["C"]
    assert state["moved"] == {"A": "C", "B": "C"}


@pytest.mark.parametrize("returned", [False, True], ids=["onward", "back-to-source"])
async def test_finish_an_old_partial_move_after_its_target_was_retired(
    db_container,
    models,
    admin_user,
    returned,
    completion_model_factory,
    transcription_model_factory,
):
    a, b, c = models.a, models.b, models.c
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, b, ["apps"])
    # Persist the state left by an older server which allowed the second move.
    destination = a if returned else c
    async with db_container() as seed:
        await models.retire_target(seed, destination)
    if not returned:
        factory = (
            completion_model_factory
            if models.table is CompletionModels
            else transcription_model_factory
        )
        async with db_container() as seed:
            other = (await factory(seed.session(), "unrelated")).id
        with pytest.raises(ValidationException, match="different target"):
            async with db_container() as mover:
                await models.migrate(mover, admin_user, a, other)
    with pytest.raises(ValidationException, match="already been migrated"):
        async with db_container() as mover:
            await models.migrate(mover, admin_user, a, b)
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, c)
    state = await models.outcome(db_container)
    assert state["app"] == "C"
    assert state["space"] == ["C"]
    assert state["moved"]["A"] == "C"


async def test_cleanup_keeps_a_retired_target_until_the_partial_move_finishes(
    db_container, models, admin_user
):
    """Removing B would erase the only link from A's history to C."""
    a, b, c = models.a, models.b, models.c
    cleanup = (
        cleanup_orphaned_models
        if models.table is CompletionModels
        else cleanup_orphaned_transcription_models
    )
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, b, ["apps"])
    async with db_container() as seed:
        await models.retire_target(seed, c)

    async with db_container() as worker:
        result = await cleanup(worker)
        assert not result["errors"]
        assert await worker.session().get(models.table, b) is not None
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, c)
    async with db_container() as worker:
        result = await cleanup(worker)
        assert not result["errors"]
        assert await worker.session().get(models.table, b) is None


async def test_opposite_partial_moves_from_an_older_release_can_be_finished(
    db_container, models, admin_user
):
    a, b, c = models.a, models.b, models.c
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, b, ["apps"])
    # Before the guard, an unrelated app could also move B → A.
    async with db_container() as seed:
        seed.session().add(models.partial_move(admin_user, b, a))
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, b)
    async with db_container() as mover:
        await models.migrate(mover, admin_user, b, c)
    state = await models.outcome(db_container)
    assert state["space"] == ["C"]
    assert state["app"] == "C"


async def test_repairing_an_old_cycle_must_wait_for_an_independent_source(
    db_container, models, admin_user
):
    """A and B once exchanged some uses. A new C → A still needs A."""
    a, b, c = models.a, models.b, models.c
    async with db_container() as seed:
        session = seed.session()
        for source, target in [(a, b), (b, a)]:
            session.add(models.partial_move(admin_user, source, target))
        link = (
            SpacesCompletionModels
            if models.table is CompletionModels
            else SpacesTranscriptionModels
        )
        session.add(link(space_id=models.space_id, **{models.column: c}))
        await session.execute(
            sa.update(Apps).where(Apps.id == models.app_id).values({models.column: c})
        )

    async with db_container() as mover:
        await models.migrate(mover, admin_user, c, a, ["apps"])
    with pytest.raises(ValidationException, match=str(c)):
        async with db_container() as mover:
            await models.migrate(mover, admin_user, a, b)
    async with db_container() as reader:
        with pytest.raises(ValidationException, match=str(c)):
            await models.service(reader).validate_migration(a, b, admin_user.tenant_id)
    state = await models.outcome(db_container)
    assert state["app"] == "A"
    assert set(state["space"]) == {"A", "C"}
    assert state["moved"] == {}

    async with db_container() as mover:
        await models.migrate(mover, admin_user, c, a, ["spaces"])
    async with db_container() as mover:
        await models.migrate(mover, admin_user, a, b)
    state = await models.outcome(db_container)
    assert state["app"] == "B"
    assert state["space"] == ["B"]
    assert state["moved"] == {"C": "A", "A": "B"}


@pytest.mark.parametrize("models", ["transcription"], indirect=True)
@pytest.mark.parametrize("in_space", [True, False])
async def test_resubmitting_the_current_transcription_model_is_not_a_new_assignment(
    client, db_container, admin_user_api_key, admin_user, models, in_space
):
    """A PATCH may echo the old model but may never restore it after a change."""
    async with db_container() as seed:
        session = seed.session()
        session.add(
            SpacesUsers(space_id=models.space_id, user_id=admin_user.id, role="admin")
        )
        session.add(
            SpacesTranscriptionModels(
                space_id=models.space_id, transcription_model_id=models.b
            )
        )
        await session.execute(
            sa.update(TranscriptionModels)
            .where(TranscriptionModels.id == models.a)
            .values(migrated_to_model_id=models.b)
        )

        if not in_space:
            await session.execute(
                sa.delete(SpacesTranscriptionModels).where(
                    SpacesTranscriptionModels.space_id == models.space_id,
                    SpacesTranscriptionModels.transcription_model_id == models.a,
                )
            )

    async def patch(name, model_id):
        return await client.patch(
            f"/api/v1/apps/{models.app_id}/",
            headers={"X-API-Key": admin_user_api_key.key},
            json={"name": name, "transcription_model": {"id": str(model_id)}},
        )

    renamed = await patch("Renamed", models.a)
    if in_space:
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["transcription_model"]["id"] == str(models.a)
    else:
        assert renamed.status_code == 400
        assert "not enabled in the space" in renamed.text
        # A name-only edit still works without selecting an unavailable model.
        renamed = await client.patch(
            f"/api/v1/apps/{models.app_id}/",
            headers={"X-API-Key": admin_user_api_key.key},
            json={"name": "Renamed"},
        )
        assert renamed.status_code == 200, renamed.text
    changed = await patch("Switched", models.b)
    assert changed.status_code == 200, changed.text
    stale = await patch("Stale", models.a)
    assert stale.status_code == 400
    async with db_container() as reader:
        app = await reader.session().get(Apps, models.app_id)
        assert app.name == "Switched"
        assert app.transcription_model_id == models.b


async def test_other_work_with_the_models_does_not_wait_for_a_migration(
    db_container, models, admin_user, app_factory
):
    async def create_an_app_that_uses(model: UUID) -> None:
        async with db_container() as container:
            uses = {"completion_model_id": None, models.column: model}
            await app_factory(container.session(), f"App with {model}", **uses)

    async with db_container() as container:
        await models.migrate(container, admin_user, models.a, models.b)
        # Not committed. Each app's foreign key is checked against a locked row.
        for model in (models.a, models.b):
            await asyncio.wait_for(create_an_app_that_uses(model), timeout=10)


async def test_a_migration_goes_ahead_when_the_one_before_it_is_undone(
    db_container, models, admin_user
):
    await _both(
        db_container,
        models,
        admin_user,
        (models.a, models.b),
        (models.a, models.c),
        undo_first=True,
    )

    assert await models.outcome(db_container) == {
        "app": "C",
        "space": ["C"],
        "moved": {"A": "C"},
        "history": [("A", "C", "completed")],
    }
