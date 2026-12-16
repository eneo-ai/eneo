from __future__ import annotations

import asyncio
import gc
import logging
import weakref
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec
from uuid import UUID, uuid4

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from redis.exceptions import ConnectionError as RedisConnectionError

import eneo.flows.runtime.flow_runtime_trace as flow_runtime_trace
from eneo.assistants.assistant import AssistantOrigin
from eneo.authentication.auth_models import (
    ApiKeyPermission,
    ApiKeyScopeType,
    ServicePrincipalInDB,
    ServicePrincipalState,
)
from eneo.authentication.principal_types import PrincipalType
from eneo.completion_models.domain.model_kwargs_capabilities import SupportedModelKwargs
from eneo.files.file_models import FileType
from eneo.files.file_service import FileService
from eneo.flows.application import flow_webhook_delivery_policy as webhook_policy
from eneo.flows.assistant_execution_snapshot import (
    build_assistant_execution_snapshot,
)
from eneo.flows.domain.canonical_json_hash import canonical_json_hash
from eneo.flows.domain.flow import (
    FlowRun,
    FlowRunStatus,
    FlowStepAttemptStatus,
    FlowStepResult,
    FlowStepResultAnnotation,
    FlowStepResultStatus,
    FlowStepRetrievalPolicy,
)
from eneo.flows.domain.flow_run_exceptions import (
    FlowRunNotFoundError,
    FlowRunPersistenceInvariantError,
)
from eneo.flows.domain.flow_step_attempt_input import (
    FlowStepAttemptStart,
)
from eneo.flows.domain.flow_webhook_delivery import (
    WebhookDeliveryIntent,
    WebhookPayloadRef,
)
from eneo.flows.domain.mapped_execution_policy import FlowMappedExecutionPolicy
from eneo.flows.domain.provider_call_evidence_gap import ProviderCallEvidenceGap
from eneo.flows.domain.rag_evidence_policy import FlowRagEvidencePolicy
from eneo.flows.domain.review_checkpoint_exceptions import (
    FlowReviewCheckpointRunNotRunningError,
    FlowReviewCheckpointStepResultIncompleteError,
    FlowReviewMultipleActiveCheckpointsError,
    FlowReviewOpenBlockedByActiveCheckpointError,
)
from eneo.flows.domain.runtime import assistant_cache_key
from eneo.flows.domain.runtime_invariant_exceptions import FlowRuntimeInvariantError
from eneo.flows.domain.step_output import (
    OUTPUT_TEXT_OVERFLOW_KEY,
    RejectedCompletion,
    StepOutputValidationException,
)
from eneo.flows.enums import (
    FlowRunLifecycleSource,
)
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_run_error import (
    FlowRunError,
    dump_flow_run_error,
    parse_flow_run_error,
)
from eneo.flows.flow_run_provenance import (
    FlowResolvedInputEdges,
    FlowResolvedInputFlowInputSource,
    FlowResolvedInputJsonPath,
    build_resolved_input_edge,
)
from eneo.flows.flow_runtime_policy import FlowRuntimePolicy
from eneo.flows.infrastructure.flow_provider_call_recorder import (
    ProviderCallEvidencePersistenceError,
)
from eneo.flows.infrastructure.flow_run_repo import FlowRunRepository
from eneo.flows.published_definition import FLOW_DEFINITION_SCHEMA_VERSION
from eneo.flows.runtime import executor as executor_module
from eneo.flows.runtime import step_deadline as step_deadline_module
from eneo.flows.runtime.document_rendering.limits import DocumentRenderLimits
from eneo.flows.runtime.executor import (
    FlowRunExecutor,
    FlowRunExecutorConfig,
    RunExecutionState,
    RuntimeStep,
    StepExecutionOutput,
    StepInputValue,
)
from eneo.flows.runtime.flow_run_actor import FlowRunActor
from eneo.flows.runtime.output_runtime import TypedOutputProcessingResult
from eneo.flows.runtime.step_execution_result import StepExecutionResult
from eneo.flows.runtime.step_execution_runtime import (
    RAG_RETRIEVAL_QUERY_CHAR_LIMIT,
    build_output_payload,
    derive_rag_retrieval_query,
)
from eneo.flows.runtime.step_failure_evidence import (
    attach_failure_evidence,
    failure_evidence,
)
from eneo.flows.runtime.step_input_resolution import resolve_input_source_text
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    OpenAIException,
    ProviderCapabilityRejectedException,
    ProviderRejectedRequestException,
    TypedIOValidationException,
)
from eneo.model_providers.domain.provider_call_observer import (
    ProviderCallObserverError,
)
from eneo.tasks.contracts import (
    TaskCapacityClass,
    TaskEnqueueResult,
    TaskEnqueueStatus,
)
from eneo.tasks.routing import FLOW_DRAIN_WEBHOOK_OUTBOX_TASK
from tests.fixtures import retrieved_info_blob_chunk
from tests.unittests.flows import executor_test_support
from tests.unittests.flows.executor_test_support import (
    DEFAULT_SNAPSHOT_PROMPT as _DEFAULT_SNAPSHOT_PROMPT,
)
from tests.unittests.flows.executor_test_support import (
    build_flow_executor as _build_executor,
)
from tests.unittests.flows.executor_test_support import (
    default_snapshot_assistant as _default_snapshot_assistant,
)
from tests.unittests.flows.executor_test_support import flow_run as _run
from tests.unittests.flows.executor_test_support import (
    published_flow_version as _published_flow_version,
)

active_snapshot_provider = executor_test_support.active_snapshot_provider


@pytest.mark.parametrize(
    "prompt_template,truncated,input_source",
    [
        ("Read: {{step_1.output.text}}", True, "previous_step"),
        ("Read the question.", False, "previous_step"),
        ("Read: {{step_1.output.text}}", True, "http_get"),
    ],
)
@pytest.mark.asyncio
async def test_complete_material_reaches_provider_and_all_persisted_aliases_are_bounded(
    user,
    prompt_template,
    truncated,
    input_source,
):
    from eneo.ai_models.completion_models.completion_model import ModelKwargs
    from eneo.flows.domain.step_output import (
        FileBackedStepText,
        parse_step_text_aliases,
    )
    from eneo.flows.runtime.http_orchestration import FlowOutsideInputResolution
    from eneo.flows.runtime.step_result_builder import (
        build_completed_step_input_payload,
    )
    from tests.unittests.flows.test_resolved_input_runtime import _file_backed_material
    from tests.unittests.flows.test_step_execution_runtime import _completion_model

    executor, _, run_repo, _ = _build_executor(user)
    executor.max_inline_text_bytes = 2048
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    text = "Full source document with åäö.\n" * 200
    prior, file, reference = _file_backed_material(text)
    executor.file_service.get_owned_file_infos.side_effect = None
    executor.file_service.get_owned_file_infos.return_value = [file]
    executor.file_service.repo.get_content_references.return_value = [reference]
    executor.file_service.get_file_content.return_value = file
    assistant = MagicMock()
    assistant.get_prompt_text.return_value = prompt_template
    assistant.completion_model = _completion_model(
        supported_model_kwargs=SupportedModelKwargs()
    )
    assistant.completion_model_kwargs = ModelKwargs()
    assistant.get_response = AsyncMock(
        return_value=SimpleNamespace(
            completion="answer",
            total_token_count=5,
            model=SimpleNamespace(name="gpt-test", provider_type="openai"),
        )
    )
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._retrieve_rag_chunks = AsyncMock(return_value=([], None, []))
    executor._run_is_cancelled = AsyncMock(return_value=False)
    input_text = (
        "Live HTTP response: approved at revision 42"
        if input_source == "http_get"
        else text
    )
    executor._resolve_http_input_source_text = AsyncMock(
        return_value=FlowOutsideInputResolution(
            text=input_text, structured=None, resolved_input_edges=()
        )
    )
    step = _runtime_step(step_order=2, input_source=input_source)
    state = _empty_execution_state()
    state.prior_results = [prior]
    state.completed_by_order = {1: prior}

    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    sent = assistant.get_response.await_args.kwargs
    assert sent["question"] == input_text
    assert (text in sent["prompt_override"]) is truncated
    attempt_input = run_repo.activate_step_attempt.await_args.kwargs["attempt_input"]
    execution = attempt_input.execution_inputs[0]
    expected_text = input_text.encode("utf-8")[:2048].decode("utf-8", errors="ignore")
    assert execution.question == expected_text
    assert execution.question_truncated is (input_source != "http_get")
    question = execution.material_aliases[0]
    prompt = attempt_input.execution_inputs[0].effective_prompt
    assert isinstance(question, FileBackedStepText)
    assert isinstance(prompt, str)
    assert prompt == sent["prompt_override"].encode("utf-8")[:2048].decode(
        "utf-8", errors="ignore"
    )
    assert attempt_input.execution_inputs[0].effective_prompt_truncated is truncated
    assert question.source_step_id == prior.step_id
    assert question.source_attempt_no == prior.current_attempt_no
    assert question.file_id == file.id
    assert question.checksum == file.checksum
    completed_input = build_completed_step_input_payload(result.output)
    assert completed_input["text"] == attempt_input.resolved_input["text"]
    assert completed_input["text"] == expected_text
    assert completed_input["source_text"] == expected_text
    assert completed_input["text_truncated"] is (input_source != "http_get")
    assert completed_input["source_text_truncated"] is (input_source != "http_get")
    assert parse_step_text_aliases(completed_input["material_aliases"]) == (question,)
    assert text not in str(completed_input)
    assert text not in attempt_input.model_dump_json()
    assert len(question.model_dump_json().encode()) <= executor.max_inline_text_bytes
    executor.file_service.get_file_content.assert_awaited_once_with(file.id)


@pytest.fixture
def captured_flow_spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(
        flow_runtime_trace, "_tracer", provider.get_tracer("test.flows")
    )
    yield exporter
    exporter.clear()


def _claimed_step_result(
    *, run_id, flow_id, tenant_id, step_id, assistant_id
) -> FlowStepResult:
    now = datetime.now(timezone.utc)
    return FlowStepResult(
        id=uuid4(),
        flow_run_id=run_id,
        flow_id=flow_id,
        tenant_id=tenant_id,
        step_id=step_id,
        step_order=1,
        assistant_id=assistant_id,
        input_payload_json=None,
        effective_prompt=None,
        output_payload_json=None,
        model_parameters_json=None,
        num_tokens_input=None,
        num_tokens_output=None,
        status=FlowStepResultStatus.RUNNING,
        flow_step_execution_hash=None,
        created_at=now,
        updated_at=now,
    )


def _step_result(output: StepExecutionOutput) -> StepExecutionResult:
    return StepExecutionResult(output=output)


def _minimal_step_execution_output() -> StepExecutionOutput:
    return StepExecutionOutput(
        input_text="hello",
        source_text="hello",
        input_source="flow_input",
        used_question_binding=False,
        full_text="answer",
        persisted_text="answer",
        generated_file_ids=[],
        tool_calls_metadata=None,
        num_tokens_input=1,
        num_tokens_output=2,
        effective_prompt="Prompt",
        model_parameters_json={"temperature": 0.2},
    )


def _typed_output_result() -> TypedOutputProcessingResult:
    return TypedOutputProcessingResult(
        structured_output=None,
        artifacts=None,
        diagnostics=[],
    )


def _webhook_step_result(
    output: StepExecutionOutput,
    *,
    run_id: UUID,
    step_id: UUID,
    step_order: int = 1,
    attempt_no: int = 1,
) -> StepExecutionResult:
    return StepExecutionResult(
        output=output,
        delivery_intents=(
            WebhookDeliveryIntent(
                flow_run_id=run_id,
                step_id=step_id,
                step_order=step_order,
                attempt_no=attempt_no,
                idempotency_key=f"{run_id}:{step_id}:{attempt_no}:webhook",
                payload=WebhookPayloadRef(
                    value=f"flow_run:{run_id}:step:{step_id}:attempt:{attempt_no}"
                ),
            ),
        ),
    )


def _run_get_mock(*runs: FlowRun) -> AsyncMock:
    sequence = list(runs)

    async def _get(*args, **kwargs):
        if sequence:
            if len(sequence) == 1:
                return sequence[0]
            return sequence.pop(0)
        raise AssertionError("Flow run get mock exhausted without fallback run")

    return AsyncMock(side_effect=_get)


def _stub_final_reads(flow_run_repo: AsyncMock, *results: FlowStepResult) -> None:
    """What finalization reads of these step results: their status facts, then
    the output of the highest-order completed one."""
    flow_run_repo.list_step_result_annotations = AsyncMock(
        return_value=[FlowStepResultAnnotation.model_validate(item) for item in results]
    )
    completed = [
        item for item in results if item.status == FlowStepResultStatus.COMPLETED
    ]
    flow_run_repo.read_last_completed_output_payload = AsyncMock(
        return_value=(
            max(completed, key=lambda item: item.step_order).output_payload_json
            if completed
            else None
        )
    )


def _service_principal(user) -> ServicePrincipalInDB:
    return ServicePrincipalInDB(
        id=uuid4(),
        tenant_id=user.tenant_id,
        display_name="Runtime service principal",
        description=None,
        scope_type=ApiKeyScopeType.TENANT,
        scope_id=None,
        state=ServicePrincipalState.ACTIVE,
        created_by_user_id=user.id,
    )


def _service_run(user, service_principal: ServicePrincipalInDB, *, api_key_id: UUID):
    return SimpleNamespace(
        id=uuid4(),
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        principal_type=PrincipalType.SERVICE_KEY.value,
        principal_user_id=None,
        principal_service_id=service_principal.id,
        created_by_api_key_id=api_key_id,
        runtime_service_permission=ApiKeyPermission.WRITE,
    )


def test_executor_keeps_service_principal_actor_and_canonical_file_service(user):
    service_principal = _service_principal(user)
    api_key_id = uuid4()
    actor = FlowRunActor.from_service_principal_run(
        run=_service_run(user, service_principal, api_key_id=api_key_id),
        service_principal=service_principal,
    )

    executor, *_ = _build_executor(user, runtime_actor=actor)

    assert executor.runtime_actor is actor
    assert executor.principal is actor.principal
    assert actor.principal.file_owner_fields() == {
        "owner_type": PrincipalType.SERVICE_KEY.value,
        "owner_user_id": None,
        "owner_service_id": service_principal.id,
    }
    assert executor._template_fill_runtime_deps().file_service is executor.file_service


def _levels_run(user) -> FlowRun:
    """The run whose steps' levels a test resolves: the preflight reads a tool
    step's server for this run's tenant and flow."""
    return _run(status=FlowRunStatus.RUNNING, user=user)


def _empty_execution_state() -> RunExecutionState:
    return RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )


@pytest.mark.asyncio
async def test_flow_is_active_delegates_to_flow_repo(user):
    executor, flow_repo, _, _ = _build_executor(user)
    flow_id = uuid4()
    tenant_id = uuid4()
    flow_repo.is_active = AsyncMock(return_value=True)

    active = await executor._flow_is_active(flow_id=flow_id, tenant_id=tenant_id)

    assert active is True
    flow_repo.is_active.assert_awaited_once_with(flow_id=flow_id, tenant_id=tenant_id)


def test_executor_accepts_grouped_config(user):
    flow_repo = AsyncMock()
    session = AsyncMock()
    flow_run_repo = AsyncMock()
    flow_version_repo = AsyncMock()
    flow_run_review_checkpoint_repo = AsyncMock()
    space_repo = AsyncMock()
    completion_service = AsyncMock()
    file_repo = AsyncMock()
    file_content_loader = AsyncMock()
    file_service = create_autospec(FileService, instance=True)
    template_asset_repo = AsyncMock()
    encryption_service = AsyncMock()
    config = FlowRunExecutorConfig(
        max_inline_text_bytes=2048,
        max_audio_files=7,
        max_generic_files=3,
        http_request_timeout_seconds=11.0,
        http_max_timeout_seconds=22.0,
        http_allow_private_networks=True,
        rag_retrieval_timeout_seconds=44.0,
        rag_evidence_policy=FlowRagEvidencePolicy(
            max_sources_with_recorded_passages=12,
            max_recorded_passages_per_source=6,
        ),
        document_render_limits=DocumentRenderLimits(max_source_chars=123),
        runtime_policy=FlowRuntimePolicy(
            default_step_timeout_seconds=70,
            max_step_timeout_seconds=100,
            hard_ceiling_seconds=100,
            max_concurrent_runs=4,
            max_concurrent_runs_capacity=4,
        ),
        mapped_execution_policy=FlowMappedExecutionPolicy(
            max_provider_calls_per_mapped_step=4
        ),
    )

    executor = FlowRunExecutor(
        # The worker opens this on a session of its own; here the executor's audit service serves.
        read_audit_service=lambda: nullcontext(executor.audit_service),
        runtime_actor=FlowRunActor.from_user(user=user),
        session=session,
        flow_repo=flow_repo,
        flow_run_repo=flow_run_repo,
        flow_run_review_checkpoint_repo=flow_run_review_checkpoint_repo,
        flow_version_repo=flow_version_repo,
        space_repo=space_repo,
        completion_service=completion_service,
        file_repo=file_repo,
        file_content_loader=file_content_loader,
        file_service=file_service,
        template_asset_repo=template_asset_repo,
        encryption_service=encryption_service,
        flow_run_terminalizer=AsyncMock(),
        config=config,
    )

    assert executor.max_inline_text_bytes == 2048
    assert executor.max_audio_files == 7
    assert executor.max_generic_files == 3
    assert executor.http_request_timeout_seconds == 11.0
    assert executor.http_max_timeout_seconds == 22.0
    assert executor.http_allow_private_networks is True
    assert executor.rag_retrieval_timeout_seconds == 44.0
    assert executor.rag_evidence_policy.max_sources_with_recorded_passages == 12
    assert executor.rag_evidence_policy.max_recorded_passages_per_source == 6
    assert executor.document_render_service.limits.max_source_chars == 123
    assert executor.mapped_execution_policy.max_provider_calls_per_mapped_step == 4
    assert (
        executor._step_deadline_seconds(
            RuntimeStep(
                step_id=uuid4(),
                step_order=1,
                assistant_id=uuid4(),
                user_description=None,
                input_source="flow_input",
                input_bindings=None,
                input_config=None,
                output_mode="pass_through",
                output_config=None,
            )
        )
        == 70.0
    )


def _assistant_for_execute_step(*, has_knowledge: bool):
    model_kwargs = MagicMock()
    model_kwargs.model_dump.return_value = {}
    model_kwargs.filter_unsupported.return_value = model_kwargs
    assistant = MagicMock()
    assistant.has_knowledge.return_value = has_knowledge
    assistant.collections = [MagicMock()] if has_knowledge else []
    assistant.websites = []
    assistant.integration_knowledge_list = []
    assistant.get_prompt_text.return_value = ""
    assistant.completion_model_kwargs = model_kwargs
    assistant.completion_model = SimpleNamespace(
        id=uuid4(),
        name="gpt-4o-mini",
        provider_type="openai",
        supported_model_kwargs=SupportedModelKwargs(),
    )
    assistant.get_response = AsyncMock(
        return_value=SimpleNamespace(
            completion="answer",
            total_token_count=42,
        )
    )
    return assistant


def _attempt_start() -> FlowStepAttemptStart:
    return FlowStepAttemptStart(
        requested_model="openai/gpt-5.4-nano",
        provider="openai",
        resolved_timeout_seconds=1200,
        input_text_length=12,
        input_tokens_estimate=3,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("identity", "head", "day"),
    [
        ({}, "Nämndmöte", "2026-09-01"),
        # A run named and dated by its form names its documents so.
        (
            {"run_label": "Testmöte 2", "run_date": date(2026, 8, 20)},
            "Testmöte 2",
            "2026-08-20",
        ),
    ],
)
async def test_documents_are_named_from_the_pinned_definition_and_creation_day(
    user, identity, head, day
):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    # Created a minute before midnight: the names keep that day, whenever it runs.
    run = _run(status=FlowRunStatus.RUNNING, user=user).model_copy(
        update={
            "created_at": datetime(2026, 9, 1, 23, 59, tzinfo=timezone.utc),
            **identity,
        }
    )
    flow_run_repo.get = AsyncMock(return_value=run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=run.flow_id,
            version=run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "name": "Nämndmöte",
                "steps": [
                    {
                        "step_id": str(uuid4()),
                        "step_order": order,
                        "assistant_id": str(uuid4()),
                        "user_description": description,
                        "input_source": source,
                        "input_type": "text",
                        "output_mode": "render_verbatim",
                        "output_type": "pdf",
                    }
                    for order, description, source in (
                        (1, "Protokoll", "flow_input"),
                        (2, "Beslut", "previous_step"),
                    )
                ],
            },
            created_at=run.created_at,
            updated_at=run.created_at,
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    # The first check after the steps are parsed; the run stops there.
    executor._validate_assistant_snapshots = AsyncMock(
        side_effect=BadRequestException("stop after naming")
    )

    await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    names = executor._file_names()
    assert names.name(step_order=1, output_type="pdf") == f"{head} Protokoll {day}.pdf"
    assert names.name(step_order=2, output_type="pdf") == f"{head} Beslut {day}.pdf"


@pytest.mark.asyncio
async def test_webhook_enqueue_keeps_completed_step_evidence(user):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = AsyncMock(return_value=running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "http_post",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_webhook_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="result",
                persisted_text="result",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=11,
                effective_prompt="prompt",
                model_parameters_json={"temperature": 0.2},
                contract_validation={
                    "schema_type_hint": "object",
                    "parse_attempted": True,
                    "parse_succeeded": True,
                    "candidate_type": "dict",
                },
                transcription_metadata={
                    "model": "kb-whisper-large",
                    "language": "sv",
                    "files_count": 1,
                    "elapsed_ms": 1200,
                },
            ),
            run_id=queued_run.id,
            step_id=step_id,
        )
    )
    executor.webhook_delivery_repo.insert_pending_delivery = AsyncMock(
        return_value=uuid4()
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "running"}
    assert flow_run_repo.save_step_result.await_count == 1
    saved = flow_run_repo.save_step_result.await_args_list[0].args[1]
    assert saved.status == FlowStepResultStatus.COMPLETED
    assert saved.input_payload_json == {
        "text": "hello",
        "text_truncated": False,
        "source_text": "hello",
        "source_text_truncated": False,
        "material_aliases": [],
        "input_source": "flow_input",
        "used_question_binding": False,
        "effective_prompt_truncated": False,
        "transcription": {
            "model": "kb-whisper-large",
            "language": "sv",
            "files_count": 1,
            "elapsed_ms": 1200,
        },
        "contract_validation": {
            "schema_type_hint": "object",
            "parse_attempted": True,
            "parse_succeeded": True,
            "candidate_type": "dict",
        },
    }
    executor.webhook_delivery_repo.insert_pending_delivery.assert_awaited_once()
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_webhook_step_enqueues_delivery_and_leaves_run_running(user):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    lifecycle_events: list[str] = []
    create_attempt = flow_run_repo.create_or_get_attempt_started.side_effect

    async def _create_attempt_in_order(**kwargs):
        lifecycle_events.append("attempt_started")
        return await create_attempt(**kwargs)

    async def _save_step_result_in_order(*args, **kwargs):
        lifecycle_events.append("step_result_saved")
        return args[1]

    async def _finish_attempt_in_order(**kwargs):
        lifecycle_events.append("attempt_finished")

    async def _insert_delivery_in_order(**kwargs):
        lifecycle_events.append("delivery_inserted")
        return uuid4()

    flow_run_repo.create_or_get_attempt_started = AsyncMock(
        side_effect=_create_attempt_in_order
    )
    flow_run_repo.save_step_result = AsyncMock(side_effect=_save_step_result_in_order)
    flow_run_repo.finish_attempt = AsyncMock(side_effect=_finish_attempt_in_order)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "http_post",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_webhook_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="result",
                persisted_text="result",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=11,
                effective_prompt="prompt",
                model_parameters_json={"temperature": 0.2},
            ),
            run_id=queued_run.id,
            step_id=step_id,
        )
    )
    executor.webhook_delivery_repo.insert_pending_delivery = AsyncMock(
        side_effect=_insert_delivery_in_order
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "running"}
    assert flow_run_repo.save_step_result.await_count == 1
    saved = flow_run_repo.save_step_result.await_args_list[0].args[1]
    assert saved.status == FlowStepResultStatus.COMPLETED
    assert saved.output_payload_json == {"text": "result"}
    call_kwargs = (
        executor.webhook_delivery_repo.insert_pending_delivery.await_args.kwargs
    )
    assert call_kwargs["flow_id"] == queued_run.flow_id
    assert call_kwargs["tenant_id"] == user.tenant_id
    assert call_kwargs["intent"].flow_run_id == queued_run.id
    assert call_kwargs["intent"].step_id == step_id
    assert lifecycle_events == [
        "attempt_started",
        "step_result_saved",
        "attempt_finished",
        "delivery_inserted",
    ]
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()


