"""
Integration tests for TranscriptionModelMigrationService.

Transcription migration is the simplest case of the shared migration engine: it
only repoints references (`apps.transcription_model_id` and the
`spaces_transcription_models` many-to-many) and marks the source migrated — no
re-indexing, no kwargs reset, no usage-stats recalculation.

These tests lock in:
- apps repoint
- spaces many-to-many repoint
- source marked migrated (migrated_to_model_id)
- the organisation's default follows, and nothing new starts on the source
- already-migrated and same-model rejections
"""

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from eneo.ai_models.migration.base_migration_service import MigrationFailedError
from eneo.ai_models.migration.model_migration_history_repo import (
    ModelMigrationHistoryRepo,
)
from eneo.database.tables.ai_models_table import TranscriptionModels
from eneo.database.tables.app_table import Apps
from eneo.database.tables.security_classifications_table import SecurityClassification
from eneo.database.tables.spaces_table import SpacesTranscriptionModels
from eneo.database.tables.tenant_table import Tenants
from eneo.database.tables.transcription_model_migration_history_table import (
    TranscriptionModelMigrationHistory,
)
from eneo.main.exceptions import BadRequestException, ValidationException


class _Api:
    def __init__(self, client, key: str):
        self.client = client
        self.headers = {"X-API-Key": key}

    async def new_space(self, name: str) -> str:
        made = await self.client.post(
            "/api/v1/spaces/", json={"name": name}, headers=self.headers
        )
        assert made.status_code == 201, made.text
        return made.json()["id"]

    async def new_app(self, space_id: str):
        return await self.client.post(
            f"/api/v1/spaces/{space_id}/applications/apps/",
            json={"name": "App"},
            headers=self.headers,
        )

    async def set_models(self, space_id: str, *models):
        return await self.client.patch(
            f"/api/v1/spaces/{space_id}/",
            json={"transcription_models": [{"id": str(model)} for model in models]},
            headers=self.headers,
        )

    async def model_of_a_new_app(self, space_id: str) -> str:
        made = await self.new_app(space_id)
        assert made.status_code == 201, made.text
        return made.json()["transcription_model"]["id"]


