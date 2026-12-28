"""Audio in an app or in knowledge needs a transcription model; nothing else does."""

import asyncio
import wave
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from arq.jobs import Job as ArqJob

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModelResponse,
)
from eneo.apps.app_runs.api import app_run_worker
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.database.tables.ai_models_table import (
    CompletionModels,
    EmbeddingModels,
    TranscriptionModels,
)
from eneo.database.tables.app_table import AppRuns
from eneo.database.tables.security_classifications_table import SecurityClassification
from eneo.database.tables.tenant_table import Tenants
from eneo.files.transcriber import Transcriber
from eneo.jobs.job_manager import job_manager
from eneo.main.exceptions import ErrorCodes
from eneo.worker import routes as worker_routes
from tests.integration.fixtures.locks import wait_until_blocked

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SPACES = "/api/v1/spaces/"


@pytest.fixture
async def headers(admin_user_api_key) -> dict[str, str]:
    return {"X-API-Key": admin_user_api_key.key}


@pytest.fixture
async def space(
    client,
    headers,
    db_container,
    completion_model_factory,
    transcription_model_factory,
) -> SimpleNamespace:
    """A shared space with the organisation's language and transcription models."""
    async with db_container() as container:
        session = container.session()
        await completion_model_factory(session, "gpt", is_default=True)
        whisper = await transcription_model_factory(session, "whisper", is_default=True)
        whisper_id = whisper.id
    created = await client.post(
        SPACES, json={"name": "Citizen service"}, headers=headers
    )
    assert created.status_code == 201, created.text
    assert [model["id"] for model in created.json()["transcription_models"]] == [
        str(whisper_id)
    ]
    return SimpleNamespace(id=created.json()["id"], transcription_model_id=whisper_id)


@pytest.fixture
def meeting() -> tuple[str, bytes, str]:
    audio = BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(1600))
    return ("meeting.wav", audio.getvalue(), "audio/wav")


@pytest.fixture
async def recording(client, headers, meeting) -> str:
    uploaded = await client.post(
        "/api/v1/files/", files={"upload_file": meeting}, headers=headers
    )
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()["id"]


