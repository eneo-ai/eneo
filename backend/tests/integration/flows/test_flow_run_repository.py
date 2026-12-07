from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import cast
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from eneo.authentication.auth_models import ApiKeyOwnership, ApiKeyPermission
from eneo.authentication.principal_types import PrincipalType
from eneo.database.database import sessionmanager
from eneo.database.tables.api_keys_v2_table import ApiKeysV2
from eneo.database.tables.flow_tables import (
    FlowRuns,
    FlowStepAttemptResolvedInputs,
    FlowStepAttempts,
    FlowStepResults,
)
from eneo.database.tables.service_principals_table import ServicePrincipals
from eneo.flows import FlowRepository, FlowVersionRepository
from eneo.flows.application.flow_run_evidence_bundle import _dump_attempt_record
from eneo.flows.application.flow_run_evidence_service import (
    EVIDENCE_EXPORT_SERIALIZED_ROW_FLOOR_BYTES,
)
from eneo.flows.application.flow_run_terminalization import FlowRunTerminalizer
from eneo.flows.domain.flow import (
    Flow,
    FlowRun,
    FlowRunStatus,
    FlowStep,
    FlowStepAttempt,
    FlowStepAttemptStatus,
    FlowStepResult,
    FlowStepResultStatus,
)
from eneo.flows.domain.flow_run_exceptions import FlowRunPersistenceInvariantError
from eneo.flows.domain.flow_run_listing import (
    FlowRunListing,
    FlowRunListOrder,
    FlowRunListSort,
)
from eneo.flows.domain.flow_run_recovery_policy import (
    FLOW_DISPATCH_MAX_ATTEMPTS,
)
from eneo.flows.domain.flow_step_attempt_input import (
    FlowStepAttemptCompletionConfiguration,
    FlowStepAttemptExecutionInput,
    FlowStepAttemptInputConflictError,
    FlowStepAttemptInputWriteError,
    FlowStepAttemptStart,
    parse_flow_step_attempt_input,
)
from eneo.flows.domain.forwarding_facts import (
    ForwardingEdgeFacts,
    ForwardingFacts,
    not_measured_forwarding_facts,
)
from eneo.flows.enums import FLOW_RUN_STATUS_FILTER_ORDER, FlowRunLifecycleSource
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_run_error import (
    FlowRunDispatchError,
    FlowRunDispatchErrorKind,
    FlowRunError,
)
from eneo.flows.flow_run_input_envelope import (
    FLOW_INPUT_TRANSCRIPTION_KEY,
    FlowRunInputEnvelopePatch,
)
from eneo.flows.flow_run_provenance import (
    FlowResolvedInputEdges,
    FlowResolvedInputEdgesConflictError,
    FlowResolvedInputEdgesUnavailableError,
    parse_attempt_provenance,
    parse_resolved_input_edges,
)
from eneo.flows.infrastructure.flow_run_repo import (
    FlowRunDispatchRedriveGenerationConflict,
    FlowRunRepository,
    _attempt_evidence_logical_bytes,
)
from eneo.flows.infrastructure.flow_run_review_checkpoint_repo import (
    FlowRunReviewCheckpointRepository,
)
from eneo.flows.principal import FlowPrincipal
from eneo.flows.runtime.step_result_builder import (
    build_activated_attempt_input,
    build_terminal_attempt_input,
)
from tests.flow_snapshot_fixtures import assistant_snapshot
from tests.integration.flows.statement_capture_support import (
    CapturedStatement,
    capture_queries,
)
from tests.integration.flows.test_flow_run_listing_and_evidence_measurement import (
    _decode_explain,
    _json_object,
)


def _plan_nodes(plan: dict[str, object]) -> Iterator[dict[str, object]]:
    yield plan
    children = plan.get("Plans")
    if not isinstance(children, list):
        return
    for child in children:
        child_plan = _json_object(child, label="plan node")
        yield from _plan_nodes(child_plan)


def _rows_produced(node: dict[str, object]) -> int:
    actual_rows = node.get("Actual Rows", 0)
    actual_loops = node.get("Actual Loops", 0)
    assert isinstance(actual_rows, (int, float))
    assert isinstance(actual_loops, (int, float))
    return int(actual_rows * actual_loops)


def _scan_rows_examined(node: dict[str, object]) -> int:
    actual_loops = node.get("Actual Loops", 0)
    assert isinstance(actual_loops, (int, float))
    examined_per_loop = node.get("Actual Rows", 0)
    assert isinstance(examined_per_loop, (int, float))
    for key in ("Rows Removed by Filter", "Rows Removed by Index Recheck"):
        removed = node.get(key, 0)
        assert isinstance(removed, (int, float))
        examined_per_loop += removed
    return int(examined_per_loop * actual_loops)


def _build_flow(
    *,
    tenant_id: UUID,
    space_id: UUID,
    user_id: UUID,
    assistant_id: UUID,
) -> Flow:
    return Flow(
        id=None,
        tenant_id=tenant_id,
        space_id=space_id,
        name="Run creation flow",
        description="Flow used for run repository tests.",
        created_by_user_id=user_id,
        owner_user_id=user_id,
        published_version=None,
        metadata_json=None,
        data_retention_days=30,
        created_at=None,
        updated_at=None,
        steps=[
            FlowStep(
                id=None,
                flow_id=uuid4(),
                tenant_id=tenant_id,
                assistant_id=assistant_id,
                step_order=1,
                user_description="Step one",
                input_source="flow_input",
                input_type="text",
                input_contract=None,
                output_mode="pass_through",
                output_type="json",
                output_contract={"type": "object"},
                input_bindings={"question": "{{flow.input.question}}"},
                output_classification_override=None,
                input_config=None,
                output_config=None,
            ),
            FlowStep(
                id=None,
                flow_id=uuid4(),
                tenant_id=tenant_id,
                assistant_id=assistant_id,
                step_order=2,
                user_description="Step two",
                input_source="previous_step",
                input_type="json",
                input_contract=None,
                output_mode="pass_through",
                output_type="json",
                output_contract={"type": "object"},
                input_bindings={"summary": "{{step_1.output.summary}}"},
                output_classification_override=None,
                input_config=None,
                output_config=None,
            ),
        ],
    )


@dataclass(frozen=True)
class _AttemptProvenanceTestContext:
    run_id: UUID
    flow_id: UUID
    step_id: UUID
    tenant_id: UUID
    trace_id: UUID
    attempt_start: FlowStepAttemptStart


def _resolved_input_aggregate(*, binding_ref: str) -> FlowResolvedInputEdges:
    return FlowResolvedInputEdges.model_validate(
        {
            "schema_version": 1,
            "edges": [
                {
                    "binding_ref": binding_ref,
                    "source": {
                        "kind": "flow_input",
                        "selector": {"kind": "json_path", "path": ["question"]},
                    },
                    "selection": {
                        "encoding": "utf8",
                        "sha256": "a" * 64,
                        "byte_size": 12,
                    },
                }
            ],
        }
    )


async def _activate_test_attempt(
    *,
    repo: FlowRunRepository,
    context: _AttemptProvenanceTestContext,
    aggregate: FlowResolvedInputEdges,
    attempt_start: FlowStepAttemptStart | None = None,
) -> FlowStepAttempt | None:
    return await repo.activate_step_attempt(
        run_id=context.run_id,
        step_id=context.step_id,
        attempt_no=1,
        tenant_id=context.tenant_id,
        resolved_input_edges=aggregate,
        attempt_input=build_activated_attempt_input(
            start=attempt_start,
            completion_configuration=(
                FlowStepAttemptCompletionConfiguration(
                    preferred_model_parameters={"temperature": 0.2}
                )
                if attempt_start is not None
                else None
            ),
            execution_inputs=(
                FlowStepAttemptExecutionInput(
                    question="Exact repository test question",
                    effective_prompt="Exact repository test prompt",
                    assistant_context_version=1,
                ),
            )
            if attempt_start is not None
            else (),
        ),
    )


@pytest.fixture
async def attempt_provenance_context(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
) -> _AttemptProvenanceTestContext:
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows attempt provenance space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow attempt provenance assistant",
            model.id,
            space_id=space.id,
        )
        flow = await FlowRepository(session=session).create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run = await FlowRunRepository(session=session).create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "attempt-provenance"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        return _AttemptProvenanceTestContext(
            run_id=run.id,
            flow_id=flow.id,
            step_id=flow.steps[0].id,
            tenant_id=admin_user.tenant_id,
            trace_id=run.trace_id,
            attempt_start=FlowStepAttemptStart(
                requested_model="openai/gpt-4o-mini",
                provider="openai",
                resolved_timeout_seconds=600,
                input_text_length=10,
                input_tokens_estimate=3,
            ),
        )


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["reused_prefix", "reviewed_transcript_snapshot"])
@pytest.mark.parametrize("review_established", [False, True])
async def test_seed_validated_prefix_copies_results_without_provider_usage(
    attempt_provenance_context, admin_user, db_container, kind, review_established
):
    from eneo.database.tables.files_table import Files
    from eneo.database.tables.flow_tables import (
        FlowRunStepInputFiles,
        FlowRuntimeUploadedFiles,
    )
    from eneo.files.file_models import FileType
    from eneo.flows.domain.transcript_regeneration import FlowRunPrefixSeed
    from eneo.flows.infrastructure.flow_provider_call_repo import (
        FlowProviderCallRepository,
    )
    from eneo.flows.infrastructure.flow_run_history_purge_repo import (
        FlowRunHistoryPurgeRepository,
    )

    context = attempt_provenance_context
    async with db_container(user=admin_user) as container:
        session = container.session()
        repo = FlowRunRepository(session=session)
        source = (
            await repo.list_step_results(
                run_id=context.run_id, tenant_id=context.tenant_id
            )
        )[0].model_copy(
            update={
                "status": FlowStepResultStatus.COMPLETED,
                "current_attempt_no": 3,
                "input_payload_json": {"text": "Source input"},
                "output_payload_json": {"text": "Approved output"},
                "flow_step_execution_hash": "a" * 64,
                "num_tokens_input": 11,
                "num_tokens_output": 23,
                "runtime_input_files_removed_at": datetime(
                    2026, 5, 4, 8, 30, tzinfo=timezone.utc
                ),
            }
        )
        file = await container.file_service().save_generated_file(
            payload=b"Shared source input",
            name="retry-input.txt",
            mimetype="text/plain",
            file_type=FileType.TEXT,
        )
        session.add(
            FlowRuntimeUploadedFiles(
                file_id=file.id,
                flow_id=context.flow_id,
                tenant_id=context.tenant_id,
                uploaded_for_step_id=context.step_id,
                owner_type="user",
                owner_user_id=admin_user.id,
            )
        )
        await session.flush()
        session.add(
            FlowRunStepInputFiles(
                flow_run_id=context.run_id,
                flow_id=context.flow_id,
                tenant_id=context.tenant_id,
                step_id=context.step_id,
                step_order=1,
                attempt_no=1,
                ordinal=1,
                file_id=file.id,
            )
        )
        await session.flush()
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == context.run_id)
            .values(status="failed", evidence_classification_level=None)
        )
        child = await repo.create(
            flow_id=context.flow_id,
            flow_version=1,
            tenant_id=context.tenant_id,
            principal_user_id=admin_user.id,
            input_payload_json={"question": "Retry"},
            step_input_files=[
                {"step_id": context.step_id, "step_order": 1, "file_ids": [file.id]}
            ],
            preseed_steps=[
                {
                    "step_id": context.step_id,
                    "assistant_id": source.assistant_id,
                    "step_order": 1,
                }
            ],
        )
        await repo.seed_validated_prefix(
            run=child,
            seed=FlowRunPrefixSeed(
                source_run_id=context.run_id,
                results=(source,),
                provenance={"source_run_id": str(context.run_id), "request_hash": "r"},
                kind=kind,
                review_established_step_ids=(
                    frozenset({source.step_id}) if review_established else frozenset()
                ),
            ),
        )
        results = await repo.list_step_results(
            run_id=child.id, tenant_id=context.tenant_id
        )
        assert len(results) == 1
        # Kills: the seed copy reading a source without a recorded level as 0,
        # which would release the imported evidence as unclassified.
        assert (
            await session.scalar(
                sa.select(FlowRuns.evidence_classification_level).where(
                    FlowRuns.id == child.id
                )
            )
        ) is None
        imported = results[0]
        assert imported.status == FlowStepResultStatus.COMPLETED
        assert imported.current_attempt_no == 1
        assert imported.input_payload_json == {"text": "Source input"}
        assert imported.output_payload_json == {"text": "Approved output"}
        assert imported.flow_step_execution_hash == "a" * 64
        assert imported.num_tokens_input == imported.num_tokens_output == 0
        # The imported step says what its source says about its files.
        assert imported.runtime_input_files_removed_at == datetime(
            2026, 5, 4, 8, 30, tzinfo=timezone.utc
        )
        assert imported.model_parameters_json == {
            "mode": kind,
            "source_run_id": str(context.run_id),
        }
        attempts = (
            await repo.list_step_attempts(run_id=child.id, tenant_id=context.tenant_id)
        ).attempts
        assert len(attempts) == 1
        attempt = attempts[0]
        assert attempt.status == FlowStepAttemptStatus.COMPLETED
        assert attempt.attempt_no == 1
        assert attempt.input_payload_json == imported.input_payload_json
        assert attempt.output_payload_json == imported.output_payload_json
        assert attempt.num_tokens_input == attempt.num_tokens_output == 0
        parsed = parse_attempt_provenance(attempt.provenance_json)
        assert parsed.status == "tracked"
        assert attempt.provenance_json == {
            "schema_version": "flow-attempt-provenance.v3",
            "kind": kind,
            "source_run_id": str(context.run_id),
            "source_step_result_id": str(source.id),
            "source_step_id": str(source.step_id),
            "source_attempt_no": 3,
            "request_hash": "r",
            "review_established": review_established,
        }
        exported, exported_provenance = _dump_attempt_record(
            attempt, resolved_inputs=parse_resolved_input_edges(None)
        )
        assert exported_provenance.status == "tracked"
        assert exported["provenance_json"] == attempt.provenance_json
        bind = session.sync_session.bind
        assert bind is not None
        with capture_queries(bind) as queries:
            identities = await repo.list_step_result_identities(
                run_id=child.id, tenant_id=context.tenant_id
            )
        assert len(queries) == 1
        assert identities[0].imported_review_established is review_established
        await session.execute(
            sa.update(FlowStepResults)
            .where(FlowStepResults.flow_run_id == child.id)
            .values(current_attempt_no=2)
        )
        later_attempt = await repo.list_step_result_identities(
            run_id=child.id, tenant_id=context.tenant_id
        )
        assert later_attempt[0].imported_review_established is None
        await session.execute(
            sa.update(FlowStepResults)
            .where(FlowStepResults.flow_run_id == child.id)
            .values(current_attempt_no=1)
        )
        provider_repo = FlowProviderCallRepository(session=session)
        assert (
            await provider_repo.measure_evidence_row_count(
                run_id=child.id, tenant_id=context.tenant_id, ceiling=1
            )
            == 0
        )
        assert (
            await provider_repo.list_usage_for_runs(
                run_ids=[child.id], tenant_id=context.tenant_id
            )
            == {}
        )
        purged = await FlowRunHistoryPurgeRepository(session=session).purge_run_history(
            [context.run_id]
        )
        assert purged.counts.flow_runs_purged == 1
        assert (
            await session.scalar(
                sa.select(FlowRuns.id).where(FlowRuns.id == context.run_id)
            )
            is None
        )
        assert (
            await session.scalar(sa.select(Files.id).where(Files.id == file.id))
            == file.id
        )
        assert (
            await repo.get(run_id=child.id, tenant_id=context.tenant_id)
        ).id == child.id
        retained_results = await repo.list_step_results(
            run_id=child.id, tenant_id=context.tenant_id
        )
        assert retained_results[0].output_payload_json == {"text": "Approved output"}
        retained_inputs = await repo.list_current_step_input_file_ids_by_step_result_id(
            run_id=child.id, tenant_id=context.tenant_id, step_results=retained_results
        )
        assert retained_inputs == {retained_results[0].id: (file.id,)}


async def _insert_service_key(
    session,
    *,
    tenant_id: UUID,
    created_by_user_id: UUID,
    display_name: str,
) -> tuple[UUID, UUID]:
    service_principal_id = uuid4()
    service_key_id = uuid4()
    await session.execute(
        sa.insert(ServicePrincipals).values(
            id=service_principal_id,
            tenant_id=tenant_id,
            display_name=display_name,
            description=None,
            scope_type="tenant",
            scope_id=None,
            state="active",
            created_by_user_id=created_by_user_id,
        )
    )
    await session.execute(
        sa.insert(ApiKeysV2).values(
            id=service_key_id,
            tenant_id=tenant_id,
            ownership=ApiKeyOwnership.SERVICE.value,
            owner_user_id=created_by_user_id,
            service_principal_id=service_principal_id,
            scope_type="tenant",
            scope_id=None,
            permission=ApiKeyPermission.ADMIN.value,
            key_type="api_key",
            key_hash=f"hash-{service_key_id}",
            hash_version="v1",
            key_prefix="test",
            key_suffix=str(service_key_id)[-8:],
            name=f"{display_name} key",
            description=None,
            resource_permissions=None,
            created_by_user_id=created_by_user_id,
        )
    )
    return service_principal_id, service_key_id


