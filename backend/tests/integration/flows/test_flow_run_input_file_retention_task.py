"""The five-minute removal of files uploaded to a flow's runs.

A file goes once its flow's time in hours has passed since its upload, with
every use of it. The runs that received it stay, and their steps record when
it went. A file a run still has to read, or one under a hold, stays.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.data_retention.application.retention_readback import (
    RetentionReadback,
    RetentionReadbackFailed,
)
from eneo.data_retention.application.retention_runner import RetentionRunReport
from eneo.data_retention.domain.retention import RetentionJobOutcome
from eneo.database.database import sessionmanager
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.files_table import Files
from eneo.database.tables.flow_tables import (
    FlowLiveTranscripts,
    FlowRetentionHolds,
    FlowRuns,
    FlowRunStepInputFiles,
    FlowRuntimeUploadedFiles,
    Flows,
    FlowStepResults,
)
from eneo.database.tables.spaces_table import Spaces
from eneo.files.file_models import FileContentVariant, FileType
from eneo.flows.api.flow_assembler import FlowAssembler
from eneo.flows.application.flow_run_history_retention_task import (
    FLOW_RUN_HISTORY_TASK,
)
from eneo.flows.application.flow_run_input_file_retention_task import (
    FLOW_RUN_INPUT_FILES_TASK,
)
from eneo.flows.infrastructure.flow_run_repo import FlowRunRepository
from eneo.main.config import get_settings
from eneo.main.retention_tasks import retention_task_registrations
from tests.integration.data_retention.retention_support import (
    run_registered_retention,
)
from tests.integration.test_flow_runtime_retention_cleanup import (
    FlowRuntimeRetentionFixture,
    _create_durable_file,
    _create_flow_runtime_fixture,
)

SPACE_DAYS = 120
HOURS = 70


@pytest.fixture
async def space(retention_session: AsyncSession, space_factory) -> Spaces:
    return await space_factory(
        retention_session,
        f"Uploaded file retention space {uuid4()}",
        data_retention_days=SPACE_DAYS,
    )


@pytest.fixture
async def assistant(
    retention_session: AsyncSession,
    space: Spaces,
    admin_user,
    completion_model_factory,
) -> Assistants:
    model = await completion_model_factory(retention_session, "gpt-4")
    assistant = Assistants(
        name="Uploaded file retention assistant",
        description="Uploaded file retention",
        user_id=admin_user.id,
        space_id=space.id,
        completion_model_id=model.id,
        completion_model_kwargs={},
        logging_enabled=True,
        is_default=False,
        published=False,
        data_retention_days=None,
    )
    retention_session.add(assistant)
    await retention_session.flush()
    return assistant


async def _run_with_upload(
    session: AsyncSession,
    *,
    tenant,
    user,
    space: Spaces,
    assistant: Assistants,
    days_old: int,
    hours: int | None = HOURS,
) -> FlowRuntimeRetentionFixture:
    """A finished run whose step received one file, uploaded `days_old` days
    ago to a flow with `hours` as its time for uploaded files."""
    fixture = await _create_flow_runtime_fixture(
        session,
        tenant=tenant,
        user=user,
        space=space,
        assistant=assistant,
        days_old=days_old,
        marked=True,
    )
    await session.execute(
        update(Flows)
        .where(Flows.id == fixture.flow.id)
        .values(flow_run_input_file_retention_hours=hours)
    )
    return fixture


async def _retain(
    session: AsyncSession,
    *,
    task: str = FLOW_RUN_INPUT_FILES_TASK,
    now: datetime | None = None,
) -> RetentionRunReport:
    return await run_registered_retention(
        session, task_name=task, now=now or datetime.now(timezone.utc)
    )


async def _has_due(session: AsyncSession) -> bool:
    [registration] = [
        task
        for task in retention_task_registrations(
            get_settings(), now=datetime.now(timezone.utc)
        )
        if task.name == FLOW_RUN_INPUT_FILES_TASK
    ]
    return await registration.build(session).has_due()


async def _file_exists(session: AsyncSession, file_id: UUID) -> bool:
    return await session.scalar(select(Files.id).where(Files.id == file_id)) is not None


async def _uses(session: AsyncSession, file_id: UUID) -> int:
    """The upload row and the bindings that still point at the file."""
    total = 0
    for table in (FlowRuntimeUploadedFiles, FlowRunStepInputFiles):
        total += (
            await session.scalar(
                select(func.count()).select_from(table).where(table.file_id == file_id)
            )
            or 0
        )
    return total


async def _removed_at(session: AsyncSession, step_result_id: UUID) -> datetime | None:
    return await session.scalar(
        select(FlowStepResults.runtime_input_files_removed_at).where(
            FlowStepResults.id == step_result_id
        )
    )


def _counts(report: RetentionRunReport) -> dict[str, int]:
    return {key: value for key, value in report.counts.items() if value}


def _blocked(report: RetentionRunReport) -> dict[str, int]:
    return {key: value for key, value in report.blocked.items() if value}


async def test_a_flows_time_removes_its_due_uploads_and_keeps_their_runs(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    """Mutants: a file taken before its hours have passed; a flow without a
    time losing its files; the run going with its file; the step left
    unmarked; the generated file going with the uploaded one."""
    session = retention_session
    args = dict(tenant=test_tenant, user=admin_user, space=space, assistant=assistant)
    due = await _run_with_upload(session, days_old=3, **args)
    history = {
        "runtime_input": {
            "files": [{"name": "meeting.txt", "checksum": "abc"}],
            "source_headers": [{"file_name": "meeting.txt"}],
            "text": "Meeting notes",
        }
    }
    await session.execute(
        update(FlowStepResults)
        .where(FlowStepResults.id == due.step_result.id)
        .values(input_payload_json=history)
    )
    young = await _run_with_upload(session, days_old=2, **args)
    no_time = await _run_with_upload(session, days_old=30, hours=None, **args)
    assert await _has_due(session)

    report = await _retain(session)

    assert report.outcome is RetentionJobOutcome.SUCCEEDED, report
    assert not _blocked(report), report
    counts = _counts(report)
    assert counts["input_files.input_files_deleted"] == 1, counts
    assert counts["input_files.input_file_bindings_deleted"] == 1, counts
    assert counts["input_files.steps_marked"] == 1, counts
    assert counts["input_files.input_primary_bytes"] == 128, counts
    assert not await _file_exists(session, due.runtime_input_file.id)
    assert await _uses(session, due.runtime_input_file.id) == 0
    assert await session.scalar(select(FlowRuns.id).where(FlowRuns.id == due.run.id))
    assert await _file_exists(session, due.generated_file.id)
    assert await _removed_at(session, due.step_result.id) is not None
    assert (
        await session.scalar(
            select(FlowStepResults.input_payload_json).where(
                FlowStepResults.id == due.step_result.id
            )
        )
        == history
    )
    for kept in (young, no_time):
        assert await _file_exists(session, kept.runtime_input_file.id)
        assert await _uses(session, kept.runtime_input_file.id) == 2
        assert await _removed_at(session, kept.step_result.id) is None
    assert not await _has_due(session)
    RetentionReadback([FLOW_RUN_INPUT_FILES_TASK]).add_round([report])


async def test_a_file_no_run_used_goes_with_its_live_text(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    """Mutants: an upload that never reached a run staying for ever; the live
    text of a removed recording staying readable."""
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=0,
    )
    uploaded_at = datetime.now(timezone.utc) - timedelta(hours=HOURS + 1)
    recording = await _add_upload(
        session, fixture, test_tenant, admin_user, uploaded_at
    )
    session.add(
        FlowLiveTranscripts(
            tenant_id=test_tenant.id,
            user_id=admin_user.id,
            flow_id=fixture.flow.id,
            flow_version=1,
            step_id=fixture.step_id,
            model_id=uuid4(),
            recording_id="recording-1",
            text="Hej.",
            segments=None,
            received_audio_seconds=1.0,
            expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            bound_file_id=recording.id,
            bound_file_ids=[recording.id],
        )
    )
    await session.flush()

    report = await _retain(session)

    counts = _counts(report)
    assert counts["input_files.input_files_deleted"] == 1, counts
    assert counts["input_files.live_transcripts_deleted"] == 1, counts
    assert not await _file_exists(session, recording.id)
    assert not await session.scalar(
        select(func.count())
        .select_from(FlowLiveTranscripts)
        .where(FlowLiveTranscripts.flow_id == fixture.flow.id)
    )
    # The run's own file is younger than the flow's time.
    assert await _file_exists(session, fixture.runtime_input_file.id)


async def test_a_file_a_run_still_has_to_read_stays_until_the_step_has_read_it(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    """A queued or running step keeps its file past the flow's time; a run
    that waits for review after the step has read it does not. Mutants: a
    file removed under a step that has not run; a review that keeps the file."""
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=3,
    )
    file_id = fixture.runtime_input_file.id
    await session.execute(
        update(FlowRuns)
        .where(FlowRuns.id == fixture.run.id)
        .values(status="running", execution_heartbeat_at=datetime.now(timezone.utc))
    )
    await session.execute(
        update(FlowStepResults)
        .where(FlowStepResults.id == fixture.step_result.id)
        .values(status="running")
    )

    waiting = await _retain(session)

    assert not _counts(waiting) and not _blocked(waiting), waiting
    assert await _file_exists(session, file_id)
    assert not await _has_due(session)

    await session.execute(
        update(FlowRuns)
        .where(FlowRuns.id == fixture.run.id)
        .values(status="awaiting_review")
    )
    await session.execute(
        update(FlowStepResults)
        .where(FlowStepResults.id == fixture.step_result.id)
        .values(status="completed")
    )

    report = await _retain(session)

    assert _counts(report)["input_files.input_files_deleted"] == 1, report
    assert not await _file_exists(session, file_id)
    assert await _removed_at(session, fixture.step_result.id) is not None


@pytest.mark.parametrize("held", ["flow", "run"])
async def test_a_hold_keeps_the_uploaded_file(
    retention_session: AsyncSession,
    test_tenant,
    admin_user,
    space,
    assistant,
    held: str,
):
    """Mutant: a hold on the flow, or on a run that received the file, keeps
    the run but not the file it was placed to keep."""
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=3,
    )
    now = datetime.now(timezone.utc)
    session.add(
        FlowRetentionHolds(
            tenant_id=test_tenant.id,
            flow_id=fixture.flow.id,
            flow_run_id=fixture.run.id if held == "run" else None,
            reason="Recorded request",
            review_by=now + timedelta(days=30),
            created_by_actor={"type": "user", "id": str(admin_user.id)},
            created_at=now,
        )
    )
    await session.flush()

    report = await _retain(session)

    assert not _counts(report) and not _blocked(report), report
    assert await _file_exists(session, fixture.runtime_input_file.id)
    assert await _removed_at(session, fixture.step_result.id) is None


async def test_a_file_two_runs_received_is_removed_once_and_marks_both(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    """Mutant: the file kept because a second run points at it, or only the
    first run's step marked."""
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=3,
    )
    at = datetime.now(timezone.utc) - timedelta(days=1)
    second = FlowRuns(
        id=uuid4(),
        flow_id=fixture.flow.id,
        flow_version=1,
        principal_type="user",
        principal_user_id=admin_user.id,
        tenant_id=test_tenant.id,
        trace_id=uuid4(),
        status="completed",
        started_at=at,
        finished_at=at,
        input_payload_json={},
        output_payload_json={},
        created_at=at,
        updated_at=at,
    )
    session.add(second)
    await session.flush()
    step = dict(
        flow_run_id=second.id,
        flow_id=fixture.flow.id,
        tenant_id=test_tenant.id,
        step_id=fixture.step_id,
        step_order=1,
    )
    second_result = FlowStepResults(
        **step,
        assistant_id=fixture.step_result.assistant_id,
        input_payload_json={},
        output_payload_json={},
        model_parameters_json={},
        status="completed",
    )
    session.add(second_result)
    session.add(
        FlowRunStepInputFiles(
            **step, attempt_no=1, file_id=fixture.runtime_input_file.id, ordinal=0
        )
    )
    await session.flush()

    report = await _retain(session)

    counts = _counts(report)
    assert counts["input_files.input_files_deleted"] == 1, counts
    assert counts["input_files.input_file_bindings_deleted"] == 2, counts
    assert counts["input_files.steps_marked"] == 2, counts
    assert not await _file_exists(session, fixture.runtime_input_file.id)
    assert await _removed_at(session, fixture.step_result.id) is not None
    assert await _removed_at(session, second_result.id) is not None