def _webhook_run(user, *, task_enqueuer):
    """An executor whose one step ends in a webhook, requesting delivery
    through ``task_enqueuer``. ``events`` records the delivery's insert, every
    commit and every delivery request, in order."""
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    flow_run_repo.get = AsyncMock(return_value=running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(
        return_value=_claimed_step_result(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            step_id=step_id,
            assistant_id=assistant_id,
        )
    )
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "http_post",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_webhook_step_result(
            _minimal_step_execution_output(), run_id=queued_run.id, step_id=step_id
        )
    )
    events: list[str] = []

    async def _insert_delivery(**_kwargs):
        events.append("delivery_inserted")
        return uuid4()

    executor.webhook_delivery_repo.insert_pending_delivery = AsyncMock(
        side_effect=_insert_delivery
    )
    executor.session.commit.side_effect = lambda: events.append("commit")
    executor.task_enqueuer = task_enqueuer

    async def execute():
        return await executor.execute(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            run_revision=queued_run.revision,
            dispatch_task_id="task-1",
            retry_count=0,
        )

    return executor, execute, events


@pytest.mark.asyncio
async def test_webhook_run_requests_its_delivery_after_the_commit(user):
    """Kills: a run that leaves its committed delivery to the next cron tick,
    and a request sent before the delivery row is committed."""
    enqueuer = AsyncMock()
    executor, execute, events = _webhook_run(user, task_enqueuer=enqueuer)

    async def _enqueue(request):
        events.append("delivery_requested")
        return TaskEnqueueResult(
            status=TaskEnqueueStatus.ACCEPTED, task_id=request.idempotency_key
        )

    enqueuer.enqueue.side_effect = _enqueue

    result = await execute()

    assert result == {"status": "running"}
    assert events[-3:] == ["delivery_inserted", "commit", "delivery_requested"]
    [request] = [call.args[0] for call in enqueuer.enqueue.await_args_list]
    assert request.task_name == FLOW_DRAIN_WEBHOOK_OUTBOX_TASK
    assert request.capacity_class is TaskCapacityClass.MAINTENANCE
    assert request.idempotency_key == FLOW_DRAIN_WEBHOOK_OUTBOX_TASK
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_webhook_run_whose_commit_fails_requests_no_delivery(user):
    enqueuer = AsyncMock()
    executor, execute, events = _webhook_run(user, task_enqueuer=enqueuer)

    def _commit():
        if "delivery_inserted" in events:
            raise RuntimeError("commit failed")
        events.append("commit")

    executor.session.commit.side_effect = _commit

    with pytest.raises(RuntimeError, match="commit failed"):
        await execute()

    enqueuer.enqueue.assert_not_awaited()


@pytest.mark.parametrize(
    "outcome",
    [
        TaskEnqueueResult(status=TaskEnqueueStatus.REFUSED),
        TaskEnqueueResult(status=TaskEnqueueStatus.OUTCOME_UNKNOWN),
        RedisConnectionError("lost reply"),
        OSError("broker unreachable"),
        RuntimeError("enqueue failed"),
    ],
    ids=["refused", "outcome_unknown", "redis_error", "os_error", "other_error"],
)
@pytest.mark.asyncio
async def test_webhook_run_stays_as_committed_when_its_delivery_request_fails(
    user, caplog, outcome
):
    """Kills: a failed best-effort request that fails the run's task or writes
    to the run after its delivery commit; the cron recovers the delivery."""
    enqueuer = AsyncMock()
    if isinstance(outcome, Exception):
        enqueuer.enqueue.side_effect = outcome
    else:
        enqueuer.enqueue.return_value = outcome
    executor, execute, events = _webhook_run(user, task_enqueuer=enqueuer)

    with caplog.at_level(logging.WARNING, logger="eneo.flows.runtime.executor"):
        result = await execute()

    assert result == {"status": "running"}
    enqueuer.enqueue.assert_awaited_once()
    assert events[-2:] == ["delivery_inserted", "commit"]
    executor.session.rollback.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    assert "flow_executor.webhook_delivery_request_" in caplog.text


@pytest.mark.asyncio
async def test_webhook_run_stops_waiting_for_its_delivery_request_at_the_deadline(
    user, caplog, monkeypatch
):
    """Kills: a request held by a broker that stops answering, which keeps the
    run's execution slot until the task's own timeout fails it."""
    monkeypatch.setattr(
        webhook_policy,
        "get_settings",
        lambda: SimpleNamespace(redis_conn_timeout=0.05),
    )
    request_cancelled = asyncio.Event()

    async def _never_answers(_request):
        try:
            await asyncio.Event().wait()
        finally:
            request_cancelled.set()

    enqueuer = AsyncMock()
    enqueuer.enqueue.side_effect = _never_answers
    executor, execute, events = _webhook_run(user, task_enqueuer=enqueuer)

    with caplog.at_level(logging.WARNING, logger="eneo.flows.runtime.executor"):
        async with asyncio.timeout(5):
            result = await execute()

    assert result == {"status": "running"}
    assert request_cancelled.is_set()
    assert events[-2:] == ["delivery_inserted", "commit"]
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    assert "flow_executor.webhook_delivery_request_failed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("left_seconds", [0.5, 1.3], ids=["none_left", "some_left"])
async def test_webhook_run_fits_its_delivery_request_in_what_is_left_of_its_invocation(
    user, caplog, monkeypatch, left_seconds
):
    """Kills: a request that outlasts the run's invocation, so the task's own
    timeout fails a run that has committed its delivery."""
    monkeypatch.setattr(
        webhook_policy,
        "get_settings",
        lambda: SimpleNamespace(redis_conn_timeout=30),
    )

    async def _never_answers(_request):
        await asyncio.Event().wait()

    enqueuer = AsyncMock()
    enqueuer.enqueue.side_effect = _never_answers
    executor, execute, events = _webhook_run(user, task_enqueuer=enqueuer)
    executor.invocation_deadline = asyncio.get_running_loop().time() + left_seconds

    with caplog.at_level(logging.WARNING, logger="eneo.flows.runtime.executor"):
        # The task's own timeout, as execute_flow_run_task sets it.
        async with asyncio.timeout_at(executor.invocation_deadline):
            result = await execute()

    assert result == {"status": "running"}
    assert events[-2:] == ["delivery_inserted", "commit"]
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    if (
        left_seconds
        <= webhook_policy.FLOW_WEBHOOK_DELIVERY_REQUEST_RETURN_MARGIN_SECONDS
    ):
        enqueuer.enqueue.assert_not_awaited()
        assert "flow_executor.webhook_delivery_request_skipped" in caplog.text
    else:
        enqueuer.enqueue.assert_awaited_once()
        assert "flow_executor.webhook_delivery_request_failed" in caplog.text


@pytest.mark.asyncio
async def test_webhook_run_cancelled_while_requesting_delivery_stays_cancelled(user):
    """Kills: a request whose failure handling swallows the task's own
    cancellation (a worker shutdown or ownership loss)."""
    requested = asyncio.Event()

    async def _pending(_request):
        requested.set()
        await asyncio.Event().wait()

    enqueuer = AsyncMock()
    enqueuer.enqueue.side_effect = _pending
    _, execute, _ = _webhook_run(user, task_enqueuer=enqueuer)

    task = asyncio.create_task(execute())
    async with asyncio.timeout(5):
        await requested.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_execute_persists_distinct_model_parameters_for_each_step(user):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    first_step_id = uuid4()
    second_step_id = uuid4()
    first_assistant_id = uuid4()
    second_assistant_id = uuid4()
    first_claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=first_step_id,
        assistant_id=first_assistant_id,
    )
    second_claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=second_step_id,
        assistant_id=second_assistant_id,
    ).model_copy(update={"step_order": 2})

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(
        side_effect=[first_claimed, second_claimed]
    )
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(first_step_id),
                        "step_order": 1,
                        "assistant_id": str(first_assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    },
                    {
                        "step_id": str(second_step_id),
                        "step_order": 2,
                        "assistant_id": str(second_assistant_id),
                        "input_source": "previous_step",
                        "output_mode": "pass_through",
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        side_effect=[
            _step_result(
                StepExecutionOutput(
                    input_text="hello",
                    source_text="hello",
                    input_source="flow_input",
                    used_question_binding=False,
                    full_text="step-one",
                    persisted_text="step-one",
                    generated_file_ids=[],
                    tool_calls_metadata=None,
                    num_tokens_input=10,
                    num_tokens_output=11,
                    effective_prompt="prompt-one",
                    model_parameters_json={
                        "model_id": str(uuid4()),
                        "model_name": "claude-haiku-4-5",
                        "provider": "anthropic",
                    },
                )
            ),
            _step_result(
                StepExecutionOutput(
                    input_text="step-one",
                    source_text="step-one",
                    input_source="previous_step",
                    used_question_binding=False,
                    full_text="step-two",
                    persisted_text="step-two",
                    generated_file_ids=[],
                    tool_calls_metadata=None,
                    num_tokens_input=12,
                    num_tokens_output=13,
                    effective_prompt="prompt-two",
                    model_parameters_json={
                        "model_id": str(uuid4()),
                        "model_name": "gpt-4o-mini",
                        "provider": "openai",
                    },
                )
            ),
        ]
    )

    def _saved() -> list[FlowStepResult]:
        return [call.args[1] for call in flow_run_repo.save_step_result.await_args_list]

    async def _list_step_result_annotations(**_kwargs):
        return [FlowStepResultAnnotation.model_validate(item) for item in _saved()]

    async def _read_last_completed_output_payload(**_kwargs):
        return _saved()[-1].output_payload_json

    flow_run_repo.list_step_result_annotations = AsyncMock(
        side_effect=_list_step_result_annotations
    )
    flow_run_repo.read_last_completed_output_payload = AsyncMock(
        side_effect=_read_last_completed_output_payload
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "completed"}
    assert flow_run_repo.save_step_result.await_count == 2
    first_saved = flow_run_repo.save_step_result.await_args_list[0].args[1]
    second_saved = flow_run_repo.save_step_result.await_args_list[1].args[1]
    assert first_saved.model_parameters_json == {
        "model_id": first_saved.model_parameters_json["model_id"],
        "model_name": "claude-haiku-4-5",
        "provider": "anthropic",
    }
    assert second_saved.model_parameters_json == {
        "model_id": second_saved.model_parameters_json["model_id"],
        "model_name": "gpt-4o-mini",
        "provider": "openai",
    }
    terminal_kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminal_kwargs["target_status"] == FlowRunStatus.COMPLETED
    assert terminal_kwargs["output_payload_json"] == second_saved.output_payload_json


@pytest.mark.asyncio
async def test_duplicate_worker_exits_when_step_already_claimed(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    running_step = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=None)
    flow_run_repo.get_step_result = AsyncMock(return_value=running_step)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "step_already_claimed"}


def _execute_setup_for_security(
    user,
    *,
    space_level: int,
    model_level: int,
    model_levels: list[int | None] | None = None,
    step_fields: dict[str, object] | None = None,
    step_fields_index: int = 0,
):
    """One step by default; `model_levels` gives one step per assistant level."""
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistants = [
        _security_assistant(uuid4(), model_level=level)
        for level in (model_levels or [model_level])
    ]
    assistant = assistants[0]
    space = _security_space(
        space_id=uuid4(), assistants=assistants, security_level=space_level
    )
    _stub_security_assistants(executor, space)
    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=None)
    flow_run_repo.get_step_result = AsyncMock(
        return_value=_claimed_step_result(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            step_id=step_id,
            assistant_id=assistant.id,
        )
    )
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id if index == 0 else uuid4()),
                        "step_order": index + 1,
                        "assistant_id": str(candidate.id),
                        "input_source": "flow_input" if index == 0 else "previous_step",
                        "output_mode": "pass_through",
                        **((step_fields or {}) if index == step_fields_index else {}),
                    }
                    for index, candidate in enumerate(assistants)
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._validate_assistant_snapshots = AsyncMock()
    executor._execute_step = AsyncMock()
    return executor, flow_run_repo, queued_run


@pytest.mark.asyncio
async def test_execute_records_the_runs_evidence_level_before_the_first_step(user):
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user, space_level=3, model_level=3
    )
    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )
    assert result == {"status": "skipped", "reason": "step_already_claimed"}
    flow_run_repo.record_evidence_classification_level.assert_awaited_once_with(
        run_id=queued_run.id,
        tenant_id=user.tenant_id,
        level=3,
        has_completed_steps=False,
    )


class _OpaqueEncryption:
    """Ciphertext that shows nothing of the plaintext, as real ciphertext does."""

    def is_encrypted(self, value: str) -> bool:
        return value.startswith("enc:")

    def can_decrypt(self, value: str) -> bool:
        return value.startswith("enc:")

    def decrypt(self, ciphertext: str) -> str:
        return ciphertext.removeprefix("enc:")[::-1]

    def encrypt(self, plaintext: str) -> str:
        return f"enc:{plaintext[::-1]}"


_TEMPLATED_CREDENTIAL = "{{ step_1.output.text }}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step_fields", "field"),
    [
        pytest.param(
            {
                "output_mode": "http_post",
                "output_config": {
                    "url": "https://example.org/hook",
                    "auth": {
                        "mode": "bearer_token",
                        "token": _OpaqueEncryption().encrypt(_TEMPLATED_CREDENTIAL),
                    },
                },
            },
            "output_config.auth.token",
            id="http_post-bearer",
        ),
        pytest.param(
            {
                "input_source": "http_get",
                "input_config": {
                    "url": "https://example.org/lookup",
                    "auth": {"mode": "none"},
                    "custom_headers": [
                        {
                            "name": "X-Key",
                            "value": _OpaqueEncryption().encrypt(_TEMPLATED_CREDENTIAL),
                            "secret": True,
                        }
                    ],
                },
            },
            "input_config.custom_headers[0].value",
            id="http_get-secret-header",
        ),
    ],
)
async def test_execute_refuses_a_stored_credential_that_holds_a_template_before_any_step(
    user, step_fields, field
):
    # A version published before credentials had to be literal: the stored
    # credential is ciphertext, so only the decrypted value shows the template.
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user, space_level=1, model_level=1, step_fields=step_fields
    )
    executor.encryption_service = _OpaqueEncryption()

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result["status"] == "failed"
    flow_run_repo.claim_step_result.assert_not_awaited()
    flow_run_repo.record_evidence_classification_level.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    terminalized = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminalized["error"].code.value == "typed_io_http_invalid_config"
    assert terminalized["error"].step_order == 1
    assert field in terminalized["error"].message
    assert _TEMPLATED_CREDENTIAL not in terminalized["error"].message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step_fields", "field"),
    [
        pytest.param(
            {
                "output_mode": "http_post",
                "output_config": {
                    "url": "https://example.org/hook",
                    "auth": {"mode": "bogus", "token": "s3cret-value"},
                },
            },
            "output_config.auth",
            id="http_post-unknown-auth-mode",
        ),
        pytest.param(
            {
                "input_source": "http_get",
                "input_config": {
                    "url": "https://example.org/lookup",
                    "auth": {"mode": "none"},
                    "timeout_seconds": "soon",
                },
            },
            "input_config.timeout_seconds",
            id="http_get-timeout-not-a-number",
        ),
        pytest.param(
            {
                "output_mode": "http_post",
                "output_config": {"url": "https://example.org/hook"},
            },
            "output_config",
            id="http_post-missing-auth",
        ),
        pytest.param(
            {
                "input_source": "http_get",
                "input_config": {"url": "not a url", "auth": {"mode": "none"}},
            },
            "input_config.url",
            id="http_get-malformed-url",
        ),
        pytest.param(
            {
                "input_source": "http_get",
                "input_config": {
                    "url": "https://example.org/lookup",
                    "auth": {"mode": "none"},
                    "timeout_seconds": 100000,
                },
            },
            "input_config.timeout_seconds",
            id="http_get-timeout-above-the-runtime-cap",
        ),
    ],
)
async def test_execute_fails_a_stored_http_config_that_does_not_parse_before_any_step(
    user, step_fields, field
):
    # The published-step parser does not validate the auth shape, so the
    # preflight is the first to read it: a controlled run failure, not a crash.
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user, space_level=1, model_level=1, step_fields=step_fields
    )
    executor.encryption_service = _OpaqueEncryption()

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "failed", "error": "typed_io_http_invalid_config"}
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    terminalized = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminalized["error"].step_order == 1
    assert field in terminalized["error"].message
    assert "bogus" not in terminalized["error"].message
    assert "s3cret-value" not in terminalized["error"].message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://alice:secret@{{ flow_input.host }}/hook", id="userinfo"),
        pytest.param("ftp://example.org/{{ flow_input.id }}", id="fixed-scheme"),
    ],
)
@pytest.mark.parametrize("side", ["input", "output"])
async def test_execute_claims_no_step_of_a_run_whose_fixed_url_parts_are_refused(
    user, side, url
):
    # What the template does not fill is authored literally, so a userinfo or a
    # scheme that is not http(s) is known before the run: the runtime would
    # refuse it only after interpolation, mid-run.
    config = {"url": url, "auth": {"mode": "none"}}
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user,
        space_level=1,
        model_level=1,
        model_levels=[1, 1],
        step_fields=(
            {"input_source": "http_get", "input_config": config}
            if side == "input"
            else {"output_mode": "http_post", "output_config": config}
        ),
        # A webhook is terminal: it is the last step.
        step_fields_index=0 if side == "input" else 1,
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "failed", "error": "typed_io_http_invalid_config"}
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    terminalized = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert f"{side}_config.url" in terminalized["error"].message
    assert "alice:secret" not in terminalized["error"].message


@pytest.mark.asyncio
async def test_execute_lets_a_literal_stored_credential_through_the_preflight(user):
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user,
        space_level=1,
        model_level=1,
        step_fields={
            "output_mode": "http_post",
            "output_config": {
                "url": "https://example.org/hook",
                "auth": {
                    "mode": "bearer_token",
                    "token": _OpaqueEncryption().encrypt("literal-token"),
                },
            },
        },
    )
    executor.encryption_service = _OpaqueEncryption()

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "step_already_claimed"}
    flow_run_repo.record_evidence_classification_level.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_fails_a_security_mismatch_before_any_step_runs(user):
    # Steps one and two clear the space; step three does not. Nothing runs.
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user, space_level=3, model_level=3, model_levels=[3, 3, 1]
    )
    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )
    assert result["status"] == "failed"
    flow_run_repo.record_evidence_classification_level.assert_not_awaited()
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("output_mode", ["pass_through", "render_verbatim"])
async def test_execute_fails_a_model_step_without_a_model_before_any_step_runs(
    user, output_mode
):
    # Kills: the run reaching its steps (an earlier step's tool call included)
    # before it meets a model step without a model, which then failed mid-run
    # saying the provider may have started work; and (render_verbatim) the
    # preflight asking about another mode than the step's.
    executor, flow_run_repo, queued_run = _execute_setup_for_security(
        user,
        space_level=1,
        model_level=1,
        model_levels=[1, None],
        step_fields={"output_mode": output_mode, "output_type": "pdf"}
        if output_mode == "render_verbatim"
        else None,
        step_fields_index=1,
    )
    # With classifications on, the level check already refuses a step whose
    # assistant has no model; the model rule must hold without it.
    executor.security_classification_enabled = False

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    if output_mode == "render_verbatim":
        # The run goes on to claim its first step.
        assert result == {"status": "skipped", "reason": "step_already_claimed"}
        return
    assert result == {
        "status": "failed",
        "error": "flow_assistant_model_provider_required",
    }
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    terminalized = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminalized["error"].step_order == 2
    assert terminalized["source"] == FlowRunLifecycleSource.INVALID_FLOW_DEFINITION


@pytest.mark.asyncio
async def test_execute_skips_when_run_claim_fails(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=False)
    executor._execute_step = AsyncMock()

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "run_running"}
    executor._execute_step.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_terminal_task_loses_worker_cas_without_lifecycle_writes(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    completed_run = _run(status=FlowRunStatus.COMPLETED, user=user)

    flow_run_repo.get = AsyncMock(return_value=completed_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=False)
    flow_run_repo.claim_step_result = AsyncMock()

    result = await executor.execute(
        run_id=completed_run.id,
        flow_id=completed_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=completed_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "run_completed"}
    flow_run_repo.mark_running_if_claimable.assert_awaited_once_with(
        run_id=completed_run.id,
        tenant_id=user.tenant_id,
        expected_revision=completed_run.revision,
    )
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_cancels_when_flow_deleted_before_step_execution(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})

    flow_run_repo.get = AsyncMock(return_value=running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    executor._flow_is_active = AsyncMock(return_value=False)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "cancelled", "reason": "flow_deleted"}
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    assert (
        executor.flow_run_terminalizer.terminalize_run.await_args.kwargs["source"]
        == FlowRunLifecycleSource.FLOW_DELETED
    )


@pytest.mark.asyncio
async def test_cancel_probe_reads_through_its_own_session(user, monkeypatch):
    """The cancel probe must not ride the executor's long-lived session.

    It is polled while a provider call is in flight. On the executor's session a
    failed statement leaves the transaction unusable, so every later probe would
    fail with it — retrying would repeat the failure rather than recover from it
    — and even successful probes would hold that connection checked out for the
    length of the call.
    """
    executor, _, flow_run_repo, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.QUEUED, user=user)
    cancelled_run = run.model_copy(update={"status": FlowRunStatus.CANCELLED})

    # The executor's own repository is unusable, as it would be after a failed
    # statement on its transaction.
    flow_run_repo.get = AsyncMock(
        side_effect=AssertionError("the probe used the executor's session")
    )

    fresh_repo = MagicMock()
    fresh_repo.get = AsyncMock(return_value=cancelled_run)

    class _Transaction:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_args):
            return False

    class _Session:
        def begin(self):
            return _Transaction()

    fresh_session = _Session()

    class _FreshSession:
        async def __aenter__(self):
            return fresh_session

        async def __aexit__(self, *_args):
            return False

    repository_factory = MagicMock(return_value=fresh_repo)
    monkeypatch.setattr(
        executor_module.sessionmanager, "session", lambda: _FreshSession()
    )
    monkeypatch.setattr(executor_module, "FlowRunRepository", repository_factory)

    assert (
        await executor._run_is_cancelled(
            run_id=run.id,
            flow_id=run.flow_id,
            tenant_id=user.tenant_id,
        )
        is True
    )
    # Identity, not merely "not the executor's repo": reading through the
    # executor's own session would otherwise still pass.
    repository_factory.assert_called_once_with(session=fresh_session)


_STEP_FAILURE_HANDLERS = (
    "_handle_attempt_start_failure",
    "_handle_typed_step_failure",
    "_handle_generic_step_failure",
)


def _step_failure_kwargs(
    handler_name: str, *, run: FlowRun, step: RuntimeStep
) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "step": step,
        "claimed": _claimed_step_result(
            run_id=run.id,
            flow_id=run.flow_id,
            tenant_id=run.tenant_id,
            step_id=step.step_id,
            assistant_id=step.assistant_id,
        ),
    }
    if handler_name == "_handle_typed_step_failure":
        return kwargs | {
            "attempt_no": 1,
            "typed_exc": TypedIOValidationException("bad output"),
            "failed_input_payload": None,
        }
    if handler_name == "_handle_generic_step_failure":
        return kwargs | {
            "attempt_no": 1,
            "exc": OpenAIException("llm boom", code="provider_error"),
        }
    return kwargs | {"state": _empty_execution_state()}