async def _insert_rotated_service_key(
    session,
    *,
    tenant_id: UUID,
    created_by_user_id: UUID,
    service_principal_id: UUID,
    rotated_from_key_id: UUID,
) -> UUID:
    service_key_id = uuid4()
    await session.execute(
        sa.insert(ApiKeysV2).values(
            id=service_key_id,
            tenant_id=tenant_id,
            ownership=ApiKeyOwnership.SERVICE.value,
            owner_user_id=created_by_user_id,
            service_principal_id=service_principal_id,
            scope_type="tenant",
            scope_id=None,
            permission=ApiKeyPermission.ADMIN.value,
            key_type="api_key",
            key_hash=f"hash-{service_key_id}",
            hash_version="v1",
            key_prefix="test",
            key_suffix=str(service_key_id)[-8:],
            name="Rotated Flow service key",
            description=None,
            resource_permissions=None,
            created_by_user_id=created_by_user_id,
            rotated_from_key_id=rotated_from_key_id,
        )
    )
    return service_key_id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_create_run_preseeds_pending_step_results(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows run-repo space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow Run Assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    },
                    {
                        "step_id": str(flow.steps[1].id),
                        "assistant_id": str(flow.steps[1].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[1].assistant_id
                        ),
                        "step_order": 2,
                    },
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        flow = flow.model_copy(update={"published_version": 1})
        flow = await flow_repo.update(flow=flow, tenant_id=admin_user.tenant_id)

        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "What happened?"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                },
                {
                    "step_id": flow.steps[1].id,
                    "assistant_id": flow.steps[1].assistant_id,
                    "step_order": 2,
                },
            ],
        )

        assert run.flow_id == flow.id
        assert run.status == "queued"

        rows = (
            (
                await session.execute(
                    sa.select(FlowStepResults)
                    .where(FlowStepResults.flow_run_id == run.id)
                    .order_by(FlowStepResults.step_order.asc())
                )
            )
            .scalars()
            .all()
        )

        assert len(rows) == 2
        assert rows[0].step_order == 1
        assert rows[1].step_order == 2
        assert rows[0].status == FlowStepResultStatus.PENDING.value
        assert rows[1].status == FlowStepResultStatus.PENDING.value