@pytest.fixture
async def collection(
    client, headers, space, db_container, admin_user, embedding_model_factory
) -> str:
    async with db_container() as container:
        session = container.session()
        provider_id = await session.scalar(
            sa.select(TranscriptionModels.provider_id).where(
                TranscriptionModels.id == space.transcription_model_id
            )
        )
        model = await embedding_model_factory(
            session,
            "embedder",
            is_enabled=True,
            tenant_id=admin_user.tenant_id,
            provider_id=provider_id,
        )
        embedder = {"id": str(model.id)}
    url = f"{SPACES}{space.id}/"
    await _patch(client, headers, url, {"embedding_models": [embedder]})
    created = await client.post(
        f"{url}knowledge/groups/",
        json={"name": "Minutes", "embedding_model": embedder},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _patch(client, headers, url: str, body: dict) -> dict:
    response = await client.patch(url, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _get(client, headers, url: str) -> dict:
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _set_transcription_models(client, headers, space, model_ids: list) -> None:
    updated = await _patch(
        client,
        headers,
        f"{SPACES}{space.id}/",
        {"transcription_models": [{"id": str(model_id)} for model_id in model_ids]},
    )
    assert len(updated["transcription_models"]) == len(model_ids)


async def _set_input(client, headers, app: dict, input_type: str) -> dict:
    return await _patch(
        client,
        headers,
        f"/api/v1/apps/{app['id']}/",
        {"input_fields": [{"type": input_type}]},
    )


async def _create_app(client, headers, space, input_type: str = "text-field") -> dict:
    created = await client.post(
        f"{SPACES}{space.id}/applications/apps/",
        json={"name": "Shorten a letter"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    if input_type == "text-field":
        return created.json()
    return await _set_input(client, headers, created.json(), input_type)


async def _run(client, headers, app: dict, *, file_id: str | None = None):
    body = {"files": [{"id": file_id}]} if file_id else {"text": "Dear neighbour"}
    return await client.post(
        f"/api/v1/apps/{app['id']}/runs/", json=body, headers=headers
    )


async def _add_to_knowledge(client, headers, collection: str, file: tuple):
    return await client.post(
        f"/api/v1/groups/{collection}/info-blobs/upload/",
        files={"file": file},
        headers=headers,
    )


async def _classify(db_container, tenant_id, *, completion: int, transcription: int):
    """Turn on classification with every model of a kind at one level.

    Returns the classification ids by level, with ``None`` for no classification.
    """
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(Tenants)
            .where(Tenants.id == tenant_id)
            .values(security_enabled=True)
        )
        ids: dict[int | None, UUID | None] = {None: None}
        for level in (1, 2, 3):
            row = SecurityClassification(
                name=f"K{level}-{uuid4().hex[:6]}",
                security_level=level,
                tenant_id=tenant_id,
            )
            session.add(row)
            await session.flush()
            ids[level] = row.id
        for table, level in (
            (CompletionModels, completion),
            (EmbeddingModels, completion),
            (TranscriptionModels, transcription),
        ):
            await session.execute(
                sa.update(table)
                .where(table.tenant_id == tenant_id)
                .values(security_classification_id=ids[level])
            )
    return ids


async def _set_model_classification(db_container, model_id, classification_id) -> None:
    """Change a model's own classification; the model stays in its spaces."""
    async with db_container() as container:
        await container.session().execute(
            sa.update(TranscriptionModels)
            .where(TranscriptionModels.id == model_id)
            .values(security_classification_id=classification_id)
        )


async def test_text_app_runs_in_a_space_without_a_transcription_model(
    client, headers, space
):
    await _set_transcription_models(client, headers, space, [])
    app = await _create_app(client, headers, space)

    # The organisation has a default model, but not in this space.
    assert app["transcription_model"] is None
    run = await _run(client, headers, app)

    assert run.status_code == 203, run.text


async def test_text_app_keeps_running_when_the_space_loses_its_transcription_model(
    client, headers, space
):
    app = await _create_app(client, headers, space)
    assert app["transcription_model"]["id"] == str(space.transcription_model_id)
    await _set_transcription_models(client, headers, space, [])

    run = await _run(client, headers, app)

    assert run.status_code == 203, run.text


async def test_app_is_created_in_an_organisation_without_a_transcription_model(
    client, headers, db_container, completion_model_factory
):
    async with db_container() as container:
        await completion_model_factory(container.session(), "gpt", is_default=True)
    created = await client.post(
        SPACES, json={"name": "Citizen service"}, headers=headers
    )
    assert created.status_code == 201, created.text

    app = await _create_app(client, headers, SimpleNamespace(id=created.json()["id"]))

    assert app["transcription_model"] is None
    assert (await _run(client, headers, app)).status_code == 203


@pytest.mark.parametrize("input_type", ["audio-upload", "audio-recorder"])
async def test_audio_app_is_refused_with_its_own_reason_when_the_space_has_no_model(
    client, headers, space, recording, input_type
):
    app = await _create_app(client, headers, space, input_type)
    await _set_transcription_models(client, headers, space, [])

    run = await _run(client, headers, app, file_id=recording)

    assert run.status_code == 400, run.text
    assert run.json()["eneo_error_code"] == ErrorCodes.TRANSCRIPTION_MODEL_UNAVAILABLE
    assert "space settings" in run.json()["message"]


@pytest.mark.parametrize("change", ["leaves-the-space", "is-switched-off"])
async def test_every_answer_about_the_app_says_whether_its_model_may_be_used(
    client, headers, space, db_container, change
):
    created = await _create_app(client, headers, space)
    url = f"/api/v1/apps/{created['id']}/"

    async def answers() -> list[bool]:
        published = await client.post(
            f"{url}publish/", params={"published": True}, headers=headers
        )
        assert published.status_code == 200, published.text
        apps = [
            await _get(client, headers, url),
            await _patch(client, headers, url, {"name": "Transcribe"}),
            await _set_input(client, headers, created, "audio-upload"),
            published.json(),
        ]
        return [app["transcription_model"]["usable_in_space"] for app in apps]

    assert created["transcription_model"]["usable_in_space"] is True
    assert await answers() == [True] * 4

    if change == "leaves-the-space":
        await _set_transcription_models(client, headers, space, [])
    else:
        async with db_container() as container:
            await container.session().execute(
                sa.update(TranscriptionModels)
                .where(TranscriptionModels.id == space.transcription_model_id)
                .values(is_enabled=False)
            )

    assert await answers() == [False] * 4


async def test_app_created_without_a_model_gets_the_space_model_when_it_takes_audio(
    client, headers, space, recording, monkeypatch
):
    await _set_transcription_models(client, headers, space, [])
    app = await _create_app(client, headers, space, "audio-upload")
    assert app["transcription_model"] is None
    refused = await _run(client, headers, app, file_id=recording)
    assert (
        refused.json()["eneo_error_code"] == ErrorCodes.TRANSCRIPTION_MODEL_UNAVAILABLE
    )

    await _set_transcription_models(
        client, headers, space, [space.transcription_model_id]
    )
    log = AsyncMock()
    monkeypatch.setattr(AuditService, "log_async", log)
    app = await _set_input(client, headers, app, "audio-recorder")

    assert app["transcription_model"]["id"] == str(space.transcription_model_id)
    changes = log.await_args.kwargs["metadata"]["changes"]
    assert changes["transcription_model"] == {
        "old": None,
        "new": app["transcription_model"]["nickname"],
    }
    assert (await _run(client, headers, app, file_id=recording)).status_code == 203


@pytest.mark.parametrize(
    ("other_edit", "logged_for_it"),
    [
        (("PATCH", "", {"prompt": {"text": "Be brief"}}), [["prompt"]]),
        (("PATCH", "", {"name": "Minutes"}), [["name"]]),
        (("POST", "publish/?published=false", None), []),
    ],
    ids=["prompt", "name", "unpublish"],
)
async def test_a_model_someone_chooses_is_kept_when_another_edit_overlaps(
    client,
    headers,
    space,
    db_container,
    transcription_model_factory,
    monkeypatch,
    other_edit,
    logged_for_it,
):
    await _set_transcription_models(client, headers, space, [])
    app = await _create_app(client, headers, space, "audio-upload")
    assert app["transcription_model"] is None
    async with db_container() as container:
        newer = await transcription_model_factory(container.session(), "whisper-2")
        newer_id = newer.id
    await _set_transcription_models(
        client, headers, space, [space.transcription_model_id, newer_id]
    )
    url = f"/api/v1/apps/{app['id']}/"
    logged: list[list[str]] = []
    others: list[asyncio.Task] = []

    async def log(self, *, action, metadata, **_):
        if action != ActionType.APP_UPDATED:
            return
        logged.append(list(metadata["changes"]))
        if len(logged) == 1:
            # The choice is written but not committed, so the other edit reads an
            # app without a model and then waits.
            method, path, body = other_edit
            others.append(
                asyncio.create_task(
                    client.request(method, url + path, json=body, headers=headers)
                )
            )
            async with db_container() as observer:
                await wait_until_blocked(observer.session(), others[0])

    monkeypatch.setattr(AuditService, "log_async", log)
    chosen = str(space.transcription_model_id)
    await _patch(client, headers, url, {"transcription_model": {"id": chosen}})
    other = await others[0]
    assert other.status_code == 200, other.text

    # Without the choice the app would have been given the newest model.
    after = await _get(client, headers, url)
    assert after["transcription_model"]["id"] == chosen
    assert logged == [["transcription_model"], *logged_for_it]


@pytest.mark.parametrize("edit", ["choose-another", "rename", "unpublish"])
async def test_an_app_can_be_edited_after_its_model_was_deleted(
    client, headers, space, db_container, transcription_model_factory, edit
):
    app = await _create_app(client, headers, space, "audio-upload")
    url = f"/api/v1/apps/{app['id']}/"
    async with db_container() as container:
        session = container.session()
        other = await transcription_model_factory(session, "whisper-2")
        other_id = str(other.id)
        # A model in use cannot be deleted, unless an app is given it meanwhile.
        await session.execute(
            sa.update(TranscriptionModels)
            .where(TranscriptionModels.id == space.transcription_model_id)
            .values(deleted_at=sa.func.now())
        )
    await _set_transcription_models(client, headers, space, [other_id])
    assert (await _get(client, headers, url))["transcription_model"] is None

    method, path, body = {
        "choose-another": ("PATCH", "", {"transcription_model": {"id": other_id}}),
        "rename": ("PATCH", "", {"name": "Minutes"}),
        "unpublish": ("POST", "publish/?published=false", None),
    }[edit]
    edited = await client.request(method, url + path, json=body, headers=headers)

    assert edited.status_code == 200, edited.text
    model = (await _get(client, headers, url))["transcription_model"]
    assert (model and model["id"]) == (None if edit == "unpublish" else other_id)


async def test_audio_app_keeps_its_model_when_the_space_gets_a_newer_one(
    client, headers, space, db_container, transcription_model_factory
):
    app = await _create_app(client, headers, space, "audio-upload")
    async with db_container() as container:
        newer = await transcription_model_factory(container.session(), "whisper-2")
        newer_id = newer.id
    await _set_transcription_models(
        client, headers, space, [space.transcription_model_id, newer_id]
    )

    app = await _set_input(client, headers, app, "audio-recorder")

    assert app["transcription_model"]["id"] == str(space.transcription_model_id)


async def test_app_is_given_a_model_that_meets_the_space_classification(
    client,
    headers,
    space,
    recording,
    db_container,
    admin_user,
    transcription_model_factory,
):
    await _set_transcription_models(client, headers, space, [])
    waiting = await _create_app(client, headers, space)
    assert waiting["transcription_model"] is None
    async with db_container() as container:
        newer = await transcription_model_factory(container.session(), "whisper-2")
        newer_id = newer.id
    ids = await _classify(
        db_container, admin_user.tenant_id, completion=2, transcription=2
    )
    await _patch(
        client,
        headers,
        f"{SPACES}{space.id}/",
        {"security_classification": {"id": str(ids[2])}},
    )
    await _set_transcription_models(
        client, headers, space, [space.transcription_model_id, newer_id]
    )
    await _set_model_classification(db_container, newer_id, None)

    created = await _create_app(client, headers, space, "audio-upload")
    switched = await _set_input(client, headers, waiting, "audio-upload")

    for app in (created, switched):
        assert app["transcription_model"]["id"] == str(space.transcription_model_id)
        run = await _run(client, headers, app, file_id=recording)
        assert run.status_code == 203, run.text


@pytest.mark.parametrize(
    ("model_level", "status"),
    [(3, 203), (2, 203), (1, 400), (None, 400)],
    ids=["above", "equal", "below", "unclassified"],
)
async def test_recording_only_goes_to_a_model_that_meets_the_space_classification(
    client,
    headers,
    space,
    recording,
    db_container,
    admin_user,
    model_level,
    status,
):
    audio_app = await _create_app(client, headers, space, "audio-upload")
    text_app = await _create_app(client, headers, space)
    ids = await _classify(
        db_container, admin_user.tenant_id, completion=2, transcription=2
    )
    await _patch(
        client,
        headers,
        f"{SPACES}{space.id}/",
        {"security_classification": {"id": str(ids[2])}},
    )
    await _set_model_classification(
        db_container, space.transcription_model_id, ids[model_level]
    )

    saved = await _get(client, headers, f"/api/v1/apps/{audio_app['id']}/")
    [offered] = (await _get(client, headers, f"{SPACES}{space.id}/"))[
        "transcription_models"
    ]
    audio = await _run(client, headers, audio_app, file_id=recording)
    text = await _run(client, headers, text_app)

    # Both say beforehand what the run answers, so nobody records in vain.
    assert saved["transcription_model"]["usable_in_space"] is (status == 203)
    assert offered["usable_in_space"] is (status == 203)
    assert audio.status_code == status, audio.text
    if status == 400:
        assert (
            audio.json()["eneo_error_code"]
            == ErrorCodes.TRANSCRIPTION_MODEL_UNAVAILABLE
        )
    assert text.status_code == 203, text.text


@pytest.mark.parametrize(
    ("model", "status"),
    [("in-the-space", 202), ("not-in-the-space", 400), ("below-the-space", 400)],
)
async def test_audio_for_knowledge_is_refused_before_it_is_queued(
    client,
    headers,
    space,
    collection,
    meeting,
    db_container,
    admin_user,
    model,
    status,
):
    if model == "not-in-the-space":
        await _set_transcription_models(client, headers, space, [])
    if model == "below-the-space":
        ids = await _classify(
            db_container, admin_user.tenant_id, completion=2, transcription=2
        )
        classification = {"security_classification": {"id": str(ids[2])}}
        await _patch(client, headers, f"{SPACES}{space.id}/", classification)
        await _set_model_classification(
            db_container, space.transcription_model_id, ids[1]
        )

    audio = await _add_to_knowledge(client, headers, collection, meeting)
    text = await _add_to_knowledge(
        client, headers, collection, ("minutes.txt", b"We meet at nine", "text/plain")
    )

    assert audio.status_code == status, audio.text
    assert text.status_code == 202, text.text
    queued = [text.json()["id"]]
    if status == 202:
        queued.append(audio.json()["id"])
    else:
        assert (
            audio.json()["eneo_error_code"]
            == ErrorCodes.KNOWLEDGE_TRANSCRIPTION_MODEL_UNAVAILABLE
        )
    # A job for the refused file would fail later and ask people to try again.
    jobs = (await _get(client, headers, "/api/v1/jobs/"))["items"]
    assert {job["id"] for job in jobs} == set(queued)


async def test_raising_the_classification_only_warns_about_apps_that_take_audio(
    client, headers, space, db_container, admin_user
):
    audio_app = await _create_app(client, headers, space, "audio-recorder")
    text_app = await _create_app(client, headers, space)
    assert text_app["transcription_model"] is not None
    ids = await _classify(
        db_container, admin_user.tenant_id, completion=3, transcription=1
    )

    preview = await client.get(
        f"{SPACES}{space.id}/security_classification/{ids[2]}/impact-analysis/",
        headers=headers,
    )

    assert preview.status_code == 200, preview.text
    assert [app["id"] for app in preview.json()["apps"]] == [audio_app["id"]]


@pytest.fixture
def transcribe(monkeypatch) -> AsyncMock:
    async def answer(self, *, model, **_):
        return CompletionModelResponse(
            completion=Completion(text="A shorter letter"),
            model=model,
            total_token_count=5,
        )

    transcribe = AsyncMock(return_value="meeting transcript")
    monkeypatch.setattr(Transcriber, "transcribe_from_filepath", transcribe)
    monkeypatch.setattr(CompletionService, "get_response", answer)
    return transcribe


async def _take(work, job_id: str) -> None:
    """Let the worker do the queued job."""
    delivery = ArqJob(job_id, redis=job_manager._redis)
    async with asyncio.timeout(5):
        while (info := await delivery.info()) is None:
            await asyncio.sleep(0.01)
    [params] = info.args
    await work({"job_id": job_id}, params)


async def _work(client, headers, db_container, run) -> str:
    """Let the worker take the queued run, and return the status it ends with."""
    assert run.status_code == 203, run.text
    run_id = run.json()["id"]
    async with db_container() as container:
        job_id = await container.session().scalar(
            sa.select(AppRuns.job_id).where(AppRuns.id == UUID(run_id))
        )
    await _take(app_run_worker.run_app, str(job_id))
    finished = await client.get(f"/api/v1/app-runs/{run_id}/", headers=headers)
    assert finished.status_code == 200, finished.text
    return finished.json()["status"]


async def test_queued_recording_is_not_sent_to_a_model_the_space_has_lost(
    client, headers, space, recording, db_container, transcribe
):
    app = await _create_app(client, headers, space, "audio-upload")
    run = await _run(client, headers, app, file_id=recording)
    # The app takes text by the time the worker starts, but the run has audio.
    await _set_input(client, headers, app, "text-field")
    await _set_transcription_models(client, headers, space, [])

    assert await _work(client, headers, db_container, run) == "failed"
    transcribe.assert_not_awaited()


async def test_queued_text_is_answered_when_the_app_has_started_to_take_audio(
    client, headers, space, db_container, transcribe
):
    app = await _create_app(client, headers, space)
    run = await _run(client, headers, app)
    await _set_input(client, headers, app, "audio-upload")
    await _set_transcription_models(client, headers, space, [])

    assert await _work(client, headers, db_container, run) == "complete"
    transcribe.assert_not_awaited()


async def test_queued_recording_is_transcribed_with_the_model_of_the_space(
    client, headers, space, recording, db_container, transcribe
):
    app = await _create_app(client, headers, space, "audio-upload")
    run = await _run(client, headers, app, file_id=recording)

    assert await _work(client, headers, db_container, run) == "complete"
    model = transcribe.await_args.kwargs["transcription_model"]
    assert model.id == space.transcription_model_id


async def test_queued_knowledge_audio_is_not_sent_to_a_model_the_space_has_lost(
    client, headers, space, collection, meeting, monkeypatch
):
    transcribe = AsyncMock()
    monkeypatch.setattr(Transcriber, "transcribe_prepared_from_filepath", transcribe)
    added = await _add_to_knowledge(client, headers, collection, meeting)
    assert added.status_code == 202, added.text
    await _set_transcription_models(client, headers, space, [])

    job_id = added.json()["id"]
    await _take(worker_routes.transcription, job_id)

    job = await _get(client, headers, f"/api/v1/jobs/{job_id}/")
    assert job["status"] == "failed"
    transcribe.assert_not_awaited()