@pytest.mark.parametrize("handler_name", _STEP_FAILURE_HANDLERS)
@pytest.mark.asyncio
async def test_step_failure_reports_the_run_outcome_when_its_write_was_refused(
    user, handler_name: str
):
    """A cancel mid-step must not be reported as this step failing.

    The step-result write is refused once the run stops being active, so when a
    user cancels while a step is in flight the failure path's attempt evidence —
    model, provider, tokens, provenance — is refused with it. The success path
    already reads that refusal as "terminalization won; report the run's
    outcome"; the failure paths discarded it, terminalized an already-terminal
    run again, and told the caller this step had failed.

    All three handlers implement the decision separately, so each is exercised:
    removing the branch from any one of them fails its own case.
    """
    executor, _, flow_run_repo, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.QUEUED, user=user)
    cancelled_run = run.model_copy(update={"status": FlowRunStatus.CANCELLED})
    step = _runtime_step(step_order=1, input_source="flow_input")

    flow_run_repo.save_step_result = AsyncMock(return_value=None)
    flow_run_repo.get = AsyncMock(return_value=cancelled_run)

    result = await getattr(executor, handler_name)(
        **_step_failure_kwargs(handler_name, run=run, step=step)
    )

    assert result == {"status": "skipped", "reason": "run_cancelled"}
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()


@pytest.mark.parametrize("handler_name", _STEP_FAILURE_HANDLERS)
async def test_step_failure_names_the_step_on_the_run_error(user, handler_name: str):
    """A client finds the failed step, and so its upload field, by the step's id."""
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _runtime_step(step_order=2, input_source="flow_input")

    await getattr(executor, handler_name)(
        **_step_failure_kwargs(handler_name, run=run, step=step)
    )

    error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs["error"]
    assert (error.step_id, error.step_order) == (step.step_id, 2)


@pytest.mark.asyncio
async def test_step_execution_failure_marks_attempt_and_run_failed(user):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        side_effect=OpenAIException("llm boom", code="provider_error")
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result["status"] == "failed"
    assert result["error"] == FlowApiErrorCode.STEP_EXECUTION_FAILED.value
    flow_run_repo.finish_attempt.assert_awaited_once()
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["status"] == FlowStepAttemptStatus.FAILED
    assert finish_kwargs["error_code"] == FlowApiErrorCode.STEP_EXECUTION_FAILED.value
    public_error = (
        "Flow step 1 execution failed. Provider work may or may not have started; "
        "retrying can repeat provider work and spend."
    )
    assert finish_kwargs["error_message"] == public_error
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    update_kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert update_kwargs["error"].message == public_error
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.status == FlowStepResultStatus.FAILED
    assert saved_result.error_message == public_error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code,context,expected_details",
    [
        (
            FlowApiErrorCode.RUN_INPUT_EXCEEDS_LIMIT,
            {"kind": "binary", "measured": 120, "ceiling": 100},
            {"measured_bytes": 120, "ceiling_bytes": 100},
        ),
        (
            FlowApiErrorCode.TYPED_IO_STRUCTURED_OUTPUT_EXCEEDS_LIMIT,
            {
                "completed_items": 2,
                "total_items": 3,
                "measured_bytes": 120,
                "ceiling_bytes": 100,
            },
            {
                "completed_items": 2,
                "total_items": 3,
                "measured_bytes": 120,
                "ceiling_bytes": 100,
            },
        ),
    ],
)
async def test_budget_failure_persists_attempt_code_and_public_run_details(
    user, code, context, expected_details
):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        side_effect=TypedIOValidationException(
            "Input or output budget exceeded", code=code.value, context=context
        )
    )
    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )
    assert result["status"] == "failed"
    attempt = flow_run_repo.finish_attempt.await_args.kwargs
    assert attempt["error_code"] == code.value
    assert attempt["status"] == FlowStepAttemptStatus.FAILED
    assert attempt["output_payload_json"] is None
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.error_code == code.value
    assert saved_result.output_payload_json is None
    error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs["error"]
    persisted = dump_flow_run_error(error)
    public = parse_flow_run_error(persisted).model_dump(mode="json", exclude_none=True)
    assert public["code"] == code.value
    assert public["retryable"] is False
    assert public["details"] == expected_details


@pytest.mark.parametrize(
    ("output_mode", "expected"),
    [
        ("pass_through", True),
        ("http_post", True),
        ("compose_text", False),
        ("transcribe_only", False),
        ("template_fill", False),
        ("render_verbatim", False),
    ],
)
def test_runtime_step_identifies_completion_provider_calling_modes(
    output_mode: str,
    expected: bool,
):
    step = replace(_step_for_execute_step(), output_mode=output_mode)

    assert step.may_call_completion_provider is expected


def test_a_step_that_sends_the_run_result_calls_no_completion_provider():
    """The POST step sends the text it reads; its model is never asked."""
    step = replace(
        _step_for_execute_step(),
        output_mode="http_post",
        output_config={
            "url": "https://receiver.example.org/results",
            "auth": {"mode": "none"},
            "body": {"mode": "run_result"},
        },
    )

    assert step.may_call_completion_provider is False
    assert (
        replace(
            step, output_config={**step.output_config, "body": {"mode": "auto"}}
        ).may_call_completion_provider
        is True
    )


@pytest.mark.asyncio
async def test_zero_call_compose_failure_has_no_provider_work_disclosure(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = replace(_step_for_execute_step(), output_mode="compose_text")
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    ).model_copy(
        update={
            "input_payload_json": {"text": "resolved compose input"},
            "effective_prompt": "Resolved compose prompt",
            "model_parameters_json": {"mode": "compose_text"},
        }
    )

    await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=RuntimeError("compose failed"),
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_message"] == "Flow step 1 execution failed."
    terminal_input = finish_kwargs["attempt_input"]
    assert terminal_input.resolved_input == {"text": "resolved compose input"}
    assert terminal_input.completion_configuration is None
    assert terminal_input.execution_inputs is None
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert "Provider work" not in terminal_error.message


@pytest.mark.asyncio
async def test_provider_call_persistence_gap_is_typed_and_not_auto_retryable(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )
    facts = ProviderCallEvidenceGap(
        call_id=uuid4(),
        ordinal=2,
        provider_request_hash="a" * 64,
        provider_response_id="response-123",
        outcome="completed",
        num_tokens_input=19,
        num_tokens_output=7,
    )

    await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=ProviderCallEvidencePersistenceError(facts=facts),
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_code"] == (
        FlowApiErrorCode.PROVIDER_CALL_EVIDENCE_PERSISTENCE_FAILED.value
    )
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert terminal_error.code is (
        FlowApiErrorCode.PROVIDER_CALL_EVIDENCE_PERSISTENCE_FAILED
    )
    assert terminal_error.retryable is False
    assert terminal_error.details is not None
    assert terminal_error.details.provider_call_evidence_gap == facts
    assert "the call was not repeated" in terminal_error.message


@pytest.mark.asyncio
async def test_provider_rate_limit_is_typed_and_safe_for_new_logical_run(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )

    result = await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=OpenAIException(
            "The AI provider rate limit was reached.",
            code="provider_rate_limited",
        ),
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.PROVIDER_RATE_LIMITED.value,
    }
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_code"] == (FlowApiErrorCode.PROVIDER_RATE_LIMITED.value)
    assert finish_kwargs["error_message"] == (
        "Flow step 1 was rate-limited by the provider; wait before starting a new run."
    )
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert terminal_error.code is FlowApiErrorCode.PROVIDER_RATE_LIMITED
    assert terminal_error.retryable is True
    assert "may or may not have started" not in terminal_error.message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_code",
    [
        "provider_unavailable",
        "provider_unreachable",
        "provider_timeout",
        "provider_connection_lost",
    ],
)
async def test_provider_unavailability_is_typed_with_unknown_outcome_disclosure(
    user, provider_code
):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )

    result = await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=OpenAIException(
            "The AI provider is temporarily unavailable.",
            code=provider_code,
        ),
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.PROVIDER_UNAVAILABLE.value,
    }
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_code"] == FlowApiErrorCode.PROVIDER_UNAVAILABLE.value
    assert finish_kwargs["error_message"] == (
        "Flow step 1 execution failed because the provider was unavailable. "
        "Provider work may or may not have started; retrying can repeat provider "
        "work and spend."
    )
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert terminal_error.code is FlowApiErrorCode.PROVIDER_UNAVAILABLE
    assert terminal_error.retryable is False
    assert "may or may not have started" in terminal_error.message


def test_an_eneo_coded_error_that_says_timed_out_is_not_a_provider_outage():
    # Kills the mutant that classifies by message text: only a provider code
    # from the transport's table makes a step failure provider unavailable.
    error = OpenAIException("The skill timed out.", code="skill_prompt_ownership")

    assert executor_module._flow_provider_error_code(error) is None


@pytest.mark.asyncio
async def test_observer_failure_reports_that_the_current_request_was_not_sent(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )

    await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=ProviderCallObserverError("request facts failed"),
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_code"] == FlowApiErrorCode.STEP_EXECUTION_FAILED.value
    assert finish_kwargs["error_message"] == (
        "Flow step 1 did not send the current provider request because request "
        "evidence could not be recorded safely."
    )
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert terminal_error.code is FlowApiErrorCode.STEP_EXECUTION_FAILED
    assert "may or may not have started" not in terminal_error.message


@pytest.mark.asyncio
async def test_known_provider_rejection_has_no_ambiguous_outcome_disclosure(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )

    await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=ProviderRejectedRequestException(
            "invalid provider request",
            code="provider_rejected_request",
        ),
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert "provider rejected the request" in finish_kwargs["error_message"]
    assert "may or may not have started" not in finish_kwargs["error_message"]
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert "may or may not have started" not in terminal_error.message


@pytest.mark.asyncio
async def test_late_capability_rejection_discloses_prior_provider_work(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )

    await executor._handle_generic_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=_empty_execution_state(),
        exc=ProviderCapabilityRejectedException(
            "response_format was rejected after an earlier provider round",
            capability="response_format",
            retry_without_capability_safe=False,
            code="provider_capability_rejected",
        ),
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert "may or may not have started" in finish_kwargs["error_message"]
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert "retrying can repeat provider work and spend" in terminal_error.message


@pytest.mark.asyncio
async def test_terminal_run_attempt_start_rejection_uses_failure_path_without_provider_call(
    user,
):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.create_or_get_attempt_started = AsyncMock(
        side_effect=FlowRunPersistenceInvariantError(
            operation="create_flow_step_attempt",
            run_id=queued_run.id,
            tenant_id=user.tenant_id,
            flow_id=queued_run.flow_id,
        )
    )
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.STEP_EXECUTION_FAILED.value,
    }
    flow_run_repo.finish_attempt.assert_not_awaited()
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.status == FlowStepResultStatus.FAILED
    assert saved_result.error_message == "Flow step 1 execution failed."
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    terminalization = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminalization["target_status"] == FlowRunStatus.FAILED
    assert (
        terminalization["error"].code
        == FlowApiErrorCode.STEP_ATTEMPT_START_FAILED.value
    )
    executor.completion_service.get_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_typed_validation_failure_persists_input_context_for_export(user):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    typed_exc = TypedIOValidationException(
        "Step 1 input: 'not json' is not of type 'object'",
        code="typed_io_contract_violation",
    )
    typed_exc.input_payload_json = {
        "text": "not json",
        "source_text": "not json",
        "input_source": "flow_input",
        "contract_validation": {
            "schema_type_hint": "object",
            "parse_attempted": True,
            "parse_succeeded": False,
            "candidate_type": "str",
        },
    }
    typed_exc.effective_prompt = "Categorize this"
    executor._execute_step = AsyncMock(side_effect=typed_exc)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result["status"] == "failed"
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["status"] == FlowStepAttemptStatus.FAILED
    assert finish_kwargs["error_code"] == "typed_io_contract_violation"
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.status == FlowStepResultStatus.FAILED
    assert saved_result.input_payload_json == typed_exc.input_payload_json
    assert saved_result.effective_prompt == "Categorize this"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_code", ["flow_llm_output_truncated", "typed_io_contract_violation"]
)
async def test_rejected_completion_is_saved_as_failure_with_known_provider_outcome(
    user, error_code
):
    executor, _, repo, _ = _build_executor(user)
    step = RuntimeStep(
        step_id=uuid4(),
        step_order=1,
        assistant_id=uuid4(),
        user_description="Read JSON",
        input_source="flow_input",
        input_bindings=None,
        input_config=None,
        output_mode="pass_through",
        output_config=None,
    )
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    claimed = _claimed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )
    completion = RejectedCompletion(
        finish_reason="length" if error_code == "flow_llm_output_truncated" else "stop",
        provider_response_id="rejected-response",
    )
    error = StepOutputValidationException(
        TypedIOValidationException("Rejected output", code=error_code),
        rejected_completion=completion,
    )
    repo.finish_attempt = AsyncMock()

    result = await executor._handle_typed_step_failure(
        run_id=run.id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=error,
        failed_input_payload=None,
    )

    assert result["status"] == "failed"
    finished = repo.finish_attempt.await_args.kwargs
    assert finished["status"] == FlowStepAttemptStatus.FAILED
    assert finished["rejected_completion"] == completion
    assert "The provider returned a response" in finished["error_message"]
    assert "may or may not" not in finished["error_message"]
    assert "The provider returned a response" in result["error"]
    assert "may or may not" not in result["error"]
    executor.flow_run_review_checkpoint_repo.open_review_checkpoint_for_completed_step.assert_not_called()


@pytest.mark.asyncio
async def test_a_typed_llm_timeout_says_provider_work_may_have_started(user):
    """A per-step LLM timeout cannot tell whether the provider did the work, so
    the attempt and the run both say a retry can repeat (and pay for) it."""
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    typed_exc = TypedIOValidationException(
        "Step 1: LLM request exceeded 600s timeout.",
        code="flow_llm_request_timeout",
    )
    executor._execute_step = AsyncMock(side_effect=typed_exc)

    await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert "Provider work may or may not have started" in finish_kwargs["error_message"]
    terminal_error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
        "error"
    ]
    assert "retrying can repeat provider work and spend" in terminal_error.message


@pytest.mark.asyncio
async def test_a_typed_failure_before_its_attempt_starts_names_the_cached_model(
    user,
):
    """Preparation can fail after the assistant is loaded but before the
    attempt start is written; the attempt row still names the model and
    provider, from the assistant cache, so a stuck run can be triaged."""
    executor, flow_repo, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()

    step_id = uuid4()
    assistant_id = uuid4()
    run_id = uuid4()
    flow_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    step = RuntimeStep(
        step_id=step_id,
        step_order=1,
        assistant_id=assistant_id,
        user_description=None,
        input_source="flow_input",
        input_bindings=None,
        input_config=None,
        output_mode="pass_through",
        output_config=None,
        output_type="text",
    )

    state = _empty_execution_state()
    snapshot = build_assistant_execution_snapshot(
        assistant=_default_snapshot_assistant(assistant_id)
    )
    step = replace(step, assistant_snapshot=snapshot)
    state.assistant_cache[assistant_cache_key(assistant_id, snapshot)] = (
        SimpleNamespace(
            completion_model=SimpleNamespace(
                litellm_model_name="openai/gpt-5.4-nano",
                name="gpt-5.4-nano",
                provider_type="openai",
            )
        )
    )

    typed_exc = TypedIOValidationException(
        "Step 1: LLM request exceeded 600s timeout.",
        code="flow_llm_request_timeout",
    )

    await executor._handle_typed_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=typed_exc,
        failed_input_payload=None,
        state=state,
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["requested_model"] == "openai/gpt-5.4-nano"
    assert finish_kwargs["provider"] == "openai"


@pytest.mark.asyncio
async def test_a_step_without_a_completion_model_that_fails_before_it_starts_names_no_model(
    user,
):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()

    step_id = uuid4()
    assistant_id = uuid4()
    run_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    snapshot = build_assistant_execution_snapshot(
        assistant=_default_snapshot_assistant(assistant_id)
    )
    step = RuntimeStep(
        step_id=step_id,
        step_order=1,
        assistant_id=assistant_id,
        user_description=None,
        input_source="flow_input",
        input_bindings=None,
        input_config=None,
        output_mode="render_verbatim",
        output_config=None,
        output_type="pdf",
        assistant_snapshot=snapshot,
    )
    # The assistant was loaded, so its completion model is known to the run.
    state = _empty_execution_state()
    state.assistant_cache[assistant_cache_key(assistant_id, snapshot)] = (
        SimpleNamespace(
            completion_model=SimpleNamespace(
                litellm_model_name="openai/gpt-5.4-nano",
                name="gpt-5.4-nano",
                provider_type="openai",
            )
        )
    )
    # Input preparation attaches the interpolated prompt to what it refuses.
    typed_exc = TypedIOValidationException(
        "Step 1: the input is larger than this step can read.",
        code=FlowApiErrorCode.TYPED_IO_INPUT_TOO_LARGE.value,
    )
    typed_exc.effective_prompt = "Never sent to a model"

    await executor._handle_typed_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=typed_exc,
        failed_input_payload=None,
        state=state,
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["requested_model"] is None
    assert finish_kwargs["provider"] is None
    assert flow_run_repo.save_step_result.await_args.args[1].effective_prompt == ""


@pytest.mark.asyncio
async def test_typed_validation_failure_terminalizes_with_bounded_public_error(user):
    executor, flow_repo, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()

    step = _step_for_execute_step(step_order=3)
    run_id = uuid4()
    flow_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=flow_id,
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )
    raw_source_excerpt = "SECRET_SOURCE_MATERIAL"
    typed_exc = TypedIOValidationException(
        "Step 3 input: "
        + raw_source_excerpt
        + (" x" * 5000)
        + " is not of type 'object'",
        code="typed_io_contract_violation",
    )

    await executor._handle_typed_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=typed_exc,
        failed_input_payload={"text": raw_source_excerpt},
        state=_empty_execution_state(),
    )

    executor._terminalize_run.assert_awaited_once()
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert isinstance(terminal_error, FlowRunError)
    assert terminal_error.code == "typed_io_contract_violation"
    assert terminal_error.step_order == 3
    assert len(terminal_error.message) <= 4096
    assert raw_source_excerpt not in terminal_error.message
    assert "flow_task_failure" not in terminal_error.message


@pytest.mark.asyncio
async def test_typed_validation_failure_unknown_code_uses_cataloged_fallback(user):
    executor, flow_repo, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()

    step = _step_for_execute_step(step_order=2)
    run_id = uuid4()
    flow_id = uuid4()
    claimed = _claimed_step_result(
        run_id=run_id,
        flow_id=flow_id,
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )
    typed_exc = TypedIOValidationException(
        "Step 2 failed with an uncataloged typed IO code.",
        code="typed_io_private_unregistered",
    )

    await executor._handle_typed_step_failure(
        run_id=run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=typed_exc,
        failed_input_payload=None,
        state=_empty_execution_state(),
    )

    fallback_code = FlowApiErrorCode.TYPED_IO_VALIDATION_FAILED.value
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_code"] == fallback_code
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.error_code == fallback_code
    terminal_error = executor._terminalize_run.await_args.kwargs["error"]
    assert terminal_error.code == fallback_code


@pytest.mark.asyncio
async def test_cancelled_step_preserves_activated_attempt_input(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    executor._rollback = AsyncMock()
    executor._commit = AsyncMock()
    step = _step_for_execute_step()
    state = _empty_execution_state()
    attempt_start = _attempt_start()
    state.attempt_start_by_step[step.step_id] = attempt_start

    result = await executor._handle_cancelled_step(
        run_id=uuid4(),
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        state=state,
    )

    assert result == {"status": "skipped", "reason": "run_cancelled"}
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["status"] == FlowStepAttemptStatus.CANCELLED
    assert finish_kwargs["requested_model"] == "openai/gpt-5.4-nano"
    assert finish_kwargs["provider"] == "openai"
    assert "attempt_input" not in finish_kwargs


@pytest.mark.asyncio
async def test_llm_timeout_failure_preserves_activated_attempt_input(user):
    executor, flow_repo, flow_run_repo, _ = _build_executor(user)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._rollback = AsyncMock()
    step = _step_for_execute_step()
    state = _empty_execution_state()
    attempt_start = _attempt_start()
    state.attempt_start_by_step[step.step_id] = attempt_start
    claimed = _claimed_step_result(
        run_id=uuid4(),
        flow_id=uuid4(),
        tenant_id=user.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )
    typed_exc = TypedIOValidationException(
        "Step 1: LLM request exceeded 1200s timeout.",
        code="flow_llm_request_timeout",
    )

    await executor._handle_typed_step_failure(
        run_id=claimed.flow_run_id,
        tenant_id=user.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=typed_exc,
        failed_input_payload=None,
        state=state,
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["error_code"] == "flow_llm_request_timeout"
    assert finish_kwargs["requested_model"] == "openai/gpt-5.4-nano"
    assert finish_kwargs["provider"] == "openai"
    terminal_input = finish_kwargs["attempt_input"]
    assert terminal_input.start == attempt_start
    assert terminal_input.resolved_input is None
    assert finish_kwargs["provenance_json"] is None


@pytest.mark.asyncio
async def test_typed_validation_failure_without_attached_context_uses_fallback_payload(
    user,
):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        side_effect=TypedIOValidationException(
            "Step 1 output: expected object",
            code="typed_io_contract_violation",
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result["status"] == "failed"
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["status"] == FlowStepAttemptStatus.FAILED
    assert finish_kwargs["error_code"] == "typed_io_contract_violation"
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.status == FlowStepResultStatus.FAILED
    assert saved_result.input_payload_json == {
        "text": "",
        "source_text": "",
        "input_source": "flow_input",
        "used_question_binding": False,
    }


@pytest.mark.asyncio
async def test_apply_output_cap_persists_file_when_over_limit(user):
    executor, _, _, _ = _build_executor(user)
    executor.max_inline_text_bytes = 5
    file_id = uuid4()
    executor.file_service.save_generated_file = AsyncMock(
        return_value=SimpleNamespace(id=file_id)
    )
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = SimpleNamespace(step_order=1)
    long_text = "abcdefghi"

    persisted_text, file_ids = await executor._apply_output_cap(
        text=long_text,
        run=run,
        step=step,
    )

    assert persisted_text == "abcde"
    assert len(persisted_text.encode("utf-8")) <= executor.max_inline_text_bytes
    assert file_ids == [file_id]
    executor.file_service.save_generated_file.assert_awaited_once_with(
        payload=long_text.encode(),
        name=f"flow-{run.id}-step-{step.step_order}-output.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
    )


@pytest.mark.asyncio
async def test_apply_output_cap_preview_is_valid_utf8_within_byte_limit(user):
    executor, _, _, _ = _build_executor(user)
    executor.max_inline_text_bytes = 5
    file_id = uuid4()
    executor.file_service.save_generated_file = AsyncMock(
        return_value=SimpleNamespace(id=file_id)
    )
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = SimpleNamespace(step_order=1)
    utf8_text = "ååå"  # 6 bytes in UTF-8, exceeds 5-byte cap.

    persisted_text, file_ids = await executor._apply_output_cap(
        text=utf8_text,
        run=run,
        step=step,
    )

    assert persisted_text == "åå"
    assert len(persisted_text.encode("utf-8")) <= executor.max_inline_text_bytes
    assert len((persisted_text + "å").encode("utf-8")) > executor.max_inline_text_bytes
    assert file_ids == [file_id]
    executor.file_service.save_generated_file.assert_awaited_once_with(
        payload=utf8_text.encode(),
        name=f"flow-{run.id}-step-{step.step_order}-output.txt",
        mimetype="text/plain",
        file_type=FileType.TEXT,
    )


def test_build_output_payload_marks_capped_text_output():
    file_id = uuid4()
    output = _minimal_step_execution_output()
    output.full_text = "abcdefghi"
    output.persisted_text = "abcd"
    output.generated_file_ids = [file_id]

    payload = build_output_payload(output)

    assert payload["text"] == "abcd"
    assert payload[OUTPUT_TEXT_OVERFLOW_KEY] == {
        "generated_file_ids": [str(file_id)],
        "inline_text_bytes": 4,
        "full_text_bytes": 9,
    }


@pytest.mark.asyncio
async def test_execute_marks_run_completed_with_last_completed_output_payload(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    existing = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    ).model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "final"},
        },
        deep=True,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=None)
    flow_run_repo.get_step_result = AsyncMock(return_value=existing)
    flow_run_repo.list_step_results = AsyncMock(return_value=[existing])
    _stub_final_reads(flow_run_repo, existing)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "completed"}
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert kwargs["target_status"] == FlowRunStatus.COMPLETED
    assert kwargs["output_payload_json"] == {"text": "final"}
    # Finalization reads the statuses and the one output, never the full rows.
    flow_run_repo.list_step_results.assert_awaited_once()
    flow_run_repo.list_step_result_annotations.assert_awaited_once_with(
        run_id=queued_run.id, tenant_id=user.tenant_id
    )
    flow_run_repo.read_last_completed_output_payload.assert_awaited_once_with(
        run_id=queued_run.id, tenant_id=user.tenant_id
    )