async def test_a_file_a_run_is_being_started_on_stays_as_locked(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    """A run that is being started holds the upload's row until it commits.
    Mutants: the file removed under it; a wait on the row; a locked file
    counted as removed, or the pass reported as clean."""
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=3,
    )
    file_id = fixture.runtime_input_file.id
    await session.commit()

    async with sessionmanager.session() as binder, binder.begin():
        await binder.execute(
            select(FlowRuntimeUploadedFiles.file_id)
            .where(FlowRuntimeUploadedFiles.file_id == file_id)
            .with_for_update(key_share=True)
        )

        report = await _retain(session)

    assert _blocked(report) == {"input_files.input_file_locked": 1}, report
    assert not _counts(report), report
    assert await _file_exists(session, file_id)
    assert await _removed_at(session, fixture.step_result.id) is None
    with pytest.raises(RetentionReadbackFailed, match="input_file_locked"):
        RetentionReadback([FLOW_RUN_INPUT_FILES_TASK]).add_round([report])


async def test_the_run_goes_by_its_own_time_after_its_file(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    """Mutant: a run whose uploaded file went first can no longer be removed,
    or its removal reports a file it no longer has."""
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=SPACE_DAYS + 1,
    )
    await _retain(session)
    assert not await _file_exists(session, fixture.runtime_input_file.id)

    report = await _retain(session, task=FLOW_RUN_HISTORY_TASK)

    assert not _blocked(report), report
    counts = _counts(report)
    assert counts["runs.runs_deleted"] == 1, counts
    assert "runs.uploads_released" not in counts, counts
    assert not await session.scalar(
        select(FlowRuns.id).where(FlowRuns.id == fixture.run.id)
    )
    assert not await _file_exists(session, fixture.generated_file.id)