@pytest.mark.asyncio
@pytest.mark.integration
async def test_save_step_result_upserts_on_run_and_step(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows run space", [model.id])
        assistant = await assistant_factory(
            session,
            "Run Assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        run_repo = FlowRunRepository(session=session)
        version_repo = FlowVersionRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        step_id = flow.steps[0].id
        assert step_id is not None

        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "assistant_id": str(assistant.id),
                        "assistant_snapshot": assistant_snapshot(assistant.id),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_row = FlowRuns(
            flow_id=flow.id,
            flow_version=1,
            principal_type="user",
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            status="queued",
            input_payload_json={"question": "What happened?"},
        )
        session.add(run_row)
        await session.flush()

        now = datetime.now(timezone.utc)
        first_result = FlowStepResult(
            id=uuid4(),
            flow_run_id=run_row.id,
            flow_id=flow.id,
            tenant_id=admin_user.tenant_id,
            step_id=step_id,
            step_order=1,
            assistant_id=assistant.id,
            input_payload_json={"question": "What happened?"},
            effective_prompt="Summarize the incident.",
            output_payload_json={"summary": "First output"},
            model_parameters_json={"model_id": str(model.id), "temperature": 0.2},
            num_tokens_input=11,
            num_tokens_output=9,
            status=FlowStepResultStatus.PENDING,
            error_message=None,
            flow_step_execution_hash="hash-1",
            created_at=now,
            updated_at=now,
        )
        await run_repo.save_step_result(
            flow_run_id=run_row.id,
            result=first_result,
            tenant_id=admin_user.tenant_id,
            attempt_no=None,
        )

        updated_result = FlowStepResult(
            id=uuid4(),
            flow_run_id=run_row.id,
            flow_id=flow.id,
            tenant_id=admin_user.tenant_id,
            step_id=step_id,
            step_order=1,
            assistant_id=assistant.id,
            input_payload_json={"question": "What happened?"},
            effective_prompt="Summarize the incident and classify.",
            output_payload_json={"summary": "Updated output", "classification": "open"},
            model_parameters_json={"model_id": str(model.id), "temperature": 0.1},
            num_tokens_input=15,
            num_tokens_output=12,
            status=FlowStepResultStatus.COMPLETED,
            error_message=None,
            flow_step_execution_hash="hash-1",
            created_at=now,
            updated_at=now,
        )
        await run_repo.save_step_result(
            flow_run_id=run_row.id,
            result=updated_result,
            tenant_id=admin_user.tenant_id,
            attempt_no=1,
        )

        count = await session.scalar(
            sa.select(sa.func.count())
            .select_from(FlowStepResults)
            .where(FlowStepResults.flow_run_id == run_row.id)
            .where(FlowStepResults.step_id == step_id)
        )
        assert count == 1

        saved = await run_repo.get_step_result(
            run_id=run_row.id,
            step_id=step_id,
            tenant_id=admin_user.tenant_id,
        )
        assert saved is not None
        assert saved.status == FlowStepResultStatus.COMPLETED
        assert saved.output_payload_json == {
            "summary": "Updated output",
            "classification": "open",
        }
        assert saved.model_parameters_json == {
            "model_id": str(model.id),
            "temperature": 0.1,
        }


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_runs_filters_by_flow_id(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows list-run space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow List Assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        version_repo = FlowVersionRepository(session=session)

        first_flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        second_flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ).model_copy(update={"name": "Second flow"}),
            tenant_id=admin_user.tenant_id,
        )

        await version_repo.create(
            flow_id=first_flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(first_flow.steps[0].id),
                        "assistant_id": str(first_flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            first_flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        await version_repo.create(
            flow_id=second_flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(second_flow.steps[0].id),
                        "assistant_id": str(second_flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            second_flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        await run_repo.create(
            flow_id=first_flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "one"},
            preseed_steps=[
                {
                    "step_id": first_flow.steps[0].id,
                    "assistant_id": first_flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        await run_repo.create(
            flow_id=second_flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "two"},
            preseed_steps=[
                {
                    "step_id": second_flow.steps[0].id,
                    "assistant_id": second_flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )

        first_flow_runs = await run_repo.list_statuses(
            tenant_id=admin_user.tenant_id,
            flow_id=first_flow.id,
        )

    assert len(first_flow_runs) == 1
    assert first_flow_runs[0].flow_id == first_flow.id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_get_idempotent_run_returns_existing_run_and_fingerprint(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows idempotent run lookup", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow Run Assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={"steps": []},
            tenant_id=admin_user.tenant_id,
        )
        flow = flow.model_copy(update={"published_version": 1})
        flow = await flow_repo.update(flow=flow, tenant_id=admin_user.tenant_id)

        run_repo = FlowRunRepository(session=session)
        created = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "What happened?"},
            preseed_steps=[],
            idempotency_key="idem-123",
            request_fingerprint="abc123fingerprint",
        )

        existing = await run_repo.get_idempotent_run(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            principal=FlowPrincipal(
                principal_type=PrincipalType.USER,
                principal_user_id=admin_user.id,
            ),
            idempotency_key="idem-123",
        )

    assert existing is not None
    existing_run, existing_fingerprint = existing
    assert existing_run.id == created.id
    assert existing_fingerprint == "abc123fingerprint"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_idempotency_key_isolated_between_user_and_service_key_principals(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows idempotent principal isolation", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow Run Assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={"steps": []},
            tenant_id=admin_user.tenant_id,
        )
        flow = flow.model_copy(update={"published_version": 1})
        flow = await flow_repo.update(flow=flow, tenant_id=admin_user.tenant_id)

        service_principal_id, service_key_id = await _insert_service_key(
            session,
            tenant_id=admin_user.tenant_id,
            created_by_user_id=admin_user.id,
            display_name="Flow service principal",
        )

        run_repo = FlowRunRepository(session=session)
        user_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_type=PrincipalType.USER.value,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "user"},
            preseed_steps=[],
            idempotency_key="same-key",
            request_fingerprint="user-fingerprint",
        )
        service_key_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_type=PrincipalType.SERVICE_KEY.value,
            principal_user_id=None,
            principal_service_id=service_principal_id,
            created_by_api_key_id=service_key_id,
            runtime_service_permission=ApiKeyPermission.ADMIN,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "service-key"},
            preseed_steps=[],
            idempotency_key="same-key",
            request_fingerprint="service-key-fingerprint",
        )

        user_existing = await run_repo.get_idempotent_run(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            idempotency_key="same-key",
            principal=FlowPrincipal(
                principal_type=PrincipalType.USER,
                principal_user_id=admin_user.id,
            ),
        )
        service_key_existing = await run_repo.get_idempotent_run(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            idempotency_key="same-key",
            principal=FlowPrincipal(
                principal_type=PrincipalType.SERVICE_KEY,
                principal_service_id=service_principal_id,
                actor_api_key_id=service_key_id,
            ),
        )

    assert user_existing is not None
    assert service_key_existing is not None
    assert user_existing[0].id == user_run.id
    assert user_existing[1] == "user-fingerprint"
    assert service_key_existing[0].id == service_key_run.id
    assert service_key_existing[1] == "service-key-fingerprint"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_service_principal_idempotency_replays_after_api_key_rotation(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows rotated service idempotency", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow Run Assistant",
            model.id,
            space_id=space.id,
        )
        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={"steps": []},
            tenant_id=admin_user.tenant_id,
        )
        flow = await flow_repo.update(
            flow=flow.model_copy(update={"published_version": 1}),
            tenant_id=admin_user.tenant_id,
        )
        service_principal_id, first_key_id = await _insert_service_key(
            session,
            tenant_id=admin_user.tenant_id,
            created_by_user_id=admin_user.id,
            display_name="Rotated Flow service principal",
        )
        rotated_key_id = await _insert_rotated_service_key(
            session,
            tenant_id=admin_user.tenant_id,
            created_by_user_id=admin_user.id,
            service_principal_id=service_principal_id,
            rotated_from_key_id=first_key_id,
        )
        run_repo = FlowRunRepository(session=session)
        created = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_type=PrincipalType.SERVICE_KEY.value,
            principal_user_id=None,
            principal_service_id=service_principal_id,
            created_by_api_key_id=first_key_id,
            runtime_service_permission=ApiKeyPermission.ADMIN,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "first key"},
            preseed_steps=[],
            idempotency_key="rotated-key",
            request_fingerprint="first-key-fingerprint",
        )

        existing = await run_repo.get_idempotent_run(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            idempotency_key="rotated-key",
            principal=FlowPrincipal(
                principal_type=PrincipalType.SERVICE_KEY,
                principal_service_id=service_principal_id,
                actor_api_key_id=rotated_key_id,
            ),
        )

    assert existing is not None
    assert existing[0].id == created.id
    assert existing[1] == "first-key-fingerprint"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_idempotency_key_isolated_between_service_principals(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows service-principal idempotency isolation", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow Run Assistant",
            model.id,
            space_id=space.id,
        )
        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={"steps": []},
            tenant_id=admin_user.tenant_id,
        )
        flow = await flow_repo.update(
            flow=flow.model_copy(update={"published_version": 1}),
            tenant_id=admin_user.tenant_id,
        )
        first_principal_id, first_key_id = await _insert_service_key(
            session,
            tenant_id=admin_user.tenant_id,
            created_by_user_id=admin_user.id,
            display_name="First Flow service principal",
        )
        second_principal_id, second_key_id = await _insert_service_key(
            session,
            tenant_id=admin_user.tenant_id,
            created_by_user_id=admin_user.id,
            display_name="Second Flow service principal",
        )
        run_repo = FlowRunRepository(session=session)
        first_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_type=PrincipalType.SERVICE_KEY.value,
            principal_user_id=None,
            principal_service_id=first_principal_id,
            created_by_api_key_id=first_key_id,
            runtime_service_permission=ApiKeyPermission.ADMIN,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "first service"},
            preseed_steps=[],
            idempotency_key="same-service-key",
            request_fingerprint="first-service-fingerprint",
        )
        second_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_type=PrincipalType.SERVICE_KEY.value,
            principal_user_id=None,
            principal_service_id=second_principal_id,
            created_by_api_key_id=second_key_id,
            runtime_service_permission=ApiKeyPermission.ADMIN,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"question": "second service"},
            preseed_steps=[],
            idempotency_key="same-service-key",
            request_fingerprint="second-service-fingerprint",
        )

        first_existing = await run_repo.get_idempotent_run(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            idempotency_key="same-service-key",
            principal=FlowPrincipal(
                principal_type=PrincipalType.SERVICE_KEY,
                principal_service_id=first_principal_id,
                actor_api_key_id=first_key_id,
            ),
        )
        second_existing = await run_repo.get_idempotent_run(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            idempotency_key="same-service-key",
            principal=FlowPrincipal(
                principal_type=PrincipalType.SERVICE_KEY,
                principal_service_id=second_principal_id,
                actor_api_key_id=second_key_id,
            ),
        )

    assert first_existing is not None
    assert second_existing is not None
    assert first_existing[0].id == first_run.id
    assert first_existing[1] == "first-service-fingerprint"
    assert second_existing[0].id == second_run.id
    assert second_existing[1] == "second-service-fingerprint"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_count_active_runs_counts_only_queued_and_running_statuses(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows active-count space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow active-count assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        queued_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "queued"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        running_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "running"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        completed_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "completed"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        awaiting_review_run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "awaiting_review"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )

        claimed = await run_repo.mark_running_if_claimable(
            run_id=running_run.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=running_run.revision,
        )
        assert claimed is True
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == completed_run.id)
            .values(status=FlowRunStatus.COMPLETED.value)
        )
        # A run paused for human review is the one status that is neither
        # terminal nor active. It holds no concurrency slot, which is exactly
        # what the public capacity contract promises.
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == awaiting_review_run.id)
            .values(status=FlowRunStatus.AWAITING_REVIEW.value)
        )

        active_count = await run_repo.count_active_runs(tenant_id=admin_user.tenant_id)
        assert active_count == 2

        await FlowRunTerminalizer(
            run_repo,
            run_repo.audit_outbox_repo,
            FlowRunReviewCheckpointRepository(
                session=run_repo.session,
                audit_outbox_repo=run_repo.audit_outbox_repo,
            ),
        ).terminalize_run(
            run_id=queued_run.id,
            tenant_id=admin_user.tenant_id,
            target_status=FlowRunStatus.CANCELLED,
            source=FlowRunLifecycleSource.USER_CANCEL,
            error=FlowRunError.from_source(
                FlowRunLifecycleSource.USER_CANCEL,
                code=FlowApiErrorCode.RUN_USER_CANCELLED,
                message="Run cancelled by user.",
            ),
        )
        active_after_cancel = await run_repo.count_active_runs(
            tenant_id=admin_user.tenant_id
        )
        assert active_after_cancel == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_create_run_rejects_cross_tenant_flow_reference(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows tenant-active-count space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow tenant-active-count assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "tenant-a"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        other_tenant_id = uuid4()
        with pytest.raises(IntegrityError):
            await run_repo.create(
                flow_id=flow.id,
                flow_version=1,
                principal_user_id=admin_user.id,
                tenant_id=other_tenant_id,
                input_payload_json={"case": "tenant-b"},
                preseed_steps=[
                    {
                        "step_id": flow.steps[0].id,
                        "assistant_id": flow.steps[0].assistant_id,
                        "step_order": 1,
                    }
                ],
            )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_terminalization_is_idempotent_after_terminal_transition(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows terminal-status space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow terminal assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "status-race"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        terminalizer = FlowRunTerminalizer(
            run_repo,
            run_repo.audit_outbox_repo,
            FlowRunReviewCheckpointRepository(
                session=run_repo.session,
                audit_outbox_repo=run_repo.audit_outbox_repo,
            ),
        )
        expected_error = FlowRunError.from_source(
            FlowRunLifecycleSource.USER_CANCEL,
            code=FlowApiErrorCode.RUN_USER_CANCELLED,
            message="Run cancelled by user.",
        )
        cancelled = await terminalizer.terminalize_run(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            target_status=FlowRunStatus.CANCELLED,
            source=FlowRunLifecycleSource.USER_CANCEL,
            error=expected_error,
        )
        completed_attempt = await terminalizer.terminalize_run(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            target_status=FlowRunStatus.COMPLETED,
            source=FlowRunLifecycleSource.EXECUTOR_COMPLETED,
            output_payload_json={"result": "should-not-overwrite"},
        )

        assert cancelled.run.status.value == "cancelled"
        assert cancelled.did_transition is True
        assert completed_attempt.run.status.value == "cancelled"
        assert completed_attempt.did_transition is False
        refetched = await run_repo.get(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
        )
        assert refetched.error == expected_error


@pytest.mark.asyncio
@pytest.mark.integration
async def test_get_sanitizes_corrupt_persisted_run_error_json(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows run-repo space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow Run Assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "corrupt-error-json"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == run.id)
            .values(
                status=FlowRunStatus.FAILED.value,
                error_json={
                    "schema_version": 2,
                    "code": "flow_task_failure",
                    "message": "raw provider secret must not leak",
                },
            )
        )
        await session.flush()

        refetched = await run_repo.get(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
        )

        assert refetched.error == FlowRunError(
            code=FlowApiErrorCode.RUN_ERROR_PAYLOAD_INVALID.value,
            message="Persisted flow run error payload is invalid.",
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_failed_terminalization_stamps_active_step_result_error_code(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows failed-step-error-code space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow failed-step-error-code assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "failed-step-error-code"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        await run_repo.claim_step_result(
            run_id=run.id,
            step_id=flow.steps[0].id,
            tenant_id=admin_user.tenant_id,
        )

        await FlowRunTerminalizer(
            run_repo,
            run_repo.audit_outbox_repo,
            FlowRunReviewCheckpointRepository(
                session=run_repo.session,
                audit_outbox_repo=run_repo.audit_outbox_repo,
            ),
        ).terminalize_run(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            target_status=FlowRunStatus.FAILED,
            source=FlowRunLifecycleSource.EXECUTOR_FAILED,
            error=FlowRunError.from_source(
                FlowRunLifecycleSource.EXECUTOR_FAILED,
                code=FlowApiErrorCode.STEP_EXECUTION_FAILED,
                message="Flow step 1 execution failed.",
            ),
        )

        row = await session.scalar(
            sa.select(FlowStepResults).where(FlowStepResults.flow_run_id == run.id)
        )
        assert row is not None
        assert row.status == FlowStepResultStatus.FAILED.value
        assert row.error_code == FlowApiErrorCode.STEP_EXECUTION_FAILED.value
        assert row.error_message == "Flow step 1 execution failed."


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claim_step_result_is_single_winner(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows claim space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow claim assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "cas"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        await session.execute(
            sa.update(FlowStepResults)
            .where(FlowStepResults.flow_run_id == run.id)
            .where(FlowStepResults.step_id == flow.steps[0].id)
            .values(
                status=FlowStepResultStatus.FAILED.value,
                error_code=FlowApiErrorCode.STEP_EXECUTION_FAILED.value,
                error_message="stale failure",
            )
        )
        await session.flush()

        first_claim = await run_repo.claim_step_result(
            run_id=run.id,
            step_id=flow.steps[0].id,
            tenant_id=admin_user.tenant_id,
        )
        second_claim = await run_repo.claim_step_result(
            run_id=run.id,
            step_id=flow.steps[0].id,
            tenant_id=admin_user.tenant_id,
        )

        assert first_claim is not None
        assert first_claim.error_code is None
        assert first_claim.error_message is None
        assert second_claim is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claim_step_result_is_single_winner_under_concurrency(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows concurrent claim space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow concurrent claim assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "concurrent-claim"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        run_id = run.id
        step_id = flow.steps[0].id
        tenant_id = admin_user.tenant_id

    async def _claim_step() -> UUID | None:
        async with sessionmanager.session() as session, session.begin():
            repo = FlowRunRepository(session=session)
            claimed = await repo.claim_step_result(
                run_id=run_id,
                step_id=step_id,
                tenant_id=tenant_id,
            )
            return claimed.id if claimed is not None else None

    claim_ids = await asyncio.gather(*[_claim_step() for _ in range(6)])

    non_null_claim_ids = [claim_id for claim_id in claim_ids if claim_id is not None]
    assert len(non_null_claim_ids) == 1

    async with sessionmanager.session() as session, session.begin():
        row = await session.scalar(
            sa.select(FlowStepResults)
            .where(FlowStepResults.flow_run_id == run_id)
            .where(FlowStepResults.step_id == step_id)
        )
        assert row is not None
        assert row.status == FlowStepResultStatus.RUNNING.value


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claim_step_result_serializes_against_terminalization(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows claim-terminalization race space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow claim-terminalization race assistant",
            model.id,
            space_id=space.id,
        )
        flow = await FlowRepository(session=session).create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run = await FlowRunRepository(session=session).create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "claim-terminalization-race"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        run_id = run.id
        step_id = flow.steps[0].id
        tenant_id = admin_user.tenant_id

    competing_query_started = asyncio.Event()

    async def _claim_after_terminalization_started() -> FlowStepResult | None:
        async with sessionmanager.session() as session, session.begin():
            sa.event.listen(
                session.sync_session,
                "do_orm_execute",
                lambda _state: competing_query_started.set(),
                once=True,
            )
            return await FlowRunRepository(session=session).claim_step_result(
                run_id=run_id,
                step_id=step_id,
                tenant_id=tenant_id,
            )

    async with sessionmanager.session() as terminal_session:
        async with terminal_session.begin():
            terminal_repo = FlowRunRepository(session=terminal_session)
            terminalized = await FlowRunTerminalizer(
                terminal_repo,
                terminal_repo.audit_outbox_repo,
                FlowRunReviewCheckpointRepository(
                    session=terminal_session,
                    audit_outbox_repo=terminal_repo.audit_outbox_repo,
                ),
            ).terminalize_run(
                run_id=run_id,
                tenant_id=tenant_id,
                target_status=FlowRunStatus.FAILED,
                source=FlowRunLifecycleSource.EXECUTOR_FAILED,
                error=FlowRunError.from_source(
                    FlowRunLifecycleSource.EXECUTOR_FAILED,
                    code=FlowApiErrorCode.STEP_EXECUTION_FAILED,
                    message="Terminalization won the race.",
                ),
            )
            assert terminalized.did_transition is True

            claim_task = asyncio.create_task(_claim_after_terminalization_started())
            await asyncio.wait_for(competing_query_started.wait(), timeout=5)
            blocked_before_terminal_commit = not claim_task.done()

        claimed = await asyncio.wait_for(claim_task, timeout=5)

    assert blocked_before_terminal_commit is True
    assert claimed is None
    async with sessionmanager.session() as session, session.begin():
        result_status = await session.scalar(
            sa.select(FlowStepResults.status)
            .where(FlowStepResults.flow_run_id == run_id)
            .where(FlowStepResults.step_id == step_id)
        )
        assert result_status == FlowStepResultStatus.FAILED.value


@pytest.mark.asyncio
@pytest.mark.integration
async def test_mark_running_if_claimable_is_single_winner(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows run-claim space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow run-claim assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "claim-run"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )

        first = await run_repo.mark_running_if_claimable(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=run.revision,
        )
        second = await run_repo.mark_running_if_claimable(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=run.revision,
        )

        assert first is True
        assert second is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_mark_running_if_claimable_is_single_winner_under_concurrency(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows concurrent run-claim space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow concurrent run-claim assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "concurrent-claim-run"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        run_id = run.id
        tenant_id = admin_user.tenant_id
        run_revision = run.revision

    async def _claim_run() -> bool:
        async with sessionmanager.session() as session, session.begin():
            repo = FlowRunRepository(session=session)
            return await repo.mark_running_if_claimable(
                run_id=run_id,
                tenant_id=tenant_id,
                expected_revision=run_revision,
            )

    claim_results = await asyncio.gather(*[_claim_run() for _ in range(6)])

    assert sum(1 for claimed in claim_results if claimed) == 1

    async with sessionmanager.session() as session, session.begin():
        row = await session.scalar(sa.select(FlowRuns).where(FlowRuns.id == run_id))
        assert row is not None
        assert row.status == FlowRunStatus.RUNNING.value


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dispatch_claim_has_one_winner_under_concurrency(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session,
            "Flows concurrent dispatch-claim space",
            [model.id],
        )
        assistant = await assistant_factory(
            session,
            "Flow concurrent dispatch-claim assistant",
            model.id,
            space_id=space.id,
        )
        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run = await FlowRunRepository(
            session=session,
        ).create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "concurrent-dispatch-claim"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        run_id = run.id
        tenant_id = run.tenant_id
        run_revision = run.revision
        pending_since = run.dispatch_pending_since

    claim_at = datetime.now(timezone.utc)

    async def _claim_dispatch() -> FlowRun | None:
        async with sessionmanager.session() as session, session.begin():
            return await FlowRunRepository(
                session=session,
            ).claim_queued_run_for_dispatch(
                run_id=run_id,
                tenant_id=tenant_id,
                expected_revision=run_revision,
                now=claim_at,
            )

    claims = await asyncio.gather(*[_claim_dispatch() for _ in range(6)])

    assert sum(claim is not None for claim in claims) == 1
    async with sessionmanager.session() as session, session.begin():
        row = await session.scalar(sa.select(FlowRuns).where(FlowRuns.id == run_id))
        assert row is not None
        assert row.dispatch_attempt_count == 1
        assert row.dispatch_pending_since == pending_since
        assert row.dispatch_next_attempt_at == claim_at + timedelta(seconds=30)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_update_input_payload_applies_transcription_patch_without_clobbering_claimed_run_state(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    from eneo.flows.domain.step_output import inline_transcript

    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows payload-merge space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow payload-merge assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )

        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"file_ids": ["f-1"], "case": "audio-case"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )

        claimed = await run_repo.mark_running_if_claimable(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=run.revision,
        )
        assert claimed is True

        draft_transcript = inline_transcript(
            text="draft transcript",
            source_step_id=flow.steps[0].id,
            source_attempt_no=1,
        )
        final_transcript = inline_transcript(
            text="transcribed text",
            source_step_id=flow.steps[0].id,
            source_attempt_no=1,
        )
        updated = await run_repo.update_input_payload(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            input_payload_patch=FlowRunInputEnvelopePatch.transcription(
                transcript=draft_transcript,
            ),
        )
        assert updated[FLOW_INPUT_TRANSCRIPTION_KEY] == draft_transcript.model_dump(
            mode="json"
        )

        updated = await run_repo.update_input_payload(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            input_payload_patch=FlowRunInputEnvelopePatch.transcription(
                transcript=final_transcript,
            ),
        )
        assert updated[FLOW_INPUT_TRANSCRIPTION_KEY] == final_transcript.model_dump(
            mode="json"
        )

        refreshed = await run_repo.get(run_id=run.id, tenant_id=admin_user.tenant_id)
        assert refreshed.status.value == FlowRunStatus.RUNNING.value
        assert refreshed.input_payload_json == {
            "file_ids": ["f-1"],
            "case": "audio-case",
            FLOW_INPUT_TRANSCRIPTION_KEY: final_transcript.model_dump(mode="json"),
        }


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_runs_supports_limit_and_offset(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows run-pagination space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow pagination assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        for index in range(3):
            await run_repo.create(
                flow_id=flow.id,
                flow_version=1,
                principal_user_id=admin_user.id,
                tenant_id=admin_user.tenant_id,
                input_payload_json={"case": f"run-{index}"},
                preseed_steps=[
                    {
                        "step_id": flow.steps[0].id,
                        "assistant_id": flow.steps[0].assistant_id,
                        "step_order": 1,
                    }
                ],
            )

        first_page = await run_repo.list_statuses(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            limit=1,
            offset=0,
        )
        second_page = await run_repo.list_statuses(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
            limit=1,
            offset=1,
        )

        assert len(first_page) == 1
        assert len(second_page) == 1
        assert first_page[0].id != second_page[0].id

        # Equal creation timestamps must not float across offset boundaries:
        # the (created_at DESC, id DESC) total order keeps page windows
        # stable for a static data set.
        all_runs = await run_repo.list_statuses(
            tenant_id=admin_user.tenant_id,
            flow_id=flow.id,
        )
        shared_created_at = all_runs[0].created_at
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.flow_id == flow.id)
            .values(created_at=shared_created_at)
        )
        expected_order = sorted((run.id for run in all_runs), reverse=True)
        paged: list[UUID] = []
        for offset in range(len(all_runs)):
            page = await run_repo.list_statuses(
                tenant_id=admin_user.tenant_id,
                flow_id=flow.id,
                limit=1,
                offset=offset,
            )
            assert len(page) == 1
            paged.append(page[0].id)
        assert paged == expected_order


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claim_step_result_returns_none_for_wrong_tenant(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows wrong-tenant claim space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow wrong-tenant assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "wrong-tenant-claim"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )

        claimed = await run_repo.claim_step_result(
            run_id=run.id,
            step_id=flow.steps[0].id,
            tenant_id=uuid4(),
        )
        assert claimed is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_create_or_get_attempt_started_is_idempotent(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows attempt idempotency space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow attempt idempotency assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "attempt-idempotency"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        step_id = flow.steps[0].id

        first = await run_repo.create_or_get_attempt_started(
            run_id=run.id,
            flow_id=flow.id,
            tenant_id=admin_user.tenant_id,
            step_id=step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="task-1",
        )
        second = await run_repo.create_or_get_attempt_started(
            run_id=run.id,
            flow_id=flow.id,
            tenant_id=admin_user.tenant_id,
            step_id=step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="task-1-duplicate",
        )

        assert first.id == second.id
        row_count = await session.scalar(
            sa.select(sa.func.count())
            .select_from(FlowStepAttempts)
            .where(FlowStepAttempts.flow_run_id == run.id)
            .where(FlowStepAttempts.step_id == step_id)
            .where(FlowStepAttempts.attempt_no == 1)
        )
        assert row_count == 1


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.integration
async def test_attempt_provenance_writers_preserve_tracked_sections(
    attempt_provenance_context,
):
    context = attempt_provenance_context
    async with sessionmanager.session() as session, session.begin():
        run_repo = FlowRunRepository(session=session)
        attempt = await run_repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="tracked-attempt-provenance",
        )
        await session.execute(
            sa.update(FlowStepAttempts)
            .where(FlowStepAttempts.id == attempt.id)
            .values(
                provenance_json={
                    "schema_version": "flow-attempt-provenance.v3",
                    "citations": {"citation_observed": True},
                }
            )
        )
        for _ in range(2):
            updated = await run_repo.activate_step_attempt(
                run_id=context.run_id,
                step_id=context.step_id,
                attempt_no=1,
                tenant_id=context.tenant_id,
                resolved_input_edges=_resolved_input_aggregate(
                    binding_ref="tracked-input"
                ),
                attempt_input=build_activated_attempt_input(
                    start=context.attempt_start
                ),
            )
            assert updated is not None

        persisted = await session.get(FlowStepAttempts, attempt.id)
        assert persisted is not None
        parsed = parse_attempt_provenance(persisted.provenance_json)
        assert parsed.provenance is not None
        assert parsed.provenance.citations is not None
        assert parsed.provenance.citations.model_dump() == {"citation_observed": True}
        parsed_attempt_input = parse_flow_step_attempt_input(
            persisted.input_payload_json
        )
        assert parsed_attempt_input.attempt_input is not None
        assert parsed_attempt_input.attempt_input.start == context.attempt_start
        resolved_input = await run_repo.get_resolved_input_edges(
            attempt_id=attempt.id,
            tenant_id=context.tenant_id,
        )
        assert resolved_input is not None
        assert resolved_input.aggregate == _resolved_input_aggregate(
            binding_ref="tracked-input"
        )


def _attempt_payload_reads(queries: list[CapturedStatement]) -> list[str]:
    return [
        query.sql
        for query in queries
        if "flow_step_attempts.input_payload_json" in query.sql
    ]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attempt_activation_and_finish_return_the_stored_row_without_reading_it_back(
    attempt_provenance_context,
):
    # Kills the mutants that return the caller's input instead of the evidence
    # the repository merged and stored, return a row that differs from the
    # stored one, or read the row's payloads back after writing them: the
    # only payload read is the locked load the merge needs.
    context = attempt_provenance_context
    aggregate = _resolved_input_aggregate(binding_ref="question")
    caller_input = build_activated_attempt_input(
        start=None,
        resolved_input={"question": "What happened?"},
        completion_configuration=FlowStepAttemptCompletionConfiguration(
            preferred_model_parameters={"temperature": 0.2}
        ),
        execution_inputs=(
            FlowStepAttemptExecutionInput(
                question="What happened?",
                effective_prompt="Answer: What happened?",
                assistant_context_version=1,
            ),
        ),
    )
    assert caller_input is not None
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="activation-returns-stored-row",
        )
        assert await repo.activate_step_attempt(
            run_id=context.run_id,
            step_id=context.step_id,
            attempt_no=1,
            tenant_id=context.tenant_id,
            resolved_input_edges=aggregate,
            attempt_input=build_activated_attempt_input(start=context.attempt_start),
        )
        bind = session.sync_session.bind
        assert bind is not None
        with capture_queries(bind) as activation_reads:
            activated = await repo.activate_step_attempt(
                run_id=context.run_id,
                step_id=context.step_id,
                attempt_no=1,
                tenant_id=context.tenant_id,
                resolved_input_edges=aggregate,
                attempt_input=caller_input,
            )
    assert activated is not None
    async with sessionmanager.session() as session, session.begin():
        stored = await session.get(FlowStepAttempts, attempt.id)
        assert stored is not None
        assert activated == FlowStepAttempt.model_validate(stored)
    assert activated.input_payload_json != caller_input.to_payload()
    (locked_load,) = _attempt_payload_reads(activation_reads)
    assert "FOR UPDATE" in locked_load

    async with sessionmanager.session() as session, session.begin():
        bind = session.sync_session.bind
        assert bind is not None
        with capture_queries(bind) as finish_reads:
            finished = await FlowRunRepository(session=session).finish_attempt(
                run_id=context.run_id,
                step_id=context.step_id,
                attempt_no=1,
                tenant_id=context.tenant_id,
                status=FlowStepAttemptStatus.COMPLETED,
                attempt_input=build_terminal_attempt_input(
                    start=context.attempt_start,
                    resolved_input={"question": "What happened?"},
                ),
                output_payload_json={"summary": "done"},
            )
    assert finished is not None
    async with sessionmanager.session() as session, session.begin():
        stored = await session.get(FlowStepAttempts, attempt.id)
        assert stored is not None
        assert finished == FlowStepAttempt.model_validate(stored)
    assert finished.status == FlowStepAttemptStatus.COMPLETED
    assert finished.output_payload_json == {"summary": "done"}
    assert finished.updated_at > activated.updated_at
    (locked_load,) = _attempt_payload_reads(finish_reads)
    assert "FOR UPDATE" in locked_load


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_tool_steps_a_run_has_completed_are_read_in_one_statement(
    attempt_provenance_context,
):
    # Kills the mutants that read the tool answers of another run, count a
    # step that read its tool but has not completed, lose the level the
    # answer was counted at, or need a statement per step: a resumed run's
    # preflight reads them once.
    context = attempt_provenance_context
    tool_answer = {
        "kind": "tool_answer",
        "mcp_server_id": str(uuid4()),
        "tool_id": str(uuid4()),
        "tool_name": "lookup_case",
        "server_classification_level": 3,
        "selector": {"kind": "json_path", "path": []},
    }
    aggregate = FlowResolvedInputEdges.model_validate(
        {
            "schema_version": 1,
            "edges": [
                {
                    "binding_ref": "tool.answer",
                    "source": tool_answer,
                    "selection": {
                        "encoding": "canonical_json",
                        "sha256": "c" * 64,
                        "byte_size": 9,
                    },
                }
            ],
        }
    )
    statements: list[str] = []

    def record(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    async with sessionmanager.session() as session, session.begin():
        run_repo = FlowRunRepository(session=session)
        await run_repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="completed-tool-steps",
        )
        assert await _activate_test_attempt(
            repo=run_repo, context=context, aggregate=aggregate
        )

        async def completed_tool_answers(run_id: UUID) -> dict[int, object]:
            answers = await run_repo.list_completed_tool_answers(
                run_id=run_id, tenant_id=context.tenant_id
            )
            return {
                order: source.model_dump(mode="json")
                for order, source in answers.items()
            }

        assert await completed_tool_answers(context.run_id) == {}
        now = datetime.now(timezone.utc)
        await run_repo.save_step_result(
            flow_run_id=context.run_id,
            result=FlowStepResult(
                id=uuid4(),
                flow_run_id=context.run_id,
                flow_id=context.flow_id,
                tenant_id=context.tenant_id,
                step_id=context.step_id,
                step_order=1,
                current_attempt_no=1,
                status=FlowStepResultStatus.COMPLETED,
                created_at=now,
                updated_at=now,
            ),
            tenant_id=context.tenant_id,
            attempt_no=1,
        )
        sa.event.listen(Engine, "before_cursor_execute", record)
        try:
            recorded = await completed_tool_answers(context.run_id)
        finally:
            sa.event.remove(Engine, "before_cursor_execute", record)
        assert recorded == {1: tool_answer}
        assert len(statements) == 1
        assert await completed_tool_answers(uuid4()) == {}


def _edge(binding_ref: str, source: dict[str, object]) -> dict[str, object]:
    return {
        "binding_ref": binding_ref,
        "source": {**source, "selector": {"kind": "json_path", "path": []}},
        "selection": {"encoding": "utf8", "sha256": "d" * 64, "byte_size": 4},
    }


_TOOL_ANSWER: dict[str, object] = {
    "kind": "tool_answer",
    "mcp_server_id": str(uuid4()),
    "tool_id": str(uuid4()),
    "tool_name": "lookup_case",
    "server_classification_level": 3,
}


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    ("read_step", "reads_the_tool", "copied"),
    [
        pytest.param("imported", True, True, id="tool-step"),
        pytest.param("imported", False, False, id="step-that-read-no-tool"),
        pytest.param("not-imported", True, None, id="argument-of-a-step-not-imported"),
    ],
)
async def test_the_prefix_import_copies_the_evidence_of_a_tool_step(
    attempt_provenance_context,
    admin_user,
    read_step: str,
    reads_the_tool: bool,
    copied: bool | None,
):
    # Kills the mutants that import a tool step without the edges of its read
    # (a run that takes it over has no level to count it at), copy the edges
    # of a step that read no tool, keep the attempt number an earlier step
    # had in the source run (the run the import creates has attempt 1 of
    # it), or copy an edge from a step the import does not take over.
    from eneo.flows.domain.transcript_regeneration import FlowRunPrefixSeed

    context = attempt_provenance_context
    argument_step_id = context.step_id if read_step == "imported" else uuid4()
    argument = {
        "kind": "step_result",
        "source_step_id": str(argument_step_id),
        "source_attempt_no": 2,
    }
    edges = [_edge("tool.arguments.case_id", argument)]
    if reads_the_tool:
        edges.append(_edge("tool.answer", _TOOL_ANSWER))
    aggregate = FlowResolvedInputEdges.model_validate(
        {"schema_version": 1, "edges": edges}
    )
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="prefix-import-evidence",
        )
        assert await _activate_test_attempt(
            repo=repo, context=context, aggregate=aggregate
        )
        source = (
            await repo.list_step_results(
                run_id=context.run_id, tenant_id=context.tenant_id
            )
        )[0].model_copy(
            update={
                "status": FlowStepResultStatus.COMPLETED,
                "current_attempt_no": 1,
                "output_payload_json": {"text": "Ärende A-17 är öppet."},
            }
        )
        child = await repo.create(
            flow_id=context.flow_id,
            flow_version=1,
            tenant_id=context.tenant_id,
            principal_user_id=admin_user.id,
            input_payload_json={"question": "Retry"},
            preseed_steps=[
                {
                    "step_id": context.step_id,
                    "assistant_id": source.assistant_id,
                    "step_order": 1,
                }
            ],
        )
        seed = FlowRunPrefixSeed(
            source_run_id=context.run_id,
            results=(source,),
            provenance={"source_run_id": str(context.run_id), "request_hash": "r"},
            kind="reused_prefix",
            review_established_step_ids=frozenset(),
        )
        if copied is None:
            with pytest.raises(ValueError, match="does not take over"):
                await repo.seed_validated_prefix(run=child, seed=seed)
            return
        await repo.seed_validated_prefix(run=child, seed=seed)
        lineage = await repo.list_current_attempt_lineage(
            tenant_id=context.tenant_id, run_ids=[child.id]
        )

    if not copied:
        assert lineage == []
        return
    (imported,) = lineage
    assert imported.edges.aggregate is not None
    assert imported.edges.aggregate.model_dump(mode="json")["edges"] == [
        _edge("tool.arguments.case_id", {**argument, "source_attempt_no": 1}),
        _edge("tool.answer", _TOOL_ANSWER),
    ]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cohort_readers_return_step_metrics_and_current_attempt_lineage(
    attempt_provenance_context,
):
    """The review readers see a step's metadata and its current attempt's edges,
    and nothing for a run they were not asked about."""
    context = attempt_provenance_context
    source_step_id = uuid4()
    aggregate = FlowResolvedInputEdges.model_validate(
        {
            "schema_version": 1,
            "edges": [
                {
                    "binding_ref": "previous",
                    "source": {
                        "kind": "step_result",
                        "source_step_id": str(source_step_id),
                        "source_attempt_no": 1,
                        "selector": {"kind": "json_path", "path": []},
                    },
                    "selection": {
                        "encoding": "utf8",
                        "sha256": "b" * 64,
                        "byte_size": 7,
                    },
                }
            ],
        }
    )
    async with sessionmanager.session() as session, session.begin():
        run_repo = FlowRunRepository(session=session)
        await run_repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="cohort-readers",
        )
        activated = await _activate_test_attempt(
            repo=run_repo, context=context, aggregate=aggregate
        )
        assert activated is not None
        now = datetime.now(timezone.utc)
        await run_repo.save_step_result(
            flow_run_id=context.run_id,
            result=FlowStepResult(
                id=uuid4(),
                flow_run_id=context.run_id,
                flow_id=context.flow_id,
                tenant_id=context.tenant_id,
                step_id=context.step_id,
                step_order=1,
                current_attempt_no=1,
                num_tokens_input=40,
                num_tokens_output=2,
                status=FlowStepResultStatus.COMPLETED,
                started_at=now - timedelta(seconds=3),
                finished_at=now,
                created_at=now,
                updated_at=now,
            ),
            tenant_id=context.tenant_id,
            attempt_no=1,
        )
        metrics = await run_repo.list_step_result_metrics(
            tenant_id=context.tenant_id, run_ids=[context.run_id]
        )
        # Token facts live on provider-call receipts since the step-token
        # receipts slice; a result saved without a completion call has none.
        assert [(m.step_id, m.status, m.usage_receipt) for m in metrics] == [
            (context.step_id, "completed", None)
        ]
        assert metrics[0].finished_at is not None
        lineage = await run_repo.list_current_attempt_lineage(
            tenant_id=context.tenant_id, run_ids=[context.run_id]
        )
        assert [(item.flow_run_id, item.step_id) for item in lineage] == [
            (context.run_id, context.step_id)
        ]
        assert lineage[0].edges.status == "tracked"
        assert lineage[0].edges.aggregate == aggregate
        assert (
            await run_repo.list_step_result_metrics(
                tenant_id=context.tenant_id, run_ids=[uuid4()]
            )
            == []
        )
        assert (
            await run_repo.list_current_attempt_lineage(
                tenant_id=context.tenant_id, run_ids=[]
            )
            == []
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_resolved_input_edges_are_written_once_with_idempotent_retry(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    aggregate = _resolved_input_aggregate(binding_ref="question")
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-write-once",
        )

        legacy = await repo.get_resolved_input_edges(
            attempt_id=attempt.id,
            tenant_id=context.tenant_id,
        )
        assert legacy is not None
        assert legacy.status == "not_tracked"

        written = await _activate_test_attempt(
            repo=repo,
            context=context,
            aggregate=aggregate,
            attempt_start=context.attempt_start,
        )
        assert written is not None
        first_updated_at = await session.scalar(
            sa.select(FlowStepAttemptResolvedInputs.updated_at).where(
                FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id
            )
        )
        identical_retry = await _activate_test_attempt(
            repo=repo,
            context=context,
            aggregate=FlowResolvedInputEdges.model_validate(
                aggregate.model_dump(mode="json")
            ),
            attempt_start=context.attempt_start,
        )
        assert identical_retry is not None
        assert (
            await session.scalar(
                sa.select(FlowStepAttemptResolvedInputs.updated_at).where(
                    FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id
                )
            )
            == first_updated_at
        )
        persisted_attempt = await session.get(FlowStepAttempts, attempt.id)
        assert persisted_attempt is not None
        persisted_attempt_input = parse_flow_step_attempt_input(
            persisted_attempt.input_payload_json
        )
        assert persisted_attempt_input.attempt_input is not None
        assert persisted_attempt_input.attempt_input.start == context.attempt_start

        with pytest.raises(FlowStepAttemptInputConflictError) as start_conflict:
            await _activate_test_attempt(
                repo=repo,
                context=context,
                aggregate=aggregate,
                attempt_start=context.attempt_start.model_copy(
                    update={
                        "resolved_timeout_seconds": (
                            context.attempt_start.resolved_timeout_seconds + 1
                        )
                    }
                ),
            )
        assert start_conflict.value.field == "start"

        with pytest.raises(FlowResolvedInputEdgesConflictError) as exc_info:
            await _activate_test_attempt(
                repo=repo,
                context=context,
                aggregate=_resolved_input_aggregate(binding_ref="other-question"),
            )
        assert exc_info.value.attempt_id == attempt.id
        assert exc_info.value.tenant_id == context.tenant_id

        persisted = await repo.get_resolved_input_edges(
            attempt_id=attempt.id,
            tenant_id=context.tenant_id,
        )
        assert persisted is not None
        assert persisted.aggregate == aggregate


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attempt_input_writes_reject_corrupt_persisted_envelope(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="corrupt-attempt-input",
        )
        corrupt_input = {
            "schema_version": "flow-step-attempt-input.v1",
            "unexpected": {},
        }
        await session.execute(
            sa.update(FlowStepAttempts)
            .where(FlowStepAttempts.id == attempt.id)
            .values(input_payload_json=corrupt_input)
        )

        with pytest.raises(FlowStepAttemptInputWriteError) as error:
            await _activate_test_attempt(
                repo=repo,
                context=context,
                aggregate=_resolved_input_aggregate(binding_ref="corrupt-input"),
                attempt_start=context.attempt_start,
            )

        assert error.value.error_code == (
            "flow_step_attempt_input_unknown_top_level_keys"
        )
        persisted_attempt = await session.get(FlowStepAttempts, attempt.id)
        assert persisted_attempt is not None
        assert persisted_attempt.input_payload_json == corrupt_input
        assert (await session.get(FlowStepAttemptResolvedInputs, attempt.id)) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_resolved_input_edges_reader_marks_corruption_without_repair(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    corrupt_payload = {"schema_version": 1, "edges": [{}]}
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-corruption",
        )
        await session.execute(
            sa.insert(FlowStepAttemptResolvedInputs).values(
                flow_step_attempt_id=attempt.id,
                resolved_input_edges_jsonb=corrupt_payload,
            )
        )
        parsed = await repo.get_resolved_input_edges(
            attempt_id=attempt.id,
            tenant_id=context.tenant_id,
        )
        assert parsed is not None
        assert parsed.status == "corrupt"
        assert parsed.aggregate is None

        with pytest.raises(FlowResolvedInputEdgesUnavailableError) as exc_info:
            await _activate_test_attempt(
                repo=repo,
                context=context,
                aggregate=_resolved_input_aggregate(binding_ref="question"),
            )
        assert exc_info.value.attempt_id == attempt.id
        assert exc_info.value.tenant_id == context.tenant_id
        assert exc_info.value.error_code == "flow_resolved_input_edges_invalid_payload"

        persisted = await session.scalar(
            sa.select(FlowStepAttemptResolvedInputs.resolved_input_edges_jsonb).where(
                FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id
            )
        )
        assert persisted == corrupt_payload


@pytest.mark.asyncio
@pytest.mark.integration
async def test_resolved_input_edges_batch_reader_projects_every_admitted_attempt(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    aggregate = _resolved_input_aggregate(binding_ref="question")
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        tracked_attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-batch-tracked",
        )
        untracked_attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=2,
            dispatch_task_id="resolved-input-batch-untracked",
        )
        await session.execute(
            sa.insert(FlowStepAttemptResolvedInputs).values(
                flow_step_attempt_id=tracked_attempt.id,
                resolved_input_edges_jsonb=aggregate.model_dump(mode="json"),
            )
        )

        lineages = await repo.list_resolved_input_edges_by_attempt_id(
            run_id=context.run_id,
            tenant_id=context.tenant_id,
            attempt_ids=(tracked_attempt.id, untracked_attempt.id),
        )

        assert set(lineages) == {tracked_attempt.id, untracked_attempt.id}
        assert lineages[tracked_attempt.id].status == "tracked"
        assert lineages[tracked_attempt.id].aggregate == aggregate
        assert lineages[untracked_attempt.id].status == "not_tracked"