@pytest.mark.asyncio
async def test_execute_returns_cancelled_when_any_step_result_cancelled(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    existing = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    ).model_copy(
        update={"status": FlowStepResultStatus.COMPLETED},
        deep=True,
    )
    cancelled_result = existing.model_copy(
        update={
            "status": FlowStepResultStatus.CANCELLED,
            "error_message": "cancelled by policy",
        },
        deep=True,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=None)
    flow_run_repo.get_step_result = AsyncMock(return_value=existing)
    flow_run_repo.list_step_results = AsyncMock(return_value=[cancelled_result])
    _stub_final_reads(flow_run_repo, cancelled_result)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "cancelled"}
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    assert (
        executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
            "target_status"
        ]
        == FlowRunStatus.CANCELLED
    )
    flow_run_repo.read_last_completed_output_payload.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_returns_run_in_progress_when_pending_results_exist(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    existing = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    ).model_copy(
        update={"status": FlowStepResultStatus.COMPLETED},
        deep=True,
    )
    pending_result = existing.model_copy(
        update={"status": FlowStepResultStatus.PENDING},
        deep=True,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=None)
    flow_run_repo.get_step_result = AsyncMock(return_value=existing)
    flow_run_repo.list_step_results = AsyncMock(return_value=[pending_result])
    _stub_final_reads(flow_run_repo, pending_result)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "run_in_progress"}
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    flow_run_repo.read_last_completed_output_payload.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_uses_persisted_next_attempt_no_for_attempt_lifecycle(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    completed = claimed.model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "done"},
        },
        deep=True,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.allocate_next_attempt_no = AsyncMock(return_value=7)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.list_step_results = AsyncMock(return_value=[])
    _stub_final_reads(flow_run_repo, completed)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="done",
                persisted_text="done",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=2,
    )

    assert result == {"status": "completed"}
    assert (
        flow_run_repo.create_or_get_attempt_started.await_args.kwargs["attempt_no"] == 7
    )
    assert flow_run_repo.finish_attempt.await_args.kwargs["attempt_no"] == 7


@pytest.mark.asyncio
async def test_execute_stops_before_claiming_later_steps_when_run_becomes_cancelled(
    user,
):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    cancelled_run = queued_run.model_copy(update={"status": FlowRunStatus.CANCELLED})
    step_id_1 = uuid4()
    step_id_2 = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id_1,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run, cancelled_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id_1),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    },
                    {
                        "step_id": str(step_id_2),
                        "step_order": 2,
                        "assistant_id": str(assistant_id),
                        "input_source": "previous_step",
                        "output_mode": "pass_through",
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="step-one",
                persisted_text="step-one",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "run_cancelled"}
    assert flow_run_repo.claim_step_result.await_count == 1
    assert flow_run_repo.create_or_get_attempt_started.await_count == 1


@pytest.mark.asyncio
async def test_execute_does_not_persist_step_after_run_cancelled_during_execution(user):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    cancelled_run = queued_run.model_copy(update={"status": FlowRunStatus.CANCELLED})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    # Execution start, the step's claim, then the refused write's report: the
    # write's active-run guard, not a reload, finds the cancellation.
    flow_run_repo.get = AsyncMock(side_effect=[running_run, running_run, cancelled_run])
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock(return_value=None)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="result",
                persisted_text="result",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "skipped", "reason": "run_cancelled"}
    flow_run_repo.save_step_result.assert_awaited_once()
    flow_run_repo.finish_attempt.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_does_not_persist_step_of_a_run_deleted_during_execution(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    deleted = FlowRunNotFoundError(
        run_id=queued_run.id, tenant_id=user.tenant_id, flow_id=queued_run.flow_id
    )

    # The run is gone once its step has executed: the write finds no active run
    # to take it, and the run read that reports the refused write says so.
    flow_run_repo.get = AsyncMock(side_effect=[running_run, running_run, deleted])
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock(return_value=None)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="result",
                persisted_text="result",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    with pytest.raises(FlowRunNotFoundError):
        await executor.execute(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            run_revision=queued_run.revision,
            dispatch_task_id="task-1",
            retry_count=0,
        )

    flow_run_repo.save_step_result.assert_awaited_once()
    flow_run_repo.finish_attempt.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    flow_run_repo.list_step_result_annotations.assert_not_awaited()


@pytest.mark.parametrize("lost_to", ["deleted", "cancelled"])
@pytest.mark.asyncio
async def test_execute_owner_guard_refuses_step_of_a_run_lost_between_steps(
    user, lost_to
):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_ids = [uuid4(), uuid4()]
    assistant_id = uuid4()
    claimed = [
        _claimed_step_result(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            step_id=step_id,
            assistant_id=assistant_id,
        ).model_copy(update={"step_order": order})
        for order, step_id in enumerate(step_ids, start=1)
    ]
    if lost_to == "deleted":
        # The run row is gone: the owner lock finds nothing to lock.
        step_two_lock_reads = [None]
        last_read: object = FlowRunNotFoundError(
            run_id=queued_run.id, tenant_id=user.tenant_id, flow_id=queued_run.flow_id
        )
    else:
        # The row locks, but a cancelled run's lease is no longer held.
        step_two_lock_reads = [queued_run.id, None]
        last_read = queued_run.model_copy(update={"status": FlowRunStatus.CANCELLED})

    # Each write runs the real owner guard: step 1 holds the lease, and the
    # run is lost while step 2 executes.
    lock_session = AsyncMock()
    lock_session.scalar = AsyncMock(
        side_effect=[queued_run.id, queued_run.id, *step_two_lock_reads]
    )
    persisted: list[FlowStepResult] = []

    async def _guarded_save(run_id, result, *, tenant_id, **_kwargs):
        await FlowRunRepository(session=lock_session).lock_execution_ownership(
            run_id=run_id, tenant_id=tenant_id
        )
        persisted.append(result)
        return result

    # Execution start, each step's claim read, then the lost write's report:
    # no per-step reload between execution and the write.
    flow_run_repo.get = AsyncMock(
        side_effect=[running_run, running_run, running_run, last_read]
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(side_effect=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock(side_effect=_guarded_save)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": order,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input" if order == 1 else "previous_step",
                        "output_mode": "pass_through",
                    }
                    for order, step_id in enumerate(step_ids, start=1)
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="result",
                persisted_text="result",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    async def _execute():
        return await executor.execute(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            run_revision=queued_run.revision,
            dispatch_task_id="task-1",
            retry_count=0,
        )

    if lost_to == "deleted":
        with pytest.raises(FlowRunNotFoundError):
            await _execute()
    else:
        assert await _execute() == {"status": "skipped", "reason": "run_cancelled"}

    assert flow_run_repo.save_step_result.await_count == 2
    assert [result.step_id for result in persisted] == step_ids[:1]
    lock_session.rollback.assert_awaited_once()
    flow_run_repo.finish_attempt.assert_awaited_once()
    assert flow_run_repo.finish_attempt.await_args.kwargs["step_id"] == step_ids[0]
    assert flow_run_repo.get.await_count == 4
    executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    flow_run_repo.list_step_result_annotations.assert_not_awaited()
    flow_run_repo.read_last_completed_output_payload.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_returns_terminal_outcome_when_review_open_loses_run_race(
    user,
    caplog,
):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    failed_run = queued_run.model_copy(
        update={
            "status": FlowRunStatus.FAILED,
            "error": FlowRunError.from_source(
                FlowRunLifecycleSource.EXECUTOR_FAILED,
                code=FlowApiErrorCode.RUN_TASK_FAILURE,
                message="Run was terminalized as failed.",
            ),
        }
    )
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    completed = claimed.model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "done"},
        },
        deep=True,
    )

    # Execution start, the step's claim, then the read reporting the refusal.
    flow_run_repo.get = AsyncMock(side_effect=[running_run, running_run, failed_run])
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    executor.flow_run_review_checkpoint_repo.open_review_checkpoint_for_completed_step = AsyncMock(
        side_effect=FlowReviewCheckpointRunNotRunningError(
            status=FlowRunStatus.FAILED.value
        )
    )
    flow_run_repo.save_step_result = AsyncMock(return_value=completed)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                        "review_policy": {"mode": "view"},
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="done",
                persisted_text="done",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    with caplog.at_level(logging.INFO, logger="eneo.flows.runtime.executor"):
        result = await executor.execute(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            run_revision=queued_run.revision,
            dispatch_task_id="task-1",
            retry_count=0,
        )

    assert result == {"status": "failed", "error": "Run was terminalized as failed."}
    executor.flow_run_review_checkpoint_repo.open_review_checkpoint_for_completed_step.assert_awaited_once()
    executor.session.rollback.assert_awaited_once()
    assert "flow_executor.review_open_skipped_run_terminal" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("review_open_error", "expected_code", "expected_message"),
    [
        (
            FlowReviewOpenBlockedByActiveCheckpointError(active_checkpoint_id=uuid4()),
            FlowApiErrorCode.REVIEW_OPEN_ACTIVE_CONFLICT_INVARIANT,
            "Review checkpoint opening failed because another checkpoint is active.",
        ),
        (
            FlowReviewCheckpointStepResultIncompleteError(
                step_id=uuid4(), attempt_no=1
            ),
            FlowApiErrorCode.REVIEW_OPEN_STEP_RESULT_INCOMPLETE_INVARIANT,
            "Review checkpoint opening failed because the completed step result was unavailable.",
        ),
        (
            FlowReviewMultipleActiveCheckpointsError(),
            FlowApiErrorCode.REVIEW_OPEN_MULTIPLE_ACTIVE_CHECKPOINTS_INVARIANT,
            "Review checkpoint opening failed because multiple checkpoints are active.",
        ),
    ],
)
async def test_execute_terminalizes_review_open_invariant_errors(
    user,
    caplog,
    review_open_error,
    expected_code,
    expected_message,
):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    failed_run = queued_run.model_copy(
        update={
            "status": FlowRunStatus.FAILED,
            "error": FlowRunError.from_source(
                FlowRunLifecycleSource.EXECUTOR_FAILED,
                code=expected_code,
                message=expected_message,
                step_id=step_id,
                step_order=1,
            ),
        }
    )
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    completed = claimed.model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "done"},
        },
        deep=True,
    )
    # Execution start, the step's claim, then the read reporting the refusal.
    flow_run_repo.get = AsyncMock(side_effect=[running_run, running_run, failed_run])
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor.flow_run_review_checkpoint_repo.open_review_checkpoint_for_completed_step = AsyncMock(
        side_effect=review_open_error
    )
    flow_run_repo.save_step_result = AsyncMock(return_value=completed)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                        "review_policy": {"mode": "view"},
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="done",
                persisted_text="done",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    with caplog.at_level(logging.INFO, logger="eneo.flows.runtime.executor"):
        result = await executor.execute(
            run_id=queued_run.id,
            flow_id=queued_run.flow_id,
            tenant_id=user.tenant_id,
            run_revision=queued_run.revision,
            dispatch_task_id="task-1",
            retry_count=0,
        )

    assert result == {"status": "failed", "error": expected_message}
    executor.flow_run_review_checkpoint_repo.open_review_checkpoint_for_completed_step.assert_awaited_once()
    executor.session.rollback.assert_awaited_once()
    executor._terminalize_run.assert_awaited_once()
    terminalize_kwargs = executor._terminalize_run.await_args.kwargs
    assert terminalize_kwargs["target_status"] == FlowRunStatus.FAILED
    assert terminalize_kwargs["source"] == FlowRunLifecycleSource.EXECUTOR_FAILED
    terminal_error = terminalize_kwargs["error"]
    assert isinstance(terminal_error, FlowRunError)
    assert terminal_error.code == expected_code
    assert terminal_error.message == expected_message
    assert terminal_error.step_id == step_id
    assert terminal_error.step_order == 1
    if isinstance(review_open_error, FlowReviewMultipleActiveCheckpointsError):
        assert (
            "flow_executor.review_open_multiple_active_terminalized_failed"
            in caplog.text
        )
    else:
        assert "flow_executor.review_open_terminalized_failed" in caplog.text


@pytest.mark.asyncio
async def test_execute_appends_completed_handoff_and_continues_with_next_step(user):
    from eneo.flows.domain.runtime import project_completed_result

    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id_1 = uuid4()
    step_id_2 = uuid4()
    assistant_id = uuid4()
    existing_completed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id_1,
        assistant_id=assistant_id,
    ).model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "current_attempt_no": 1,
            "input_payload_json": {
                "text": "step-1 input " * 512,
                "source_text": "step-1 source " * 512,
                "runtime_input": {"text": "runtime"},
            },
            "effective_prompt": "step-1 prompt " * 256,
            "output_payload_json": {"text": "from-step-1"},
        },
        deep=True,
    )
    # Each read is a fresh row, as the database's are.
    handoff_reads: list[weakref.ref[FlowStepResult]] = []

    async def _get_step_result(**_kwargs):
        row = existing_completed.model_copy(deep=True)
        handoff_reads.append(weakref.ref(row))
        return row

    handoff_retained_during_step_2: list[bool] = []
    claimed_second = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id_2,
        assistant_id=assistant_id,
    )
    completed_second = claimed_second.model_copy(
        update={
            "step_order": 2,
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "from-step-2"},
        },
        deep=True,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(side_effect=[None, claimed_second])
    flow_run_repo.get_step_result = AsyncMock(side_effect=_get_step_result)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.list_step_results = AsyncMock(return_value=[])
    _stub_final_reads(flow_run_repo, completed_second)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id_1),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    },
                    {
                        "step_id": str(step_id_2),
                        "step_order": 2,
                        "assistant_id": str(assistant_id),
                        "input_source": "previous_step",
                        "output_mode": "pass_through",
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    async def _execute_second_step(**_kwargs):
        # Step 2 runs while the handed-off row's projection is what the run
        # holds of step 1: the row read for the handoff is gone.
        gc.collect()
        handoff_retained_during_step_2.append(
            any(read() is not None for read in handoff_reads)
        )
        return _step_result(
            StepExecutionOutput(
                input_text="from-step-1",
                source_text="from-step-1",
                input_source="previous_step",
                used_question_binding=False,
                full_text="from-step-2",
                persisted_text="from-step-2",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )

    executor._execute_step = AsyncMock(side_effect=_execute_second_step)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "completed"}
    flow_run_repo.create_or_get_attempt_started.assert_awaited_once()
    assert (
        flow_run_repo.create_or_get_attempt_started.await_args.kwargs["step_id"]
        == step_id_2
    )
    executor._execute_step.assert_awaited_once()
    assert len(handoff_reads) == 1
    assert handoff_retained_during_step_2 == [False]
    held = executor._execute_step.await_args.kwargs["state"].completed_by_order[1]
    assert held == project_completed_result(existing_completed)
    assert held.output_payload_json == {"text": "from-step-1"}
    assert held.input_payload_json == {"runtime_input": {"text": "runtime"}}
    assert held.effective_prompt is None


@pytest.mark.asyncio
async def test_execute_cancels_when_flow_deleted_after_first_step_and_keeps_completed_evidence(
    user,
):
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id_1 = uuid4()
    step_id_2 = uuid4()
    assistant_id = uuid4()
    claimed_first = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id_1,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed_first)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id_1),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    },
                    {
                        "step_id": str(step_id_2),
                        "step_order": 2,
                        "assistant_id": str(assistant_id),
                        "input_source": "previous_step",
                        "output_mode": "pass_through",
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(side_effect=[True, True, False])
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="step-one",
                persisted_text="step-one",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "cancelled", "reason": "flow_deleted"}
    assert flow_run_repo.save_step_result.await_count >= 1
    first_saved = flow_run_repo.save_step_result.await_args_list[0].args[1]
    assert first_saved.status == FlowStepResultStatus.COMPLETED
    update_kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert update_kwargs["target_status"] == FlowRunStatus.CANCELLED
    assert update_kwargs["source"] == FlowRunLifecycleSource.FLOW_DELETED
    assert update_kwargs["error"].message == "Flow was deleted during execution."


def _runtime_step(
    *,
    step_order: int,
    input_source: str,
    input_bindings: dict[str, object] | None = None,
) -> RuntimeStep:
    return RuntimeStep(
        step_id=uuid4(),
        step_order=step_order,
        assistant_id=uuid4(),
        user_description=None,
        input_source=input_source,
        input_bindings=input_bindings,
        input_config=None,
        output_mode="pass_through",
        output_config=None,
    )


def _completed_step_result(
    *,
    run_id,
    flow_id,
    tenant_id,
    step_order: int,
    text: str,
) -> FlowStepResult:
    now = datetime.now(timezone.utc)
    return FlowStepResult(
        id=uuid4(),
        flow_run_id=run_id,
        flow_id=flow_id,
        tenant_id=tenant_id,
        step_id=uuid4(),
        step_order=step_order,
        assistant_id=uuid4(),
        current_attempt_no=1,
        input_payload_json={"text": f"input-{step_order}"},
        effective_prompt="prompt",
        output_payload_json={"text": text},
        model_parameters_json={},
        num_tokens_input=1,
        num_tokens_output=1,
        status=FlowStepResultStatus.COMPLETED,
        flow_step_execution_hash="hash",
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
async def test_resolve_step_input_question_binding_overrides_source_text(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    prior = [
        _completed_step_result(
            run_id=run.id,
            flow_id=run.flow_id,
            tenant_id=run.tenant_id,
            step_order=1,
            text="HELLO WORLD",
        )
    ]
    step = _runtime_step(
        step_order=2,
        input_source="previous_step",
        input_bindings={"question": "Summarize: {{step_1.output.text}}"},
    )
    context = executor.variable_resolver.build_context(run.input_payload_json, prior)

    resolved = await executor._resolve_step_input(
        step=step,
        context=context,
        run=run,
        prior_results=prior,
    )

    assert resolved.text == "Summarize: HELLO WORLD"
    assert resolved.used_question_binding is True


@pytest.mark.asyncio
async def test_resolve_step_input_underlag_ignores_unread_implicit_source(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    overflowed = _completed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_order=1,
        text="preview",
    ).model_copy(
        update={
            "output_payload_json": {
                "text": "preview",
                OUTPUT_TEXT_OVERFLOW_KEY: {
                    "generated_file_ids": [str(uuid4())],
                    "inline_text_bytes": 7,
                    "full_text_bytes": 20,
                },
            }
        }
    )
    transcript = _completed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_order=2,
        text="HELLO WORLD",
    )
    prior = [overflowed, transcript]
    step = _runtime_step(
        step_order=3,
        input_source="all_previous_steps",
        input_bindings={"question": "Samtal: {{step_2.output.text}}"},
    )
    context = executor.variable_resolver.build_context(run.input_payload_json, prior)

    resolved = await executor._resolve_step_input(
        step=step,
        context=context,
        run=run,
        prior_results=prior,
    )

    assert resolved.text == "Samtal: HELLO WORLD"
    assert resolved.used_question_binding is True
    assert resolved.source_text == ""
    assert [
        edge.source.source_step_id
        for edge in resolved.edges
        if edge.source.kind == "step_result"
    ] == [transcript.step_id]
    assert [item.code for item in resolved.diagnostics] == ["flow_underlag_summary"]


@pytest.mark.asyncio
async def test_resolve_step_input_source_refs_match_lowered_question(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    prior = [
        _completed_step_result(
            run_id=run.id,
            flow_id=run.flow_id,
            tenant_id=run.tenant_id,
            step_order=1,
            text="HELLO WORLD",
        )
    ]
    step = _runtime_step(
        step_order=2,
        input_source="previous_step",
        input_bindings={
            "question": "Summarize:",
            "source_refs": [
                {"step_ref": "step_1", "output": "text", "label": "Source"}
            ],
        },
    )
    context = executor.variable_resolver.build_context(run.input_payload_json, prior)

    resolved = await executor._resolve_step_input(
        step=step,
        context=context,
        run=run,
        prior_results=prior,
    )

    assert resolved.text == "Summarize:\n\nSource: HELLO WORLD"
    assert resolved.used_question_binding is True


@pytest.mark.asyncio
async def test_resolve_step_input_explicit_question_binding_is_resolved(
    user,
):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    prior = [
        _completed_step_result(
            run_id=run.id,
            flow_id=run.flow_id,
            tenant_id=run.tenant_id,
            step_order=1,
            text="HELLO WORLD",
        )
    ]
    step = _runtime_step(
        step_order=2,
        input_source="previous_step",
        input_bindings={
            "question": "Du ska alltid konvertera texten till stora bokstäver"
        },
    )
    context = executor.variable_resolver.build_context(run.input_payload_json, prior)

    resolved = await executor._resolve_step_input(
        step=step,
        context=context,
        run=run,
        prior_results=prior,
    )

    assert resolved.text == "Du ska alltid konvertera texten till stora bokstäver"
    assert resolved.used_question_binding is True


@pytest.mark.asyncio
async def test_resolve_step_input_runtime_question_binding_must_consume_runtime_input(
    user,
):
    executor, _, _, _ = _build_executor(user)
    file_id = uuid4()
    executor.file_service.get_files_by_ids.return_value = [
        SimpleNamespace(
            id=file_id,
            text="runtime file text",
            checksum=f"checksum-{file_id}",
            size=17,
        )
    ]
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = RuntimeStep(
        step_id=uuid4(),
        step_order=1,
        assistant_id=uuid4(),
        user_description=None,
        input_source="flow_input",
        input_type="document",
        input_bindings={"question": "Use uploaded context"},
        input_config={"runtime_input": {"enabled": True, "input_format": "document"}},
        output_mode="pass_through",
        output_config=None,
    )
    context = executor.variable_resolver.build_context(run.input_payload_json, [])

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._resolve_step_input(
            step=step,
            context=context,
            run=run,
            prior_results=[],
            requested_file_ids=[file_id],
        )

    assert exc_info.value.code == "flow_runtime_input_not_consumed"


@pytest.mark.asyncio
async def test_resolve_step_input_raises_for_unknown_source(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _runtime_step(step_order=1, input_source="unknown_source")

    with pytest.raises(BadRequestException, match="Unsupported input source"):
        await executor._resolve_step_input(
            step=step,
            context={},
            run=run,
            prior_results=[],
        )


@pytest.mark.asyncio
async def test_execute_fails_run_when_claimed_step_result_missing(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=None)
    flow_run_repo.get_step_result = AsyncMock(return_value=None)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.STEP_MISSING.value,
    }
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    assert (
        executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
            "target_status"
        ]
        == FlowRunStatus.FAILED
    )


@pytest.mark.asyncio
async def test_execute_fails_run_when_definition_snapshot_is_invalid(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    definition_json = {
        "schema_version": FLOW_DEFINITION_SCHEMA_VERSION,
        "flow_id": str(queued_run.flow_id),
        "name": "Test flow",
        "description": None,
        "metadata_json": None,
        "steps": [
            {
                "step_id": str(uuid4()),
                "step_order": 1,
                "assistant_id": str(uuid4()),
                "input_source": "flow_input",
                "output_mode": "invalid_mode",
            }
        ],
    }
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=canonical_json_hash(definition_json),
            definition_json=definition_json,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.DEFINITION_STEPS_INVALID.value,
    }
    assert type(result["error"]) is str
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    assert (
        executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
            "target_status"
        ]
        == FlowRunStatus.FAILED
    )
    run_error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
        "error"
    ]
    assert run_error.code == FlowApiErrorCode.DEFINITION_STEPS_INVALID.value
    assert run_error.source == FlowRunLifecycleSource.INVALID_FLOW_DEFINITION