@pytest.mark.parametrize("retry", [True, False], ids=["retry", "regeneration"])
async def test_replay_and_removal_serialize(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant, retry
):
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=3,
    )
    run_id, tenant_id = fixture.run.id, test_tenant.id
    file_id = fixture.runtime_input_file.id
    await session.commit()

    async def read_replay_step(reader: AsyncSession):
        repo = FlowRunRepository(reader)
        await repo.lock_step_results_for_replay(run_id=run_id, tenant_id=tenant_id)
        read = repo.list_step_result_identities if retry else repo.list_step_results
        [step] = await read(run_id=run_id, tenant_id=tenant_id)
        return step

    async with sessionmanager.session() as replay, replay.begin():
        assert (await read_replay_step(replay)).runtime_input_files_removed_at is None
        report = await _retain(session)
        assert _blocked(report) == {"input_files.input_file_locked": 1}
        assert await _uses(replay, file_id) == 2

    await _retain(session)
    await session.commit()
    async with sessionmanager.session() as replay, replay.begin():
        assert (
            await read_replay_step(replay)
        ).runtime_input_files_removed_at is not None
        assert await _uses(replay, file_id) == 0


async def _add_upload(session, fixture, test_tenant, admin_user, uploaded_at):
    recording = await _create_durable_file(
        session,
        tenant_id=test_tenant.id,
        user_id=admin_user.id,
        name="recording.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
        payload=b"a" * 64,
        variant=FileContentVariant.EXTRACTED_TEXT,
        created_at=uploaded_at,
    )
    session.add(
        FlowRuntimeUploadedFiles(
            file_id=recording.id,
            flow_id=fixture.flow.id,
            tenant_id=test_tenant.id,
            uploaded_for_step_id=fixture.step_id,
            owner_type="user",
            owner_user_id=admin_user.id,
            owner_service_id=None,
            created_at=uploaded_at,
            updated_at=uploaded_at,
        )
    )
    await session.flush()
    return recording