async def test_forwarding_facts_are_written_once_and_read_per_tenant(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    facts = ForwardingFacts(
        schema_version=1,
        measured=True,
        call_count=2,
        edges=(
            ForwardingEdgeFacts(
                edge_index=0,
                byte_size=12,
                shingle_count=1,
                sample_every=1,
                repeated_bytes=0,
                copied_to_output_ratio=1.0,
            ),
        ),
        output_byte_size=12,
        output_shingle_count=1,
        output_verbatim_ratio=1.0,
    )
    later = not_measured_forwarding_facts(reason="cpu_budget_exceeded")
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="forwarding-facts",
        )
        record = {
            "run_id": context.run_id,
            "step_id": context.step_id,
            "attempt_no": 1,
        }

        # No resolved inputs yet: nothing to attach the facts to.
        assert not await repo.record_forwarding_facts(
            **record, tenant_id=context.tenant_id, facts=facts
        )
        await _activate_test_attempt(
            repo=repo,
            context=context,
            aggregate=_resolved_input_aggregate(binding_ref="question"),
        )
        assert not await repo.record_forwarding_facts(
            **record, tenant_id=uuid4(), facts=facts
        )
        assert await repo.record_forwarding_facts(
            **record, tenant_id=context.tenant_id, facts=facts
        )
        # Written once: a later write changes nothing.
        assert not await repo.record_forwarding_facts(
            **record, tenant_id=context.tenant_id, facts=later
        )

        assert await repo.list_forwarding_facts_by_attempt_id(
            tenant_id=context.tenant_id, attempt_ids=(attempt.id, uuid4())
        ) == {attempt.id: facts}
        assert (
            await repo.list_forwarding_facts_by_attempt_id(
                tenant_id=uuid4(), attempt_ids=(attempt.id,)
            )
            == {}
        )
        assert (
            await repo.list_forwarding_facts_by_attempt_id(
                tenant_id=context.tenant_id, attempt_ids=()
            )
            == {}
        )

        await session.execute(
            sa.update(FlowStepAttemptResolvedInputs)
            .where(FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id)
            .values(forwarding_facts_jsonb={"schema_version": 99})
        )
        assert (
            await repo.list_forwarding_facts_by_attempt_id(
                tenant_id=context.tenant_id, attempt_ids=(attempt.id,)
            )
            == {}
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_resolved_input_lineage_participates_in_attempt_evidence_budget(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    aggregate = _resolved_input_aggregate(binding_ref="x" * 6000)
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-budget",
        )
        payload = aggregate.model_dump(mode="json")
        await session.execute(
            sa.insert(FlowStepAttemptResolvedInputs).values(
                flow_step_attempt_id=attempt.id,
                resolved_input_edges_jsonb=payload,
            )
        )
        lineage_logical_bytes = int(
            await session.scalar(
                sa.select(
                    sa.func.octet_length(
                        sa.cast(
                            FlowStepAttemptResolvedInputs.resolved_input_edges_jsonb,
                            sa.Text,
                        )
                    )
                ).where(
                    FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id
                )
            )
            or 0
        )

        measurement = await repo.measure_step_attempt_evidence(
            run_id=context.run_id,
            tenant_id=context.tenant_id,
        )
        admitted = await repo.list_step_attempts(
            run_id=context.run_id,
            tenant_id=context.tenant_id,
            limit=1,
            logical_byte_budget=lineage_logical_bytes - 1,
        )

        assert measurement.logical_json_bytes >= lineage_logical_bytes
        assert admitted.attempts == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_resolved_input_edges_reject_initial_write_after_attempt_terminal(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-terminal-absent",
        )
        await session.execute(
            sa.update(FlowStepAttempts)
            .where(FlowStepAttempts.id == attempt.id)
            .values(
                status=FlowStepAttemptStatus.COMPLETED.value,
                finished_at=datetime.now(timezone.utc),
            )
        )

        written = await _activate_test_attempt(
            repo=repo,
            context=context,
            aggregate=_resolved_input_aggregate(binding_ref="question"),
        )

        assert written is None
        assert (await session.get(FlowStepAttemptResolvedInputs, attempt.id)) is None
        parsed = await repo.get_resolved_input_edges(
            attempt_id=attempt.id,
            tenant_id=context.tenant_id,
        )
        assert parsed is not None
        assert parsed.status == "not_tracked"


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    ("second_binding_ref", "expected_second_result"),
    [("question", "tracked"), ("conflicting-question", "conflict")],
)
async def test_resolved_input_edges_serialize_concurrent_writers(
    attempt_provenance_context,
    second_binding_ref: str,
    expected_second_result: str,
) -> None:
    context = attempt_provenance_context
    aggregate = _resolved_input_aggregate(binding_ref="question")
    async with sessionmanager.session() as session, session.begin():
        attempt = await FlowRunRepository(
            session=session
        ).create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-concurrent",
        )

    second_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def _second_write() -> str:
        async with sessionmanager.session() as session, session.begin():
            pid = await session.scalar(sa.select(sa.func.pg_backend_pid()))
            assert pid is not None
            second_pid.set_result(pid)
            try:
                result = await _activate_test_attempt(
                    repo=FlowRunRepository(session=session),
                    context=context,
                    aggregate=_resolved_input_aggregate(binding_ref=second_binding_ref),
                )
            except FlowResolvedInputEdgesConflictError:
                return "conflict"
            assert result is not None
            return "tracked"

    second_task: asyncio.Task[str] | None = None
    try:
        async with sessionmanager.session() as session, session.begin():
            await session.execute(
                sa.select(FlowStepAttempts.id)
                .where(FlowStepAttempts.id == attempt.id)
                .where(FlowStepAttempts.tenant_id == context.tenant_id)
                .with_for_update()
            )
            second_task = asyncio.create_task(_second_write())
            waiting_pid = await second_pid
            deadline = monotonic() + 5
            while monotonic() < deadline:
                is_blocked = await session.scalar(
                    sa.text(
                        "SELECT cardinality(pg_blocking_pids(:waiting_pid)) > 0"
                    ).bindparams(waiting_pid=waiting_pid)
                )
                if is_blocked:
                    break
                await asyncio.sleep(0.02)
            else:
                pytest.fail("second resolved-input writer did not wait on parent lock")

            first_result = await _activate_test_attempt(
                repo=FlowRunRepository(session=session),
                context=context,
                aggregate=aggregate,
            )
            assert first_result is not None

        assert second_task is not None
        assert await second_task == expected_second_result
    finally:
        if second_task is not None and not second_task.done():
            second_task.cancel()

    async with sessionmanager.session() as session, session.begin():
        rows = (
            await session.scalars(
                sa.select(FlowStepAttemptResolvedInputs).where(
                    FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id
                )
            )
        ).all()
        assert len(rows) == 1
        persisted = await FlowRunRepository(session=session).get_resolved_input_edges(
            attempt_id=attempt.id,
            tenant_id=context.tenant_id,
        )
        assert persisted is not None
        assert persisted.aggregate == aggregate