@pytest.mark.asyncio
async def test_execute_terminalizes_malformed_definition_envelope(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    definition_json = {
        "flow_id": str(queued_run.flow_id),
        "name": "Malformed flow",
        "steps": [],
    }
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=canonical_json_hash(definition_json),
            definition_json=definition_json,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.DEFINITION_SCHEMA_VERSION_MISSING.value,
    }
    flow_run_repo.create_or_get_attempt_started.assert_not_awaited()
    run_error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
        "error"
    ]
    assert run_error.code is FlowApiErrorCode.DEFINITION_SCHEMA_VERSION_MISSING
    assert run_error.source is FlowRunLifecycleSource.INVALID_FLOW_DEFINITION


@pytest.mark.asyncio
async def test_execute_terminalizes_definition_without_executable_steps(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    definition_json = {
        "schema_version": FLOW_DEFINITION_SCHEMA_VERSION,
        "flow_id": str(queued_run.flow_id),
        "name": "Test flow",
        "description": None,
        "metadata_json": None,
        "steps": [],
    }
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=canonical_json_hash(definition_json),
            definition_json=definition_json,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": "flow_definition_no_executable_steps",
    }
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()
    assert (
        executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
            "target_status"
        ]
        == FlowRunStatus.FAILED
    )
    run_error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
        "error"
    ]
    assert run_error.code == "flow_definition_no_executable_steps"
    assert run_error.source == FlowRunLifecycleSource.INVALID_FLOW_DEFINITION
    flow_run_repo.create_or_get_attempt_started.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_rejects_question_binding_input_contract_before_step_execution(
    user,
):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(uuid4()),
                        "step_order": 1,
                        "assistant_id": str(uuid4()),
                        "input_source": "flow_input",
                        "output_type": "json",
                        "output_mode": "pass_through",
                    },
                    {
                        "step_id": str(uuid4()),
                        "step_order": 2,
                        "assistant_id": str(uuid4()),
                        "input_source": "previous_step",
                        "input_type": "text",
                        "input_bindings": {
                            "question": (
                                "{{ step_1.output.structured }}\n\n"
                                "Källmaterial: {{ step_1.output.text }}"
                            )
                        },
                        "input_contract": {
                            "type": "object",
                            "properties": {"title": {"type": "string"}},
                        },
                        "output_mode": "pass_through",
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.INPUT_CONTRACT_INAPPLICABLE.value,
    }
    flow_run_repo.create_or_get_attempt_started.assert_not_awaited()
    run_error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
        "error"
    ]
    assert run_error.code == FlowApiErrorCode.INPUT_CONTRACT_INAPPLICABLE
    assert run_error.source == FlowRunLifecycleSource.INVALID_FLOW_DEFINITION
    assert run_error.step_order == 2


def test_run_error_from_bad_request_sanitizes_context(user) -> None:
    executor, _, _, _ = _build_executor(user)

    error = executor._run_error_from_bad_request(
        BadRequestException(
            "Step review_policy is invalid.",
            code="flow_review_policy_invalid",
            context={
                "step_order": 3,
                "step_description": "Analysera bakgrund",
                "secret_token": "must not leak",
            },
        ),
        source=FlowRunLifecycleSource.INVALID_FLOW_DEFINITION,
        default_code=FlowApiErrorCode.DEFINITION_INVALID,
    )

    assert error.code == FlowApiErrorCode.REVIEW_POLICY_INVALID
    assert error.step_order == 3
    assert error.details is not None
    assert error.details.model_dump(exclude_none=True) == {
        "step_description": "Analysera bakgrund"
    }


def test_run_error_from_bad_request_falls_back_and_logs_uncataloged_code(
    user, caplog
) -> None:
    executor, _, _, _ = _build_executor(user)

    with caplog.at_level(logging.WARNING):
        error = executor._run_error_from_bad_request(
            BadRequestException(
                "Definition parser returned a private code.",
                code="flow_private_parser_code",
            ),
            source=FlowRunLifecycleSource.INVALID_FLOW_DEFINITION,
            default_code=FlowApiErrorCode.DEFINITION_INVALID,
        )

    assert error.code == FlowApiErrorCode.DEFINITION_INVALID
    assert "flow_executor.bad_request_uncataloged_code" in caplog.text
    assert "flow_private_parser_code" in caplog.text


def test_run_error_from_bad_request_falls_back_and_logs_non_terminal_code(
    user, caplog
) -> None:
    executor, _, _, _ = _build_executor(user)

    with caplog.at_level(logging.WARNING):
        error = executor._run_error_from_bad_request(
            BadRequestException(
                "Parser returned a request-time code.",
                code=FlowApiErrorCode.FLOW_NOT_PUBLISHED.value,
            ),
            source=FlowRunLifecycleSource.INVALID_FLOW_DEFINITION,
            default_code=FlowApiErrorCode.DEFINITION_INVALID,
        )

    assert error.code == FlowApiErrorCode.DEFINITION_INVALID
    assert "flow_executor.bad_request_non_terminal_code" in caplog.text
    assert FlowApiErrorCode.FLOW_NOT_PUBLISHED.value in caplog.text


# --- RunExecutionState ---


def test_run_execution_state_append_completed():
    """append_completed tracks results and builds accumulated text."""
    now = datetime.now(timezone.utc)
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    result = FlowStepResult(
        id=uuid4(),
        flow_run_id=uuid4(),
        flow_id=uuid4(),
        tenant_id=uuid4(),
        step_id=uuid4(),
        step_order=1,
        assistant_id=uuid4(),
        input_payload_json={},
        effective_prompt="",
        output_payload_json={"text": "hello"},
        model_parameters_json={},
        num_tokens_input=1,
        num_tokens_output=1,
        status=FlowStepResultStatus.COMPLETED,
        flow_step_execution_hash="h",
        created_at=now,
        updated_at=now,
    )
    state.append_completed(result)

    assert 1 in state.completed_by_order
    assert len(state.prior_results) == 1
    accumulated_text = state.all_previous_text_before(2)
    assert "<step_1_output>" in accumulated_text
    assert "hello" in accumulated_text


def test_run_execution_state_all_previous_text_before_accumulates():
    """Multiple appends build up ordered all_previous text before a step."""
    now = datetime.now(timezone.utc)
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    for order, text in [(1, "first"), (2, "second")]:
        result = FlowStepResult(
            id=uuid4(),
            flow_run_id=uuid4(),
            flow_id=uuid4(),
            tenant_id=uuid4(),
            step_id=uuid4(),
            step_order=order,
            assistant_id=uuid4(),
            input_payload_json={},
            effective_prompt="",
            output_payload_json={"text": text},
            model_parameters_json={},
            num_tokens_input=1,
            num_tokens_output=1,
            status=FlowStepResultStatus.COMPLETED,
            flow_step_execution_hash="h",
            created_at=now,
            updated_at=now,
        )
        state.append_completed(result)

    accumulated_text = state.all_previous_text_before(3)
    assert "<step_1_output>" in accumulated_text
    assert "<step_2_output>" in accumulated_text
    assert "first" in accumulated_text
    assert "second" in accumulated_text


def test_run_execution_state_preserves_structured_only_prior_output_as_empty_text(
    user,
):
    now = datetime.now(timezone.utc)
    result = FlowStepResult(
        id=uuid4(),
        flow_run_id=uuid4(),
        flow_id=uuid4(),
        tenant_id=uuid4(),
        step_id=uuid4(),
        step_order=1,
        assistant_id=uuid4(),
        input_payload_json={},
        effective_prompt="",
        output_payload_json={"structured": {"decision": "approve"}},
        model_parameters_json={},
        num_tokens_input=1,
        num_tokens_output=1,
        status=FlowStepResultStatus.COMPLETED,
        flow_step_execution_hash="h",
        created_at=now,
        updated_at=now,
    )
    state = RunExecutionState(
        completed_by_order={1: result},
        prior_results=[result],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )

    assert (
        resolve_input_source_text(
            input_source="all_previous_steps",
            input_type="text",
            run=_run(status=FlowRunStatus.RUNNING, user=user),
            step_order=2,
            prior_results=[result],
            state=state,
            logger=MagicMock(),
        )
        == "<step_1_output>\n\n</step_1_output>\n"
    )


# --- Assistant cache ---


@pytest.mark.asyncio
async def test_assistant_cache_hit(user):
    executor, _, _, _ = _build_executor(user)
    assistant = _default_snapshot_assistant(uuid4())
    snapshot = build_assistant_execution_snapshot(assistant=assistant)
    state = _empty_execution_state()
    state.flow_id = uuid4()

    result1 = await executor._load_assistant(assistant.id, state, snapshot=snapshot)
    result2 = await executor._load_assistant(assistant.id, state, snapshot=snapshot)

    assert result1 is result2
    executor.space_repo.get_execution_assistant.assert_awaited_once()
    executor.space_repo.completion_model_repo.one.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_rejects_later_mcp_assistant_before_any_step_effect(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    first_assistant = _default_snapshot_assistant(uuid4())
    second_assistant = _default_snapshot_assistant(uuid4())
    first_snapshot = build_assistant_execution_snapshot(assistant=first_assistant)
    second_snapshot = build_assistant_execution_snapshot(assistant=second_assistant)
    assert first_snapshot is not None
    assert second_snapshot is not None
    second_assistant.mcp_servers = [SimpleNamespace(id=uuid4())]

    assistants = {
        first_assistant.id: first_assistant,
        second_assistant.id: second_assistant,
    }
    executor.space_repo.get_execution_assistant.side_effect = (
        lambda *, space_id, assistant_id: assistants[assistant_id]
    )
    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.list_step_results = AsyncMock(return_value=[])
    flow_run_repo.claim_step_result = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(uuid4()),
                        "step_order": 1,
                        "assistant_id": str(first_assistant.id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                        "assistant_snapshot": first_snapshot,
                    },
                    {
                        "step_id": str(uuid4()),
                        "step_order": 2,
                        "assistant_id": str(second_assistant.id),
                        "input_source": "previous_step",
                        "output_mode": "http_post",
                        "output_config": {
                            "url": "https://example.test/delivery",
                            "auth": {"mode": "none"},
                        },
                        "assistant_snapshot": second_snapshot,
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock()
    insert_pending_delivery = AsyncMock()
    executor.webhook_delivery_repo = SimpleNamespace(
        insert_pending_delivery=insert_pending_delivery
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.ASSISTANT_SNAPSHOT_DRIFT.value,
    }
    flow_run_repo.claim_step_result.assert_not_awaited()
    flow_run_repo.create_or_get_attempt_started.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    insert_pending_delivery.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_cancels_as_flow_deleted_when_the_flow_is_gone_at_assistant_load(
    user,
):
    # The delete commits after the claim gate read the flow as active.
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    assistant = _default_snapshot_assistant(uuid4())
    snapshot = build_assistant_execution_snapshot(assistant=assistant)
    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(uuid4()),
                        "step_order": 1,
                        "assistant_id": str(assistant.id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                        "assistant_snapshot": snapshot,
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor.flow_repo.get = AsyncMock(side_effect=NotFoundException("Flow not found."))
    executor._execute_step = AsyncMock()

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "cancelled", "reason": "flow_deleted"}
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    terminalized = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminalized["target_status"] is FlowRunStatus.CANCELLED
    assert terminalized["source"] is FlowRunLifecycleSource.FLOW_DELETED
    assert terminalized["error"].code is FlowApiErrorCode.FLOW_DELETED


def _security_assistant(
    assistant_id: UUID, *, model_level: int | None = 3, prompt: str = ""
) -> SimpleNamespace:
    """``model_level`` None: the assistant has no model."""
    return SimpleNamespace(
        id=assistant_id,
        get_prompt_text=lambda: prompt,
        completion_model=None
        if model_level is None
        else SimpleNamespace(
            security_classification=SimpleNamespace(security_level=model_level)
        ),
        collections=[],
        websites=[],
        integration_knowledge_list=[],
        mcp_servers=[],
    )


def _security_space(
    *,
    space_id: UUID,
    assistants: list[SimpleNamespace],
    security_level: int,
) -> SimpleNamespace:
    assistants_by_id = {assistant.id: assistant for assistant in assistants}
    return SimpleNamespace(
        id=space_id,
        default_assistant=None,
        assistants=assistants,
        security_classification=SimpleNamespace(security_level=security_level),
        get_assistant=lambda assistant_id: assistants_by_id[assistant_id],
    )


def _stub_security_assistants(executor, space):
    async def load_assistant(assistant_id, state, *, snapshot=None):
        state.flow_space = space
        return space.get_assistant(assistant_id)

    executor._load_assistant = AsyncMock(side_effect=load_assistant)


def _security_step(
    *,
    step_order: int,
    assistant_id: UUID,
    input_source: str = "flow_input",
    input_bindings: dict[str, object] | None = None,
    output_mode: str = "pass_through",
    input_config: dict[str, object] | None = None,
    output_config: dict[str, object] | None = None,
) -> RuntimeStep:
    return RuntimeStep(
        step_id=uuid4(),
        step_order=step_order,
        assistant_id=assistant_id,
        user_description=f"Step {step_order}",
        input_source=input_source,
        input_bindings=input_bindings,
        input_config=input_config,
        output_mode=output_mode,
        output_config=output_config,
    )


async def _validate_security_steps(
    executor: FlowRunExecutor,
    state: RunExecutionState,
    steps: list[RuntimeStep],
    run: FlowRun,
) -> dict[int, int | None]:
    levels: dict[int, int | None] = {}
    for step in steps:
        levels[step.step_order] = await executor._validate_runtime_step_security(
            step=step,
            state=state,
            run=run,
            prior_output_levels_by_order=levels,
            tool_preflight=None,
        )
    return levels


@pytest.mark.asyncio
async def test_runtime_preflight_classifies_bound_steps_before_anything_completes(user):
    # Fresh run: nothing has completed yet, but step 2 binds step 1 whose
    # override classifies its output at 3; a level-1 model must be rejected.
    executor, _, _, _ = _build_executor(user)
    strong = _security_assistant(uuid4(), model_level=3)
    weak = _security_assistant(uuid4(), model_level=1)
    space = _security_space(
        space_id=uuid4(), assistants=[strong, weak], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=3,
    )
    bound = _security_step(
        step_order=2,
        assistant_id=weak.id,
        input_source="previous_step",
        input_bindings={"question": "Underlag: {{ step_1.output.text }}"},
    )

    with pytest.raises(BadRequestException) as exc_info:
        await executor._resolve_step_output_levels(
            steps=[first, bound],
            state=_empty_execution_state(),
            run=_levels_run(user),
            tool_preflight=None,
        )

    assert exc_info.value.code == "flow_step_security_classification_mismatch"


@pytest.mark.asyncio
async def test_runtime_preflight_asks_no_model_of_a_step_that_sends_the_run_result(
    user,
):
    # The step sends the run's deliverables and calls no model: its weak
    # assistant and the stale prompt and input left from an earlier mode are
    # not judged, and what it sends keeps the highest earlier level, here of
    # a step that is neither next to it nor delivered.
    executor, _, _, _ = _build_executor(user)
    strong = _security_assistant(uuid4(), model_level=3)
    weak = _security_assistant(
        uuid4(), model_level=1, prompt="{{ step_99.output.text }}"
    )
    space = _security_space(
        space_id=uuid4(), assistants=[strong, weak], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=3,
    )
    unclassified = _security_step(step_order=2, assistant_id=weak.id)
    sender = _security_step(
        step_order=3,
        assistant_id=weak.id,
        input_source="previous_step",
        input_bindings={"question": "{{ step_99.output.text }}"},
        output_mode="http_post",
        output_config={
            "url": "https://receiver.example.org/results",
            "auth": {"mode": "none"},
            "body": {"mode": "run_result"},
        },
    )

    levels = await executor._resolve_step_output_levels(
        steps=[first, unclassified, sender],
        state=_empty_execution_state(),
        run=_levels_run(user),
        tool_preflight=None,
    )

    assert levels == {1: 3, 2: 1, 3: 3}


@pytest.mark.asyncio
async def test_runtime_preflight_reads_prompt_references_when_underlag_is_literal(user):
    # The underlag reads no step, but the assistant prompt interpolates step 1:
    # the model still receives classified content.
    executor, _, _, _ = _build_executor(user)
    strong = _security_assistant(uuid4(), model_level=3)
    weak = _security_assistant(
        uuid4(), model_level=1, prompt="Bakgrund: {{ step_1.output.text }}"
    )
    space = _security_space(
        space_id=uuid4(), assistants=[strong, weak], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=3,
    )
    literal = _security_step(
        step_order=2,
        assistant_id=weak.id,
        input_source="all_previous_steps",
        input_bindings={"question": "Sammanfatta kort."},
    )

    with pytest.raises(BadRequestException) as exc_info:
        await executor._resolve_step_output_levels(
            steps=[first, literal],
            state=_empty_execution_state(),
            run=_levels_run(user),
            tool_preflight=None,
        )

    assert exc_info.value.code == "flow_step_security_classification_mismatch"


@pytest.mark.asyncio
async def test_runtime_preflight_ignores_prompts_of_deterministic_steps(user):
    # compose_text emits the resolved input and never sends the assistant
    # prompt to a model, so a prompt reference to a classified step is not
    # content the model receives.
    executor, _, _, _ = _build_executor(user)
    strong = _security_assistant(uuid4(), model_level=3)
    weak = _security_assistant(
        uuid4(), model_level=1, prompt="Bakgrund: {{ step_1.output.text }}"
    )
    space = _security_space(
        space_id=uuid4(), assistants=[strong, weak], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=3,
    )
    compose = _security_step(
        step_order=2,
        assistant_id=weak.id,
        input_source="previous_step",
        input_bindings={"question": "Fast text."},
        output_mode="compose_text",
    )

    levels = await executor._resolve_step_output_levels(
        steps=[first, compose],
        state=_empty_execution_state(),
        run=_levels_run(user),
        tool_preflight=None,
    )

    assert levels == {1: 3, 2: 1}


def _authored_http(**fields: object) -> dict[str, object]:
    return {"url": "https://example.org/hook", "auth": {"mode": "none"}, **fields}


_READ_STEP_1 = "{{ step_1.output.text }}"
_LITERAL_UNDERLAG = {"question": "Fast text."}


async def _preflight_levels(
    user,
    *,
    later: list[tuple[int, dict[str, object]]],
    first_level: int = 3,
) -> dict[int, int | None]:
    """Preflight a classified first step followed by steps of the given model level.

    Each later step reads step 1 only through the fields given for it (a
    template_fill binding, an http_post template, an http_get template); its
    input is a literal underlag, so no other channel carries step 1.
    """
    executor, _, _, _ = _build_executor(user)
    strong = _security_assistant(uuid4(), model_level=3)
    assistants = [_security_assistant(uuid4(), model_level=level) for level, _ in later]
    space = _security_space(
        space_id=uuid4(), assistants=[strong, *assistants], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=first_level,
    )
    rest = [
        replace(
            _security_step(
                step_order=order,
                assistant_id=assistant.id,
                input_source="previous_step",
                input_bindings=_LITERAL_UNDERLAG,
            ),
            **fields,
        )
        for order, (assistant, (_, fields)) in enumerate(
            zip(assistants, later), start=2
        )
    ]
    return await executor._resolve_step_output_levels(
        steps=[first, *rest],
        state=_empty_execution_state(),
        run=_levels_run(user),
        tool_preflight=None,
    )


_CHANNELS_READING_STEP_1: list[tuple[str, dict[str, object]]] = [
    (
        "http_post-url",
        {
            "output_mode": "http_post",
            "output_config": _authored_http(url=f"https://example.org/{_READ_STEP_1}"),
        },
    ),
    (
        "http_post-body",
        {
            "output_mode": "http_post",
            "output_config": _authored_http(
                body={"mode": "text_template", "template": _READ_STEP_1}
            ),
        },
    ),
    (
        "http_get-url",
        {
            "input_source": "http_get",
            "input_bindings": None,
            "input_config": _authored_http(url=f"https://example.org/{_READ_STEP_1}"),
        },
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [fields for _, fields in _CHANNELS_READING_STEP_1],
    ids=[name for name, _ in _CHANNELS_READING_STEP_1],
)
async def test_runtime_preflight_reads_config_templates_of_model_steps(user, fields):
    with pytest.raises(BadRequestException) as exc_info:
        await _preflight_levels(user, later=[(1, fields)])

    assert exc_info.value.code == "flow_step_security_classification_mismatch"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [fields for _, fields in _CHANNELS_READING_STEP_1],
    ids=[name for name, _ in _CHANNELS_READING_STEP_1],
)
async def test_runtime_preflight_lifts_the_step_that_templates_a_classified_step(
    user, fields
):
    levels = await _preflight_levels(user, later=[(3, fields)])

    assert levels == {1: 3, 2: 3}


@pytest.mark.asyncio
async def test_runtime_preflight_lifts_a_template_fill_that_binds_a_classified_step(
    user,
):
    # A deterministic step has no model to clear, yet what it renders carries
    # step 1's level: a later low model reading it is refused, an equal one is not.
    fill = {
        "output_mode": "template_fill",
        "output_config": {"bindings": {"beslut": _READ_STEP_1}},
    }
    reads_the_fill = {"input_bindings": {"question": "{{ step_2.output.text }}"}}

    assert await _preflight_levels(user, later=[(1, fill)]) == {1: 3, 2: 3}
    assert await _preflight_levels(user, later=[(1, fill), (3, reads_the_fill)]) == {
        1: 3,
        2: 3,
        3: 3,
    }
    with pytest.raises(BadRequestException) as exc_info:
        await _preflight_levels(user, later=[(1, fill), (1, reads_the_fill)])

    assert exc_info.value.code == "flow_step_security_classification_mismatch"


@pytest.mark.asyncio
async def test_runtime_preflight_refuses_a_template_fill_override_below_what_it_binds(
    user,
):
    fill = {
        "output_mode": "template_fill",
        "output_config": {"bindings": {"beslut": _READ_STEP_1}},
        "output_classification_override": 1,
    }

    with pytest.raises(BadRequestException) as exc_info:
        await _preflight_levels(user, later=[(1, fill)])

    assert exc_info.value.code == "flow_step_output_classification_write_down"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(
            {
                "output_mode": "template_fill",
                "output_config": {"bindings": {"namn": "{{ indata_text }}"}},
            },
            id="template_fill-binding-of-the-flow-input",
        ),
        pytest.param(
            {
                "output_mode": "http_post",
                "output_config": _authored_http(
                    url="https://example.org/{{ step_2.status }}"
                ),
            },
            id="http_post-template-of-the-step-itself",
        ),
        pytest.param(
            {
                "input_source": "http_get",
                "input_bindings": None,
                "input_config": _authored_http(url="https://example.org/lookup"),
            },
            id="http_get-without-a-template",
        ),
    ],
)
async def test_runtime_preflight_leaves_config_without_a_classified_read_alone(
    user, fields
):
    levels = await _preflight_levels(user, later=[(1, fields)])

    assert levels == {1: 3, 2: 1}


@pytest.mark.asyncio
async def test_runtime_step_security_reuses_flow_space_for_all_assistants(user):
    executor, _, _, _ = _build_executor(user)
    assistant_one = _default_snapshot_assistant(uuid4())
    assistant_two = _default_snapshot_assistant(uuid4())
    space = executor.space_repo.get_execution_space.return_value
    space.security_classification = SimpleNamespace(security_level=1)
    model = executor.space_repo.completion_model_repo.one.return_value
    model.security_classification = SimpleNamespace(security_level=3)
    state = _empty_execution_state()
    state.flow_id = uuid4()
    steps = [
        replace(
            _security_step(step_order=order, assistant_id=assistant.id),
            assistant_snapshot=build_assistant_execution_snapshot(assistant=assistant),
        )
        for order, assistant in enumerate(
            [assistant_one, assistant_two, assistant_one], start=1
        )
    ]

    levels = await _validate_security_steps(
        executor=executor, state=state, steps=steps, run=_levels_run(user)
    )

    assert levels == {1: 1, 2: 1, 3: 1}
    assert len(state.assistant_cache) == 2
    assert state.flow_space is space
    executor.space_repo.get_execution_space.assert_awaited_once()
    assert executor.space_repo.get_execution_assistant.await_count == 2