async def test_first_removal_preserves_later_upload_and_timestamp(
    retention_session: AsyncSession, test_tenant, admin_user, space, assistant
):
    session = retention_session
    fixture = await _run_with_upload(
        session,
        tenant=test_tenant,
        user=admin_user,
        space=space,
        assistant=assistant,
        days_old=3,
    )
    now = datetime.now(timezone.utc)
    later = await _add_upload(session, fixture, test_tenant, admin_user, now)
    session.add(
        FlowRunStepInputFiles(
            flow_run_id=fixture.run.id,
            flow_id=fixture.flow.id,
            tenant_id=test_tenant.id,
            step_id=fixture.step_id,
            step_order=1,
            attempt_no=1,
            file_id=later.id,
            ordinal=1,
        )
    )
    await session.flush()

    async def poll():
        status = await FlowRunRepository(session).get_status(
            run_id=fixture.run.id, flow_id=fixture.flow.id, tenant_id=test_tenant.id
        )
        return FlowAssembler.to_run_status_public(status)

    original = await poll()
    assert original.input_files_revision
    assert (await poll()).input_files_revision == original.input_files_revision
    await _retain(session, now=now)
    partial = await poll()
    assert partial.input_files_revision != original.input_files_revision
    assert not await _file_exists(session, fixture.runtime_input_file.id)
    assert await _uses(session, later.id) == 2
    first = await _removed_at(session, fixture.step_result.id)
    assert first is not None
    await session.commit()
    await _retain(session, now=now + timedelta(hours=HOURS))
    assert not await _file_exists(session, later.id)
    assert await _removed_at(session, fixture.step_result.id) == first
    complete = await poll()
    assert complete.revision == partial.revision == original.revision
    assert complete.input_files_revision
    assert complete.input_files_revision not in {
        original.input_files_revision,
        partial.input_files_revision,
    }
    assert (await poll()).input_files_revision == complete.input_files_revision
