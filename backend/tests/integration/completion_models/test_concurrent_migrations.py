"""Two migrations at the same moment, each in its own database session.

The first has moved its references but not committed. The second starts from the
state before it, and has to end as if it had been asked for afterwards."""

import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa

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

    async def migrate(
        self, container, user, source: UUID, target: UUID, types=None
    ) -> MigrationResult:
        service = (
            container.completion_model_migration_service()
            if self.table is CompletionModels
            else container.transcription_model_migration_service()
        )
        return await service.migrate_model_usage(
            from_model_id=source,
            to_model_id=target,
            entity_types=types,
            user=user,
            confirm_migration=True,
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
async def test_an_app_edit_cannot_put_a_migrated_model_back(
    db_container, models, admin_user, choose_source
):
    """The editor sees A before the migration commits. A rename keeps B.
    An explicit request for A has to pick a different model."""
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
            await models.migrate(mover, admin_user, models.a, models.b)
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
        assert getattr(app, models.column) == models.b
    assert (await models.outcome(db_container))["moved"] == {"A": "B"}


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