@pytest.mark.asyncio
async def test_a_preflight_refusal_names_its_step_on_the_failed_run(user):
    executor, _, _, _ = _build_executor(user)
    strong = _security_assistant(uuid4(), model_level=3)
    weak = _security_assistant(uuid4(), model_level=1)
    space = _security_space(
        space_id=uuid4(), assistants=[strong, weak], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=3,
    )
    second = _security_step(
        step_order=2, assistant_id=weak.id, input_source="previous_step"
    )

    with pytest.raises(BadRequestException) as exc_info:
        await executor._resolve_step_output_levels(
            steps=[first, second],
            state=_empty_execution_state(),
            run=_levels_run(user),
            tool_preflight=None,
        )

    context = exc_info.value.context
    assert context is not None
    assert context["step_id"] == str(second.step_id)
    assert context["cause"] == "reads"
    assert context["source_step_orders"] == [1]
    # The execution space carries no model list, so a run refusal claims none.
    assert "qualifying_model_ids" not in context
    run_error = executor._run_error_from_bad_request(
        exc_info.value,
        source=FlowRunLifecycleSource.INVALID_FLOW_DEFINITION,
        default_code=FlowApiErrorCode.DEFINITION_INVALID,
    )
    assert run_error.step_order == 2
    # The refusal codes are request-path codes: a run reports the definition
    # as invalid, as the guide says.
    assert run_error.code is FlowApiErrorCode.DEFINITION_INVALID


def test_the_executor_config_carries_the_tenants_security_switch():
    on = FlowRunExecutorConfig.from_settings(max_inline_text_bytes=1)
    off = FlowRunExecutorConfig.from_settings(
        max_inline_text_bytes=1, security_classification_enabled=False
    )

    assert on.security_classification_enabled is True
    assert off.security_classification_enabled is False


@pytest.mark.asyncio
async def test_a_preflight_while_classifications_are_off_classifies_nothing(user):
    executor, _, _, _ = _build_executor(user)
    executor.security_classification_enabled = False
    strong = _security_assistant(uuid4(), model_level=3)
    weak = _security_assistant(uuid4(), model_level=1)
    space = _security_space(
        space_id=uuid4(), assistants=[strong, weak], security_level=1
    )
    _stub_security_assistants(executor, space)
    first = replace(
        _security_step(step_order=1, assistant_id=strong.id),
        output_classification_override=3,
    )
    second = _security_step(
        step_order=2, assistant_id=weak.id, input_source="previous_step"
    )

    levels = await executor._resolve_step_output_levels(
        steps=[first, second],
        state=_empty_execution_state(),
        run=_levels_run(user),
        tool_preflight=None,
    )

    assert levels == {1: None, 2: None}


def _step_for_execute_step(*, step_order: int = 1) -> RuntimeStep:
    return RuntimeStep(
        step_id=uuid4(),
        step_order=step_order,
        assistant_id=uuid4(),
        user_description=None,
        input_source="flow_input",
        input_bindings=None,
        input_config=None,
        output_mode="pass_through",
        output_config=None,
        output_type="text",
        input_type="text",
    )


def test_derive_rag_retrieval_query_keeps_short_input_unchanged():
    derivation = derive_rag_retrieval_query(
        step=_step_for_execute_step(),
        input_text="hello",
    )

    assert derivation.query == "hello"
    assert derivation.to_metadata() == {
        "strategy": "input_text",
        "input_truncated": False,
        "query_length": 5,
    }


def test_derive_rag_retrieval_query_bounds_long_input_without_description():
    full_underlag = "Long transcript body. " * 5000

    derivation = derive_rag_retrieval_query(
        step=_step_for_execute_step(),
        input_text=full_underlag,
    )

    assert derivation.query == full_underlag[:RAG_RETRIEVAL_QUERY_CHAR_LIMIT]
    assert derivation.to_metadata() == {
        "strategy": "input_text",
        "input_truncated": True,
        "query_length": RAG_RETRIEVAL_QUERY_CHAR_LIMIT,
    }


def test_derive_rag_retrieval_query_combines_description_and_bounded_excerpt():
    step = replace(
        _step_for_execute_step(),
        user_description="Identify procurement risks.",
    )

    derivation = derive_rag_retrieval_query(
        step=step,
        input_text="Policy context. " * 5000,
    )

    assert derivation.query.startswith("Identify procurement risks.")
    assert "Policy context." in derivation.query
    assert len(derivation.query) == RAG_RETRIEVAL_QUERY_CHAR_LIMIT
    assert derivation.to_metadata() == {
        "strategy": "step_description_with_input_excerpt",
        "input_truncated": True,
        "query_length": RAG_RETRIEVAL_QUERY_CHAR_LIMIT,
    }


def test_derive_rag_retrieval_query_bounds_overlong_description():
    step = replace(
        _step_for_execute_step(),
        user_description="D" * (RAG_RETRIEVAL_QUERY_CHAR_LIMIT + 50),
    )

    derivation = derive_rag_retrieval_query(
        step=step,
        input_text="Policy context.",
    )

    assert derivation.query == "D" * RAG_RETRIEVAL_QUERY_CHAR_LIMIT
    assert derivation.to_metadata() == {
        "strategy": "step_description_only",
        "input_truncated": True,
        "query_length": RAG_RETRIEVAL_QUERY_CHAR_LIMIT,
    }


def _assistant_for_snapshot(
    *,
    assistant_id,
    model_id,
    prompt: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=assistant_id,
        origin=AssistantOrigin.FLOW_MANAGED,
        prompt=SimpleNamespace(text=prompt, user_id=None),
        get_prompt_text=lambda: prompt,
        completion_model=SimpleNamespace(
            id=model_id,
            name="gpt-5.4-nano",
            nickname="Nano",
            litellm_model_name="openai/gpt-5.4-nano",
            provider_id=UUID(int=2),
            provider_type="openai",
            get_model_route=lambda **_: "openai/gpt-5.4-nano",
            security_classification=None,
        ),
        completion_model_kwargs={"temperature": 0.2},
        collections=[],
        websites=[],
        integration_knowledge_list=[],
        mcp_servers=[],
        attachments=[],
        inline_file_text=False,
        user=None,
        name="Assistant",
        logging_enabled=False,
    )


@pytest.mark.asyncio
async def test_execute_step_records_flow_step_span(user, captured_flow_spans):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step(step_order=2)

    class _Handler:
        async def execute(self, **_kwargs):
            return _step_result(_minimal_step_execution_output())

    executor._build_step_handler = MagicMock(return_value=_Handler())

    result = await executor._execute_step(
        step=step,
        run=run,
        state=_empty_execution_state(),
        attempt_no=3,
    )

    assert result.output.full_text == "answer"
    span = captured_flow_spans.get_finished_spans()[0]
    assert span.name == flow_runtime_trace.FLOW_STEP_EXECUTE_SPAN_NAME
    assert set(span.attributes) <= flow_runtime_trace.FLOW_STEP_SPAN_ATTRIBUTE_KEYS
    assert span.attributes["flow.run.id"] == str(run.id)
    assert span.attributes["flow.run.trace_id"] == str(run.trace_id)
    assert span.attributes["flow.id"] == str(run.flow_id)
    assert span.attributes["flow.tenant.id"] == str(run.tenant_id)
    assert span.attributes["flow.step.id"] == str(step.step_id)
    assert span.attributes["flow.step.order"] == 2
    assert span.attributes["flow.step.attempt_no"] == 3
    assert span.attributes["flow.step.result.status"] == "completed"


@pytest.mark.asyncio
async def test_execute_step_shares_one_deadline_with_every_dependency(user):
    """Dependencies built during an attempt (also the per-item ones a mapped
    handler builds) carry the attempt's single budget, and the budget is
    released when the attempt ends."""
    executor, _, _, _ = _build_executor(user)
    executor._step_deadline_seconds = lambda step: 42.0
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    seen: list[object] = []

    class _Handler:
        async def execute(self, **kwargs):
            for _ in range(2):
                deps = executor._build_step_execution_runtime_deps(
                    step=step, run=run, attempt_no=kwargs["attempt_no"]
                )
                seen.append((deps.deadline, deps.llm_request_timeout_seconds))
            assert executor._active_step_deadline is not None
            return _step_result(_minimal_step_execution_output())

    executor._build_step_handler = MagicMock(return_value=_Handler())

    await executor._execute_step(
        step=step, run=run, state=_empty_execution_state(), attempt_no=1
    )

    assert len(seen) == 2
    assert seen[0][0] is seen[1][0]
    assert seen[0][0] is not None and seen[0][0].budget_seconds == 42.0
    assert seen[0][1] == 42.0
    assert executor._active_step_deadline is None


@pytest.mark.asyncio
async def test_step_timeout_above_the_organisation_maximum_fails_with_its_own_code(
    user,
):
    """A step budget above the organisation's maximum fails the step and the
    run with the catalogued code and the numbers, not the generic typed code."""
    executor, _, flow_run_repo, _ = _build_executor(user)
    executor._step_deadline_seconds = FlowRunExecutorConfig(
        max_inline_text_bytes=1024,
        runtime_policy=FlowRuntimePolicy(
            default_step_timeout_seconds=70,
            max_step_timeout_seconds=100,
            hard_ceiling_seconds=100,
            max_concurrent_runs=4,
            max_concurrent_runs_capacity=4,
        ),
    ).step_deadline_seconds
    flow_run_repo.finish_attempt = AsyncMock()
    executor._terminalize_run = AsyncMock()
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = replace(_step_for_execute_step(step_order=2), timeout_seconds=150)

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(
            step=step, run=run, state=_empty_execution_state(), attempt_no=1
        )

    claimed = _claimed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    )
    await executor._handle_typed_step_failure(
        run_id=run.id,
        tenant_id=run.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=exc_info.value,
        failed_input_payload=None,
        state=_empty_execution_state(),
    )

    code = "flow_step_timeout_exceeds_tenant_max"
    assert flow_run_repo.finish_attempt.await_args.kwargs["error_code"] == code
    assert executor._terminalize_run.await_args.kwargs["error"].code == code
    assert exc_info.value.context == {
        "step_order": 2,
        "timeout_seconds": 150,
        "max_step_timeout_seconds": 100,
    }


@pytest.mark.asyncio
async def test_execute_step_backstop_fails_typed_with_completed_call_evidence(
    user, monkeypatch
):
    """Work that cannot check the budget itself is stopped by the executor's
    backstop, fails with the typed step timeout, and keeps the evidence a
    mapped handler hung on the cancellation."""
    monkeypatch.setattr(
        step_deadline_module, "STEP_DEADLINE_BACKSTOP_GRACE_SECONDS", 0.0
    )
    executor, _, _, _ = _build_executor(user)
    executor._step_deadline_seconds = lambda step: 0.05
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step(step_order=3)

    class _Handler:
        async def execute(self, **_kwargs):
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError as exc:
                attach_failure_evidence(
                    exc, rag_metadata={"status": "partial", "calls": 1}
                )
                raise
            raise AssertionError("the backstop must cancel the handler")

    executor._build_step_handler = MagicMock(return_value=_Handler())

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(
            step=step, run=run, state=_empty_execution_state(), attempt_no=1
        )

    assert exc_info.value.code == "flow_step_timeout"
    assert "Step 3: execution budget of 0.05s exhausted during step execution" in str(
        exc_info.value
    )
    assert failure_evidence(exc_info.value).rag_metadata == {
        "status": "partial",
        "calls": 1,
    }
    assert executor._active_step_deadline is None


@pytest.mark.asyncio
async def test_execute_step_leaves_an_inner_timeout_alone_inside_the_grace(
    user, monkeypatch
):
    """Only the backstop's own expiry means the budget ran out: an inner
    wait that times out after the budget but before the backstop keeps its
    identity and its evidence."""
    clock = {"now": 0.0}
    monkeypatch.setattr(step_deadline_module, "_now", lambda: clock["now"])
    monkeypatch.setattr(
        step_deadline_module, "STEP_DEADLINE_BACKSTOP_GRACE_SECONDS", 30.0
    )
    executor, _, _, _ = _build_executor(user)
    executor._step_deadline_seconds = lambda step: 1.0
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()

    class _Handler:
        async def execute(self, **_kwargs):
            clock["now"] = 5.0  # past the budget, inside the backstop grace
            inner = TimeoutError("some inner wait")
            attach_failure_evidence(inner, rag_metadata={"status": "retrieved"})
            raise inner

    executor._build_step_handler = MagicMock(return_value=_Handler())

    with pytest.raises(TimeoutError, match="some inner wait") as exc_info:
        await executor._execute_step(
            step=step, run=run, state=_empty_execution_state(), attempt_no=1
        )

    assert failure_evidence(exc_info.value).rag_metadata == {"status": "retrieved"}


@pytest.mark.asyncio
async def test_execute_step_backstop_message_reads_the_scope_before_it_closes(
    user, monkeypatch
):
    """Progress and in-flight facts recorded by the phases reach the backstop's
    message: the scope is still published when the timeout is converted."""
    monkeypatch.setattr(
        step_deadline_module, "STEP_DEADLINE_BACKSTOP_GRACE_SECONDS", 0.0
    )
    executor, _, _, _ = _build_executor(user)
    executor._step_deadline_seconds = lambda step: 0.05
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()

    class _Handler:
        async def execute(self, **_kwargs):
            step_deadline_module.record_step_progress("2 of 5 items completed")
            step_deadline_module.mark_provider_request_in_flight(True)
            await asyncio.sleep(5)

    executor._build_step_handler = MagicMock(return_value=_Handler())

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(
            step=step, run=run, state=_empty_execution_state(), attempt_no=1
        )

    message = str(exc_info.value)
    assert "2 of 5 items completed" in message
    assert "may still complete" in message


@pytest.mark.asyncio
async def test_execute_step_refuses_a_result_that_completed_after_the_budget(
    user, monkeypatch
):
    """The backstop grace exists so a provider wait can report first; a
    result that arrives inside it, after the budget, is not a completed step."""
    monkeypatch.setattr(
        step_deadline_module, "STEP_DEADLINE_BACKSTOP_GRACE_SECONDS", 2.0
    )
    executor, _, _, _ = _build_executor(user)
    executor._step_deadline_seconds = lambda step: 0.05
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step(step_order=2)

    class _Handler:
        async def execute(self, **_kwargs):
            await asyncio.sleep(0.15)
            return _step_result(
                replace(
                    _minimal_step_execution_output(),
                    rag_metadata={"status": "retrieved", "chunk_count": 3},
                )
            )

    executor._build_step_handler = MagicMock(return_value=_Handler())

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(
            step=step, run=run, state=_empty_execution_state(), attempt_no=1
        )

    assert exc_info.value.code == "flow_step_timeout"
    assert "during finalization" in str(exc_info.value)
    # What the late result retrieved is still the failed attempt's evidence.
    assert failure_evidence(exc_info.value).rag_metadata == {
        "status": "retrieved",
        "chunk_count": 3,
    }


@pytest.mark.asyncio
async def test_execute_step_marks_flow_step_span_failed(user, captured_flow_spans):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()

    class _Handler:
        async def execute(self, **_kwargs):
            raise RuntimeError("provider failed")

    executor._build_step_handler = MagicMock(return_value=_Handler())

    with pytest.raises(RuntimeError, match="provider failed"):
        await executor._execute_step(
            step=step,
            run=run,
            state=_empty_execution_state(),
            attempt_no=1,
        )

    span = captured_flow_spans.get_finished_spans()[0]
    assert span.name == flow_runtime_trace.FLOW_STEP_EXECUTE_SPAN_NAME
    assert span.attributes["flow.step.result.status"] == "failed"
    assert span.status.status_code.name == "ERROR"


@pytest.mark.asyncio
async def test_execute_rejects_stale_snapshot_before_step_claim_or_assistant_load(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    snapshot = build_assistant_execution_snapshot(
        assistant=_default_snapshot_assistant(assistant_id)
    )
    assert snapshot is not None
    snapshot["instructions"] = "Altered after publication."
    flow_run_repo.get = AsyncMock(return_value=running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.list_step_results = AsyncMock()
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._load_assistant = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "schema_version": FLOW_DEFINITION_SCHEMA_VERSION,
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                        "assistant_snapshot": snapshot,
                    }
                ],
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "failed", "error": "flow_definition_steps_invalid"}
    flow_run_repo.list_step_results.assert_not_awaited()
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._load_assistant.assert_not_awaited()


@pytest.mark.asyncio
async def test_validate_assistant_snapshots_accepts_matching_execution_surface(user):
    executor, _, _, _ = _build_executor(user)
    assistant_id = uuid4()
    model_id = uuid4()
    assistant = _assistant_for_snapshot(
        assistant_id=assistant_id,
        model_id=model_id,
        prompt="Summarize the case.",
    )
    snapshot = build_assistant_execution_snapshot(
        assistant=assistant,
    )
    assert snapshot is not None
    step = replace(
        _step_for_execute_step(),
        assistant_id=assistant_id,
        assistant_snapshot=snapshot,
    )
    state = _empty_execution_state()
    executor._load_assistant = AsyncMock(return_value=assistant)

    await executor._validate_assistant_snapshots(
        steps=[step],
        state=state,
        run_id=uuid4(),
    )

    executor._load_assistant.assert_awaited_once_with(
        assistant_id, state, snapshot=snapshot
    )


@pytest.mark.asyncio
async def test_validate_assistant_snapshots_requires_schema_versioned_snapshots(user):
    executor, _, _, _ = _build_executor(user)
    executor._load_assistant = AsyncMock()

    with pytest.raises(BadRequestException, match="snapshot is missing"):
        await executor._validate_assistant_snapshots(
            steps=[_step_for_execute_step()],
            state=_empty_execution_state(),
            run_id=uuid4(),
        )

    executor._load_assistant.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_step_records_attempt_start_before_llm_dispatch(user):
    executor, _, flow_run_repo, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    state = _empty_execution_state()
    assistant = _assistant_for_execute_step(has_knowledge=False)
    assistant.get_prompt_text.return_value = "Prompt"

    async def _get_response(**kwargs):
        flow_run_repo.activate_step_attempt.assert_awaited_once()
        executor._commit.assert_awaited_once()
        persisted_input = flow_run_repo.activate_step_attempt.await_args.kwargs[
            "attempt_input"
        ]
        assert persisted_input.execution_inputs is not None
        assert persisted_input.execution_inputs[0].question == kwargs["question"]
        assert (
            persisted_input.execution_inputs[0].effective_prompt
            == kwargs["prompt_override"]
        )
        assert (
            persisted_input.execution_inputs[0].assistant_context_version
            == kwargs["version"]
        )
        assert persisted_input.completion_configuration is not None
        persisted_parameters = (
            persisted_input.completion_configuration.preferred_model_parameters
        )
        for key, value in kwargs["model_kwargs"].model_dump(exclude_none=False).items():
            assert persisted_parameters[key] == value
        assert kwargs["provider_call_observer"].resolved_input_edge_indexes == (0,)
        return SimpleNamespace(completion="answer", total_token_count=42)

    assistant.get_response = AsyncMock(side_effect=_get_response)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello",
            source_text="hello",
            input_source="flow_input",
            edges=(
                build_resolved_input_edge(
                    binding_ref="input",
                    source=FlowResolvedInputFlowInputSource(
                        kind="flow_input",
                        selector=FlowResolvedInputJsonPath(
                            kind="json_path", path=("text",)
                        ),
                    ),
                    selected_value="hello",
                ),
            ),
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()

    await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    record_kwargs = flow_run_repo.activate_step_attempt.await_args.kwargs
    attempt_input = record_kwargs["attempt_input"]
    assert attempt_input is not None
    attempt_start = attempt_input.start
    assert attempt_start is not None
    assert attempt_start.requested_model == "gpt-4o-mini"
    assert attempt_start.provider == "openai"
    assert (
        attempt_start.resolved_timeout_seconds
        == executor.runtime_policy.default_step_timeout_seconds
    )
    assert attempt_start.input_text_length == 5
    # The provider reports the input's real token count; the start counts none.
    assert attempt_start.input_tokens_estimate is None
    assert attempt_input.resolved_input is not None
    assert attempt_input.resolved_input["text"] == "hello"
    assert attempt_input.execution_inputs is not None
    assert len(attempt_input.execution_inputs) == 1
    assert len(attempt_input.execution_inputs[0].effective_prompt) >= 5
    assert record_kwargs["resolved_input_edges"].edges[0].binding_ref == "input"
    assert state.attempt_start_by_step[step.step_id] == attempt_start
    assert state.activated_attempts == {(step.step_id, 1)}

    with pytest.raises(FlowRuntimeInvariantError, match="activated more than once"):
        await executor._activate_step_attempt(
            run=run,
            step=step,
            state=state,
            attempt_no=1,
            resolved_input_edges=FlowResolvedInputEdges(schema_version=1, edges=()),
            attempt_start=None,
        )
    flow_run_repo.activate_step_attempt.assert_awaited_once()


@pytest.mark.asyncio
async def test_assistant_prompt_file_backed_reference_persists_typed_failure_without_provider_io(
    user,
):
    executor, _, flow_run_repo, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step(step_order=2)
    prior = _completed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_order=1,
        text="preview",
    ).model_copy(
        update={
            "output_payload_json": {
                "text": "preview",
                "text_overflow": {
                    "generated_file_ids": [str(uuid4())],
                    "inline_text_bytes": 7,
                    "full_text_bytes": 20,
                },
            }
        }
    )
    state = _empty_execution_state()
    state.completed_by_order[1] = prior
    state.prior_results.append(prior)
    assistant = _assistant_for_execute_step(has_knowledge=False)
    assistant.get_prompt_text.return_value = "Use {{ step_1.output.text }}"
    snapshot = build_assistant_execution_snapshot(
        assistant=_default_snapshot_assistant(step.assistant_id)
    )
    step = replace(step, assistant_snapshot=snapshot)
    state.assistant_cache[assistant_cache_key(step.assistant_id, snapshot)] = assistant
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="current input",
            source_text="current input",
            input_source="flow_input",
        )
    )

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(
            step=step,
            run=run,
            state=state,
            attempt_no=1,
        )

    assert exc_info.value.code == FlowApiErrorCode.TYPED_IO_INPUT_TOO_LARGE.value
    assistant.get_response.assert_not_awaited()

    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._rollback = AsyncMock()
    executor._terminalize_run = AsyncMock()
    claimed = _claimed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    ).model_copy(update={"step_order": step.step_order})

    await executor._handle_typed_step_failure(
        run_id=run.id,
        tenant_id=run.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=exc_info.value,
        failed_input_payload=None,
        state=state,
    )

    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    assert finish_kwargs["status"] == FlowStepAttemptStatus.FAILED
    assert (
        finish_kwargs["error_code"] == FlowApiErrorCode.TYPED_IO_INPUT_TOO_LARGE.value
    )
    assert finish_kwargs["requested_model"] == "gpt-4o-mini"
    assert finish_kwargs["provider"] == "openai"
    for response_field in (
        "response_model",
        "finish_reason",
        "provider_response_id",
        "num_tokens_input",
        "num_tokens_output",
    ):
        assert finish_kwargs.get(response_field) is None
    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.status == FlowStepResultStatus.FAILED
    assert saved_result.error_code == FlowApiErrorCode.TYPED_IO_INPUT_TOO_LARGE.value