@pytest.mark.integration
@pytest.mark.asyncio
class TestTranscriptionModelMigration:
    """End-to-end tests for transcription model migration."""

    async def test_migrate_apps_from_inactive_source_model(
        self,
        db_container,
        transcription_model_factory,
        app_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            old_model = await transcription_model_factory(
                session, "whisper-old", is_enabled=False
            )
            new_model = await transcription_model_factory(session, "whisper-new")

            # App referencing the source transcription model (completion model
            # left null — both FKs are nullable).
            app = await app_factory(
                session, "Transcribe App", None, transcription_model_id=old_model.id
            )

            migration_service = container.transcription_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                entity_types=["apps"],
                user=admin_user,
                confirm_migration=True,
            )

            assert result.success is True
            assert result.migrated_count == 1
            assert result.details["apps"] == 1

            updated_app = (
                await session.execute(select(Apps).where(Apps.id == app.id))
            ).scalar_one()
            assert updated_app.transcription_model_id == new_model.id

            # The source has no remaining apps/spaces, so even an apps-only API
            # call has completed the source migration and can latch it.
            src = (
                await session.execute(
                    select(TranscriptionModels).where(
                        TranscriptionModels.id == old_model.id
                    )
                )
            ).scalar_one()
            assert src.migrated_to_model_id == new_model.id

    async def test_partial_migrations_latch_after_last_remaining_surface(
        self,
        db_container,
        transcription_model_factory,
        app_factory,
        space_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            old_model = await transcription_model_factory(
                session, "whisper-old", is_default=True
            )
            new_model = await transcription_model_factory(session, "whisper-new")

            await app_factory(
                session, "Transcribe App", None, transcription_model_id=old_model.id
            )
            space = await space_factory(session, "Transcription Space")
            session.add(
                SpacesTranscriptionModels(
                    space_id=space.id, transcription_model_id=old_model.id
                )
            )
            await session.flush()

            migration_service = container.transcription_model_migration_service()
            await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                entity_types=["apps"],
                user=admin_user,
                confirm_migration=True,
            )

            src = (
                await session.execute(
                    select(TranscriptionModels).where(
                        TranscriptionModels.id == old_model.id
                    )
                )
            ).scalar_one()
            assert src.migrated_to_model_id is None
            assert (src.is_default, new_model.is_default) == (True, False)

            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                entity_types=["spaces"],
                user=admin_user,
                confirm_migration=True,
            )

            assert result.success is True
            assert result.details["spaces"] == 1
            await session.refresh(src)
            await session.refresh(new_model)
            assert src.migrated_to_model_id == new_model.id
            assert (src.is_default, new_model.is_default) == (False, True)

    async def test_partial_migrations_reject_split_targets(
        self,
        db_container,
        transcription_model_factory,
        app_factory,
        space_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            old_model = await transcription_model_factory(session, "whisper-old")
            first_target = await transcription_model_factory(session, "whisper-new-a")
            second_target = await transcription_model_factory(session, "whisper-new-b")

            await app_factory(
                session, "Transcribe App", None, transcription_model_id=old_model.id
            )
            space = await space_factory(session, "Transcription Space")
            session.add(
                SpacesTranscriptionModels(
                    space_id=space.id, transcription_model_id=old_model.id
                )
            )
            await session.flush()

            migration_service = container.transcription_model_migration_service()
            await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=first_target.id,
                entity_types=["apps"],
                user=admin_user,
                confirm_migration=True,
            )

            with pytest.raises(ValidationException):
                await migration_service.migrate_model_usage(
                    from_model_id=old_model.id,
                    to_model_id=second_target.id,
                    entity_types=["spaces"],
                    user=admin_user,
                    confirm_migration=True,
                )

    async def test_migrate_spaces_successfully(
        self,
        db_container,
        transcription_model_factory,
        space_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            old_model = await transcription_model_factory(session, "whisper-old")
            new_model = await transcription_model_factory(session, "whisper-new")

            space = await space_factory(session, "Transcription Space")
            session.add(
                SpacesTranscriptionModels(
                    space_id=space.id, transcription_model_id=old_model.id
                )
            )
            await session.flush()

            migration_service = container.transcription_model_migration_service()
            result = await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                entity_types=["spaces"],
                user=admin_user,
                confirm_migration=True,
            )

            assert result.success is True
            assert result.details["spaces"] == 1

            # Space now references the new model, not the old one.
            links = (
                (
                    await session.execute(
                        select(SpacesTranscriptionModels.transcription_model_id).where(
                            SpacesTranscriptionModels.space_id == space.id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert new_model.id in links
            assert old_model.id not in links

    @pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
    async def test_a_target_is_blocked_by_the_spaces_that_would_refuse_it(
        self,
        db_container,
        transcription_model_factory,
        space_factory,
        admin_user,
        enabled,
    ):
        async with db_container() as container:
            session = container.session()
            tenant = await session.get_one(Tenants, admin_user.tenant_id)
            tenant.security_enabled = enabled
            # Numbered from 0, as Eneo does: the lowest is a requirement too.
            levels = [
                SecurityClassification(
                    tenant_id=admin_user.tenant_id, name=name, security_level=level
                )
                for level, name in enumerate(("Public", "Internal", "Secret"))
            ]
            session.add_all(levels)
            await session.flush()
            old_model = await transcription_model_factory(session, "whisper-old")
            new_model = await transcription_model_factory(session, "whisper-new")
            space_ids = []
            for required in (None, *levels):
                space = await space_factory(
                    session,
                    f"{required.name if required else 'Open'} space",
                    security_classification_id=required.id if required else None,
                )
                space_ids.append(space.id)
                session.add(
                    SpacesTranscriptionModels(
                        space_id=space.id, transcription_model_id=old_model.id
                    )
                )
            spaces = [await container.space_repo().one(id) for id in space_ids]

            found = []
            for target in (None, *levels):
                new_model.security_classification_id = target.id if target else None
                await session.flush()
                await session.refresh(new_model, ["security_classification"])
                service = container.transcription_model_migration_service()
                result = await service.validate_migration(
                    old_model.id, new_model.id, admin_user.tenant_id
                )
                found.append(list(zip(result.warning_codes, result.warnings)))
                # Those where an editor may not add the model either.
                model = await container.transcription_model_repo().one(new_model.id)
                refusing = []
                for space in spaces:
                    try:
                        space.validate_model_security_compatibility(model)
                    except BadRequestException:
                        refusing.append(space)
                blocked = [code.split(":")[1] for code in result.warning_codes]
                assert blocked == ([str(len(refusing))] if refusing else [])

        code = "security_classification_insufficient"
        higher = "a higher security classification than the target model has"
        assert found == (
            [
                [
                    (
                        f"{code}:3:none",
                        "3 spaces require a security classification, and the target "
                        "model has none",
                    )
                ],
                [(f"{code}:2:Public", f"2 spaces require {higher} (Public)")],
                [(f"{code}:1:Internal", f"1 space requires {higher} (Internal)")],
                [],
            ]
            if enabled
            else [[], [], [], []]
        )

    async def test_a_technical_failure_undoes_the_move_and_is_recorded(
        self,
        db_container,
        transcription_model_factory,
        space_factory,
        admin_user,
        monkeypatch,
    ):
        """After the references have moved, before the move is noted as done."""
        update_history = ModelMigrationHistoryRepo.update_migration_history

        async def fail_on_completed(self, *args, **values):
            if values["status"] == "completed":
                await self.session.execute(sa.text("SELECT 1 / 0"))
            return await update_history(self, *args, **values)

        async with db_container() as container:
            session = container.session()
            old_model = await transcription_model_factory(session, "whisper-old")
            new_model = await transcription_model_factory(session, "whisper-new")
            space = await space_factory(session, "Transcription Space")
            session.add(
                SpacesTranscriptionModels(
                    space_id=space.id, transcription_model_id=old_model.id
                )
            )
            await session.flush()
            old_id, new_id, space_id = old_model.id, new_model.id, space.id
            monkeypatch.setattr(
                ModelMigrationHistoryRepo, "update_migration_history", fail_on_completed
            )
            service = container.transcription_model_migration_service()
            with pytest.raises(MigrationFailedError) as failure:
                await service.migrate_model_usage(
                    from_model_id=old_id,
                    to_model_id=new_id,
                    user=admin_user,
                    confirm_migration=True,
                )

        history = TranscriptionModelMigrationHistory
        async with db_container() as container:
            session = container.session()
            [attempt] = await session.scalars(select(history))
            assert (attempt.status, attempt.error_message) == (
                "failed",
                str(failure.value),
            )
            assert str(attempt.migration_id) in str(failure.value)
            links = await session.scalars(
                select(SpacesTranscriptionModels.transcription_model_id).where(
                    SpacesTranscriptionModels.space_id == space_id
                )
            )
            assert list(links) == [old_id]

    async def test_source_marked_and_double_migration_rejected(
        self,
        db_container,
        transcription_model_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            old_model = await transcription_model_factory(session, "whisper-old")
            new_model = await transcription_model_factory(session, "whisper-new")

            migration_service = container.transcription_model_migration_service()
            # No apps/spaces — still marks the source migrated.
            await migration_service.migrate_model_usage(
                from_model_id=old_model.id,
                to_model_id=new_model.id,
                user=admin_user,
                confirm_migration=True,
            )

            src = (
                await session.execute(
                    select(TranscriptionModels).where(
                        TranscriptionModels.id == old_model.id
                    )
                )
            ).scalar_one()
            assert src.migrated_to_model_id == new_model.id

            # Migrating an already-migrated source must be rejected.
            with pytest.raises(ValidationException):
                await migration_service.migrate_model_usage(
                    from_model_id=old_model.id,
                    to_model_id=new_model.id,
                    user=admin_user,
                    confirm_migration=True,
                )

    async def test_same_model_rejected(
        self,
        db_container,
        transcription_model_factory,
        admin_user,
    ):
        async with db_container() as container:
            session = container.session()

            model = await transcription_model_factory(session, "whisper-x")

            migration_service = container.transcription_model_migration_service()
            with pytest.raises(ValidationException):
                await migration_service.migrate_model_usage(
                    from_model_id=model.id,
                    to_model_id=model.id,
                    user=admin_user,
                    confirm_migration=True,
                )

    async def test_new_spaces_and_apps_start_on_the_model_the_default_moved_to(
        self,
        client,
        db_container,
        admin_user,
        admin_user_api_key,
        completion_model_factory,
        transcription_model_factory,
    ):
        """The source stays enabled, and is newer than the target."""
        api = _Api(client, admin_user_api_key.key)
        async with db_container() as container:
            session = container.session()
            await completion_model_factory(session, "chat", is_default=True)
            target = (await transcription_model_factory(session, "whisper-new")).id
        async with db_container() as container:
            session = container.session()
            source = (
                await transcription_model_factory(
                    session, "whisper-old", is_default=True
                )
            ).id
        async with db_container() as container:
            other = (
                await transcription_model_factory(container.session(), "whisper-other")
            ).id
        earlier = await api.new_space("Earlier")
        assert await api.model_of_a_new_app(earlier) == str(source)

        async with db_container() as container:
            await container.transcription_model_migration_service().migrate_model_usage(
                from_model_id=source,
                to_model_id=target,
                user=admin_user,
                confirm_migration=True,
            )

        assert await api.model_of_a_new_app(earlier) == str(target)
        later = await api.new_space("Later")
        assert await api.model_of_a_new_app(later) == str(target)

        # What a settings page that was opened before the migration sends.
        refused = await api.set_models(earlier, source, other)
        assert refused.status_code == 400
        assert refused.json()["message"] == "The selected model is no longer available."
        assert await api.model_of_a_new_app(earlier) == str(target)

    async def test_nothing_new_starts_on_a_default_that_was_migrated_earlier(
        self,
        client,
        db_container,
        admin_user_api_key,
        completion_model_factory,
        transcription_model_factory,
    ):
        """What a migration left before it moved the default: the source is still
        the default, and a space that was made afterwards has nothing else."""
        api = _Api(client, admin_user_api_key.key)
        async with db_container() as container:
            session = container.session()
            await completion_model_factory(session, "chat", is_default=True)
            target = (await transcription_model_factory(session, "whisper-new")).id
        async with db_container() as container:
            session = container.session()
            source = (
                await transcription_model_factory(
                    session, "whisper-old", is_default=True
                )
            ).id
        left_behind = await api.new_space("Left behind")
        async with db_container() as container:
            await container.session().execute(
                sa.update(TranscriptionModels)
                .where(TranscriptionModels.id == source)
                .values(migrated_to_model_id=target)
            )

        personal = await client.get(
            "/api/v1/spaces/type/personal/", headers=api.headers
        )
        assert await api.model_of_a_new_app(personal.json()["id"]) == str(target)
        later = await api.new_space("Later")
        assert await api.model_of_a_new_app(later) == str(target)

        # A text app can start without transcription. Neither enabling audio
        # nor explicitly choosing the old default may create a new binding.
        created = await api.new_app(left_behind)
        assert created.status_code == 201, created.text
        assert created.json()["transcription_model"] is None
        url = f"/api/v1/apps/{created.json()['id']}/"
        audio = await client.patch(
            url, headers=api.headers, json={"input_fields": [{"type": "audio-upload"}]}
        )
        assert audio.status_code == 200, audio.text
        assert audio.json()["transcription_model"] is None
        refused = await client.patch(
            url, headers=api.headers, json={"transcription_model": {"id": str(source)}}
        )
        assert refused.status_code == 400
        reloaded = await client.get(url, headers=api.headers)
        assert reloaded.status_code == 200, reloaded.text
        assert reloaded.json()["transcription_model"] is None

        # The old model may stay with those that already have it.
        enabled = await api.set_models(left_behind, source, target)
        assert enabled.status_code == 200, enabled.text
        assert await api.model_of_a_new_app(left_behind) == str(target)