@pytest.mark.asyncio
@pytest.mark.integration
async def test_normal_attempt_hydration_does_not_load_resolved_input_edges(
    attempt_provenance_context,
) -> None:
    context = attempt_provenance_context
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        attempt = await repo.create_or_get_attempt_started(
            run_id=context.run_id,
            flow_id=context.flow_id,
            tenant_id=context.tenant_id,
            step_id=context.step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="resolved-input-deferred",
        )
        await _activate_test_attempt(
            repo=repo,
            context=context,
            aggregate=_resolved_input_aggregate(binding_ref="question"),
        )

    async with sessionmanager.session() as session, session.begin():
        row = await session.scalar(
            sa.select(FlowStepAttempts).where(FlowStepAttempts.id == attempt.id)
        )
        assert row is not None
        await session.refresh(row)
        assert not hasattr(row, "resolved_input_edges_jsonb")
        assert not hasattr(row, "resolved_input_edge_count")
        assert (
            await session.scalar(
                sa.select(
                    FlowStepAttemptResolvedInputs.resolved_input_edge_count
                ).where(
                    FlowStepAttemptResolvedInputs.flow_step_attempt_id == attempt.id
                )
            )
            == 1
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_create_or_get_attempt_started_is_single_row_under_concurrency(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows concurrent attempt space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow concurrent attempt assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "concurrent-attempt"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        run_id = run.id
        flow_id = flow.id
        step_id = flow.steps[0].id
        tenant_id = admin_user.tenant_id

    async def _start_attempt(worker_name: str) -> UUID:
        async with sessionmanager.session() as session, session.begin():
            repo = FlowRunRepository(session=session)
            attempt = await repo.create_or_get_attempt_started(
                run_id=run_id,
                flow_id=flow_id,
                tenant_id=tenant_id,
                step_id=step_id,
                step_order=1,
                attempt_no=1,
                dispatch_task_id=worker_name,
            )
            return attempt.id

    attempt_ids = await asyncio.gather(
        *[_start_attempt(f"task-{index}") for index in range(6)]
    )

    assert len(set(attempt_ids)) == 1

    async with sessionmanager.session() as session, session.begin():
        row_count = await session.scalar(
            sa.select(sa.func.count())
            .select_from(FlowStepAttempts)
            .where(FlowStepAttempts.flow_run_id == run_id)
            .where(FlowStepAttempts.step_id == step_id)
            .where(FlowStepAttempts.attempt_no == 1)
        )
        assert row_count == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attempt_start_serializes_against_terminalization(
    setup_database,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with sessionmanager.session() as session, session.begin():
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows attempt-terminalization race space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow attempt-terminalization race assistant",
            model.id,
            space_id=space.id,
        )
        flow = await FlowRepository(session=session).create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run = await FlowRunRepository(session=session).create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "attempt-terminalization-race"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        run_id = run.id
        flow_id = flow.id
        step_id = flow.steps[0].id
        tenant_id = admin_user.tenant_id

    competing_query_started = asyncio.Event()

    async def _start_attempt_after_terminalization_started() -> (
        FlowRunPersistenceInvariantError | None
    ):
        async with sessionmanager.session() as session, session.begin():
            sa.event.listen(
                session.sync_session,
                "do_orm_execute",
                lambda _state: competing_query_started.set(),
                once=True,
            )
            try:
                await FlowRunRepository(session=session).create_or_get_attempt_started(
                    run_id=run_id,
                    flow_id=flow_id,
                    tenant_id=tenant_id,
                    step_id=step_id,
                    step_order=1,
                    attempt_no=1,
                    dispatch_task_id="terminal-race-task",
                )
            except FlowRunPersistenceInvariantError as exc:
                return exc
            return None

    async with sessionmanager.session() as terminal_session:
        async with terminal_session.begin():
            terminal_repo = FlowRunRepository(session=terminal_session)
            terminalized = await FlowRunTerminalizer(
                terminal_repo,
                terminal_repo.audit_outbox_repo,
                FlowRunReviewCheckpointRepository(
                    session=terminal_session,
                    audit_outbox_repo=terminal_repo.audit_outbox_repo,
                ),
            ).terminalize_run(
                run_id=run_id,
                tenant_id=tenant_id,
                target_status=FlowRunStatus.FAILED,
                source=FlowRunLifecycleSource.EXECUTOR_FAILED,
                error=FlowRunError.from_source(
                    FlowRunLifecycleSource.EXECUTOR_FAILED,
                    code=FlowApiErrorCode.STEP_ATTEMPT_START_FAILED,
                    message="Terminalization won the race.",
                ),
            )
            assert terminalized.did_transition is True

            attempt_task = asyncio.create_task(
                _start_attempt_after_terminalization_started()
            )
            await asyncio.wait_for(competing_query_started.wait(), timeout=5)
            blocked_before_terminal_commit = not attempt_task.done()

        invariant_error = await asyncio.wait_for(attempt_task, timeout=5)

    assert blocked_before_terminal_commit is True
    assert invariant_error is not None
    assert invariant_error.operation == "create_flow_step_attempt"
    assert invariant_error.run_id == run_id
    assert invariant_error.tenant_id == tenant_id
    assert invariant_error.flow_id == flow_id
    async with sessionmanager.session() as session, session.begin():
        started_attempts = await session.scalar(
            sa.select(sa.func.count())
            .select_from(FlowStepAttempts)
            .where(FlowStepAttempts.flow_run_id == run_id)
            .where(FlowStepAttempts.status == FlowStepAttemptStatus.STARTED.value)
        )
        assert started_attempts == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancel_terminalization_only_updates_pending_or_running_steps(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flows cancel-step-status space", [model.id]
        )
        assistant = await assistant_factory(
            session,
            "Flow cancel-step-status assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    },
                    {
                        "step_id": str(flow.steps[1].id),
                        "assistant_id": str(flow.steps[1].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[1].assistant_id
                        ),
                        "step_order": 2,
                    },
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "mark-cancelled"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                },
                {
                    "step_id": flow.steps[1].id,
                    "assistant_id": flow.steps[1].assistant_id,
                    "step_order": 2,
                },
            ],
        )

        await run_repo.claim_step_result(
            run_id=run.id,
            step_id=flow.steps[0].id,
            tenant_id=admin_user.tenant_id,
        )
        await session.execute(
            sa.update(FlowStepResults)
            .where(FlowStepResults.flow_run_id == run.id)
            .where(FlowStepResults.step_id == flow.steps[1].id)
            .values(status=FlowStepResultStatus.COMPLETED.value)
        )
        await session.flush()

        await FlowRunTerminalizer(
            run_repo,
            run_repo.audit_outbox_repo,
            FlowRunReviewCheckpointRepository(
                session=run_repo.session,
                audit_outbox_repo=run_repo.audit_outbox_repo,
            ),
        ).terminalize_run(
            run_id=run.id,
            tenant_id=admin_user.tenant_id,
            target_status=FlowRunStatus.CANCELLED,
            source=FlowRunLifecycleSource.USER_CANCEL,
            error=FlowRunError.from_source(
                FlowRunLifecycleSource.USER_CANCEL,
                code=FlowApiErrorCode.RUN_USER_CANCELLED,
                message="cancelled in test",
            ),
        )

        rows = (
            (
                await session.execute(
                    sa.select(FlowStepResults)
                    .where(FlowStepResults.flow_run_id == run.id)
                    .order_by(FlowStepResults.step_order.asc())
                )
            )
            .scalars()
            .all()
        )
        assert rows[0].status == FlowStepResultStatus.CANCELLED.value
        assert rows[0].error_code == FlowApiErrorCode.RUN_USER_CANCELLED.value
        assert rows[1].status == FlowStepResultStatus.COMPLETED.value
        assert rows[1].error_code is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_finish_attempt_is_idempotent(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(session, "Flows finish-attempt space", [model.id])
        assistant = await assistant_factory(
            session,
            "Flow finish-attempt assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        version_repo = FlowVersionRepository(session=session)
        await version_repo.create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    }
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run_repo = FlowRunRepository(session=session)
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "finish-attempt"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                }
            ],
        )
        step_id = flow.steps[0].id

        await run_repo.create_or_get_attempt_started(
            run_id=run.id,
            flow_id=flow.id,
            tenant_id=admin_user.tenant_id,
            step_id=step_id,
            step_order=1,
            attempt_no=1,
            dispatch_task_id="task-finish-1",
        )
        attempt_start = FlowStepAttemptStart(
            requested_model="openai/gpt-4o-mini",
            provider="openai",
            resolved_timeout_seconds=600,
            input_text_length=8,
            input_tokens_estimate=2,
        )
        activated = await run_repo.activate_step_attempt(
            run_id=run.id,
            step_id=step_id,
            attempt_no=1,
            tenant_id=admin_user.tenant_id,
            resolved_input_edges=FlowResolvedInputEdges(
                schema_version=1,
                edges=(),
            ),
            attempt_input=build_activated_attempt_input(
                start=attempt_start,
                completion_configuration=FlowStepAttemptCompletionConfiguration(
                    preferred_model_parameters={"temperature": 0.2}
                ),
                execution_inputs=(
                    FlowStepAttemptExecutionInput(
                        question="Exact question",
                        effective_prompt="Exact prompt",
                        assistant_context_version=1,
                    ),
                ),
            ),
        )
        assert activated is not None

        first = await run_repo.finish_attempt(
            run_id=run.id,
            step_id=step_id,
            attempt_no=1,
            tenant_id=admin_user.tenant_id,
            status=FlowStepAttemptStatus.COMPLETED,
            requested_model="conflicting-terminal-model",
            provider="conflicting-terminal-provider",
            attempt_input=build_terminal_attempt_input(
                start=attempt_start,
                resolved_input={
                    "question": "original",
                    "api_key": "super-secret",
                },
            ),
            output_payload_json={"summary": "done"},
        )
        second = await run_repo.finish_attempt(
            run_id=run.id,
            step_id=step_id,
            attempt_no=1,
            tenant_id=admin_user.tenant_id,
            status=FlowStepAttemptStatus.COMPLETED,
            attempt_input=build_terminal_attempt_input(
                start=attempt_start,
                resolved_input={"question": "overwritten"},
            ),
            output_payload_json={"summary": "overwritten"},
        )

        assert first is not None
        assert first.finished_at is not None
        parsed_first_input = parse_flow_step_attempt_input(first.input_payload_json)
        assert parsed_first_input.attempt_input is not None
        assert parsed_first_input.attempt_input.start == attempt_start
        assert parsed_first_input.attempt_input.resolved_input == {
            "question": "original",
            "api_key": "super-secret",
        }
        assert parsed_first_input.attempt_input.execution_inputs is not None
        assert (
            parsed_first_input.attempt_input.execution_inputs[0].effective_prompt
            == "Exact prompt"
        )
        assert parsed_first_input.attempt_input.execution_inputs[0].question == (
            "Exact question"
        )
        assert parsed_first_input.attempt_input.completion_configuration is not None
        assert (
            parsed_first_input.attempt_input.completion_configuration.preferred_model_parameters
            == {"temperature": 0.2}
        )
        assert first.requested_model == "openai/gpt-4o-mini"
        assert first.provider == "openai"
        assert first.output_payload_json == {"summary": "done"}
        assert second is None
        stored_attempt = await session.scalar(
            sa.select(FlowStepAttempts)
            .where(FlowStepAttempts.flow_run_id == run.id)
            .where(FlowStepAttempts.step_id == step_id)
            .where(FlowStepAttempts.attempt_no == 1)
        )
        assert stored_attempt is not None
        parsed_stored_input = parse_flow_step_attempt_input(
            stored_attempt.input_payload_json
        )
        assert parsed_stored_input.attempt_input is not None
        assert parsed_stored_input.attempt_input.resolved_input == {
            "question": "original",
            "api_key": "super-secret",
        }
        assert stored_attempt.output_payload_json == {"summary": "done"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dispatch_lifecycle_uses_one_durable_epoch_and_exact_cas(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session,
            "Flows dispatch lifecycle space",
            [model.id],
        )
        assistant = await assistant_factory(
            session,
            "Flow dispatch lifecycle assistant",
            model.id,
            space_id=space.id,
        )

        flow_repo = FlowRepository(session=session)
        version_repo = FlowVersionRepository(session=session)
        first_flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        second_flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ).model_copy(update={"name": "Second dispatch flow"}),
            tenant_id=admin_user.tenant_id,
        )
        for flow in (first_flow, second_flow):
            await version_repo.create(
                flow_id=flow.id,
                version=1,
                definition_json={
                    "steps": [
                        {
                            "step_id": str(flow.steps[0].id),
                            "assistant_id": str(flow.steps[0].assistant_id),
                            "assistant_snapshot": assistant_snapshot(
                                flow.steps[0].assistant_id
                            ),
                            "step_order": 1,
                        }
                    ]
                },
                tenant_id=admin_user.tenant_id,
            )

        run_repo = FlowRunRepository(session=session)

        async def _create_run(*, flow: Flow, case: str) -> FlowRun:
            return await run_repo.create(
                flow_id=flow.id,
                flow_version=1,
                principal_user_id=admin_user.id,
                tenant_id=admin_user.tenant_id,
                input_payload_json={"case": case},
                run_label=case,
                preseed_steps=[
                    {
                        "step_id": flow.steps[0].id,
                        "assistant_id": flow.steps[0].assistant_id,
                        "step_order": 1,
                    }
                ],
            )

        due_first = await _create_run(flow=first_flow, case="due-first")
        not_due = await _create_run(flow=first_flow, case="not-due")
        due_second = await _create_run(flow=second_flow, case="due-second")

        for run in (due_first, not_due, due_second):
            assert run.status == FlowRunStatus.QUEUED
            assert run.dispatch_pending_since is not None
            assert run.dispatch_next_attempt_at == run.dispatch_pending_since
            assert run.dispatch_attempt_count == 0
            assert run.dispatch_last_attempt_at is None
            assert run.dispatch_last_error is None
            assert run.dispatched_at is None
            assert run.dispatch_exhausted_at is None

        now = datetime.now(timezone.utc)
        first_pending_since = now - timedelta(minutes=20)
        first_stable_updated_at = now
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == due_first.id)
            .values(
                dispatch_pending_since=first_pending_since,
                dispatch_next_attempt_at=now - timedelta(minutes=5),
                updated_at=first_stable_updated_at,
            )
        )
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == not_due.id)
            .values(
                dispatch_pending_since=now - timedelta(minutes=30),
                dispatch_next_attempt_at=now + timedelta(minutes=5),
                updated_at=now - timedelta(days=1),
            )
        )
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == due_second.id)
            .values(
                dispatch_pending_since=now - timedelta(minutes=25),
                dispatch_next_attempt_at=now - timedelta(minutes=10),
                updated_at=now,
            )
        )
        await session.flush()

        first_flow_due = await run_repo.list_dispatchable_queued_runs(
            tenant_id=admin_user.tenant_id,
            flow_id=first_flow.id,
            due_at=now,
            limit=10,
        )
        oldest_only = await run_repo.list_dispatchable_queued_runs(
            tenant_id=admin_user.tenant_id,
            due_at=now,
            limit=1,
        )
        run_scoped = await run_repo.list_dispatchable_queued_runs(
            tenant_id=admin_user.tenant_id,
            flow_id=first_flow.id,
            run_id=due_first.id,
            due_at=now,
            limit=10,
        )

        assert [item.id for item in first_flow_due] == [due_first.id]
        assert [item.id for item in oldest_only] == [due_second.id]
        assert [item.id for item in run_scoped] == [due_first.id]

        ambiguous_retry = await _create_run(flow=second_flow, case="ambiguous-retry")
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == ambiguous_retry.id)
            .values(
                dispatch_attempt_count=FLOW_DISPATCH_MAX_ATTEMPTS - 1,
                dispatch_last_attempt_at=now - timedelta(minutes=1),
                dispatch_last_error=None,
                dispatch_next_attempt_at=now,
                dispatched_at=None,
            )
        )
        final_ambiguous_claim = await run_repo.claim_queued_run_for_dispatch(
            run_id=ambiguous_retry.id,
            tenant_id=ambiguous_retry.tenant_id,
            expected_revision=ambiguous_retry.revision,
            now=now,
        )
        assert final_ambiguous_claim is not None
        assert (
            final_ambiguous_claim.dispatch_attempt_count == FLOW_DISPATCH_MAX_ATTEMPTS
        )
        assert final_ambiguous_claim.dispatch_last_error is None
        assert final_ambiguous_claim.dispatched_at == now

        ambiguous_then_rejected = await run_repo.record_dispatch_failure(
            run_id=final_ambiguous_claim.id,
            tenant_id=final_ambiguous_claim.tenant_id,
            expected_revision=final_ambiguous_claim.revision,
            expected_attempt_count=final_ambiguous_claim.dispatch_attempt_count,
            error=FlowRunDispatchError.from_kind(
                FlowRunDispatchErrorKind.EXECUTION_BACKEND_FAILURE
            ),
            now=now + timedelta(seconds=1),
        )
        assert ambiguous_then_rejected is not None
        assert ambiguous_then_rejected.dispatch_exhausted_at == now + timedelta(
            seconds=1
        )
        assert ambiguous_then_rejected.dispatched_at == now

        wrong_revision_claim = await run_repo.claim_queued_run_for_dispatch(
            run_id=due_first.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=due_first.revision + 1,
            now=now,
            flow_id=first_flow.id,
        )
        claimed = await run_repo.claim_queued_run_for_dispatch(
            run_id=due_first.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=due_first.revision,
            now=now,
            flow_id=first_flow.id,
        )
        duplicate_claim = await run_repo.claim_queued_run_for_dispatch(
            run_id=due_first.id,
            tenant_id=admin_user.tenant_id,
            expected_revision=due_first.revision,
            now=now,
            flow_id=first_flow.id,
        )

        assert wrong_revision_claim is None
        assert claimed is not None
        assert duplicate_claim is None
        assert claimed.dispatch_attempt_count == 1
        assert claimed.dispatch_last_attempt_at == now
        assert claimed.dispatch_next_attempt_at == now + timedelta(seconds=30)
        assert claimed.dispatch_pending_since == first_pending_since
        assert claimed.updated_at == first_stable_updated_at

        safe_error = FlowRunDispatchError.from_kind(
            FlowRunDispatchErrorKind.EXECUTION_BACKEND_FAILURE
        )
        failure_at = now + timedelta(seconds=1)
        failed = await run_repo.record_dispatch_failure(
            run_id=claimed.id,
            tenant_id=claimed.tenant_id,
            expected_revision=claimed.revision,
            expected_attempt_count=claimed.dispatch_attempt_count,
            error=safe_error,
            now=failure_at,
        )
        assert failed is not None
        assert failed.dispatch_attempt_count == 1
        assert failed.dispatch_last_error == safe_error
        assert failed.dispatch_next_attempt_at == failure_at + timedelta(seconds=30)
        assert failed.dispatch_exhausted_at is None
        assert failed.dispatch_pending_since == first_pending_since
        assert failed.updated_at == first_stable_updated_at

        second_attempt_at = failure_at + timedelta(seconds=31)
        second_attempt = await run_repo.claim_queued_run_for_dispatch(
            run_id=failed.id,
            tenant_id=failed.tenant_id,
            expected_revision=failed.revision,
            now=second_attempt_at,
        )
        assert second_attempt is not None
        assert second_attempt.dispatch_last_error is None
        accepted_at = second_attempt_at + timedelta(seconds=1)
        accepted = await run_repo.record_dispatch_accepted(
            run_id=second_attempt.id,
            tenant_id=second_attempt.tenant_id,
            expected_revision=second_attempt.revision,
            expected_attempt_count=second_attempt.dispatch_attempt_count,
            now=accepted_at,
        )
        assert accepted is not None
        assert accepted.dispatch_attempt_count == 2
        assert accepted.dispatch_last_attempt_at == second_attempt_at
        assert accepted.dispatch_last_error is None
        assert accepted.dispatch_next_attempt_at == accepted_at + timedelta(seconds=120)
        assert accepted.dispatched_at == accepted_at
        assert accepted.dispatch_pending_since == first_pending_since
        assert accepted.updated_at == first_stable_updated_at

        unknown_outcome_claim = await run_repo.claim_queued_run_for_dispatch(
            run_id=due_second.id,
            tenant_id=due_second.tenant_id,
            expected_revision=due_second.revision,
            now=now,
        )
        assert unknown_outcome_claim is not None
        unknown_outcome = await run_repo.record_dispatch_outcome_unknown(
            run_id=unknown_outcome_claim.id,
            tenant_id=unknown_outcome_claim.tenant_id,
            expected_revision=unknown_outcome_claim.revision,
            expected_attempt_count=unknown_outcome_claim.dispatch_attempt_count,
            now=now + timedelta(seconds=1),
        )
        assert unknown_outcome is not None
        assert unknown_outcome.status == FlowRunStatus.QUEUED
        assert unknown_outcome.dispatch_last_error is None
        assert unknown_outcome.dispatched_at == now + timedelta(seconds=1)
        assert unknown_outcome.dispatch_next_attempt_at == now + timedelta(seconds=30)
        assert unknown_outcome.dispatch_exhausted_at is None

        accepted_after_unknown_claim = await run_repo.claim_queued_run_for_dispatch(
            run_id=unknown_outcome.id,
            tenant_id=unknown_outcome.tenant_id,
            expected_revision=unknown_outcome.revision,
            now=now + timedelta(seconds=31),
        )
        assert accepted_after_unknown_claim is not None
        accepted_after_unknown = await run_repo.record_dispatch_accepted(
            run_id=accepted_after_unknown_claim.id,
            tenant_id=accepted_after_unknown_claim.tenant_id,
            expected_revision=accepted_after_unknown_claim.revision,
            expected_attempt_count=accepted_after_unknown_claim.dispatch_attempt_count,
            now=now + timedelta(seconds=32),
        )
        assert accepted_after_unknown is not None
        assert accepted_after_unknown.dispatched_at == now + timedelta(seconds=1)

        assert not await run_repo.mark_running_if_claimable(
            run_id=due_second.id,
            tenant_id=due_second.tenant_id,
            expected_revision=due_second.revision + 1,
        )
        assert await run_repo.mark_running_if_claimable(
            run_id=due_second.id,
            tenant_id=due_second.tenant_id,
            expected_revision=due_second.revision,
        )
        assert not await run_repo.mark_running_if_claimable(
            run_id=due_second.id,
            tenant_id=due_second.tenant_id,
            expected_revision=due_second.revision,
        )

        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == not_due.id)
            .values(
                dispatch_attempt_count=FLOW_DISPATCH_MAX_ATTEMPTS,
                dispatch_last_error=safe_error.model_dump(mode="json"),
                dispatch_next_attempt_at=now,
            )
        )
        exhausted = await run_repo.mark_dispatch_exhausted_if_due(
            run_id=not_due.id,
            tenant_id=not_due.tenant_id,
            expected_revision=not_due.revision,
            now=now,
        )
        assert exhausted is not None
        assert exhausted.dispatch_attempt_count == FLOW_DISPATCH_MAX_ATTEMPTS
        assert exhausted.dispatch_next_attempt_at is None
        assert exhausted.dispatch_exhausted_at == now

        never_accepted_redrive = (
            await run_repo.rearm_exhausted_accepted_dispatch_for_redrive(
                run_id=exhausted.id,
                tenant_id=exhausted.tenant_id,
                expected_revision=exhausted.revision,
                expected_dispatch_exhausted_at=exhausted.dispatch_exhausted_at,
                now=now + timedelta(seconds=1),
            )
        )
        assert never_accepted_redrive is None

        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == exhausted.id)
            .values(dispatched_at=now - timedelta(minutes=1))
        )
        missing_generation = (
            await run_repo.rearm_exhausted_accepted_dispatch_for_redrive(
                run_id=exhausted.id,
                tenant_id=exhausted.tenant_id,
                expected_revision=exhausted.revision,
                expected_dispatch_exhausted_at=None,
                now=now + timedelta(seconds=1),
            )
        )
        assert missing_generation == FlowRunDispatchRedriveGenerationConflict(
            current_dispatch_exhausted_at=exhausted.dispatch_exhausted_at
        )

        redrive_at = now + timedelta(seconds=2)
        rearmed = await run_repo.rearm_exhausted_accepted_dispatch_for_redrive(
            run_id=exhausted.id,
            tenant_id=exhausted.tenant_id,
            expected_revision=exhausted.revision,
            expected_dispatch_exhausted_at=exhausted.dispatch_exhausted_at,
            now=redrive_at,
        )
        assert rearmed is not None
        assert rearmed.status == FlowRunStatus.QUEUED
        assert rearmed.run_label == "not-due"
        persisted = await run_repo.get(run_id=rearmed.id, tenant_id=rearmed.tenant_id)
        assert persisted.run_label == "not-due"
        assert rearmed.dispatch_pending_since == redrive_at
        assert rearmed.dispatch_attempt_count == 0
        assert rearmed.dispatch_last_attempt_at is None
        assert rearmed.dispatch_last_error is None
        assert rearmed.dispatch_next_attempt_at == redrive_at
        assert rearmed.dispatch_exhausted_at is None
        assert rearmed.dispatched_at is None

        stale_retry_during_rearmed_epoch = (
            await run_repo.rearm_exhausted_accepted_dispatch_for_redrive(
                run_id=exhausted.id,
                tenant_id=exhausted.tenant_id,
                expected_revision=exhausted.revision,
                expected_dispatch_exhausted_at=exhausted.dispatch_exhausted_at,
                now=redrive_at + timedelta(seconds=1),
            )
        )
        assert stale_retry_during_rearmed_epoch == (
            FlowRunDispatchRedriveGenerationConflict(current_dispatch_exhausted_at=None)
        )

        later_exhausted_at = redrive_at + timedelta(minutes=1)
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == exhausted.id)
            .values(
                dispatch_attempt_count=FLOW_DISPATCH_MAX_ATTEMPTS,
                dispatch_next_attempt_at=None,
                dispatched_at=redrive_at,
                dispatch_exhausted_at=later_exhausted_at,
            )
        )
        stale_redrive = await run_repo.rearm_exhausted_accepted_dispatch_for_redrive(
            run_id=exhausted.id,
            tenant_id=exhausted.tenant_id,
            expected_revision=exhausted.revision,
            expected_dispatch_exhausted_at=exhausted.dispatch_exhausted_at,
            now=later_exhausted_at + timedelta(seconds=1),
        )
        assert stale_redrive == FlowRunDispatchRedriveGenerationConflict(
            current_dispatch_exhausted_at=later_exhausted_at
        )

        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == exhausted.id)
            .values(
                status=FlowRunStatus.RUNNING.value,
                execution_heartbeat_at=sa.func.clock_timestamp(),
            )
        )
        converged = await run_repo.rearm_exhausted_accepted_dispatch_for_redrive(
            run_id=exhausted.id,
            tenant_id=exhausted.tenant_id,
            expected_revision=exhausted.revision,
            expected_dispatch_exhausted_at=exhausted.dispatch_exhausted_at,
            now=later_exhausted_at + timedelta(seconds=2),
        )
        assert converged is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_provenance_measurement_and_bounded_attempt_read(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
):
    """The preflight measures exactly, and a narrowed read keeps every current attempt.

    Seeds two steps with rerun history and RAG aggregates of known size, then
    proves the aggregate query returns the exact recorded-passage total, that a
    limited read always includes both current attempts, that history is
    admitted newest-first, and that the byte budget excludes history a row
    limit alone would admit.
    """
    async with db_container() as container:
        session = container.session()
        model = await completion_model_factory(session, "gpt-4o-mini")
        space = await space_factory(
            session, "Flow provenance measure space", [model.id]
        )
        assistant = await assistant_factory(
            session, "Flow provenance measure assistant", model.id, space_id=space.id
        )
        flow_repo = FlowRepository(session=session)
        run_repo = FlowRunRepository(session=session)
        flow = await flow_repo.create(
            flow=_build_flow(
                tenant_id=admin_user.tenant_id,
                space_id=space.id,
                user_id=admin_user.id,
                assistant_id=assistant.id,
            ),
            tenant_id=admin_user.tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={
                "steps": [
                    {
                        "step_id": str(flow.steps[0].id),
                        "assistant_id": str(flow.steps[0].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[0].assistant_id
                        ),
                        "step_order": 1,
                    },
                    {
                        "step_id": str(flow.steps[1].id),
                        "assistant_id": str(flow.steps[1].assistant_id),
                        "assistant_snapshot": assistant_snapshot(
                            flow.steps[1].assistant_id
                        ),
                        "step_order": 2,
                    },
                ]
            },
            tenant_id=admin_user.tenant_id,
        )
        run = await run_repo.create(
            flow_id=flow.id,
            flow_version=1,
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            input_payload_json={"case": "provenance-measure"},
            preseed_steps=[
                {
                    "step_id": flow.steps[0].id,
                    "assistant_id": flow.steps[0].assistant_id,
                    "step_order": 1,
                },
                {
                    "step_id": flow.steps[1].id,
                    "assistant_id": flow.steps[1].assistant_id,
                    "step_order": 2,
                },
            ],
        )
        tenant_id = run.tenant_id
        step_one, step_two = flow.steps[0].id, flow.steps[1].id
        assert step_one is not None and step_two is not None

        # Step 1: three attempts (1, 2 historical; 3 current). Step 2: one.
        for attempt_no in (1, 2, 3):
            await run_repo.create_or_get_attempt_started(
                run_id=run.id,
                flow_id=flow.id,
                tenant_id=tenant_id,
                step_id=step_one,
                step_order=1,
                attempt_no=attempt_no,
                dispatch_task_id=f"measure-{attempt_no}",
            )
        await run_repo.create_or_get_attempt_started(
            run_id=run.id,
            flow_id=flow.id,
            tenant_id=tenant_id,
            step_id=step_two,
            step_order=2,
            attempt_no=1,
            dispatch_task_id="measure-s2",
        )
        for step_id, step_order, current in ((step_one, 1, 3), (step_two, 2, 1)):
            saved = await run_repo.save_step_result(
                flow_run_id=run.id,
                tenant_id=tenant_id,
                attempt_no=current,
                result_file_references=[],
                result=FlowStepResult(
                    flow_run_id=run.id,
                    flow_id=flow.id,
                    tenant_id=tenant_id,
                    step_id=step_id,
                    step_order=step_order,
                    assistant_id=assistant.id,
                    input_payload_json={"text": "in"},
                    output_payload_json={"text": "out"},
                    status=FlowStepResultStatus.COMPLETED,
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                ),
            )
            assert saved is not None

        # Seed RAG aggregates of known size directly: this test owns the
        # repository's SQL semantics; the writer path has its own tests.
        async def set_rag_bytes(step_id, attempt_no, passage_bytes):
            await session.execute(
                sa.update(FlowStepAttempts)
                .where(FlowStepAttempts.flow_run_id == run.id)
                .where(FlowStepAttempts.step_id == step_id)
                .where(FlowStepAttempts.attempt_no == attempt_no)
                .values(
                    provenance_json={
                        "schema_version": "flow-attempt-provenance.v3",
                        "rag": {
                            "status": "success",
                            "recorded_passage_bytes": passage_bytes,
                            "filler": "x" * 2048,
                        },
                    }
                )
            )

        await set_rag_bytes(step_one, 1, 1000)
        await set_rag_bytes(step_one, 2, 2000)
        await set_rag_bytes(step_one, 3, 3000)
        # step 2 attempt 1 keeps no RAG: absent aggregates count as zero.

        size = await run_repo.measure_step_attempt_evidence(
            run_id=run.id, tenant_id=tenant_id
        )
        assert size.attempt_count == 4
        assert size.recorded_passage_bytes == 6000
        # TOAST compresses the repetitive filler far below its logical size —
        # the very reason stored bytes are a materialization floor and must
        # never be reported as a passage count.
        assert 0 < size.stored_provenance_bytes < 3 * 2048

        # A narrowed read keeps both current attempts and admits the newest
        # history first: limit 3 = 2 currents + history slot for (1, 2).
        narrowed = await run_repo.list_step_attempts(
            run_id=run.id,
            tenant_id=tenant_id,
            limit=3,
            logical_byte_budget=10 * 1024 * 1024,
        )
        assert [(a.step_order, a.attempt_no) for a in narrowed.attempts] == [
            (1, 2),
            (1, 3),
            (2, 1),
        ]
        assert narrowed.total_count == 4
        assert narrowed.current_total == 2
        assert narrowed.current_admitted == 2
        assert narrowed.count_truncated is True

        # Currents consume the byte budget first. A one-byte budget excludes
        # every row because emitted attempt text, including dispatch_task_id, is
        # measured as serialized JSON even when the payload JSON is absent.
        tiny_budget = await run_repo.list_step_attempts(
            run_id=run.id,
            tenant_id=tenant_id,
            limit=3,
            logical_byte_budget=1,
        )
        assert tiny_budget.attempts == []
        assert tiny_budget.total_count == 4
        assert tiny_budget.current_total == 2
        assert tiny_budget.current_admitted == 0

        # Zero admission still returns one sentinel from the same statement.
        # Its counts are honest lower bounds and identify the known excluded
        # current step without a second query on a different snapshot.
        nothing = await run_repo.list_step_attempts(
            run_id=run.id,
            tenant_id=tenant_id,
            limit=0,
            logical_byte_budget=1,
        )
        assert nothing.attempts == []
        assert nothing.total_count == 1
        assert nothing.current_total == 1
        assert nothing.current_admitted == 0
        assert nothing.current_step_orders_not_loaded == (2,)
        assert nothing.count_truncated is True

        # The logical passage budget catches what compression hides: these
        # aggregates say 6000 passage bytes while TOAST stores them far
        # smaller, so a 2500-byte passage budget must exclude on the logical
        # measure even though every stored-byte check would pass.
        logical = await run_repo.list_step_attempts(
            run_id=run.id,
            tenant_id=tenant_id,
            limit=10,
            logical_byte_budget=10 * 1024 * 1024,
            passage_byte_budget=2500,
        )
        admitted_pairs = [(a.step_order, a.attempt_no) for a in logical.attempts]
        # Admission order is currents first — (2,1): 0 bytes, (1,3): 3000 over
        # budget, so only the passage-free current fits.
        assert admitted_pairs == [(2, 1)]
        assert logical.total_count == 4
        assert logical.count_truncated is False

        # Unlimited read is unchanged: every attempt, oldest first.
        # Corruption in the persisted aggregate must never crash a statement
        # or slip under a size budget as zero. Seed one nonnumeric and one
        # negative value, then prove both readers surface them.
        await session.execute(
            sa.update(FlowStepAttempts)
            .where(FlowStepAttempts.flow_run_id == run.id)
            .where(FlowStepAttempts.step_id == step_one)
            .where(FlowStepAttempts.attempt_no == 1)
            .values(
                provenance_json={
                    "schema_version": "flow-attempt-provenance.v3",
                    "rag": {"status": "success", "recorded_passage_bytes": "12abc"},
                }
            )
        )
        await session.execute(
            sa.update(FlowStepAttempts)
            .where(FlowStepAttempts.flow_run_id == run.id)
            .where(FlowStepAttempts.step_id == step_one)
            .where(FlowStepAttempts.attempt_no == 2)
            .values(
                provenance_json={
                    "schema_version": "flow-attempt-provenance.v3",
                    "rag": {"status": "success", "recorded_passage_bytes": -500},
                }
            )
        )
        corrupt_size = await run_repo.measure_step_attempt_evidence(
            run_id=run.id, tenant_id=tenant_id
        )
        assert corrupt_size.attempt_count == 4
        # Only the intact attempt-3 aggregate still counts toward the total.
        assert corrupt_size.recorded_passage_bytes == 3000
        assert corrupt_size.corrupt_passage_aggregates == 2

        # Under a passage budget, corrupt rows are excluded rather than
        # admitted at a fictitious zero size — and the page says so.
        guarded = await run_repo.list_step_attempts(
            run_id=run.id,
            tenant_id=tenant_id,
            limit=10,
            passage_byte_budget=10 * 1024 * 1024,
        )
        guarded_pairs = [(a.step_order, a.attempt_no) for a in guarded.attempts]
        assert (1, 1) not in guarded_pairs
        assert (1, 2) not in guarded_pairs
        assert guarded.corrupt_passage_aggregates == 2
        assert guarded.total_count == 4

        everything = await run_repo.list_step_attempts(
            run_id=run.id, tenant_id=tenant_id
        )
        assert [(a.step_order, a.attempt_no) for a in everything.attempts] == [
            (1, 1),
            (1, 2),
            (1, 3),
            (2, 1),
        ]
        assert everything.total_count == 4
        assert everything.count_truncated is False

        # The fixed per-row export floor is conservative for a real minimal
        # attempt, and every unbounded attempt field emitted by
        # `_dump_attempt_record` is independently charged by the repository's
        # logical-byte expression.
        minimal_attempt_row = FlowStepAttempts(
            flow_run_id=run.id,
            flow_id=flow.id,
            tenant_id=tenant_id,
            step_id=step_one,
            step_order=1,
            attempt_no=4,
            status=FlowStepAttemptStatus.COMPLETED.value,
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
        )
        session.add(minimal_attempt_row)
        await session.flush()
        dumped_minimal, _ = _dump_attempt_record(
            FlowStepAttempt.model_validate(minimal_attempt_row),
            resolved_inputs=parse_resolved_input_edges(None),
        )
        serialized_minimal_bytes = len(
            json.dumps(
                dumped_minimal,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        assert serialized_minimal_bytes < EVIDENCE_EXPORT_SERIALIZED_ROW_FLOOR_BYTES

        logical_byte_query = (
            sa.select(_attempt_evidence_logical_bytes())
            .select_from(FlowStepAttempts)
            .outerjoin(
                FlowStepAttemptResolvedInputs,
                FlowStepAttemptResolvedInputs.flow_step_attempt_id
                == FlowStepAttempts.id,
            )
            .where(FlowStepAttempts.id == minimal_attempt_row.id)
        )
        baseline_logical_bytes = int((await session.scalar(logical_byte_query)) or 0)
        charged_fields = (
            (FlowStepAttempts.provenance_json, {"value": "x"}),
            (FlowStepAttempts.input_payload_json, {"value": "x"}),
            (FlowStepAttempts.output_payload_json, {"value": "x"}),
            (FlowStepAttempts.dispatch_task_id, "x"),
            (FlowStepAttempts.error_code, "x"),
            (FlowStepAttempts.error_message, "x"),
            (FlowStepAttempts.requested_model, "x"),
            (FlowStepAttempts.response_model, "x"),
            (FlowStepAttempts.provider, "x"),
            (FlowStepAttempts.finish_reason, "x"),
            (FlowStepAttempts.provider_response_id, "x"),
            (FlowStepAttempts.flow_step_execution_hash, "x"),
        )
        for column, value in charged_fields:
            await session.execute(
                sa.update(FlowStepAttempts)
                .where(FlowStepAttempts.id == minimal_attempt_row.id)
                .values({column: value})
            )
            charged_bytes = int((await session.scalar(logical_byte_query)) or 0)
            assert charged_bytes > baseline_logical_bytes, column.key
            await session.execute(
                sa.update(FlowStepAttempts)
                .where(FlowStepAttempts.id == minimal_attempt_row.id)
                .values({column: None})
            )

        # Materially exceed the interactive ceiling and make the newest
        # attempt current. Both bounded branches now contain the two current
        # attempts, so the final candidate relation must deduplicate that
        # overlap before admitting recent history.
        last_attempt_no = 5_003
        now = datetime.now(timezone.utc)
        session.add_all(
            [
                FlowStepAttempts(
                    flow_run_id=run.id,
                    flow_id=flow.id,
                    tenant_id=tenant_id,
                    step_id=step_one,
                    step_order=1,
                    attempt_no=attempt_no,
                    status=FlowStepAttemptStatus.COMPLETED.value,
                    started_at=now,
                    finished_at=now,
                )
                for attempt_no in range(5, last_attempt_no + 1)
            ]
        )
        await session.flush()
        await session.execute(
            sa.update(FlowStepResults)
            .where(FlowStepResults.flow_run_id == run.id)
            .where(FlowStepResults.tenant_id == tenant_id)
            .where(FlowStepResults.step_id == step_one)
            .values(current_attempt_no=last_attempt_no)
        )
        await session.execute(sa.text("ANALYZE flow_step_attempts"))
        await session.execute(sa.text("ANALYZE flow_step_results"))

        limit = 500
        candidate_limit = limit + 1
        bind = session.sync_session.bind
        assert bind is not None
        with capture_queries(bind) as captured:
            bounded = await run_repo.list_step_attempts(
                run_id=run.id,
                tenant_id=tenant_id,
                limit=limit,
            )
        assert len(captured) == 1

        bounded_pairs = [
            (attempt.step_order, attempt.attempt_no) for attempt in bounded.attempts
        ]
        assert len(bounded_pairs) == limit
        assert bounded_pairs[0] == (1, last_attempt_no - 498)
        assert bounded_pairs[-2:] == [(1, last_attempt_no), (2, 1)]
        assert (1, last_attempt_no - 499) not in bounded_pairs
        assert bounded.total_count == candidate_limit
        assert bounded.current_total == 2
        assert bounded.current_admitted == 2
        assert bounded.current_step_orders_not_loaded == ()
        assert bounded.count_truncated is True

        connection = await session.connection()
        captured_statement = captured[0]
        explain_result = await connection.exec_driver_sql(
            f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {captured_statement.sql}",
            captured_statement.parameters,
        )
        explain = _decode_explain(explain_result.scalar_one())
        plan = _json_object(explain.get("Plan"), label="EXPLAIN Plan")
        nodes = list(_plan_nodes(plan))

        scan_rows = [
            (
                cast(str, node["Node Type"]),
                node.get("Relation Name"),
                node.get("Alias"),
                node.get("Filter"),
                node.get("Index Name"),
                _scan_rows_examined(node),
            )
            for node in nodes
            if isinstance(node.get("Node Type"), str)
            and cast(str, node["Node Type"]).endswith("Scan")
        ]
        assert scan_rows
        bad_scan_rows = [
            scan_row for scan_row in scan_rows if scan_row[-1] > candidate_limit
        ]
        assert not bad_scan_rows, bad_scan_rows

        bounded_inputs = [
            (
                cast(str, node["Node Type"]),
                _rows_produced(child),
            )
            for node in nodes
            if node.get("Node Type") in {"Aggregate", "WindowAgg"}
            for child in (
                _json_object(raw_child, label="bounded aggregate input")
                for raw_child in cast(list[object], node.get("Plans", []))
            )
        ]
        assert any(node_type == "WindowAgg" for node_type, _ in bounded_inputs)
        assert any(node_type == "Aggregate" for node_type, _ in bounded_inputs)
        assert all(rows <= candidate_limit for _, rows in bounded_inputs), (
            bounded_inputs
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_run_label_database_length_constraint(attempt_provenance_context):
    context = attempt_provenance_context
    async with sessionmanager.session() as session, session.begin():
        repo = FlowRunRepository(session=session)
        for label in [None, "x", "ö" * 120]:
            await session.execute(
                sa.update(FlowRuns)
                .where(FlowRuns.id == context.run_id)
                .values(run_label=label)
            )
            persisted = await repo.get(
                run_id=context.run_id, tenant_id=context.tenant_id
            )
            assert persisted.run_label == label
        for label in ["", "ö" * 121]:
            with pytest.raises(IntegrityError, match="ck_flow_runs_run_label_length"):
                async with session.begin_nested():
                    await session.execute(
                        sa.update(FlowRuns)
                        .where(FlowRuns.id == context.run_id)
                        .values(run_label=label)
                    )


async def test_retry_prefix_measurement_and_identities_do_not_hydrate_payloads(
    attempt_provenance_context, db_container
):
    context = attempt_provenance_context
    payload = {"text": "å" * 50}
    captured_input = {"text": "input" * 20}
    parameters = {"model": "captured model"}
    prompt = "Captured prompt"
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(FlowStepResults)
            .where(FlowStepResults.flow_run_id == context.run_id)
            .values(
                output_payload_json=payload,
                input_payload_json=captured_input,
                effective_prompt=prompt,
                model_parameters_json=parameters,
                status="completed",
                current_attempt_no=3,
            )
        )
        repo = FlowRunRepository(session=session)
        identities = await repo.list_step_result_identities(
            run_id=context.run_id, tenant_id=context.tenant_id
        )
        assert len(identities) == 1
        assert identities[0].current_attempt_no == 3
        assert identities[0].status == FlowStepResultStatus.COMPLETED
        assert not hasattr(identities[0], "output_payload_json")
        measured = await repo.measure_prefix_results(
            run_id=context.run_id, tenant_id=context.tenant_id, step_orders=(1,)
        )
        assert measured.step_count == 1
        assert measured.logical_bytes == sum(
            len(json.dumps(value, ensure_ascii=False).encode())
            for value in (payload, captured_input, parameters, prompt)
        )
        empty = await repo.measure_prefix_results(
            run_id=context.run_id, tenant_id=uuid4(), step_orders=(1,)
        )
        assert empty.step_count == empty.logical_bytes == 0


@dataclass(frozen=True)
class _ListedRun:
    id: UUID
    principal_user_id: UUID | None
    principal_service_id: UUID | None
    status: str
    run_label: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class _ListedRunHistory:
    tenant_id: UUID
    flow_id: UUID
    other_flow_id: UUID
    user_id: UUID
    colleague_id: UUID
    service_principal_id: UUID
    starter_names: dict[UUID, tuple[str, ...]]
    runs: tuple[_ListedRun, ...]


_LIST_SORTS: tuple[FlowRunListSort, ...] = (
    "created_at",
    "started_at",
    "status",
    "duration",
)
_LIST_ORDERS: tuple[FlowRunListOrder, ...] = ("asc", "desc")
_LISTED_RUN_BASE = datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc)
# (starter, created, started, finished, status, label); times are minutes after
# the base. Creation times tie, queued runs have no start, a start can fall
# after a later run's creation, and durations tie (1 and 0 minutes), so every
# order reaches its tie-breaks.
_LISTED_RUN_SPECS = (
    ("user", 0, 0, 10, "completed", "Case alpha"),
    ("colleague", 0, 1, 2, "failed", None),
    ("service", 0, None, None, "queued", None),
    ("user", 1, 5, 6, "completed", None),
    ("colleague", 2, 2, 12, "completed", "alpha follow-up"),
    ("service", 2, 3, 4, "failed", "Case beta"),
    ("user", 3, None, None, "queued", None),
    ("user", 3, 3, None, "running", None),
    ("service", 4, 4, 14, "completed", None),
    ("colleague", 5, None, 5, "cancelled", None),
    ("user", 5, 5, 5, "completed", None),
    ("user", 6, None, None, "queued", "ALPHA"),
)


async def _create_listed_flow(
    session,
    *,
    tenant_id: UUID,
    user_id: UUID,
    completion_model_factory,
    space_factory,
    assistant_factory,
) -> tuple[UUID, UUID]:
    """A listed flow and a second flow of the same tenant, each at version 1."""
    model = await completion_model_factory(session, "gpt-4o-mini")
    space = await space_factory(session, "Flows run listing space", [model.id])
    assistant = await assistant_factory(
        session, "Flow listing assistant", model.id, space_id=space.id
    )
    flow_ids: list[UUID] = []
    for name in ("Listed flow", "Other flow"):
        flow = await FlowRepository(session=session).create(
            flow=_build_flow(
                tenant_id=tenant_id,
                space_id=space.id,
                user_id=user_id,
                assistant_id=assistant.id,
            ).model_copy(update={"name": name}),
            tenant_id=tenant_id,
        )
        await FlowVersionRepository(session=session).create(
            flow_id=flow.id,
            version=1,
            definition_json={"steps": []},
            tenant_id=tenant_id,
        )
        flow_ids.append(flow.id)
    return flow_ids[0], flow_ids[1]


async def _seed_listed_run_history(
    session,
    *,
    admin_user,
    user_factory,
    completion_model_factory,
    space_factory,
    assistant_factory,
) -> _ListedRunHistory:
    tenant_id = admin_user.tenant_id
    flow_id, other_flow_id = await _create_listed_flow(
        session,
        tenant_id=tenant_id,
        user_id=admin_user.id,
        completion_model_factory=completion_model_factory,
        space_factory=space_factory,
        assistant_factory=assistant_factory,
    )
    colleague = await user_factory(
        session, username="Robin Lister", email="robin.lister@example.com"
    )
    service_principal_id, service_key_id = await _insert_service_key(
        session,
        tenant_id=tenant_id,
        created_by_user_id=admin_user.id,
        display_name="Nightly import",
    )
    run_repo = FlowRunRepository(session=session)

    async def create_run(starter: str, target_flow_id: UUID) -> UUID:
        if starter == "service":
            run = await run_repo.create(
                flow_id=target_flow_id,
                flow_version=1,
                principal_type=PrincipalType.SERVICE_KEY.value,
                principal_service_id=service_principal_id,
                created_by_api_key_id=service_key_id,
                runtime_service_permission=ApiKeyPermission.ADMIN,
                tenant_id=tenant_id,
                input_payload_json={},
                preseed_steps=[],
            )
        else:
            run = await run_repo.create(
                flow_id=target_flow_id,
                flow_version=1,
                principal_user_id=(
                    admin_user.id if starter == "user" else colleague.id
                ),
                tenant_id=tenant_id,
                input_payload_json={},
                preseed_steps=[],
            )
        return run.id

    def at(minutes: int | None) -> datetime | None:
        return (
            None if minutes is None else _LISTED_RUN_BASE + timedelta(minutes=minutes)
        )

    runs: list[_ListedRun] = []
    for starter, created, started, finished, status, label in _LISTED_RUN_SPECS:
        run_id = await create_run(starter, flow_id)
        listed = _ListedRun(
            id=run_id,
            principal_user_id=(
                None
                if starter == "service"
                else admin_user.id
                if starter == "user"
                else colleague.id
            ),
            principal_service_id=service_principal_id if starter == "service" else None,
            status=status,
            run_label=label,
            created_at=cast(datetime, at(created)),
            started_at=at(started),
            finished_at=at(finished),
        )
        await session.execute(
            sa.update(FlowRuns)
            .where(FlowRuns.id == run_id)
            .values(
                status=status,
                run_label=label,
                created_at=listed.created_at,
                started_at=listed.started_at,
                finished_at=listed.finished_at,
                execution_heartbeat_at=listed.started_at
                if status == "running"
                else None,
            )
        )
        runs.append(listed)
    # Another flow's run, labelled to match the search, is never listed.
    other_run_id = await create_run("user", other_flow_id)
    await session.execute(
        sa.update(FlowRuns)
        .where(FlowRuns.id == other_run_id)
        .values(run_label="alpha elsewhere", created_at=at(4))
    )
    return _ListedRunHistory(
        tenant_id=tenant_id,
        flow_id=flow_id,
        other_flow_id=other_flow_id,
        user_id=admin_user.id,
        colleague_id=colleague.id,
        service_principal_id=service_principal_id,
        starter_names={
            admin_user.id: (admin_user.username, admin_user.email),
            colleague.id: (colleague.username, colleague.email),
            service_principal_id: ("Nightly import",),
        },
        runs=tuple(runs),
    )


def _listed_scopes(history: _ListedRunHistory) -> dict[str, dict[str, object]]:
    """The run lists a caller can ask for: a tenant admin's, a member's own,
    a service key's own, and searches over labels and starter names."""
    return {
        "admin": {},
        "user": {"principal_user_id": history.user_id},
        "colleague": {"principal_user_id": history.colleague_id},
        "service": {"principal_service_id": history.service_principal_id},
        "label search": {"search": "alpha"},
        "starter search": {"search": "robin"},
        "service search": {"search": "nightly"},
        "own search": {"principal_user_id": history.user_id, "search": "alpha"},
        "no match": {"principal_user_id": history.user_id, "search": "zz-none"},
    }


def _in_scope(
    history: _ListedRunHistory, run: _ListedRun, scope: dict[str, object]
) -> bool:
    if (
        "principal_user_id" in scope
        and run.principal_user_id != scope["principal_user_id"]
    ):
        return False
    if (
        "principal_service_id" in scope
        and run.principal_service_id != scope["principal_service_id"]
    ):
        return False
    search = cast(str | None, scope.get("search"))
    if search is None:
        return True
    starter = cast(UUID, run.principal_user_id or run.principal_service_id)
    texts = (run.run_label or "", *history.starter_names[starter])
    return any(search.lower() in text.lower() for text in texts)


def _expected_run_order(runs: list[_ListedRun], *, sort: str, order: str) -> list[UUID]:
    """``run_list_order`` restated over Python values: stable sorts from the
    last tie-break to the first."""
    descending = order == "desc"
    newest_first = sorted(runs, key=lambda run: (run.created_at, run.id), reverse=True)
    if sort == "created_at":
        ordered = sorted(
            runs, key=lambda run: (run.created_at, run.id), reverse=descending
        )
    elif sort == "started_at":
        ordered = sorted(
            runs,
            key=lambda run: (run.started_at or run.created_at, run.created_at, run.id),
            reverse=descending,
        )
    elif sort == "status":
        position = {
            status.value: index
            for index, status in enumerate(FLOW_RUN_STATUS_FILTER_ORDER)
        }
        ordered = sorted(
            newest_first, key=lambda run: position[run.status], reverse=descending
        )
    else:
        finished = [run for run in newest_first if run.finished_at is not None]
        ordered = sorted(
            finished,
            key=lambda run: cast(datetime, run.finished_at)
            - (run.started_at or run.created_at),
            reverse=descending,
        ) + [run for run in newest_first if run.finished_at is None]
    return [run.id for run in ordered]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_run_list_pages_follow_the_documented_order_for_every_sort(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
    user_factory,
):
    async with db_container() as container:
        session = container.session()
        history = await _seed_listed_run_history(
            session,
            admin_user=admin_user,
            user_factory=user_factory,
            completion_model_factory=completion_model_factory,
            space_factory=space_factory,
            assistant_factory=assistant_factory,
        )
        run_repo = FlowRunRepository(session=session)
        mismatches: list[tuple[str, str, str, int, list[UUID], list[UUID]]] = []
        for scope_name, scope in _listed_scopes(history).items():
            principals = {key: value for key, value in scope.items() if key != "search"}
            listed = [run for run in history.runs if _in_scope(history, run, scope)]
            for sort in _LIST_SORTS:
                for order in _LIST_ORDERS:
                    expected = _expected_run_order(listed, sort=sort, order=order)
                    listing = FlowRunListing.of(
                        search=cast(str | None, scope.get("search")),
                        sort=sort,
                        order=order,
                    )
                    for offset in (None, 0, 2, 4):
                        page = await run_repo.list_statuses(
                            tenant_id=history.tenant_id,
                            flow_id=history.flow_id,
                            limit=None if offset is None else 2,
                            offset=offset,
                            listing=listing,
                            **principals,  # type: ignore[arg-type]
                        )
                        window = (
                            expected
                            if offset is None
                            else expected[offset : offset + 2]
                        )
                        actual = [run.id for run in page]
                        if actual != window:
                            mismatches.append(
                                (scope_name, sort, order, offset or 0, window, actual)
                            )

    assert mismatches == []
    # The fixture exercises what it claims: ties, missing starts, every scope.
    assert len({run.created_at for run in history.runs}) < len(history.runs)
    assert any(run.started_at is None for run in history.runs)
    assert all(
        any(_in_scope(history, run, scope) for run in history.runs)
        for name, scope in _listed_scopes(history).items()
        if name != "no match"
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_run_status_counts_equal_a_tally_of_the_listed_runs(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
    user_factory,
):
    async with db_container() as container:
        session = container.session()
        history = await _seed_listed_run_history(
            session,
            admin_user=admin_user,
            user_factory=user_factory,
            completion_model_factory=completion_model_factory,
            space_factory=space_factory,
            assistant_factory=assistant_factory,
        )
        run_repo = FlowRunRepository(session=session)
        for scope_name, scope in _listed_scopes(history).items():
            tally = Counter(
                run.status for run in history.runs if _in_scope(history, run, scope)
            )
            counts = await run_repo.count_statuses(
                tenant_id=history.tenant_id,
                flow_id=history.flow_id,
                **scope,  # type: ignore[arg-type]
            )
            assert counts == {
                status: tally.get(status.value, 0) for status in FlowRunStatus
            }, scope_name


def _plan_index_scans(
    explain: dict[str, object],
) -> list[tuple[str, object, object]]:
    """Each plan node's type, index and scan direction."""
    plan = _json_object(explain.get("Plan"), label="EXPLAIN Plan")
    return [
        (
            cast(str, node["Node Type"]),
            node.get("Index Name"),
            node.get("Scan Direction"),
        )
        for node in _plan_nodes(plan)
    ]


async def _plan_of_one_read(
    session, read: Awaitable[object]
) -> list[tuple[str, object, object]]:
    """The plan nodes of the one statement ``read`` sends."""
    bind = session.sync_session.bind
    assert bind is not None
    with capture_queries(bind) as captured:
        await read
    assert len(captured) == 1
    connection = await session.connection()
    explain = await connection.exec_driver_sql(
        f"EXPLAIN (FORMAT JSON) {captured[0].sql}", captured[0].parameters
    )
    return _plan_index_scans(_decode_explain(explain.scalar_one()))


def _vacuum_flow_runs(test_settings) -> None:
    """An index-only scan pays off once the visibility map marks the pages."""
    engine = sa.create_engine(
        test_settings.sync_database_url, isolation_level="AUTOCOMMIT"
    )
    try:
        with engine.connect() as autocommit:
            autocommit.execute(sa.text("VACUUM (ANALYZE) flow_runs"))
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_run_list_indexes_are_eligible_for_the_started_at_page_and_the_count(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
    user_factory,
    test_settings,
):
    """Plan eligibility only, with sequential and bitmap scans disabled (a
    fixture this small is cheaper to read whole): the started_at
    page of each run list (an admin's, a light starter's own, a service key's
    own) can be read in index order without a sort, and a vacuumed flow's
    status count from the index alone. A starter with most of a flow's runs
    may read the flow index instead, as it should. The plans measured at
    scale are in revision 202610241000; the tests above pin correctness."""
    async with db_container() as container:
        session = container.session()
        history = await _seed_listed_run_history(
            session,
            admin_user=admin_user,
            user_factory=user_factory,
            completion_model_factory=completion_model_factory,
            space_factory=space_factory,
            assistant_factory=assistant_factory,
        )
        await session.execute(
            sa.text(
                "INSERT INTO flow_runs (flow_id, flow_version, tenant_id, "
                "principal_type, principal_user_id, principal_service_id, "
                "runtime_service_permission, status, created_at, started_at, "
                "finished_at) "
                "SELECT CASE WHEN n <= 3000 THEN CAST(:flow_id AS uuid) "
                "ELSE CAST(:other_flow_id AS uuid) END, 1, :tenant_id, "
                "CASE WHEN starter = 'service' THEN 'service_key' "
                "ELSE 'user' END, "
                "CASE WHEN starter = 'colleague' THEN CAST(:colleague_id AS uuid) "
                "WHEN starter = 'user' THEN CAST(:user_id AS uuid) END, "
                "CASE WHEN starter = 'service' THEN CAST(:service_id AS uuid) END, "
                "CASE WHEN starter = 'service' THEN 'admin' END, "
                "'completed', "
                "CAST(:base AS timestamptz) - n * interval '1 minute', "
                "CAST(:base AS timestamptz) - n * interval '1 minute' "
                "+ interval '1 second', "
                "CAST(:base AS timestamptz) - n * interval '1 minute' "
                "+ interval '30 seconds' "
                # The listed flow holds a fifth of the tenant's runs, mostly
                # the user's; the colleague's and the key's runs are few there
                # and many in the other flow.
                "FROM (SELECT n, CASE "
                "WHEN n % 50 = 0 OR (n > 3000 AND n % 2 = 0) THEN 'service' "
                "WHEN n % 30 = 0 OR n > 3000 THEN 'colleague' "
                "ELSE 'user' END AS starter "
                "FROM generate_series(1, 15000) AS n) AS filler"
            ),
            {
                "flow_id": history.flow_id,
                "other_flow_id": history.other_flow_id,
                "tenant_id": history.tenant_id,
                "colleague_id": str(history.colleague_id),
                "user_id": str(history.user_id),
                "service_id": str(history.service_principal_id),
                "base": _LISTED_RUN_BASE,
            },
        )
    _vacuum_flow_runs(test_settings)
    async with db_container() as container:
        session = container.session()
        await session.execute(sa.text("SET LOCAL enable_seqscan = off"))
        await session.execute(sa.text("SET LOCAL enable_bitmapscan = off"))
        run_repo = FlowRunRepository(session=session)
        pages = {
            "ix_flow_runs_flow_listing": {},
            "ix_flow_runs_flow_user_listing": {
                "principal_user_id": history.colleague_id
            },
            "ix_flow_runs_flow_service_listing": {
                "principal_service_id": history.service_principal_id
            },
        }
        for index_name, principals in pages.items():
            for order in _LIST_ORDERS:
                nodes = await _plan_of_one_read(
                    session,
                    run_repo.list_statuses(
                        tenant_id=history.tenant_id,
                        flow_id=history.flow_id,
                        limit=26,
                        offset=0,
                        listing=FlowRunListing.of(sort="started_at", order=order),
                        **principals,  # type: ignore[arg-type]
                    ),
                )
                direction = "Forward" if order == "desc" else "Backward"
                assert ("Index Scan", index_name, direction) in nodes, (
                    index_name,
                    order,
                    nodes,
                )
                assert not any("Sort" in node[0] for node in nodes), nodes

        count_nodes = await _plan_of_one_read(
            session,
            run_repo.count_statuses(
                tenant_id=history.tenant_id, flow_id=history.flow_id
            ),
        )
        assert any(
            node[:2] == ("Index Only Scan", "ix_flow_runs_flow_listing")
            for node in count_nodes
        ), count_nodes


@pytest.mark.asyncio
@pytest.mark.integration
async def test_starter_status_counts_are_eligible_for_their_status_indexes(
    db_container,
    completion_model_factory,
    space_factory,
    assistant_factory,
    admin_user,
    user_factory,
    test_settings,
):
    """Plan eligibility only: a vacuumed flow's status count for a member or a
    service key can be read from that starter's status index alone, already
    in status order. Sequential and bitmap scans are disabled because a
    fixture this small is cheaper to read whole. Sorts and hash aggregation
    are disabled because, in a table other tests have filled, the starter's
    foreign-key index plus a sort can cost about the same. The plans
    measured at scale are in revision 202610241100."""
    async with db_container() as container:
        session = container.session()
        history = await _seed_listed_run_history(
            session,
            admin_user=admin_user,
            user_factory=user_factory,
            completion_model_factory=completion_model_factory,
            space_factory=space_factory,
            assistant_factory=assistant_factory,
        )
    _vacuum_flow_runs(test_settings)
    async with db_container() as container:
        session = container.session()
        await session.execute(sa.text("SET LOCAL enable_seqscan = off"))
        await session.execute(sa.text("SET LOCAL enable_bitmapscan = off"))
        await session.execute(sa.text("SET LOCAL enable_sort = off"))
        await session.execute(sa.text("SET LOCAL enable_hashagg = off"))
        run_repo = FlowRunRepository(session=session)
        counts = (
            ("ix_flow_runs_flow_user_status", {"principal_user_id": history.user_id}),
            (
                "ix_flow_runs_flow_user_status",
                {"principal_user_id": history.colleague_id},
            ),
            (
                "ix_flow_runs_flow_service_status",
                {"principal_service_id": history.service_principal_id},
            ),
        )
        for index_name, principal in counts:
            nodes = await _plan_of_one_read(
                session,
                run_repo.count_statuses(
                    tenant_id=history.tenant_id,
                    flow_id=history.flow_id,
                    **principal,  # type: ignore[arg-type]
                ),
            )
            assert any(node[:2] == ("Index Only Scan", index_name) for node in nodes), (
                index_name,
                nodes,
            )