@pytest.mark.asyncio
async def test_execute_step_uses_rag_chunks_when_knowledge_present(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello", source_text="hello", input_source="flow_input"
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    source_id = uuid4()
    chunks = [
        retrieved_info_blob_chunk(
            info_blob_id=source_id,
            info_blob_title="Finance update",
            chunk_no=1,
            score=0.91,
            text="Sundsvalls kommun redovisar ett positivt resultat för 2025.",
        ),
        retrieved_info_blob_chunk(
            info_blob_id=source_id,
            info_blob_title="Finance update",
            chunk_no=2,
            score=0.77,
            text="I november låg prognosen på lägre nivå men utfallet förbättrades.",
        ),
    ]
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock(
        return_value=SimpleNamespace(chunks=chunks, no_duplicate_chunks=[chunks[0]])
    )

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    executor.references_service.get_references.assert_awaited_once()
    rag_kwargs = executor.references_service.get_references.await_args.kwargs
    assert rag_kwargs["question"] == "hello"
    assert rag_kwargs["version"] == 1
    assert rag_kwargs["include_info_blobs"] is False
    assert assistant.get_response.await_args.kwargs["info_blob_chunks"] == chunks
    assert output.rag_metadata is not None
    assert output.rag_metadata["query_derivation"] == {
        "strategy": "input_text",
        "input_truncated": False,
        "query_length": 5,
    }
    assert output.rag_metadata["status"] == "success"
    assert output.rag_metadata["chunks_retrieved"] == 2
    assert output.rag_metadata["raw_chunks_count"] == 2
    assert output.rag_metadata["deduped_chunks_count"] == 1
    assert output.rag_metadata["attempted"] is True
    assert output.rag_metadata["retrieval_duration_ms"] is not None
    assert output.rag_metadata["retrieval_error_type"] is None
    assert output.rag_metadata["sources_with_recorded_passages"] == 1
    assert output.rag_metadata["passages_recorded"] == 2
    assert output.rag_metadata["passages_truncated"] == 0
    assert len(output.rag_metadata["references"]) == 1
    reference = output.rag_metadata["references"][0]
    assert reference["id"] == str(source_id)
    assert reference["matched_chunk_count"] == 2
    assert reference["recorded_passage_count"] == 2
    assert reference["best_score"] == pytest.approx(0.91)
    assert [passage["text"] for passage in reference["passages"]] == [
        chunk.text for chunk in chunks
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retrieval_policy",
    [None, FlowStepRetrievalPolicy(version=1, mode="fail_closed")],
)
async def test_execute_step_derives_bounded_rag_query_from_step_description(
    user,
    retrieval_policy: FlowStepRetrievalPolicy | None,
):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = replace(
        _step_for_execute_step(),
        user_description="Identify procurement risks and cite policy context.",
        retrieval_policy=retrieval_policy,
    )
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    full_underlag = "Introductory procurement record. " + (
        "Long supporting material that should stay in the LLM prompt only. " * 4000
    )
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text=full_underlag,
            source_text=full_underlag,
            input_source="flow_input",
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    source_id = uuid4()
    chunk = SimpleNamespace(
        info_blob_id=source_id,
        info_blob_title="Procurement policy",
        chunk_no=1,
        score=0.83,
        text="Procurement policy chunk.",
    )
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock(
        return_value=SimpleNamespace(chunks=[chunk], no_duplicate_chunks=[chunk])
    )

    if retrieval_policy is not None:
        with pytest.raises(TypedIOValidationException) as exc_info:
            await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
        assistant.get_response.assert_not_awaited()
        assert "query_truncated" in str(exc_info.value)
        assert "this completion call" in str(exc_info.value)
        failed_payload = exc_info.value.input_payload_json
        assert isinstance(failed_payload, dict)
        assert failed_payload["rag"]["status"] == "success"
        assert {item["code"] for item in failed_payload["diagnostics"]} >= {
            "rag_retrieval_query_truncated",
            "rag_retrieval_fail_closed",
        }
        return

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    rag_kwargs = executor.references_service.get_references.await_args.kwargs
    query = rag_kwargs["question"]
    assert "Identify procurement risks and cite policy context." in query
    assert query != full_underlag
    assert len(query) <= 2048
    assert len(query) < len(full_underlag)
    assert assistant.get_response.await_args.kwargs["question"] == full_underlag
    assert output.rag_metadata is not None
    assert output.rag_metadata["query_derivation"] == {
        "strategy": "step_description_with_input_excerpt",
        "input_truncated": True,
        "query_length": len(query),
    }
    assert output.rag_metadata["status"] == "success"
    assert [
        diagnostic.code
        for diagnostic in output.diagnostics
        if diagnostic.code.startswith("rag_retrieval_")
    ] == ["rag_retrieval_query_truncated"]


@pytest.mark.asyncio
async def test_execute_step_derives_bounded_rag_query_from_long_input_without_description(
    user,
):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    full_underlag = "Long transcript body. " * 5000
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text=full_underlag,
            source_text=full_underlag,
            input_source="flow_input",
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock(
        return_value=SimpleNamespace(chunks=[], no_duplicate_chunks=[])
    )

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    query = executor.references_service.get_references.await_args.kwargs["question"]
    assert query == full_underlag[:2048]
    assert assistant.get_response.await_args.kwargs["question"] == full_underlag
    assert output.rag_metadata is not None
    assert output.rag_metadata["query_derivation"] == {
        "strategy": "input_text",
        "input_truncated": True,
        "query_length": 2048,
    }
    assert any(
        diagnostic.code == "rag_retrieval_query_truncated"
        for diagnostic in output.diagnostics
    )
    assert any(
        diagnostic.code == "rag_retrieval_no_chunks"
        for diagnostic in output.diagnostics
    )
    assert output.rag_metadata["status"] == "no_chunks"


@pytest.mark.asyncio
async def test_execute_step_zero_chunks_explicit_best_effort_calls_provider_without_context(
    user,
):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = replace(
        _step_for_execute_step(),
        retrieval_policy=FlowStepRetrievalPolicy(version=1, mode="best_effort"),
    )
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello", source_text="hello", input_source="flow_input"
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock(
        return_value=SimpleNamespace(chunks=[], no_duplicate_chunks=[])
    )

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    assistant.get_response.assert_awaited_once()
    assert assistant.get_response.await_args.kwargs["info_blob_chunks"] == []
    assert output.rag_metadata is not None
    assert output.rag_metadata["status"] == "no_chunks"
    assert output.rag_metadata["retrieval_policy"] == {
        "version": 1,
        "mode": "best_effort",
    }
    assert any(item.code == "rag_retrieval_no_chunks" for item in output.diagnostics)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("retrieval_outcome", "expected_status", "expected_diagnostic"),
    [
        ("no_chunks", "no_chunks", "rag_retrieval_no_chunks"),
        ("timeout", "timeout", "rag_retrieval_timeout"),
        ("error", "error", "rag_retrieval_failed"),
        ("no_service", "skipped_no_service", None),
        ("no_knowledge", "skipped_no_knowledge", None),
        ("no_input", "skipped_no_input", None),
    ],
)
@pytest.mark.parametrize("output_mode", ["pass_through", "http_post"])
async def test_execute_step_fail_closed_retrieval_outcomes_fail_before_provider_io(
    user,
    retrieval_outcome: str,
    expected_status: str,
    expected_diagnostic: str | None,
    output_mode: str,
):
    executor, _, flow_run_repo, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = replace(
        _step_for_execute_step(),
        output_mode=output_mode,
        retrieval_policy=FlowStepRetrievalPolicy(version=1, mode="fail_closed"),
    )
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(
        has_knowledge=retrieval_outcome != "no_knowledge"
    )
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="" if retrieval_outcome == "no_input" else "hello",
            source_text="hello",
            input_source="flow_input",
        )
    )
    executor.references_service = (
        None if retrieval_outcome == "no_service" else AsyncMock()
    )
    executor.webhook_delivery_repo.insert_pending_delivery = AsyncMock()
    if retrieval_outcome == "no_chunks":
        assert executor.references_service is not None
        executor.references_service.get_references = AsyncMock(
            return_value=SimpleNamespace(chunks=[], no_duplicate_chunks=[])
        )
    elif retrieval_outcome == "timeout":
        assert executor.references_service is not None
        executor.references_service.get_references = AsyncMock(
            side_effect=asyncio.TimeoutError()
        )
    elif retrieval_outcome == "error":
        assert executor.references_service is not None
        executor.references_service.get_references = AsyncMock(
            side_effect=RuntimeError("retrieval unavailable")
        )

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    activated_input = flow_run_repo.activate_step_attempt.await_args.kwargs[
        "attempt_input"
    ]
    assert activated_input.resolved_input is not None
    assert activated_input.resolved_input["text"] == (
        "" if retrieval_outcome == "no_input" else "hello"
    )
    assert activated_input.execution_inputs is not None
    assert activated_input.execution_inputs[0].question == (
        "" if retrieval_outcome == "no_input" else "hello"
    )

    assistant.get_response.assert_not_awaited()
    executor.webhook_delivery_repo.insert_pending_delivery.assert_not_awaited()
    assert exc_info.value.code == "typed_io_validation_failed"
    failed_payload = exc_info.value.input_payload_json
    assert isinstance(failed_payload, dict)
    assert failed_payload["rag"]["status"] == expected_status
    if expected_diagnostic is not None:
        assert expected_diagnostic in {
            item["code"] for item in failed_payload["diagnostics"]
        }
    assert "rag_retrieval_fail_closed" in {
        item["code"] for item in failed_payload["diagnostics"]
    }
    assert "this completion call" in str(exc_info.value)

    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.save_step_result = AsyncMock()
    executor._rollback = AsyncMock()
    executor._terminalize_run = AsyncMock()
    executor._commit = AsyncMock()
    claimed = _claimed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_id=step.step_id,
        assistant_id=step.assistant_id,
    ).model_copy(update={"step_order": step.step_order})

    await executor._handle_typed_step_failure(
        run_id=run.id,
        tenant_id=run.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        typed_exc=exc_info.value,
        failed_input_payload=failed_payload,
        state=state,
    )

    saved_result = flow_run_repo.save_step_result.await_args.args[1]
    assert saved_result.status == FlowStepResultStatus.FAILED
    assert saved_result.input_payload_json["rag"]["status"] == expected_status
    assert "rag_retrieval_fail_closed" in {
        item["code"] for item in saved_result.input_payload_json["diagnostics"]
    }
    finish_kwargs = flow_run_repo.finish_attempt.await_args.kwargs
    terminal_input = finish_kwargs["attempt_input"]
    assert terminal_input.start == state.attempt_start_by_step[step.step_id]
    assert terminal_input.resolved_input is None
    assert finish_kwargs["provenance_json"]["rag"]


@pytest.mark.asyncio
async def test_execute_step_skips_rag_when_assistant_has_no_knowledge(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=False)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello", source_text="hello", input_source="flow_input"
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock()

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    executor.references_service.get_references.assert_not_awaited()
    assert assistant.get_response.await_args.kwargs["info_blob_chunks"] == []
    assert output.rag_metadata is not None
    assert output.rag_metadata["status"] == "skipped_no_knowledge"
    assert output.rag_metadata["attempted"] is False


@pytest.mark.asyncio
async def test_execute_step_rag_timeout_appends_diagnostic_and_continues(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello", source_text="hello", input_source="flow_input"
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock(
        side_effect=asyncio.TimeoutError()
    )

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    assert assistant.get_response.await_args.kwargs["info_blob_chunks"] == []
    assert output.rag_metadata is not None
    assert output.rag_metadata["status"] == "timeout"
    assert output.rag_metadata["error_code"] == "rag_retrieval_timeout"
    assert output.rag_metadata["retrieval_error_type"] == "TimeoutError"
    assert any(d.code == "rag_retrieval_timeout" for d in output.diagnostics)


@pytest.mark.asyncio
async def test_execute_step_rag_failure_appends_diagnostic_and_continues(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = _step_for_execute_step()
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello", source_text="hello", input_source="flow_input"
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock(
        side_effect=RuntimeError("boom")
    )

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    assert assistant.get_response.await_args.kwargs["info_blob_chunks"] == []
    assert output.rag_metadata is not None
    assert output.rag_metadata["status"] == "error"
    assert output.rag_metadata["error_code"] == "rag_retrieval_failed"
    assert output.rag_metadata["retrieval_error_type"] == "RuntimeError"
    assert any(d.code == "rag_retrieval_failed" for d in output.diagnostics)


@pytest.mark.asyncio
async def test_execute_step_skips_rag_when_input_is_whitespace(user):
    executor, _, _, _ = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    step = replace(
        _step_for_execute_step(),
        user_description="Use policy knowledge to classify the input.",
    )
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor._load_assistant = AsyncMock(return_value=assistant)
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="   ", source_text="   ", input_source="flow_input"
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.references_service = AsyncMock()
    executor.references_service.get_references = AsyncMock()

    output = (
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    ).output

    executor.references_service.get_references.assert_not_awaited()
    assert output.rag_metadata is not None
    assert output.rag_metadata["query_derivation"] == {
        "strategy": "empty_input",
        "input_truncated": False,
        "query_length": 0,
    }
    assert output.rag_metadata["status"] == "skipped_no_input"
    assert output.rag_metadata["attempted"] is False


@pytest.mark.asyncio
async def test_retrieve_rag_chunks_records_a_full_production_retrieval_for_one_source(
    user,
):
    # Version-1 retrieval returns at most 30 chunks in total. When they all
    # come from one source, the default policy must record every one — the
    # old default of 5 dropped 25 of them from the run knowledge viewer.
    executor, _, _, _ = _build_executor(user)
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor.references_service = AsyncMock()

    source_id = uuid4()
    chunks = [
        retrieved_info_blob_chunk(
            info_blob_id=source_id,
            info_blob_title="Source 0",
            chunk_no=chunk_index + 1,
            score=1.0 - (chunk_index * 0.01),
            text=f"Chunk {chunk_index} from source 0 " * 8,
        )
        for chunk_index in range(30)
    ]
    executor.references_service.get_references = AsyncMock(
        return_value=SimpleNamespace(chunks=chunks, no_duplicate_chunks=chunks[:1])
    )

    _, metadata, diagnostics = await executor._retrieve_rag_chunks(
        assistant=assistant,
        question="what happened?",
        run_id=uuid4(),
        step_order=1,
    )

    assert diagnostics == []
    assert metadata["status"] == "success"
    assert metadata["passages_recorded"] == 30
    assert len(metadata["references"]) == 1
    assert len(metadata["references"][0]["passages"]) == 30
    assert metadata["references"][0]["matched_chunk_count"] == 30


@pytest.mark.asyncio
async def test_retrieve_rag_chunks_lists_every_source_and_bounds_passage_detail(
    user,
):
    executor, _, _, _ = _build_executor(user)
    assistant = _assistant_for_execute_step(has_knowledge=True)
    executor.references_service = AsyncMock()

    chunks = []
    for source_index in range(27):
        source_id = uuid4()
        for chunk_index in range(7):
            chunks.append(
                retrieved_info_blob_chunk(
                    info_blob_id=source_id,
                    info_blob_title=f"Source {source_index}",
                    chunk_no=chunk_index + 1,
                    score=1.0 - (chunk_index * 0.01),
                    text=f"Chunk {chunk_index} from source {source_index} " * 8,
                )
            )

    executor.references_service.get_references = AsyncMock(
        return_value=SimpleNamespace(chunks=chunks, no_duplicate_chunks=chunks[:27])
    )

    _, metadata, diagnostics = await executor._retrieve_rag_chunks(
        assistant=assistant,
        question="what happened?",
        run_id=uuid4(),
        step_order=1,
    )

    assert diagnostics == []
    assert metadata["status"] == "success"
    assert metadata["unique_sources"] == 27
    assert len(metadata["references"]) == 27
    assert metadata["sources_with_recorded_passages"] == 25
    # This synthetic fixture (27 sources x 7 chunks) exceeds any real
    # version-1 retrieval to exercise the source-count cap: 25 recorded
    # sources x 7 passages each = 175.
    assert metadata["passages_recorded"] == 175
    assert metadata["raw_chunks_count"] == len(chunks)
    assert metadata["deduped_chunks_count"] == 27
    # The default policy records up to 30 passages per source, matching
    # version-1 retrieval's 30-chunk total.
    assert all(len(reference["passages"]) <= 30 for reference in metadata["references"])
    assert all(
        reference["matched_chunk_count"] == 7 for reference in metadata["references"]
    )
    assert [
        reference["recorded_passage_count"] for reference in metadata["references"][25:]
    ] == [0, 0]


# --- Prior results bootstrap ---


@pytest.mark.asyncio
async def test_prior_results_bootstrap_once(user):
    """The run's step results are read in full once, at bootstrap; the run
    itself once per step, before its claim."""
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id_1, step_id_2 = uuid4(), uuid4()
    assistant_id = uuid4()

    claimed_1 = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id_1,
        assistant_id=assistant_id,
    )
    claimed_2 = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id_2,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(side_effect=[claimed_1, claimed_2])
    flow_run_repo.finish_attempt = AsyncMock()
    # Bootstrap reads a fresh run; finalization finds both steps completed.
    completed_1 = claimed_1.model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "out1"},
        },
        deep=True,
    )
    completed_2 = claimed_2.model_copy(
        update={
            "step_order": 2,
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "out2"},
        },
        deep=True,
    )
    flow_run_repo.list_step_results = AsyncMock(return_value=[])
    _stub_final_reads(flow_run_repo, completed_1, completed_2)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id_1),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    },
                    {
                        "step_id": str(step_id_2),
                        "step_order": 2,
                        "assistant_id": str(assistant_id),
                        "input_source": "previous_step",
                        "output_mode": "pass_through",
                    },
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="result",
                persisted_text="result",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=11,
                effective_prompt="prompt",
                model_parameters_json={"temperature": 0.2},
            )
        )
    )

    await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    # Full step results: the bootstrap only. Finalization reads the statuses
    # and the last completed output.
    assert flow_run_repo.list_step_results.call_count == 1
    flow_run_repo.list_step_result_annotations.assert_awaited_once()
    flow_run_repo.read_last_completed_output_payload.assert_awaited_once()
    terminal_kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminal_kwargs["output_payload_json"] == {"text": "out2"}
    # The run: once when execution starts and once per step before its claim.
    # A successful step does not read it again before its write, whose
    # active-run guard and ownership lock decide whether the run still takes it.
    assert flow_run_repo.get.await_count == 1 + 2


@pytest.mark.asyncio
async def test_execute_terminalizes_checksum_drift_before_step_claim(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    step_id = uuid4()
    assistant_id = uuid4()

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.list_step_results = AsyncMock()
    flow_run_repo.claim_step_result = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=canonical_json_hash({"steps": []}),
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.DEFINITION_CHECKSUM_MISMATCH.value,
    }
    flow_run_repo.list_step_results.assert_not_awaited()
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_terminalizes_wrong_flow_snapshot_before_step_claim(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.list_step_results = AsyncMock()
    flow_run_repo.claim_step_result = AsyncMock()
    executor._execute_step = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "flow_id": str(uuid4()),
                "steps": [
                    {
                        "step_id": str(uuid4()),
                        "step_order": 1,
                        "assistant_id": str(uuid4()),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ],
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.DEFINITION_FLOW_ID_INVALID.value,
    }
    flow_run_repo.list_step_results.assert_not_awaited()
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor._execute_step.assert_not_awaited()
    run_error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
        "error"
    ]
    assert run_error.code is FlowApiErrorCode.DEFINITION_FLOW_ID_INVALID
    assert run_error.source is FlowRunLifecycleSource.INVALID_FLOW_DEFINITION


@pytest.mark.asyncio
async def test_execute_fails_before_claim_when_schema_versioned_snapshot_missing(user):
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    step_id = uuid4()
    assistant_id = uuid4()

    flow_run_repo.get = AsyncMock(
        return_value=queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    )
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.list_step_results = AsyncMock(return_value=[])
    flow_run_repo.claim_step_result = AsyncMock()
    executor._load_assistant = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "schema_version": 1,
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ],
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.ASSISTANT_SNAPSHOT_REPUBLISH_REQUIRED.value,
    }
    executor._load_assistant.assert_not_awaited()
    flow_run_repo.claim_step_result.assert_not_awaited()
    executor.flow_run_terminalizer.terminalize_run.assert_awaited_once()


# --- File cache ---


@pytest.mark.asyncio
async def test_file_cache_hit(user):
    executor, _, _, _ = _build_executor(user)
    step_id = uuid4()
    file_id = uuid4()
    fake_file = SimpleNamespace(
        id=file_id,
        text="doc text",
        checksum=f"checksum-{file_id}",
        size=8,
    )
    executor.file_service.get_files_by_ids.return_value = [fake_file]

    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )

    run = _run(status=FlowRunStatus.RUNNING, user=user)
    run = run.model_copy(
        update={
            "input_payload_json": {
                "text": "x",
            }
        }
    )
    step = RuntimeStep(
        step_id=step_id,
        step_order=1,
        assistant_id=uuid4(),
        user_description=None,
        input_source="flow_input",
        input_bindings=None,
        input_config={"runtime_input": True},
        output_mode="pass_through",
        output_config=None,
        input_type="document",
    )
    context = executor.variable_resolver.build_context(run.input_payload_json, [])

    await executor._resolve_step_input(
        step=step,
        context=context,
        run=run,
        prior_results=[],
        state=state,
        requested_file_ids=[file_id],
    )
    await executor._resolve_step_input(
        step=step,
        context=context,
        run=run,
        prior_results=[],
        state=state,
        requested_file_ids=[file_id],
    )

    assert executor.file_service.get_files_by_ids.await_count == 1


def _make_audit_service():
    audit_service = AsyncMock()
    audit_service.log_async = AsyncMock(return_value=None)
    return audit_service


@pytest.mark.asyncio
async def test_execute_audits_completed_run_terminal_state(user):
    audit_service = _make_audit_service()
    executor, flow_repo, flow_run_repo, flow_version_repo = _build_executor(user)
    executor.audit_service = audit_service
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )
    completed_result = claimed.model_copy(
        update={
            "status": FlowStepResultStatus.COMPLETED,
            "output_payload_json": {"text": "done"},
        },
        deep=True,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_run_repo.list_step_results = AsyncMock(return_value=[completed_result])
    _stub_final_reads(flow_run_repo, completed_result)
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(
        return_value=_step_result(
            StepExecutionOutput(
                input_text="hello",
                source_text="hello",
                input_source="flow_input",
                used_question_binding=False,
                full_text="done",
                persisted_text="done",
                generated_file_ids=[],
                tool_calls_metadata=None,
                num_tokens_input=10,
                num_tokens_output=10,
                effective_prompt="prompt",
                model_parameters_json={},
            )
        )
    )

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "completed"}
    audit_service.log_async.assert_not_awaited()
    terminal_kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminal_kwargs["target_status"] == FlowRunStatus.COMPLETED
    assert terminal_kwargs["source"] == FlowRunLifecycleSource.EXECUTOR_COMPLETED


@pytest.mark.asyncio
async def test_execute_audits_failed_run_terminal_state(user):
    audit_service = _make_audit_service()
    executor, _, flow_run_repo, flow_version_repo = _build_executor(user)
    executor.audit_service = audit_service
    queued_run = _run(status=FlowRunStatus.QUEUED, user=user)
    running_run = queued_run.model_copy(update={"status": FlowRunStatus.RUNNING})
    step_id = uuid4()
    assistant_id = uuid4()
    claimed = _claimed_step_result(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        step_id=step_id,
        assistant_id=assistant_id,
    )

    flow_run_repo.get = _run_get_mock(running_run, running_run)
    flow_run_repo.mark_running_if_claimable = AsyncMock(return_value=True)
    flow_run_repo.claim_step_result = AsyncMock(return_value=claimed)
    flow_run_repo.finish_attempt = AsyncMock()
    flow_version_repo.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=queued_run.flow_id,
            version=queued_run.flow_version,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                    }
                ]
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    executor._flow_is_active = AsyncMock(return_value=True)
    executor._execute_step = AsyncMock(side_effect=RuntimeError("boom"))

    result = await executor.execute(
        run_id=queued_run.id,
        flow_id=queued_run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=queued_run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": FlowApiErrorCode.STEP_EXECUTION_FAILED.value,
    }
    audit_service.log_async.assert_not_awaited()
    terminal_kwargs = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs
    assert terminal_kwargs["target_status"] == FlowRunStatus.FAILED
    assert terminal_kwargs["source"] == FlowRunLifecycleSource.EXECUTOR_FAILED


@pytest.mark.asyncio
async def test_validate_runtime_step_security_rejects_write_down(user):
    executor, _, _, _ = _build_executor(user)
    assistant_id = uuid4()
    space = SimpleNamespace(
        id=uuid4(),
        default_assistant=None,
        assistants=[],
        security_classification=SimpleNamespace(security_level=1),
    )
    assistant = SimpleNamespace(
        get_prompt_text=lambda: "",
        completion_model=SimpleNamespace(
            security_classification=SimpleNamespace(security_level=3)
        ),
        collections=[],
        websites=[],
        integration_knowledge_list=[],
        mcp_servers=[],
    )
    executor._load_assistant = AsyncMock(return_value=assistant)
    state = RunExecutionState(
        completed_by_order={},
        prior_results=[],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    state.flow_space = space
    step = RuntimeStep(
        step_id=uuid4(),
        step_order=2,
        assistant_id=assistant_id,
        user_description="Step 2",
        input_source="previous_step",
        input_bindings=None,
        input_config=None,
        output_mode="pass_through",
        output_config=None,
        output_classification_override=1,
    )

    with pytest.raises(BadRequestException, match="output classification override"):
        await executor._validate_runtime_step_security(
            step=step,
            state=state,
            run=_levels_run(user),
            prior_output_levels_by_order={1: 3},
            tool_preflight=None,
        )


def _v2_model(user):
    from eneo.completion_models.domain.completion_model import CompletionModel

    now = datetime.now(timezone.utc)
    return CompletionModel(
        tenant=user.tenant,
        tenant_id=user.tenant_id,
        id=uuid4(),
        created_at=now,
        updated_at=now,
        nickname="Model label",
        name="model-a",
        provider_id=uuid4(),
        provider_type="provider-a",
        litellm_model_name=None,
        max_input_tokens=8192,
        max_output_tokens=1024,
        vision=False,
        family=None,
        hosting=None,
        org=None,
        stability=None,
        open_source=False,
        description=None,
        nr_billion_parameters=None,
        hf_link=None,
        is_deprecated=False,
        deployment_name=None,
        is_org_enabled=True,
        is_org_default=False,
        reasoning=False,
        model_kwargs_capabilities=SupportedModelKwargs.model_validate(
            {
                "temperature": {"supported": True, "control": "slider"},
            }
        ),
    )


def _v2_snapshot(assistant_id, model, *, prompt="Frozen instructions"):
    payload = {
        "schema_version": 2,
        "assistant_id": str(assistant_id),
        "origin": "flow_managed",
        "instructions": prompt,
        "completion_model": {
            "model_id": str(model.id),
            "provider_id": str(model.provider_id),
            "provider_type": model.provider_type,
            "resolved_route": model.get_model_route(),
        },
        "completion_model_kwargs": {"temperature": 0.2},
        "knowledge_refs": [],
        "attachments": [],
        "inline_file_text": False,
    }
    return {**payload, "execution_surface_hash": canonical_json_hash(payload)}


def _v2_executor_run(user, snapshot, model):
    executor, _, runs, versions = _build_executor(user)
    run = _run(status=FlowRunStatus.RUNNING, user=user)
    assistant_id = UUID(snapshot["assistant_id"])
    from eneo.ai_models.completion_models.completion_model import ModelKwargs
    from eneo.assistants.assistant import Assistant
    from eneo.prompts.prompt_factory import PromptFactory

    live = Assistant(
        id=assistant_id,
        user=None,
        space_id=uuid4(),
        completion_model=model,
        name="Live label",
        prompt=PromptFactory.create_prompt(
            text=_DEFAULT_SNAPSHOT_PROMPT,
            description=None,
            user_id=user.id,
            tenant_id=user.tenant_id,
        ),
        completion_model_kwargs=ModelKwargs(temperature=0.7),
        logging_enabled=False,
        websites=[],
        collections=[],
        attachments=[],
        published=False,
    )
    space = SimpleNamespace(
        id=uuid4(),
        tenant_id=user.tenant_id,
        default_assistant=None,
        assistants=[live],
        get_assistant=lambda assistant_id: live,
        security_classification=None,
    )
    executor.space_repo.get_space_by_assistant = AsyncMock(return_value=space)
    executor.space_repo.one = AsyncMock(return_value=space)
    executor.space_repo.get_execution_space = AsyncMock(return_value=space)
    executor.space_repo.get_execution_assistant = AsyncMock(
        side_effect=lambda **_: next(iter(space.assistants), None)
    )
    executor.flow_repo.get = AsyncMock(return_value=SimpleNamespace(space_id=space.id))
    executor.space_repo.completion_model_repo.one = AsyncMock(return_value=model)
    executor.references_service = AsyncMock()
    executor._flow_is_active = AsyncMock(return_value=True)
    runs.get = AsyncMock(return_value=run)
    runs.mark_running_if_claimable = AsyncMock(return_value=True)
    runs.list_step_results = AsyncMock(return_value=[])
    step_id = uuid4()
    versions.get = AsyncMock(
        return_value=_published_flow_version(
            flow_id=run.flow_id,
            version=1,
            tenant_id=user.tenant_id,
            definition_checksum=None,
            created_at=run.created_at,
            updated_at=run.updated_at,
            definition_json={
                "steps": [
                    {
                        "step_id": str(step_id),
                        "step_order": 1,
                        "assistant_id": str(assistant_id),
                        "input_source": "flow_input",
                        "output_mode": "pass_through",
                        "assistant_snapshot": snapshot,
                    }
                ]
            },
        )
    )
    return executor, run, live


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["route", "explicit_route", "provider_id", "provider_type"]
)
async def test_v2_route_rename_refused_before_provider_io(user, change):
    model = _v2_model(user)
    if change == "explicit_route":
        model.litellm_model_name = "provider-a/explicit-route"
    snapshot = _v2_snapshot(uuid4(), model)
    if change in {"route", "explicit_route"}:
        model.name = "model-b"
    elif change == "provider_id":
        model.provider_id = uuid4()
    else:
        model.provider_type = "provider-b"
    executor, run, _ = _v2_executor_run(user, snapshot, model)

    result = await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "failed", "error": "flow_assistant_snapshot_drift"}
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()
    assert (
        executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
            "target_status"
        ]
        == FlowRunStatus.FAILED
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot_kind", ["v1", "missing"])
async def test_published_snapshot_requires_republication_before_provider_io(
    user, snapshot_kind
):
    model = _v2_model(user)
    executor, run, live = _v2_executor_run(user, _v2_snapshot(uuid4(), model), model)
    surface = {
        "schema_version": 1,
        "assistant_id": str(live.id),
        "instructions": live.get_prompt_text(),
        "completion_model": {"id": str(model.id), "litellm_model_name": None},
        "completion_model_kwargs": {"temperature": 0.7},
        "knowledge_refs": [],
    }
    snapshot = {
        **surface,
        "origin": live.origin.value,
        "completion_model": {
            **surface["completion_model"],
            "name": model.name,
            "nickname": model.nickname,
        },
        "execution_surface_hash": canonical_json_hash(surface),
    }
    version = executor.flow_version_repo.get.return_value
    version.definition_json["steps"][0]["assistant_snapshot"] = (
        snapshot if snapshot_kind == "v1" else None
    )
    version.definition_checksum = canonical_json_hash(version.definition_json)
    executor.flow_run_repo.claim_step_result.return_value = _claimed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        step_id=UUID(version.definition_json["steps"][0]["step_id"]),
        assistant_id=live.id,
    )

    result = await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": "flow_assistant_snapshot_republish_required",
    }
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()


@pytest.mark.asyncio
async def test_published_snapshot_builder_freezes_tenant_model_route(user):
    model = _v2_model(user)
    executor, run, live = _v2_executor_run(user, _v2_snapshot(uuid4(), model), model)
    snapshot = build_assistant_execution_snapshot(assistant=live)
    version = executor.flow_version_repo.get.return_value
    version.definition_json["steps"][0]["assistant_snapshot"] = snapshot
    version.definition_checksum = canonical_json_hash(version.definition_json)
    executor.flow_run_repo.claim_step_result.return_value = _claimed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        step_id=UUID(version.definition_json["steps"][0]["step_id"]),
        assistant_id=live.id,
    )
    model.name = "model-b"
    assert (
        snapshot["execution_surface_hash"]
        != build_assistant_execution_snapshot(assistant=live)["execution_surface_hash"]
    )

    result = await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {"status": "failed", "error": "flow_assistant_snapshot_drift"}
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "nickname",
        "rename_after_preflight",
        "two_snapshots",
        "removed_prompt",
        "removed_assistant",
        "resources",
        "retry",
    ],
)
async def test_v2_frozen_prompt_and_nickname_reach_completion(
    user, monkeypatch, scenario
):
    model = _v2_model(user)
    assistant_id = uuid4()
    snapshot = _v2_snapshot(assistant_id, model)
    executor, run, live = _v2_executor_run(user, snapshot, model)
    if scenario == "resources":
        from eneo.object_content.content import ObjectContentUnavailableError

        executor.space_repo.one.side_effect = ObjectContentUnavailableError(
            "Unrelated application attachment is unreadable"
        )
        from eneo.files.file_models import File, FileMetadata
        from eneo.flows.assistant_execution_snapshot import (
            build_assistant_execution_snapshot,
        )

        resources = [
            SimpleNamespace(
                id=uuid4(),
                tenant_id=user.tenant_id,
                embedding_model=SimpleNamespace(
                    id=uuid4(), security_classification=None
                ),
            )
            for _ in range(3)
        ]
        live._collections, live._websites, live._integration_knowledge_list = (
            [resources[0]],
            [resources[1]],
            [resources[2]],
        )
        files = [
            File(
                id=uuid4(),
                name=f"File {index}",
                checksum=f"checksum-{index}",
                size=4,
                text="text",
                file_type=FileType.TEXT,
                owner_type=PrincipalType.USER,
                owner_user_id=user.id,
                tenant_id=user.tenant_id,
            )
            for index in range(2)
        ]
        live._attachments = list(reversed(files))
        live.prompt.text = "Frozen instructions"
        live.completion_model_kwargs.temperature = 0.2
        live.inline_file_text = False
        snapshot = build_assistant_execution_snapshot(assistant=live)
        live._collections, live._websites, live._integration_knowledge_list = [], [], []
        live._attachments = []
        live.prompt.text = _DEFAULT_SNAPSHOT_PROMPT
        live.completion_model_kwargs.temperature = 0.7
        live.inline_file_text = True
        for method, resource in zip(
            ("get_collection", "get_website", "get_integration_knowledge"), resources
        ):
            setattr(executor.space_repo, method, AsyncMock(return_value=resource))
        metadata = {
            file.id: FileMetadata.model_validate(file.model_dump()) for file in files
        }
        executor.file_repo.get_by_id.side_effect = lambda file_id, **_: metadata[
            file_id
        ]
        executor.file_content_loader.load.return_value = {
            file.id: file for file in files
        }
        chunks = [
            retrieved_info_blob_chunk(
                info_blob_id=uuid4(),
                info_blob_title="Source",
                chunk_no=0,
                score=0.9,
                text="Evidence",
            )
        ]
        executor.references_service.get_references.return_value = SimpleNamespace(
            chunks=chunks,
            no_duplicate_chunks=chunks,
        )
    model.nickname = "Renamed label"
    state = _empty_execution_state()
    state.flow_id = run.flow_id
    step = replace(
        _step_for_execute_step(), assistant_id=assistant_id, assistant_snapshot=snapshot
    )
    monkeypatch.setattr(
        executor_module,
        "load_active_litellm_provider",
        AsyncMock(
            return_value=SimpleNamespace(
                id=model.provider_id, provider_type=model.provider_type
            )
        ),
        raising=False,
    )
    executor._resolve_step_input = AsyncMock(
        return_value=StepInputValue(
            text="hello",
            source_text="hello",
            input_source="flow_input",
            edges=(
                build_resolved_input_edge(
                    binding_ref="input",
                    source=FlowResolvedInputFlowInputSource(
                        kind="flow_input",
                        selector=FlowResolvedInputJsonPath(
                            kind="json_path", path=("text",)
                        ),
                    ),
                    selected_value="hello",
                ),
            ),
        )
    )
    executor._process_typed_output = AsyncMock(return_value=_typed_output_result())
    executor._apply_output_cap = AsyncMock(return_value=("answer", []))
    executor._commit = AsyncMock()
    executor.completion_service.get_response = AsyncMock(
        return_value=SimpleNamespace(
            completion="answer",
            total_token_count=42,
        )
    )

    steps = [step]
    if scenario in {"two_snapshots", "resources"}:
        other_snapshot = (
            _v2_snapshot(assistant_id, model, prompt="Second frozen instructions")
            if scenario == "two_snapshots"
            else build_assistant_execution_snapshot(assistant=live)
        )
        if scenario == "resources":
            other_snapshot = {**snapshot, "instructions": "Second frozen instructions"}
            other_snapshot["execution_surface_hash"] = canonical_json_hash(
                {
                    key: value
                    for key, value in other_snapshot.items()
                    if key != "execution_surface_hash"
                }
            )
        steps.append(
            replace(
                step, step_id=uuid4(), step_order=2, assistant_snapshot=other_snapshot
            )
        )
    if scenario == "removed_prompt":
        live.prompt = None
    if scenario == "removed_assistant":
        from eneo.main.exceptions import NotFoundException

        space = executor.space_repo.one.return_value
        space.assistants = []
        space.get_assistant = MagicMock(side_effect=NotFoundException())
        executor.space_repo.get_space_by_assistant.side_effect = NotFoundException()
    if scenario == "retry":
        await executor._validate_assistant_snapshots(
            steps=steps, state=state, run_id=run.id
        )
        state = _empty_execution_state()
        state.flow_id = run.flow_id
        live.completion_model_kwargs.temperature = 0.9
    state.flow_id = run.flow_id
    await executor._validate_assistant_snapshots(
        steps=steps, state=state, run_id=run.id
    )
    if scenario == "rename_after_preflight":
        model.name = "model-b"
    for current_step in steps:
        await executor._execute_step(
            step=current_step, run=run, state=state, attempt_no=1
        )

    calls = executor.completion_service.get_response.await_args_list
    if scenario == "two_snapshots":
        assert calls[1].kwargs["prompt"] == "Second frozen instructions"
    if scenario == "resources":
        executor.space_repo.one.assert_not_awaited()
        for method in ("get_collection", "get_website", "get_integration_knowledge"):
            getattr(executor.space_repo, method).assert_awaited_once()
        assert calls[1].kwargs["prompt"] == "Second frozen instructions"
        retrieved = executor.references_service.get_references.await_args.kwargs
        assert retrieved["collections"] == [resources[0]]
        assert retrieved["websites"] == [resources[1]]
        assert retrieved["integration_knowledge_list"] == [resources[2]]
        assert calls[0].kwargs["prompt_files"] == list(reversed(files))
    call = calls[0].kwargs
    assert call["prompt"] == "Frozen instructions"
    assert call["model"].get_model_route() == "provider-a/model-a"
    assert call["model_kwargs"].temperature == 0.2
    assert call["inline_file_text"] is False
    assert live.get_prompt_text() == (
        "" if scenario == "removed_prompt" else _DEFAULT_SNAPSHOT_PROMPT
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "missing_model",
        "foreign_model",
        "inactive_provider",
        "missing_file",
        "foreign_file",
        "checksum",
        "missing_knowledge",
        "foreign_knowledge",
    ],
)
async def test_v2_resource_integrity_refused_before_provider_io(
    user, monkeypatch, failure
):
    from eneo.main.exceptions import NotFoundException, ProviderInactiveException

    model = _v2_model(user)
    snapshot = _v2_snapshot(uuid4(), model)
    resource_id = uuid4()
    if failure in {"missing_file", "foreign_file", "checksum"}:
        snapshot["attachments"] = [
            {"file_id": str(resource_id), "checksum": "original"}
        ]
    if failure in {"missing_knowledge", "foreign_knowledge"}:
        snapshot["knowledge_refs"] = [{"kind": "collection", "id": str(resource_id)}]
    snapshot["execution_surface_hash"] = canonical_json_hash(
        {
            key: value
            for key, value in snapshot.items()
            if key != "execution_surface_hash"
        }
    )
    executor, run, _ = _v2_executor_run(user, snapshot, model)
    provider = AsyncMock(
        return_value=SimpleNamespace(
            id=model.provider_id,
            provider_type=model.provider_type,
        )
    )
    monkeypatch.setattr(executor_module, "load_active_litellm_provider", provider)
    if failure == "missing_model":
        executor.space_repo.completion_model_repo.one.side_effect = NotFoundException()
    elif failure == "foreign_model":
        model.tenant_id = uuid4()
    elif failure == "inactive_provider":
        provider.side_effect = ProviderInactiveException("inactive")
    elif failure == "missing_file":
        executor.file_repo.get_by_id.side_effect = NotFoundException()
    elif failure in {"foreign_file", "checksum"}:
        executor.file_repo.get_by_id.return_value = SimpleNamespace(
            id=resource_id,
            tenant_id=uuid4() if failure == "foreign_file" else user.tenant_id,
        )
        executor.file_content_loader.load.return_value = {
            resource_id: SimpleNamespace(
                id=resource_id,
                checksum="changed",
            )
        }
    else:
        executor.space_repo.get_collection.side_effect = NotFoundException()

    result = await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": "flow_assistant_snapshot_resource_invalid",
    }
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()
    if failure == "foreign_file":
        executor.file_content_loader.load.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["mcp", "classification"])
async def test_v2_preserves_preflight_refusals(user, monkeypatch, failure):
    model = _v2_model(user)
    snapshot = _v2_snapshot(uuid4(), model)
    executor, run, live = _v2_executor_run(user, snapshot, model)
    monkeypatch.setattr(
        executor_module,
        "load_active_litellm_provider",
        AsyncMock(
            return_value=SimpleNamespace(
                id=model.provider_id, provider_type=model.provider_type
            )
        ),
    )
    if failure == "mcp":
        live.mcp_servers = [SimpleNamespace(id=uuid4())]
    else:
        executor.space_repo.one.return_value.security_classification = SimpleNamespace(
            security_level=2
        )
        model.security_classification = SimpleNamespace(security_level=1)

    result = await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result["status"] == "failed"
    error = executor.flow_run_terminalizer.terminalize_run.await_args.kwargs["error"]
    assert ("MCP" if failure == "mcp" else "classification") in error.message
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()


@pytest.mark.asyncio
async def test_v2_snapshots_share_flow_space_classification(user, monkeypatch):
    model = _v2_model(user)
    model.security_classification = SimpleNamespace(security_level=10)
    snapshot = _v2_snapshot(uuid4(), model)
    executor, run, live = _v2_executor_run(user, snapshot, model)
    flow_space = executor.space_repo.one.return_value
    flow_space.security_classification = SimpleNamespace(security_level=2)
    monkeypatch.setattr(
        executor_module,
        "load_active_litellm_provider",
        AsyncMock(
            return_value=SimpleNamespace(
                id=model.provider_id, provider_type=model.provider_type
            )
        ),
    )
    published_step = replace(
        _step_for_execute_step(),
        assistant_id=live.id,
        assistant_snapshot=build_assistant_execution_snapshot(assistant=live),
    )
    frozen_step = replace(
        _step_for_execute_step(step_order=2),
        assistant_id=live.id,
        assistant_snapshot=snapshot,
    )
    state = _empty_execution_state()
    state.flow_id = run.flow_id
    steps = [published_step, frozen_step]

    await executor._validate_assistant_snapshots(
        steps=steps, state=state, run_id=run.id
    )
    levels = await executor._resolve_step_output_levels(
        steps=steps, state=state, run=_levels_run(user), tool_preflight=None
    )

    assert levels == {1: 2, 2: 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["integrity", "unavailable"])
async def test_v2_attachment_storage_failures_preserve_error_semantics(
    user, monkeypatch, failure
):
    from eneo.object_content.content import (
        ObjectContentIntegrityError,
        ObjectContentUnavailableError,
    )

    model = _v2_model(user)
    snapshot = _v2_snapshot(uuid4(), model)
    file_id = uuid4()
    snapshot["attachments"] = [{"file_id": str(file_id), "checksum": "original"}]
    snapshot["execution_surface_hash"] = canonical_json_hash(
        {
            key: value
            for key, value in snapshot.items()
            if key != "execution_surface_hash"
        }
    )
    executor, run, _ = _v2_executor_run(user, snapshot, model)
    monkeypatch.setattr(
        executor_module,
        "load_active_litellm_provider",
        AsyncMock(
            return_value=SimpleNamespace(
                id=model.provider_id, provider_type=model.provider_type
            )
        ),
    )
    executor.file_repo.get_by_id.return_value = SimpleNamespace(
        id=file_id, tenant_id=user.tenant_id
    )
    error = (
        ObjectContentIntegrityError("corrupt")
        if failure == "integrity"
        else ObjectContentUnavailableError("offline")
    )
    executor.file_content_loader.load.side_effect = error

    execution = executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )
    if failure == "unavailable":
        with pytest.raises(ObjectContentUnavailableError) as exc:
            await execution
        assert exc.value is error
        executor.flow_run_terminalizer.terminalize_run.assert_not_awaited()
    else:
        result = await execution
        assert result == {
            "status": "failed",
            "error": "flow_assistant_snapshot_resource_invalid",
        }
        assert (
            executor.flow_run_terminalizer.terminalize_run.await_args.kwargs[
                "target_status"
            ]
            == FlowRunStatus.FAILED
        )
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["collection", "website", "integration_knowledge"])
async def test_v2_foreign_knowledge_is_refused_at_repository_boundary(
    user, monkeypatch, kind
):
    from unittest.mock import Mock

    from eneo.spaces.space_repo import SpaceRepository

    model = _v2_model(user)
    snapshot = _v2_snapshot(uuid4(), model)
    resource_id = uuid4()
    snapshot["knowledge_refs"] = [{"kind": kind, "id": str(resource_id)}]
    snapshot["execution_surface_hash"] = canonical_json_hash(
        {
            key: value
            for key, value in snapshot.items()
            if key != "execution_surface_hash"
        }
    )
    executor, run, _ = _v2_executor_run(user, snapshot, model)
    mock_repo = executor.space_repo
    session = AsyncMock()

    async def select_foreign_resource(query):
        compiled = query.compile()
        assert "tenant_id =" in str(query.whereclause)
        assert user.tenant_id in compiled.params.values()
        assert resource_id in compiled.params.values()
        return None

    session.scalar.side_effect = select_foreign_resource
    repo = SpaceRepository(
        session=session,
        tenant=user.tenant,
        factory=Mock(),
        file_content_loader=executor.file_content_loader,
        completion_model_repo=mock_repo.completion_model_repo,
        transcription_model_repo=Mock(),
        embedding_model_repo=AsyncMock(),
        http_auth_encryption=Mock(),
    )
    repo.one = mock_repo.one
    repo.get_execution_space = mock_repo.one
    repo.get_execution_assistant = AsyncMock(
        return_value=mock_repo.one.return_value.assistants[0]
    )
    repo._get_from_query = AsyncMock(
        side_effect=AssertionError("Foreign space hydration reached")
    )
    executor.space_repo = repo
    monkeypatch.setattr(
        executor_module,
        "load_active_litellm_provider",
        AsyncMock(
            return_value=SimpleNamespace(
                id=model.provider_id, provider_type=model.provider_type
            )
        ),
    )

    result = await executor.execute(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=user.tenant_id,
        run_revision=run.revision,
        dispatch_task_id="task-1",
        retry_count=0,
    )

    assert result == {
        "status": "failed",
        "error": "flow_assistant_snapshot_resource_invalid",
    }
    session.scalar.assert_awaited_once()
    repo._get_from_query.assert_not_awaited()
    repo.embedding_model_repo.one.assert_not_awaited()
    repo.factory.create_space_from_db.assert_not_called()
    executor.flow_run_repo.claim_step_result.assert_not_awaited()
    executor.references_service.get_references.assert_not_awaited()
    executor.completion_service.get_response.assert_not_awaited()
