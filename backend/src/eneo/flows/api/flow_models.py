from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, Literal, NotRequired, Self, TypeAlias, cast
from uuid import UUID

from pydantic import (
    AliasChoices,
    AliasPath,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    GetPydanticSchema,
    PlainSerializer,
    StrictInt,
    StringConstraints,
    ValidatorFunctionWrapHandler,
    WithJsonSchema,
    WrapValidator,
    computed_field,
    field_validator,
    model_validator,
    with_config,
)
from pydantic.config import JsonDict
from typing_extensions import TypedDict

from eneo.ai_models.completion_models.completion_model import (
    CompletionModelSparse,
    ModelKwargs,
)
from eneo.assistants.api.assistant_models import AssistantType, ModelInfo
from eneo.authentication.auth_models import (
    FlowServicePrincipalActorPublic,
)
from eneo.authentication.principal_types import PrincipalType
from eneo.collections.presentation.collection_models import CollectionPublic
from eneo.files.file_models import FilePublic, FileRestrictions
from eneo.flows.api.flow_run_contract_models import (
    FLOW_RUN_CONTRACT_PUBLIC_EXAMPLE as FLOW_RUN_CONTRACT_PUBLIC_EXAMPLE,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowCitationSummaryPublic as FlowCitationSummaryPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowFinalOutputContractPublic as FlowFinalOutputContractPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowReviewStepContractPublic as FlowReviewStepContractPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowRunContractPublic as FlowRunContractPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowRunDeliverable as FlowRunDeliverable,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowRunDeliverablePublic as FlowRunDeliverablePublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowRunResultPublic as FlowRunResultPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowRuntimeInputContractPublic as FlowRuntimeInputContractPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowRuntimeUploadPolicyPublic as FlowRuntimeUploadPolicyPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowTemplateReadinessPublic as FlowTemplateReadinessPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FormFieldPublic as FormFieldPublic,
)
from eneo.flows.application.flow_run_evidence import (
    DebugRagSummary,
    EvidenceLimitIdentifier,
    EvidenceSectionIdentifier,
    RunViewEvidenceOmission,
)
from eneo.flows.application.flow_run_evidence_export_manifest import (
    EvidenceExportManifest,
)
from eneo.flows.application.flow_run_evidence_export_summary import (
    MODELS_USED_DESCRIPTION,
    STEP_MODELS_USED_DESCRIPTION,
    EvidenceExportSummary,
)
from eneo.flows.assistant_execution_snapshot import assistant_execution_surface_hash
from eneo.flows.domain.canonical_json_hash import canonical_json_hash
from eneo.flows.domain.flow import (
    FlowRunReviewCheckpointEdit,
    FlowStepRetrievalPolicy,
    parse_flow_step_retrieval_policy,
)
from eneo.flows.domain.flow_run_retention_policy import FlowRunRetentionProjection
from eneo.flows.domain.flow_step_attempt_input import (
    FlowAttemptToolCallState,
    FlowStepAttemptInput,
    attempt_tool_call_state,
    parse_flow_step_attempt_input,
)
from eneo.flows.domain.flow_webhook_delivery import FlowWebhookDeliveryState
from eneo.flows.domain.live_fallback import LiveFallbackReason
from eneo.flows.domain.long_material import LongMaterialConfig, LongMaterialCoverage
from eneo.flows.domain.one_line_text import ONE_LINE_TEXT_MAX_CHARS
from eneo.flows.domain.provider_call import (
    PROVIDER_CALL_EVIDENCE_PAGE_EXAMPLE,
    ProviderCallEvidencePage,
)
from eneo.flows.domain.rag_evidence import (
    RecordedPassageContent,
    RetrievedSource,
)
from eneo.flows.domain.review_reject_reason import (
    FLOW_REVIEW_REJECT_REASON_MAX_LENGTH,
    normalize_review_reject_reason,
)
from eneo.flows.domain.runtime import StepDiagnosticSeverity
from eneo.flows.domain.step_deliverable import (
    FLOW_STEP_DELIVERABLE_KEY,
    FlowStepDeliverable,
)
from eneo.flows.domain.step_output import StepMaterialReference, parse_step_text_aliases
from eneo.flows.domain.text_processing import TextProcessingConfig
from eneo.flows.domain.transcript_corrections import FlowTranscriptCorrectionRevision
from eneo.flows.enums import (
    OPEN_FLOW_STEP_ATTEMPT_STATUSES,
    FlowInputSource,
    FlowInputType,
    FlowOutputMode,
    FlowOutputType,
    FlowRunReviewCheckpointState,
    FlowRunStatus,
    FlowRuntimeInputFormat,
    FlowStepAttemptStatus,
    FlowStepResultStatus,
)
from eneo.flows.enums import (
    FlowOutputDelivery as FlowOutputDelivery,
)
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_authoring_name import MAX_FLOW_NAME_LENGTH
from eneo.flows.flow_error_taxonomy import FLOW_ERROR_TAXONOMY
from eneo.flows.flow_review_policy import (
    FLOW_STEP_REVIEW_POLICY_DESCRIPTION,
    FlowStepReviewMode,
    FlowStepReviewPolicy,
)
from eneo.flows.flow_run_error import (
    FlowRunDispatchError,
    FlowRunError,
    NullablePublicTerminalErrorCode,
)
from eneo.flows.flow_run_provenance import FlowResolvedInputLineage
from eneo.flows.flow_run_step_result_file import FlowRunStepResultFile
from eneo.flows.published_definition import (
    FLOW_DEFINITION_SCHEMA_VERSION,
    PublishedDefinitionIntegrityStatus,
    published_definition_checksum,
)
from eneo.integration.presentation.models import IntegrationKnowledgePublic
from eneo.json_types import JsonValue
from eneo.main.exceptions import BadRequestException, ErrorCodes
from eneo.main.models import (
    NOT_PROVIDED,
    InDB,
    ModelId,
    NotProvided,
    ResourcePermissionsMixin,
    partial_model,
)
from eneo.prompts.api.prompt_models import PromptCreate, PromptPublic
from eneo.questions.question import UseTools
from eneo.users.user import UserSparse
from eneo.websites.presentation.website_models import WebsitePublic

FLOW_RUN_RETENTION_PROJECTION_DESCRIPTION = (
    "The Flow run-history time that applies. The Space's time caps every Flow in "
    "the Space, and a Flow may choose a shorter one. Runs past it are removed only "
    "by an explicit administrator purge. Off means neither the Space nor the Flow "
    "has a time."
)
FLOW_SPARSE_STEP_COUNT_DESCRIPTION = (
    "Number of steps in the flow's current step definitions. This reflects "
    "the editable draft; once a flow is published, editing is blocked, so a "
    "published flow's steps are frozen to what was published."
)
FLOW_SPARSE_INPUT_TYPE_DESCRIPTION = (
    "Runtime input format of the flow's first step that accepts runtime "
    "input, in step order. Null when no step accepts runtime input. Uses "
    "the same `FlowRuntimeInputFormat` values as "
    "`FlowRuntimeInputContractPublic.input_format` on the run contract, so "
    "clients can reuse one input-type label mapping for both."
)
FLOW_SPARSE_OUTPUT_TYPE_DESCRIPTION = (
    "Terminal output type of the flow's last step, in step order. Null when "
    "the flow has no steps. Uses the same `FlowOutputType` values as "
    "`FlowFinalOutputContractPublic.output_type` on the run contract, so "
    "clients can reuse one output-type label mapping for both."
)
FLOW_SPARSE_DELIVERY_DESCRIPTION = (
    "How clients receive the result of the flow's last step, in step order. "
    "Null when the flow has no steps. Uses the same `FlowOutputDelivery` "
    "values and rule as `FlowFinalOutputContractPublic.delivery` on the run "
    "contract, so clients can use one rule for both."
)


class FlowEvidenceExportTooLargeContext(BaseModel):
    model_config = ConfigDict(extra="allow")

    section: EvidenceSectionIdentifier
    limit: EvidenceLimitIdentifier
    detail: Literal["raw", "redacted"] | None = None
    hint: str


class FlowEvidenceExportTooLargeError(BaseModel):
    message: str
    eneo_error_code: ErrorCodes
    code: Literal["flow_evidence_export_too_large"]
    context: FlowEvidenceExportTooLargeContext
    request_id: str | None = None
    error_id: str | None = None
    details: dict[str, Any] | None = None


def _validate_flow_step_output_config(value: object) -> object:
    parse_flow_step_retrieval_policy(value)
    return value


@with_config(ConfigDict(extra="allow"))
class _FlowStepOutputConfigShape(TypedDict):
    deliverable: NotRequired[FlowStepDeliverable]


def _keep_as_sent(value: object, check: ValidatorFunctionWrapHandler) -> object:
    check(value)
    return value


# The deliverable is checked as a model, so an error is placed at its field
# (`output_config.deliverable.label`), where an editor shows it; the dict is
# kept, and dumped, as sent, so the stored config is unchanged.
FlowStepOutputConfigRequest: TypeAlias = Annotated[
    dict[str, Any],
    GetPydanticSchema(
        lambda _source, handler: handler.generate_schema(_FlowStepOutputConfigShape)
    ),
    WrapValidator(_keep_as_sent),
    PlainSerializer(lambda value: value, return_type=dict[str, Any]),
    BeforeValidator(_validate_flow_step_output_config),
    WithJsonSchema(
        {
            "type": "object",
            "properties": {
                "retrieval_policy": FlowStepRetrievalPolicy.model_json_schema(),
                FLOW_STEP_DELIVERABLE_KEY: {
                    **FlowStepDeliverable.model_json_schema(),
                    "description": (
                        "Marks this step as one of the run's deliverables: text "
                        "or a document a client lists with its label in "
                        "`deliverables` on the run contract and the run. Only a "
                        "step whose output is text or a document of its own can "
                        "carry it, and only a document step a `file_name`: "
                        "saving any other step removes what it cannot carry, "
                        "and publishing or importing one refuses it."
                    ),
                },
            },
            "additionalProperties": True,
        }
    ),
]


def _validate_public_principal_actor_shape(
    *,
    label: str,
    principal_type: PrincipalType | None,
    user_id: UUID | None,
    service_principal: FlowServicePrincipalActorPublic | None,
    required: bool,
) -> None:
    if principal_type is None:
        if required or user_id is not None or service_principal is not None:
            raise ValueError(f"{label} principal type is required.")
        return

    if principal_type == PrincipalType.USER:
        if user_id is None or service_principal is not None:
            raise ValueError(
                f"{label} user principal requires user id and no service principal."
            )
        return

    if principal_type == PrincipalType.SERVICE_KEY:
        if user_id is not None or service_principal is None:
            raise ValueError(
                f"{label} service principal requires service principal and no user id."
            )
        return

    raise ValueError(f"{label} principal type is unsupported.")


FLOW_STEP_PUBLIC_EXAMPLE: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-000000000101",
    "assistant_id": "00000000-0000-0000-0000-000000000201",
    "step_order": 1,
    "user_description": "Transcribe uploaded audio into Swedish text.",
    "input_source": "flow_input",
    "input_type": "audio",
    "output_mode": "transcribe_only",
    "output_type": "text",
    "created_at": "2026-03-17T09:30:00Z",
    "updated_at": "2026-03-17T09:30:00Z",
}

FLOW_ASSISTANT_EXECUTION_SNAPSHOT_EXAMPLE: JsonDict = {
    "schema_version": 2,
    "assistant_id": "00000000-0000-0000-0000-000000000201",
    "origin": "flow_managed",
    "instructions": "Transcribe uploaded audio into Swedish text.",
    "completion_model": {
        "model_id": "00000000-0000-0000-0000-000000000501",
        "provider_id": "00000000-0000-0000-0000-000000000502",
        "provider_type": "openai",
        "resolved_route": "example-model",
    },
    "completion_model_kwargs": {},
    "knowledge_refs": [],
    "attachments": [],
    "inline_file_text": False,
}
FLOW_ASSISTANT_EXECUTION_SNAPSHOT_EXAMPLE["execution_surface_hash"] = (
    assistant_execution_surface_hash(FLOW_ASSISTANT_EXECUTION_SNAPSHOT_EXAMPLE)
)

FLOW_PUBLISHED_DEFINITION_EXAMPLE: JsonDict = {
    "schema_version": FLOW_DEFINITION_SCHEMA_VERSION,
    "flow_id": "00000000-0000-0000-0000-000000000001",
    "name": "Employee Review Summary",
    "description": "Transcribe a review conversation.",
    "steps": [
        {
            "step_id": "00000000-0000-0000-0000-000000000101",
            "step_order": 1,
            "assistant_id": "00000000-0000-0000-0000-000000000201",
            "assistant_snapshot": FLOW_ASSISTANT_EXECUTION_SNAPSHOT_EXAMPLE,
            "input_source": "flow_input",
            "input_type": "audio",
            "output_mode": "transcribe_only",
            "output_type": "text",
        }
    ],
}
FLOW_PUBLISHED_DEFINITION_EXAMPLE_CHECKSUM = published_definition_checksum(
    FLOW_PUBLISHED_DEFINITION_EXAMPLE
)

FLOW_SPARSE_PUBLIC_EXAMPLE: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-000000000001",
    "tenant_id": "00000000-0000-0000-0000-000000000010",
    "space_id": "00000000-0000-0000-0000-000000000020",
    "space_name": "HR",
    "name": "Employee Review Summary",
    "description": "Transcribe a review conversation and return a PDF summary.",
    "created_by_user_id": "00000000-0000-0000-0000-000000000030",
    "owner_user_id": "00000000-0000-0000-0000-000000000030",
    "published_version": 3,
    "step_count": 2,
    "input_type": "audio",
    "output_type": "pdf",
    "delivery": "artifact",
    "metadata_json": {"wizard": {"transcription_enabled": True}},
    "run_history_retention": {
        "state": "configured",
        "effective_days": 30,
        "source": "flow",
        "contributors": {"space": {"days": 90}, "flow": {"days": 30}},
    },
    "run_input_file_retention_hours": 70,
    "permissions": {
        "can_edit": True,
        "can_publish": True,
        "can_delete": True,
        "can_run": True,
        "can_view_runs": True,
    },
    "created_at": "2026-03-17T09:30:00Z",
    "updated_at": "2026-03-17T10:00:00Z",
}

FLOW_PUBLIC_EXAMPLE: dict[str, Any] = {
    **FLOW_SPARSE_PUBLIC_EXAMPLE,
    "draft_revision": 3,
    "steps": [
        FLOW_STEP_PUBLIC_EXAMPLE,
        {
            "id": "00000000-0000-0000-0000-000000000102",
            "assistant_id": "00000000-0000-0000-0000-000000000202",
            "step_order": 2,
            "user_description": "Summarize the transcription into a PDF for HR follow-up.",
            "input_source": "previous_step",
            "input_type": "text",
            "output_mode": "pass_through",
            "output_type": "pdf",
            "created_at": "2026-03-17T09:30:00Z",
            "updated_at": "2026-03-17T09:30:00Z",
        },
    ],
}


FLOW_RUN_STARTED_BY_PUBLIC_EXAMPLE: dict[str, Any] = {
    "principal_type": "user",
    "id": "00000000-0000-0000-0000-000000000030",
    "display_name": "Alex Example",
    "email": "alex.example@example.com",
}

FLOW_RUN_SUMMARY_PUBLIC_EXAMPLE: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-000000000301",
    "flow_id": "00000000-0000-0000-0000-000000000001",
    "flow_version": 3,
    "purpose": "production",
    "principal_type": "user",
    "started_by": FLOW_RUN_STARTED_BY_PUBLIC_EXAMPLE,
    "run_label": "Case 123",
    "run_date": None,
    "tenant_id": "00000000-0000-0000-0000-000000000010",
    "trace_id": "00000000-0000-0000-0000-000000000302",
    "revision": 1,
    "status": "queued",
    "dispatch_pending_since": "2026-03-17T10:05:00Z",
    "dispatch_attempt_count": 0,
    "dispatch_last_attempt_at": None,
    "dispatch_last_error": None,
    "dispatch_next_attempt_at": "2026-03-17T10:05:00Z",
    "dispatched_at": None,
    "dispatch_exhausted_at": None,
    "cancelled_at": None,
    "started_at": None,
    "finished_at": None,
    "job_id": "00000000-0000-0000-0000-000000000401",
    "created_at": "2026-03-17T10:05:00Z",
    "updated_at": "2026-03-17T10:05:00Z",
}

FLOW_RUN_PUBLIC_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_SUMMARY_PUBLIC_EXAMPLE,
    "error": None,
    "input_payload_json": {"employee_name": "Alex Example"},
    "speaker_labels": None,
    "max_speakers": None,
    "result": None,
    "result_files": [],
    "deliverables": [],
    "token_usage": None,
    "transcription_usage": None,
}

FLOW_RUN_WEBHOOK_DELIVERY_EXAMPLE: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-000000000601",
    "step_id": "00000000-0000-0000-0000-000000000101",
    "step_order": 1,
    "attempt_no": 1,
    "delivery_status": "delivered",
    "delivery_attempts": 1,
    "next_delivery_at": None,
    "delivered_at": "2026-03-17T10:05:31Z",
    "dead_lettered_at": None,
    "created_at": "2026-03-17T10:05:30Z",
    "updated_at": "2026-03-17T10:05:31Z",
}

FLOW_RUN_WEBHOOK_DELIVERY_STATE_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_WEBHOOK_DELIVERY_EXAMPLE,
    "state": "delivered",
}

FLOW_RUN_STATUS_PUBLIC_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_SUMMARY_PUBLIC_EXAMPLE,
    "status": "completed",
    "dispatch_pending_since": None,
    "dispatch_attempt_count": 1,
    "dispatch_last_attempt_at": "2026-03-17T10:05:00Z",
    "dispatch_next_attempt_at": None,
    "dispatched_at": "2026-03-17T10:05:00Z",
    "started_at": "2026-03-17T10:05:01Z",
    "finished_at": "2026-03-17T10:05:30Z",
    "updated_at": "2026-03-17T10:05:30Z",
    "result_delivery": {
        **FLOW_RUN_WEBHOOK_DELIVERY_EXAMPLE,
        "next_delivery_at": "2026-03-17T10:06:30Z",
        "delivery_status": "pending",
        "delivered_at": None,
        "updated_at": "2026-03-17T10:05:31Z",
        "state": "retry_scheduled",
    },
}

FLOW_RUN_QUEUED_AFTER_DISPATCH_EXAMPLE: dict[str, object] = {
    **FLOW_RUN_PUBLIC_EXAMPLE,
    "dispatch_attempt_count": 1,
    "dispatch_last_attempt_at": "2026-03-17T10:05:01Z",
    "dispatch_next_attempt_at": "2026-03-17T10:05:31Z",
    "dispatched_at": "2026-03-17T10:05:01Z",
    "updated_at": "2026-03-17T10:05:01Z",
}

FLOW_RUN_STEP_PUBLIC_EXAMPLE: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-000000000501",
    "flow_run_id": "00000000-0000-0000-0000-000000000301",
    "flow_id": "00000000-0000-0000-0000-000000000001",
    "tenant_id": "00000000-0000-0000-0000-000000000010",
    "step_id": "00000000-0000-0000-0000-000000000101",
    "step_order": 1,
    "assistant_id": "00000000-0000-0000-0000-000000000201",
    "status": "completed",
    "input_payload_json": {
        "diagnostics": [
            {
                "code": "runtime_input_consumed",
                "message": "Uploaded audio file was used.",
                "severity": "info",
            }
        ]
    },
    "runtime_input_file_removal_status": "none",
    "input_text_aliases": [],
    "effective_prompt_truncated": False,
    "runtime_input_file_ids": ["00000000-0000-0000-0000-000000000701"],
    "runtime_input_files": [
        {
            "file_id": "00000000-0000-0000-0000-000000000701",
            "name": "annual-review.mp3",
            "mimetype": "audio/mpeg",
        }
    ],
    "output_payload_json": {"text": "Hello and welcome to the annual review..."},
    "result_files": [],
    "current_attempt_no": 1,
    "num_tokens_input": 0,
    "num_tokens_output": 0,
    "error_code": None,
    "error_message": None,
    "diagnostics": [
        {
            "code": "runtime_input_consumed",
            "message": "Uploaded audio file was used.",
            "severity": "info",
        }
    ],
    "started_at": "2026-03-17T10:05:05Z",
    "finished_at": "2026-03-17T10:05:30Z",
    "created_at": "2026-03-17T10:05:05Z",
    "updated_at": "2026-03-17T10:05:30Z",
}

# Evidence step records name their input files inside
# `input_payload_json.runtime_input.files` instead.
FLOW_RUN_EVIDENCE_STEP_EXAMPLE: dict[str, Any] = {
    key: value
    for key, value in FLOW_RUN_STEP_PUBLIC_EXAMPLE.items()
    if key != "runtime_input_files"
}


FLOW_RUN_REDISPATCH_RESPONSE_EXAMPLE: dict[str, Any] = {
    "run": FLOW_RUN_QUEUED_AFTER_DISPATCH_EXAMPLE,
    "redispatched_count": 1,
}

FLOW_RUN_RETRY_PUBLIC_EXAMPLE: dict[str, Any] = {
    "run": FLOW_RUN_QUEUED_AFTER_DISPATCH_EXAMPLE,
    "created": True,
    "source_run_id": "00000000-0000-0000-0000-000000000099",
    "first_executed_step_order": 2,
    "reused_step_orders": [1],
}

# Step identity here matches the review step in FLOW_RUN_CONTRACT_PUBLIC_EXAMPLE, so a
# reader who follows the documented journey sees one consistent flow across every example.
FLOW_RUN_REVIEW_CHECKPOINT_PUBLIC_EXAMPLE: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-000000000901",
    "tenant_id": "00000000-0000-0000-0000-000000000010",
    "flow_id": "00000000-0000-0000-0000-000000000001",
    "flow_run_id": "00000000-0000-0000-0000-000000000301",
    "step_id": "00000000-0000-0000-0000-000000000103",
    "step_order": 3,
    "attempt_no": 1,
    "state": "awaiting_review",
    "revision": 1,
    "schema_version": 1,
    "original_payload_json": {
        "text": '{"answer": "Draft answer."}',
        "structured": {"answer": "Draft answer."},
    },
    "current_payload_json": {
        "text": '{"answer": "Draft answer."}',
        "structured": {"answer": "Draft answer."},
    },
    "step_label": "Review transcription",
    "review_mode": "edit",
    "output_type": "json",
    "output_contract": {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
    },
    "next_step_ids": ["00000000-0000-0000-0000-000000000104"],
    "requester_user_id": "00000000-0000-0000-0000-000000000030",
    "requester_service_principal": None,
    "requester_principal_type": "user",
    "decided_by_user_id": None,
    "decided_by_service_principal": None,
    "decided_by_principal_type": None,
    "edited_at": None,
    "approved_at": None,
    "rejected_at": None,
    "resumed_at": None,
    "cancelled_at": None,
    "expires_at": "2026-03-31T10:05:30Z",
    "expired_at": None,
    "created_at": "2026-03-17T10:05:30Z",
    "updated_at": "2026-03-17T10:05:30Z",
}

FLOW_RUN_REVIEW_CHECKPOINT_EVIDENCE_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_REVIEW_CHECKPOINT_PUBLIC_EXAMPLE,
    "state": "resumed",
    "revision": 4,
    "decision": "approved",
    "current_payload_json": {
        "text": '{"answer": "Edited answer."}',
        "structured": {"answer": "Edited answer."},
    },
    "resume_key_present": True,
    "edited_at": "2026-03-17T10:06:30Z",
    "approved_at": "2026-03-17T10:07:30Z",
    "resumed_at": "2026-03-17T10:08:00Z",
}

FLOW_RUN_REVIEW_CHECKPOINT_EDIT_REQUEST_EXAMPLE: dict[str, Any] = {
    "expected_checkpoint_revision": 1,
    "edited_value": {"answer": "Edited answer."},
}

FLOW_RUN_REVIEW_CHECKPOINT_APPROVE_REQUEST_EXAMPLE: dict[str, Any] = {
    "expected_checkpoint_revision": 2,
}

FLOW_RUN_REVIEW_CHECKPOINT_RESUME_REQUEST_EXAMPLE: dict[str, Any] = {
    "expected_checkpoint_revision": 3,
}

FLOW_RUN_REVIEW_CHECKPOINT_REJECT_REQUEST_EXAMPLE: dict[str, Any] = {
    "expected_checkpoint_revision": 2,
    "reason": "The draft cannot be used for this case.",
}

FLOW_RUN_REVIEW_CHECKPOINT_EDITED_RESPONSE_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_REVIEW_CHECKPOINT_PUBLIC_EXAMPLE,
    "state": "edited",
    "revision": 2,
    "current_payload_json": {
        "text": '{"answer": "Edited answer."}',
        "structured": {"answer": "Edited answer."},
    },
    "decided_by_user_id": "00000000-0000-0000-0000-000000000030",
    "decided_by_service_principal": None,
    "decided_by_principal_type": "user",
    "edited_at": "2026-03-17T10:06:30Z",
}

FLOW_RUN_REVIEW_CHECKPOINT_APPROVED_RESPONSE_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_REVIEW_CHECKPOINT_EDITED_RESPONSE_EXAMPLE,
    "state": "approved",
    "revision": 3,
    "approved_at": "2026-03-17T10:07:30Z",
}

FLOW_RUN_REVIEW_CHECKPOINT_REJECTED_RESPONSE_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_REVIEW_CHECKPOINT_EDITED_RESPONSE_EXAMPLE,
    "state": "rejected",
    "revision": 3,
    "rejected_at": "2026-03-17T10:07:30Z",
}

FLOW_RUN_REVIEW_CHECKPOINT_RESUME_RESPONSE_EXAMPLE: dict[str, Any] = {
    "checkpoint": {
        **FLOW_RUN_REVIEW_CHECKPOINT_APPROVED_RESPONSE_EXAMPLE,
        "state": "resumed",
        "revision": 4,
        "resumed_at": "2026-03-17T10:08:00Z",
    },
    "run": {
        **FLOW_RUN_PUBLIC_EXAMPLE,
        "status": "queued",
        "revision": 2,
    },
}

PAGINATED_FLOW_SPARSE_RESPONSE_EXAMPLE: dict[str, Any] = {
    "items": [FLOW_SPARSE_PUBLIC_EXAMPLE],
    "has_more": False,
    "count": 1,
}

FLOW_RUN_STATUS_COUNTS_PUBLIC_EXAMPLE: dict[str, Any] = {
    "queued": 1,
    "running": 0,
    "awaiting_review": 0,
    "completed": 12,
    "failed": 2,
    "cancelled": 0,
}

PAGINATED_FLOW_RUN_RESPONSE_EXAMPLE: dict[str, Any] = {
    "items": [FLOW_RUN_SUMMARY_PUBLIC_EXAMPLE],
    "has_more": False,
    "count": 1,
    "status_counts": FLOW_RUN_STATUS_COUNTS_PUBLIC_EXAMPLE,
}


class FlowStepInputConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    text_processing: TextProcessingConfig | None = None
    long_material: LongMaterialConfig | None = Field(
        default=None,
        description=(
            "How the step reads input larger than its model's input capacity. "
            "Unset, such input fails the step with "
            "`typed_io_input_exceeds_model_window`."
        ),
    )


def _validate_step_input_config(value: object) -> dict[str, Any]:
    return FlowStepInputConfig.model_validate(value).model_dump(
        mode="json", exclude_unset=True
    )


FlowStepInputConfigValue = Annotated[
    dict[str, Any],
    BeforeValidator(
        _validate_step_input_config, json_schema_input_type=FlowStepInputConfig
    ),
]


class FlowStepCreateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "assistant_id": "00000000-0000-0000-0000-000000000001",
                "step_order": 1,
                "user_description": "Transcribe incoming audio",
                "input_source": "flow_input",
                "input_type": "audio",
                "output_mode": "transcribe_only",
                "output_type": "text",
            }
        },
    )

    assistant_id: UUID
    step_order: int
    timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Optional per-step execution budget in seconds: one wall-clock "
            "deadline for the whole step execution, covering input resolution "
            "(including transcription), retrieval, every provider request of the "
            "step and finalization. Unset, the effective runtime policy's default "
            "applies (the organisation's flow runtime settings, else the "
            "deployment default). A value above that policy's maximum is refused "
            "with `flow_step_timeout_exceeds_tenant_max` when the flow is saved "
            "or published, and fails a run that still meets it. Exhaustion fails "
            "the run with `flow_step_timeout`."
        ),
    )
    user_description: str | None = None
    input_source: FlowInputSource = Field(
        description=(
            "Where the step's input comes from. `tool` names one MCP tool in "
            "`input_config.tool` (`mcp_server_id`, `tool_id`, `arguments`). "
            "Each argument is a fixed JSON value or one whole reference such "
            "as `{{flow_input.field}}`. A fixed string cannot contain "
            "`{{...}}`: it is read as a reference, and there is no escape "
            "syntax. Argument values are stored and returned as written and "
            "are not treated as secrets, so a credential does not belong in "
            "one; the MCP server's credential is stored with the server. A "
            "tool step reads text or JSON, takes no uploaded files and cannot "
            "use the output mode `template_fill`. Publish also requires each "
            "reference to name one of these: an earlier step's text "
            "(`step_N.output.text`, or the step's name alone), its status, "
            "its error message or a field of its declared contract, a "
            "declared run-form field, or a runtime variable. Publish does not "
            "judge whether a runtime variable that depends on the run's data "
            "(a transcript, an upload) has a value in a run. Any other "
            "configuration is refused with `typed_io_tool_invalid_config`. A "
            "run calls the tool once per step attempt and takes its answer as "
            "the step's input: for `input_type` `json` the structured "
            "content, or text that is a JSON object or array; for `text` the "
            "text."
        ),
    )
    input_type: FlowInputType
    input_contract: dict[str, Any] | None = None
    output_mode: FlowOutputMode
    output_type: FlowOutputType
    output_contract: dict[str, Any] | None = None
    input_bindings: dict[str, Any] | None = None
    output_classification_override: int | None = None
    input_config: FlowStepInputConfigValue | None = None
    # Set: pydantic leaves a field's title out when its schema checks a typed
    # dict, and the published schema keeps the title it had.
    output_config: FlowStepOutputConfigRequest | None = Field(
        default=None, title="Output Config"
    )
    review_policy: FlowStepReviewPolicy | None = Field(
        default=None,
        description=FLOW_STEP_REVIEW_POLICY_DESCRIPTION,
    )

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def _validate_timeout_seconds(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("timeout_seconds must be an integer.")
        if value <= 0:
            raise ValueError("timeout_seconds must be greater than zero.")
        return value

    @model_validator(mode="after")
    def _validate_retrieval_policy_output_mode(self) -> Self:
        parse_flow_step_retrieval_policy(
            self.output_config,
            output_mode=self.output_mode,
        )
        return self


class FlowStepUpdateRequest(FlowStepCreateRequest):
    id: UUID | None = Field(
        default=None,
        description=(
            "Persisted draft step id. Omit for a new step; include it to update, "
            "reorder, or retain an existing draft step."
        ),
    )


# What a flow's name can hold: the length its materialization allows, and no
# NUL, which the database cannot store.
FlowName: TypeAlias = Annotated[
    str, Field(max_length=MAX_FLOW_NAME_LENGTH, pattern=r"^[^\x00]*$")
]


class FlowCreateRequest(BaseModel):
    """A new flow starts with no steps: each step runs an assistant the flow
    owns, and those exist only once the flow does."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "space_id": "00000000-0000-0000-0000-000000000001",
                "name": "Municipality Intake Transcription",
                "description": "Transcribe and summarize citizen audio",
            }
        },
    )

    space_id: UUID
    name: FlowName
    description: str | None = None
    metadata_json: dict[str, Any] | None = None


@partial_model
class FlowUpdateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Municipality Intake Transcription v2",
                "description": "Transcribe, redact, and summarize citizen audio submissions.",
                "steps": [
                    {
                        "id": "00000000-0000-0000-0000-000000000101",
                        "assistant_id": "00000000-0000-0000-0000-000000000002",
                        "step_order": 1,
                        "user_description": "Transcribe incoming audio",
                        "input_source": "flow_input",
                        "input_type": "audio",
                        "output_mode": "transcribe_only",
                        "output_type": "text",
                    }
                ],
                "metadata_json": {"wizard": {"transcription_enabled": True}},
                "expected_revision": 3,
            }
        },
    )

    name: FlowName
    description: str | None
    steps: list[FlowStepUpdateRequest]
    metadata_json: dict[str, Any] | None | NotProvided = Field(default=NOT_PROVIDED)
    form_field_renames: dict[str, str] | None = Field(
        default=None,
        description=(
            "Run form fields this update renames, from the saved name to the name "
            "the field has in `metadata_json.form_schema`. Every read of a renamed "
            "field in the steps (prompts, input bindings, HTTP requests, template "
            "bindings, tool arguments) follows it. A saved field the new form no "
            "longer has and this map does not name is removed, and the update is "
            "refused with `flow_form_field_still_read` while a step reads it. A "
            "rename the form does not describe is refused with "
            "`flow_form_field_rename_invalid`."
        ),
        examples=[{"kommun": "ort"}],
    )
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description=(
            "The `draft_revision` the editor read before making these changes. "
            "When set, the update is refused with `400` and code `stale_revision` "
            "if the draft has moved on since; when omitted the write is fenced on "
            "the revision read at the start of this request."
        ),
    )


class FlowStepPublic(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, json_schema_extra={"example": FLOW_STEP_PUBLIC_EXAMPLE}
    )

    id: UUID | None = None
    assistant_id: UUID
    step_order: int
    timeout_seconds: int | None = None
    user_description: str | None = None
    input_source: FlowInputSource
    input_type: FlowInputType
    input_contract: dict[str, Any] | None = None
    output_mode: FlowOutputMode
    output_type: FlowOutputType
    output_contract: dict[str, Any] | None = None
    input_bindings: dict[str, Any] | None = None
    output_classification_override: int | None = None
    input_config: dict[str, Any] | None = None
    output_config: dict[str, Any] | None = None
    review_policy: FlowStepReviewPolicy | None = Field(
        default=None,
        description=FLOW_STEP_REVIEW_POLICY_DESCRIPTION,
    )
    created_at: datetime | None = None
    updated_at: datetime | None = None


class FlowPermissionsPublic(BaseModel):
    """What the caller may do with the flow: whether the access checks of
    each action let this caller through. The flow's state is the action's own
    concern: publishing an invalid draft, editing a published flow or running
    an unpublished one answers 400 with its own code."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={"example": FLOW_SPARSE_PUBLIC_EXAMPLE["permissions"]},
    )

    can_edit: bool = Field(
        description=(
            "Change the draft (`PATCH /flows/{id}/`, `PATCH /flows/{id}/editor/`): "
            "`flows_manage`, the space's permission to edit flows, and being "
            "the draft's owner, a space owner or a tenant admin. Never for a "
            "service key."
        ),
        examples=[True],
    )
    can_publish: bool = Field(
        description=(
            "Publish and unpublish (`POST /flows/{id}/publish/`, "
            "`/unpublish/`): as `can_edit`, with the space's permission to "
            "publish flows."
        ),
        examples=[True],
    )
    can_delete: bool = Field(
        description=(
            "Delete the flow (`DELETE /flows/{id}/`): as `can_edit`, with the "
            "space's permission to delete flows."
        ),
        examples=[False],
    )
    can_run: bool = Field(
        description=(
            "Start runs and upload their files (`POST /flows/{id}/runs/`): "
            "`flows_run` and read access to the flow; a service key in scope "
            "only for a published flow."
        ),
        examples=[True],
    )
    can_view_runs: bool = Field(
        description=(
            "Read the flow's runs (`GET /flows/{id}/runs/` and a run's status, "
            "steps and evidence): `flows_view` (or a service key in scope) and "
            "read access to the flow. Which runs the list shows follows the "
            "run rules."
        ),
        examples=[True],
    )


class FlowSparsePublic(BaseModel):
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={"example": FLOW_SPARSE_PUBLIC_EXAMPLE},
    )

    id: UUID
    tenant_id: UUID
    space_id: UUID
    space_name: str = Field(
        description=(
            "Name of the space the flow belongs to, as stored, so clients can "
            "group a list by space without reading spaces."
        ),
    )
    name: str
    description: str | None = None
    created_by_user_id: UUID | None = None
    owner_user_id: UUID | None = None
    published_version: int | None = None
    step_count: int = Field(description=FLOW_SPARSE_STEP_COUNT_DESCRIPTION)
    input_type: FlowRuntimeInputFormat | None = Field(
        default=None,
        description=FLOW_SPARSE_INPUT_TYPE_DESCRIPTION,
    )
    output_type: FlowOutputType | None = Field(
        default=None,
        description=FLOW_SPARSE_OUTPUT_TYPE_DESCRIPTION,
    )
    delivery: FlowOutputDelivery | None = Field(
        default=None,
        description=FLOW_SPARSE_DELIVERY_DESCRIPTION,
    )
    metadata_json: dict[str, Any] | None = None
    run_history_retention: FlowRunRetentionProjection = Field(
        description=FLOW_RUN_RETENTION_PROJECTION_DESCRIPTION,
    )
    run_input_file_retention_hours: int | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "run_input_file_retention_hours", "flow_run_input_file_retention_hours"
        ),
        description=(
            "Hours after the upload at which a file uploaded as input to a run "
            "of the Flow is removed automatically, while the run and what it "
            "produced stay until the run's own time. Null when uploaded files "
            "stay as long as the run."
        ),
    )
    permissions: FlowPermissionsPublic = Field(
        description=(
            "What the caller may do with this flow, by the same access checks "
            "the actions make, so a client can leave out what would be refused "
            "with 403."
        ),
    )
    created_at: datetime | None = None
    updated_at: datetime | None = None


class FlowPublic(FlowSparsePublic):
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={"example": FLOW_PUBLIC_EXAMPLE},
    )

    steps: list[FlowStepPublic]
    draft_revision: int = Field(
        description=(
            "Compare token for the next draft edit. Send it back as "
            "`expected_revision` on `PATCH /flows/{id}/`; a stale value returns "
            "`400` with code `stale_revision` instead of overwriting a newer draft."
        ),
    )


class StepRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    streamed: bool = Field(
        default=False,
        description=(
            "The step's audio was streamed to a live transcription session while "
            "it was recorded, so its live text is the requested transcript. Send it "
            "for that recording whether or not a `live_transcript_id` came back, "
            "and only for audio steps with files. When the live text cannot be "
            "used, the transcription model transcribes the files and the step's "
            "result gives `live_fallback_reason`."
        ),
    )
    live_transcript_id: UUID | None = Field(
        default=None,
        description=(
            "The `transcript_id` of the live session that heard this step's audio; "
            "only with `streamed`. It goes with the step's one file, or with every "
            "part in recording order and `single_recording`. Admission binds it to "
            "the files. A transcript that cannot be bound does not refuse the run: "
            "the step records why in `live_fallback_reason`."
        ),
    )
    single_recording: bool = Field(
        default=False,
        description=(
            "The step's audio files are the parts of one recording, listed in "
            "recording order in `file_ids`, such as a recorder that starts a new "
            "file every 20 minutes or again after a break; a break between parts "
            "is fine. Speakers are then labelled once across all parts, so one "
            "voice keeps one label. Only for audio steps; with one file it changes "
            "nothing. Leave it false for separate recordings."
        ),
    )
    file_ids: list[UUID] = Field(
        default_factory=lambda: cast(list[UUID], []),
        description=(
            "Uploaded file ids to attach to this specific step. Use the step ids "
            "from `GET /api/v1/flows/{id}/run-contract/` rather than sending all "
            "files to the first step. File order is preserved for this step after "
            "duplicate ids are collapsed by first occurrence."
        ),
    )


FLOW_RUN_CREATE_REQUEST_EXAMPLE: dict[str, Any] = {
    "expected_flow_version": 3,
    "input_payload_json": {"employee_name": "Alex Example"},
    "step_inputs": {
        "00000000-0000-0000-0000-000000000101": {
            "file_ids": ["00000000-0000-0000-0000-000000000701"]
        }
    },
}


class FlowRunCreateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_CREATE_REQUEST_EXAMPLE},
    )

    run_label: str | None = Field(
        default=None,
        description=(
            "Caller-supplied run label. Normalized to Unicode NFC and trimmed on "
            "creation; must contain 1–120 characters and no line breaks or control "
            "characters. Omitted or null, the run takes the value of the flow's "
            "form field with the role `run_label` (made one line and cut to 120 "
            "characters), else no label. The label is "
            "run metadata: the content-free list and status reads return it and "
            "the list searches it, so name the run rather than describe its content."
        ),
    )
    expected_flow_version: int | None = Field(
        default=None,
        description=(
            "Published flow version the caller prepared against. Send the "
            "`published_flow_version` returned by the run contract to avoid starting "
            "a run after the flow was republished with different inputs."
        ),
    )
    input_payload_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Combine the inline inputs from the published run contract in one object. "
            "Use each `form_fields` entry's `name` as its key. When `requires_text_input` "
            "is true, include nonblank `text`. The browser collects an object or array "
            "for each key in `json_input.keys`. For a flow without form fields or "
            "uploads, a direct read of the whole value (such as `flow_input.json`) "
            'can also take a scalar such as `{"json": 7}`. The `indata_json` alias, '
            "nested reads and the separate `check-json` endpoint need objects or arrays. "
            "Send the values again after a successful `check-json` request. Attach "
            "uploads separately through `step_inputs`."
        ),
    )
    step_inputs: dict[UUID, StepRunInput] | None = Field(
        default=None,
        description=(
            "Per-step runtime inputs keyed by the `step_id` from each entry in "
            "`steps_requiring_input`. To route uploads, put the returned file ids "
            "in `step_inputs[step_id].file_ids` in the order the step should read them."
        ),
    )
    speaker_labels: bool | None = Field(
        default=None,
        description=(
            "Whether this run's transcription labels speakers. Send it only when "
            "`transcription.speaker_labels.selectable` in the run contract is true; "
            "otherwise the request is refused with 422 "
            "`flow_run_speaker_labels_not_selectable`. Null or omitted uses the "
            "flow's default. Labelling speakers makes the run take longer."
        ),
    )
    max_speakers: Annotated[StrictInt, Field(ge=1)] | None = Field(
        default=None,
        description=(
            "An upper bound on how many speakers the transcription may find, for a "
            "run that labels speakers. Send it only when "
            "`transcription.max_speakers` in the run contract is present; for a run "
            "that labels no speakers the request is refused with 422 "
            "`flow_run_max_speakers_not_available`. It is an upper bound, not an "
            "exact count, because a recording part may hold fewer people. Null "
            "means automatic, even when the form or the flow sets a count; "
            "omitted uses the form's count field, else the flow's default "
            "(`transcription.max_speakers.default` in the run contract), else "
            "automatic. Whole numbers from 1 only."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def reject_removed_top_level_file_ids(cls, data: object) -> object:
        if isinstance(data, Mapping) and "file_ids" in data:
            raise BadRequestException(
                "Top-level file_ids is no longer supported. Call the run contract endpoint "
                "to find the target step id, then send uploaded files as "
                "step_inputs[step_id].file_ids.",
                code=FlowApiErrorCode.RUN_TOP_LEVEL_FILE_IDS_NOT_SUPPORTED.value,
                context={
                    "invalid_field": "file_ids",
                    "expected_field": "step_inputs[step_id].file_ids",
                    "contract_endpoint": "/api/v1/flows/{id}/run-contract/",
                },
            )
        return cast(object, data)


class FlowAssistantCreateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"example": {"name": "Flow Step Assistant"}}
    )

    name: str


class FlowAssistantUpdateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Flow Step Assistant",
                "prompt": {"text": "Summarize the extracted contract fields."},
            }
        },
    )

    name: str | None = None
    prompt: PromptCreate | None = None
    attachments: list[ModelId] | None = None
    groups: list[ModelId] | None = None
    websites: list[ModelId] | None = None
    integration_knowledge_list: list[ModelId] | None = None
    completion_model: ModelId | None = None
    completion_model_kwargs: ModelKwargs | None = None
    logging_enabled: bool | None = None
    description: str | None = None
    insight_enabled: bool | None = None
    data_retention_days: int | None = None
    metadata_json: dict[str, object] | None | NotProvided = Field(default=NOT_PROVIDED)
    icon_id: UUID | None | NotProvided = Field(default=NOT_PROVIDED)


@partial_model
class FlowEditorStepPatch(FlowStepUpdateRequest):
    """A sparse edit using the core's existing field types and validation."""

    model_config = ConfigDict(extra="forbid")


class FlowEditorStepChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step_id: UUID
    changes: FlowEditorStepPatch

    @model_validator(mode="after")
    def preserve_step_identity(self) -> Self:
        if self.changes.model_fields_set & {"id", "assistant_id", "step_order"}:
            raise ValueError("Sparse edits cannot change step identity or ordering.")
        return self


class FlowEditorAssistantChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assistant_id: UUID
    step_id: UUID | None = Field(
        default=None,
        description=(
            "The step whose assistant this changes. When other steps share the "
            "assistant, this step gets its own copy of it with the change, and "
            "the other steps keep the assistant as it was; the saved revision "
            "shows the step with its new `assistant_id`. Without `step_id` the "
            "change reaches every step that uses the assistant."
        ),
        examples=["00000000-0000-0000-0000-000000000102"],
    )
    changes: FlowAssistantUpdateRequest


class FlowEditorNewStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A name of blanks would leave the step unnamed.
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    configuration: FlowEditorStepPatch
    assistant: FlowAssistantUpdateRequest = Field(
        default_factory=FlowAssistantUpdateRequest
    )

    @model_validator(mode="after")
    def preserve_server_assigned_identity(self) -> Self:
        if self.configuration.model_fields_set & {"id", "assistant_id", "step_order"}:
            raise ValueError(
                "New steps receive their identity and order from the core."
            )
        return self


class FlowEditorStepSlot(BaseModel):
    """A place in the new step order: a saved step, or a new step by its index
    in ``new_steps``."""

    model_config = ConfigDict(extra="forbid")

    step_id: UUID | None = None
    new_step: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def name_exactly_one_step(self) -> Self:
        if (self.step_id is None) == (self.new_step is None):
            raise ValueError("A slot names either a saved step or a new step.")
        return self


class FlowEditorUpdateRequest(BaseModel):
    """One revision-fenced edit of the definition and its managed assistants.

    ``step_order``, when given, is the new order of the steps: the saved steps
    it leaves out are removed, and new steps sit where it places them (else
    they follow the saved steps). Reads of a step that moves follow it; a
    read that would lose its step refuses the edit."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "expected_revision": 4,
                "definition": {"description": "Summarize and file citizen letters."},
                "new_steps": [
                    {
                        "name": "Check the facts",
                        "configuration": {
                            "input_source": "previous_step",
                            "input_type": "text",
                            "output_mode": "compose_text",
                            "output_type": "text",
                        },
                        "assistant": {
                            "prompt": {"text": "Check the summary against the letter."}
                        },
                    }
                ],
                "step_order": [
                    {"step_id": "00000000-0000-0000-0000-000000000101"},
                    {"new_step": 0},
                    {"step_id": "00000000-0000-0000-0000-000000000102"},
                ],
                "step_edits": [
                    {
                        "step_id": "00000000-0000-0000-0000-000000000102",
                        "changes": {"user_description": "Write the reply"},
                    }
                ],
            }
        },
    )

    expected_revision: int = Field(ge=0)
    new_steps: list[FlowEditorNewStep] = Field(
        default_factory=list[FlowEditorNewStep], max_length=256
    )
    step_order: list[FlowEditorStepSlot] | None = Field(default=None, max_length=256)
    step_edits: list[FlowEditorStepChange] = Field(
        default_factory=list[FlowEditorStepChange], max_length=256
    )
    definition: FlowUpdateRequest
    assistants: list[FlowEditorAssistantChange] = Field(
        default_factory=list[FlowEditorAssistantChange], max_length=256
    )

    @model_validator(mode="after")
    def validate_revision_and_assistants(self) -> Self:
        if self.definition.expected_revision not in (None, self.expected_revision):
            raise ValueError("Definition and editor revisions must agree.")
        if (
            self.step_edits or self.new_steps
        ) and "steps" in self.definition.model_fields_set:
            raise ValueError("Use sparse step edits or a full replacement, not both.")
        step_ids = [change.step_id for change in self.step_edits]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("A step can only be updated once per edit.")
        ids = [(change.assistant_id, change.step_id) for change in self.assistants]
        if len(ids) != len(set(ids)):
            raise ValueError("An assistant can only be updated once per edit.")
        if self.step_order is not None:
            if "steps" in self.definition.model_fields_set:
                raise ValueError("Use step_order or a full replacement, not both.")
            placed_ids = [slot.step_id for slot in self.step_order if slot.step_id]
            if len(placed_ids) != len(set(placed_ids)):
                raise ValueError("A step can only be placed once.")
            placed_new = sorted(
                slot.new_step for slot in self.step_order if slot.new_step is not None
            )
            if placed_new != list(range(len(self.new_steps))):
                raise ValueError("step_order must place every new step once.")
            if {change.step_id for change in self.step_edits} - set(placed_ids):
                raise ValueError("A step the edit removes cannot also be changed.")
        return self


# A security-classification preview evaluates the same fields and writes
# nothing, so its candidates take `FlowAssistantUpdateRequest` without the fence.
class FlowAssistantPatchRequest(FlowAssistantUpdateRequest):
    """A flow assistant update: its fields and the draft revision it is fenced on."""

    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description=(
            "The flow's `draft_revision` the editor read before making this "
            "change. A step's assistant is part of the flow's draft: the update "
            "advances `draft_revision` by one, and is refused with `400` and "
            "code `stale_revision` if the draft has moved on since; when omitted "
            "the write is fenced on the revision read at the start of this "
            "request."
        ),
    )


class FlowAssistantPublic(InDB, ResourcePermissionsMixin):
    """Public Flow-managed assistant projection without MCP configuration."""

    model_config = ConfigDict(from_attributes=True)

    name: str
    prompt: PromptPublic | None = None
    space_id: UUID
    completion_model_kwargs: ModelKwargs
    logging_enabled: bool | None
    attachments: list[FilePublic]
    allowed_attachments: FileRestrictions
    groups: list[CollectionPublic]
    websites: list[WebsitePublic]
    integration_knowledge_list: list[IntegrationKnowledgePublic]
    completion_model: CompletionModelSparse | None = None
    published: bool = False
    user: UserSparse
    tools: UseTools
    type: AssistantType
    model_info: ModelInfo | None = None
    description: str | None = None
    icon_id: UUID | None = None
    insight_enabled: bool
    data_retention_days: int | None = None
    metadata_json: dict[str, object] | None = None
    is_help_assistant: bool = False


class FlowAssistantUpdatePublic(FlowAssistantPublic):
    """The updated assistant and the flow draft revision its update produced."""

    draft_revision: int = Field(
        ge=0,
        description=(
            "The flow's `draft_revision` after this update. Send it as "
            "`expected_revision` with the next change to the flow or to one of "
            "its assistants."
        ),
    )


class FlowRunTokenUsagePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    num_tokens_input: int = Field(
        ge=0,
        description=(
            "Recorded input tokens consumed by the run, including provider-reported "
            "and estimated counts."
        ),
    )
    num_tokens_output: int = Field(
        ge=0,
        description=(
            "Recorded output tokens consumed by the run, including provider-reported "
            "and estimated counts."
        ),
    )
    num_tokens_total: int = Field(
        ge=0,
        description="Total recorded input and output tokens consumed by the run.",
    )
    input_completeness: Literal["complete", "incomplete"] = Field(
        description=(
            "Whether every contributing provider call has a recorded input token count."
        ),
    )
    output_completeness: Literal["complete", "incomplete"] = Field(
        description=(
            "Whether every contributing provider call has a recorded output token "
            "count."
        ),
    )


class FlowRunTranscriptionUsagePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    audio_seconds: float = Field(
        ge=0,
        description=(
            "Audio this run sent to a transcription provider, summed over every "
            "completed request in every attempt. Rejected requests contribute "
            "nothing. This is what was sent, not a price and not proof of billing."
        ),
    )
    completeness: Literal["complete", "incomplete"] = Field(
        description=(
            "Whether every transcription request this run made reached a known "
            "outcome. `incomplete` means the total is a lower bound: a request "
            "may have been charged without Eneo learning its result."
        ),
    )
    recording_seconds: float | None = Field(
        default=None,
        ge=0,
        description=(
            "Length of the audio the run's transcription steps read, as measured "
            "by those steps. Unlike `audio_seconds` it counts each recording "
            "once, however many providers it was sent to. Null when no step "
            "measured its audio."
        ),
    )


class FlowRunStartedByPublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": FLOW_RUN_STARTED_BY_PUBLIC_EXAMPLE,
            "examples": [
                FLOW_RUN_STARTED_BY_PUBLIC_EXAMPLE,
                {
                    "principal_type": "service_key",
                    "id": "00000000-0000-0000-0000-000000000040",
                    "display_name": "Case intake integration",
                    "email": None,
                },
            ],
        },
    )

    principal_type: PrincipalType = Field(
        description=(
            "Who started the run: `user` for a person (also through a module "
            "session or a personal API key) or `service_key` for a service key."
        ),
    )
    id: UUID = Field(
        description=(
            "For `user`, the user's id. For `service_key`, the id of the "
            "service principal behind the key, which stays the same when the "
            "key is rotated. Compare it with your own id to tell whether you "
            "started the run: retrying a failed run requires the principal "
            "that started it."
        ),
    )
    display_name: str | None = Field(
        description=(
            "Name to show for the starter: the user's username, else their "
            "email, or the service key's name. Null when the account can no "
            "longer be read."
        ),
    )
    email: str | None = Field(
        default=None,
        description="The user's email. Always null for a service key.",
    )


class FlowRunSummaryPublic(BaseModel):
    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_SUMMARY_PUBLIC_EXAMPLE},
    )

    id: UUID = Field(
        description=(
            "Durable run identifier. Use it as the `{run_id}` path segment for "
            "polling, review, cancel, and artifact requests."
        ),
    )
    flow_id: UUID = Field(description="Identifier of the flow that owns this run.")
    flow_version: int = Field(
        description=(
            "Published flow version this run is pinned to. It is the version the "
            "run executes against even after the flow is republished."
        ),
    )
    principal_type: PrincipalType | None = Field(
        default=None,
        description=(
            "Principal kind that created the run, once resolved. Service-key "
            "callers only see runs their own key created."
        ),
    )
    started_by: FlowRunStartedByPublic | None = Field(
        default=None,
        description=(
            "Who started the run, by id and name. It is shown to every caller "
            "who may see the run: the starter, tenant admins, and admins and "
            "owners of the flow's space. A service key sees only runs it "
            "started, so only its own name. Null when the run has no resolved "
            "principal."
        ),
    )
    run_label: str | None = Field(
        default=None,
        min_length=1,
        max_length=ONE_LINE_TEXT_MAX_CHARS,
        description=(
            "The run's name, as the caller supplied it on creation or else the "
            "value of the flow's form field with the role `run_label` (NFC, "
            "trimmed, one line). It also heads the names of the documents the run "
            "generates. It is run metadata, not run content: it is returned by the "
            "content-free list and status reads and matched by the list's "
            "`search`, so it should name the run (a case number, a meeting), not "
            "carry what the run is about. Null when the run has none."
        ),
        examples=["Case 123"],
    )
    run_date: date | None = Field(
        default=None,
        description=(
            "The day the run is about (a meeting's), from the value of the flow's "
            "form field with the role `run_date`. Run metadata like `run_label`; "
            "null when the flow has no such field or it was left empty."
        ),
        examples=["2026-10-01"],
    )
    tenant_id: UUID = Field(description="Tenant that owns the run and its data.")
    trace_id: UUID = Field(
        description=(
            "Correlation id shared by this run's audit and evidence records. Quote "
            "it in support requests."
        ),
    )
    revision: int = Field(
        description=("Monotonic run lifecycle compare token."),
    )
    purpose: Literal["production", "test"] = Field(
        description="Immutable purpose recorded when the run was created.",
    )
    status: FlowRunStatus = Field(
        description=(
            "Current lifecycle status. `queued` and `running` are active, "
            "`awaiting_review` means a human review checkpoint is open and the run "
            "will not advance until it is approved and resumed, and `completed`, "
            "`failed`, and `cancelled` are terminal. Call "
            "`GET {api_prefix}/flows/runs/status-capabilities/` for the machine-readable "
            "matrix that says which statuses to keep polling, cancel, or redispatch."
        ),
    )
    dispatch_pending_since: datetime | None = Field(
        default=None,
        description=(
            "Stable timestamp when the most recent queue-entry dispatch epoch "
            "began. It does not move when dispatch is retried."
        ),
    )
    dispatch_attempt_count: int = Field(
        ge=0,
        description=(
            "Broker dispatch attempts claimed in the most recent queue-entry "
            "dispatch epoch."
        ),
    )
    dispatch_last_attempt_at: datetime | None = Field(
        default=None,
        description="Timestamp of the latest claimed broker dispatch attempt.",
    )
    dispatch_last_error: FlowRunDispatchError | None = Field(
        default=None,
        description=(
            "Last bounded, secret-free diagnosis for the most recent dispatch "
            "epoch. A later successful dispatch preserves this diagnostic."
        ),
    )
    dispatch_next_attempt_at: datetime | None = Field(
        default=None,
        description=(
            "Sole dispatch eligibility clock. It remains set while a queued broker "
            "delivery awaits worker claim or bounded recovery, and becomes null "
            "after claim, exhaustion, or another lifecycle transition."
        ),
    )
    dispatched_at: datetime | None = Field(
        default=None,
        description=(
            "Timestamp when this dispatch epoch first became possibly accepted: either "
            "the broker confirmed acceptance or a later claim proved an earlier "
            "attempt ended without a durable rejection receipt."
        ),
    )
    dispatch_exhausted_at: datetime | None = Field(
        default=None,
        description=(
            "Timestamp when bounded attempts were exhausted for this dispatch epoch."
        ),
    )
    cancelled_at: datetime | None = Field(
        default=None,
        description="When the run was cancelled. Null unless `status` is `cancelled`.",
    )
    started_at: datetime | None = Field(
        default=None,
        description="When a worker began executing the first step. Null while queued.",
    )
    finished_at: datetime | None = Field(
        default=None,
        description="When the run reached a terminal status. Null while non-terminal.",
    )
    job_id: UUID | None = Field(
        default=None,
        description=(
            "Background job that owns the current execution attempt. Diagnostic "
            "only; it is not addressable through the public API."
        ),
    )
    created_at: datetime = Field(description="When the run row was created.")
    updated_at: datetime = Field(
        description="When the run row last changed. It moves on every status change."
    )


_STATUS_COUNT_DESCRIPTION = (
    "Listed runs with status `{status}`, within `mine` and `search` and before "
    "any `status` filter."
)


class FlowRunStatusCountsPublic(BaseModel):
    """How many listed runs have each status, every status included."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_STATUS_COUNTS_PUBLIC_EXAMPLE},
    )

    queued: int = Field(
        ge=0, description=_STATUS_COUNT_DESCRIPTION.format(status="queued")
    )
    running: int = Field(
        ge=0, description=_STATUS_COUNT_DESCRIPTION.format(status="running")
    )
    awaiting_review: int = Field(
        ge=0, description=_STATUS_COUNT_DESCRIPTION.format(status="awaiting_review")
    )
    completed: int = Field(
        ge=0, description=_STATUS_COUNT_DESCRIPTION.format(status="completed")
    )
    failed: int = Field(
        ge=0, description=_STATUS_COUNT_DESCRIPTION.format(status="failed")
    )
    cancelled: int = Field(
        ge=0, description=_STATUS_COUNT_DESCRIPTION.format(status="cancelled")
    )


class FlowRunListItemPublic(FlowRunSummaryPublic):
    """Run metadata and recorded provider usage, without run content."""

    token_usage: FlowRunTokenUsagePublic | None = None
    transcription_usage: FlowRunTranscriptionUsagePublic | None = None


class FlowRunListPublic(BaseModel):
    """One page of a flow's run history."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": PAGINATED_FLOW_RUN_RESPONSE_EXAMPLE},
    )

    items: list[FlowRunListItemPublic] = Field(
        description="The returned page of runs, in the requested order."
    )
    count: int = Field(description="Number of runs in `items`, not a total.")
    has_more: bool = Field(
        description="Whether another page exists after the returned offset window."
    )
    status_counts: FlowRunStatusCountsPublic | None = Field(
        description=(
            "How many runs the caller may list have each status, counted over every "
            "page within `mine` and `search` and without the `status` filter, so a "
            "status filter can show what each choice would leave. Counted when the "
            "page is read; a run can move on before the next read. Null only when "
            "the request passed `include_status_counts=false`."
        ),
    )


class FlowRunPublic(FlowRunSummaryPublic):
    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_PUBLIC_EXAMPLE},
    )

    error: FlowRunError | None = Field(
        default=None,
        description=(
            "Structured terminal run error available only through audited detail "
            "and evidence reads. API consumers should branch on `error.code`; null "
            "means the run has no terminal run-level error."
        ),
    )
    input_payload_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Inline input accepted at creation, including normalized form fields, "
            "free text and JSON when supplied. Step results reference uploaded files."
        ),
    )
    speaker_labels: bool | None = Field(
        default=None,
        description=(
            "The run's speaker-label setting, settled when the run was created: "
            "true when the flow requires labels, else the run's own choice, else "
            "the flow's default at that time. Null when the run recorded no "
            "setting: the flow offers no speaker-label option, or the run "
            "predates recording it; a new run then follows the flow's current "
            "default. When true or false, a new run keeps the setting by sending "
            "it as `speaker_labels`, only when the run contract's "
            "`transcription.speaker_labels.selectable` is true."
        ),
    )
    max_speakers: int | None = Field(
        default=None,
        ge=1,
        description=(
            "The upper bound on speakers the run settled at creation: its own "
            "`max_speakers`, else the form's speaker-count field, else the "
            "flow's default. Null when the bound is automatic or the run labels "
            "no speakers. Send it as "
            "`max_speakers` to start a new run with the same bound."
        ),
    )
    result: FlowRunResultPublic | None = Field(
        default=None,
        description=(
            "Typed successful final result. Null while the run is incomplete or "
            "when it ended without a successful final result."
        ),
    )
    result_files: list[FlowRunStepResultFile] = Field(
        default_factory=lambda: cast(list[FlowRunStepResultFile], []),
        description=(
            "Every downloadable file produced by the current attempt of any step, "
            "including files the final result does not carry. Download one with "
            "`POST {api_prefix}/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/` "
            "using its `file_id`, and only when its `availability` is `available`."
        ),
    )
    deliverables: list[FlowRunDeliverable] = Field(
        default_factory=lambda: cast(list[FlowRunDeliverable], []),
        description=(
            "Every text and document the run delivered, in step order, each "
            "with its label: the run contract's `deliverables` for this run. "
            "Branch on `kind`: an `artifact` lists its files, a `text` has no "
            "`files` and its text is the step's output. Read `result` for the "
            "terminal output alone. An `artifact` lists only the step's "
            "document files, while `result.files` lists every current file of "
            "the last step. Download a file with its `file_id` through "
            "`POST {api_prefix}/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/`, "
            "and only when its `availability` is `available`. Empty until the "
            "run has completed."
        ),
    )
    transcription_usage: FlowRunTranscriptionUsagePublic | None = Field(
        default=None,
        description=(
            "Audio this run sent to a transcription provider, or null when it "
            "made no transcription requests. Independent of `token_usage`: "
            "transcription is not metered in tokens."
        ),
    )
    token_usage: FlowRunTokenUsagePublic | None = Field(
        default=None,
        description=(
            "Aggregated recorded token usage for every model attempt in this run. "
            "Null when no token-metered call exists or retention left no recoverable "
            "count."
        ),
    )


class FlowRunWebhookDeliveryPublic(BaseModel):
    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_WEBHOOK_DELIVERY_EXAMPLE},
    )

    id: UUID
    step_id: UUID
    step_order: int = Field(ge=1)
    attempt_no: int = Field(ge=1)
    delivery_status: Literal["pending", "delivered", "dead_lettered"]
    delivery_attempts: int = Field(
        ge=0,
        description="Persisted delivery attempts charged when the sender claims work.",
    )
    next_delivery_at: datetime | None = None
    delivered_at: datetime | None = None
    dead_lettered_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class FlowRunWebhookDeliveryStatePublic(FlowRunWebhookDeliveryPublic):
    """A delivery as it stands when read. The run's evidence keeps the
    delivery's record without it."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_WEBHOOK_DELIVERY_STATE_EXAMPLE},
    )

    state: FlowWebhookDeliveryState = Field(
        description=(
            "Where the delivery stands when read. `sending`: not tried yet, "
            "an attempt is being sent, or the next one is due. "
            "`retry_scheduled`: an attempt failed and the next is at "
            "`next_delivery_at`, still ahead. `delivered` and "
            "`dead_lettered` are final, as in `delivery_status`. Branch on "
            "this rather than on `delivery_attempts`, which counts an "
            "attempt while it is being sent."
        ),
    )


class FlowRunStatusPublic(FlowRunSummaryPublic):
    """A run's status as polled: its lifecycle and where its outbound
    delivery stands, without run content."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_STATUS_PUBLIC_EXAMPLE},
    )

    input_files_revision: str | None = Field(
        default=None,
        description=(
            "Opaque cache key for the run's input file bindings. When it changes, "
            "refresh steps and evidence even if the run has finished."
        ),
    )
    result_delivery: FlowRunWebhookDeliveryStatePublic | None = Field(
        default=None,
        description=(
            "The latest delivery of the run's last step when that step sends "
            "over HTTP (the run's result, or its own answer with a plain POST); "
            "null when the run has none yet or its last step sends nothing. "
            "It names no address, header or content. The same delivery is "
            "last in the detail's `webhook_deliveries`."
        ),
    )


FLOW_RUN_ERROR_PUBLIC_EXAMPLE: dict[str, Any] = {
    "schema_version": 1,
    "code": FlowApiErrorCode.STEP_TIMEOUT.value,
    "message": "Step 2 exceeded its execution budget during provider_request.",
    "source": "executor_failed",
    "step_order": 2,
    "retryable": False,
    "details": {"phase": "provider_request", "provider_work_may_have_completed": True},
    "user_action": (
        "Check the run before retrying and ask the flow author to raise the "
        "step's time budget or reduce the input."
    ),
    "consumer_action": (
        "Do not auto-retry because an in-flight provider request may still "
        "complete and bill; inspect the run, then raise the step's "
        "timeout_seconds or reduce the input before a new run."
    ),
}


class FlowRunErrorPublic(FlowRunError):
    """A run's terminal error with the Flow error taxonomy's guidance for its code."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        json_schema_extra={
            "description": (
                "Structured terminal run error with the error taxonomy's guidance "
                "for its code. Clients should branch on `code`, not on the "
                "human-readable message."
            ),
            "examples": [FLOW_RUN_ERROR_PUBLIC_EXAMPLE],
        },
    )

    user_action: str | None = Field(
        description=(
            "What the person who started or reviews the run can do, from the Flow "
            "error taxonomy (the errors reference's guidance), in English. A "
            "localized client shows its own catalog's sentence for `code` and "
            "falls back to this. Null for a code the taxonomy does not list."
        ),
        examples=["Ask an administrator to configure document rendering."],
    )
    consumer_action: str | None = Field(
        description=(
            "What an API client should do about this error, from the Flow error "
            "taxonomy, in English. Null for a code the taxonomy does not list."
        ),
        examples=[
            "Configure the shared tool runtime before publishing or starting a run."
        ],
    )

    @classmethod
    def with_guidance(cls, error: FlowRunError) -> "FlowRunErrorPublic":
        entry = FLOW_ERROR_TAXONOMY.get(FlowApiErrorCode(error.code))
        return cls.model_validate(
            {
                **error.model_dump(),
                "user_action": entry.user_action if entry else None,
                "consumer_action": entry.consumer_action if entry else None,
            }
        )


FLOW_RUN_EVIDENCE_ACCESS_PUBLIC_EXAMPLE: dict[str, Any] = {
    "can_read_evidence": True,
    "can_export_redacted": True,
    "can_export_raw": False,
    "read_refusal_code": None,
    "redacted_export_refusal_code": None,
    "raw_export_refusal_code": "flow_run_evidence_raw_export_forbidden",
}

_EVIDENCE_REFUSAL_CODE_DESCRIPTION = (
    "The `code` {route} would refuse this caller with (`flow_run_access_denied`, "
    "`flow_run_evidence_forbidden`, `flow_run_evidence_export_disabled`, "
    "`flow_run_evidence_raw_export_forbidden` or `insufficient_tenant_permission`), "
    "or null when it would answer."
)


class FlowRunEvidenceAccessPublic(BaseModel):
    """What the caller may do with this run's evidence, decided when the run
    detail is read by the same run access policy the evidence routes use."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_EVIDENCE_ACCESS_PUBLIC_EXAMPLE},
    )

    can_read_evidence: bool = Field(
        description=(
            "Whether `GET .../runs/{run_id}/evidence/` and the provider-call pages "
            "would answer this caller. Offer the trace only when true."
        ),
    )
    can_export_redacted: bool = Field(
        description=(
            "Whether the redacted evidence export (`.../evidence/export` with "
            "`detail=redacted`) would answer this caller. It includes the flow's "
            "export setting."
        ),
    )
    can_export_raw: bool = Field(
        description=(
            "Whether the raw evidence export (`detail=raw` with a reason) would "
            "answer this caller. It includes the flow's export setting and the "
            "classification-3 rule: evidence held to classification 3 (the space's "
            "level now or the level the run recorded) is exported raw only to "
            "space owners, tenant admins, and the roles the tenant's evidence "
            "policy allows."
        ),
    )
    read_refusal_code: str | None = Field(
        description=_EVIDENCE_REFUSAL_CODE_DESCRIPTION.format(
            route="the evidence read"
        ),
        examples=[None, "insufficient_tenant_permission"],
    )
    redacted_export_refusal_code: str | None = Field(
        description=_EVIDENCE_REFUSAL_CODE_DESCRIPTION.format(
            route="the redacted export"
        ),
        examples=[None, "flow_run_evidence_export_disabled"],
    )
    raw_export_refusal_code: str | None = Field(
        description=_EVIDENCE_REFUSAL_CODE_DESCRIPTION.format(route="the raw export"),
        examples=[None, "flow_run_evidence_raw_export_forbidden"],
    )


def _completed_run_document_example(
    *, step: int, file: int, name: str
) -> dict[str, Any]:
    return {
        "flow_run_id": "00000000-0000-0000-0000-000000000301",
        "flow_id": "00000000-0000-0000-0000-000000000001",
        "tenant_id": "00000000-0000-0000-0000-000000000010",
        "step_result_id": f"00000000-0000-0000-0000-00000000045{step}",
        "step_id": f"00000000-0000-0000-0000-00000000010{step}",
        "step_order": step,
        "attempt_no": 1,
        "file_id": f"00000000-0000-0000-0000-00000000070{file}",
        "ordinal": 0,
        "source": "declared_artifact",
        "name": name,
        "checksum": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "size": 14012,
        "mimetype": (
            "application/pdf"
            if name.endswith(".pdf")
            else "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
        "file_type": "document",
        "availability": "available",
    }


_SUMMARY_DOCUMENT_EXAMPLE = _completed_run_document_example(
    step=2, file=2, name="Summary Alex Example 2026-03-17.pdf"
)
_REPORT_DOCUMENT_EXAMPLE = _completed_run_document_example(
    step=4, file=3, name="Report Alex Example 2026-03-17.docx"
)

FLOW_RUN_DETAIL_PUBLIC_EXAMPLE: dict[str, Any] = {
    **FLOW_RUN_PUBLIC_EXAMPLE,
    "status": "completed",
    "dispatch_pending_since": None,
    "dispatch_attempt_count": 1,
    "dispatch_last_attempt_at": "2026-03-17T10:05:01Z",
    "dispatch_next_attempt_at": None,
    "dispatched_at": "2026-03-17T10:05:01Z",
    "started_at": "2026-03-17T10:05:02Z",
    "finished_at": "2026-03-17T10:06:10Z",
    "updated_at": "2026-03-17T10:06:10Z",
    "result": {"kind": "artifact", "files": [_REPORT_DOCUMENT_EXAMPLE]},
    "result_files": [_SUMMARY_DOCUMENT_EXAMPLE, _REPORT_DOCUMENT_EXAMPLE],
    "deliverables": [
        {
            "kind": "artifact",
            "step_id": _SUMMARY_DOCUMENT_EXAMPLE["step_id"],
            "step_order": 2,
            "label": "Summary",
            "output_type": "pdf",
            "files": [_SUMMARY_DOCUMENT_EXAMPLE],
        },
        {
            "kind": "artifact",
            "step_id": _REPORT_DOCUMENT_EXAMPLE["step_id"],
            "step_order": 4,
            "label": "Report",
            "output_type": "docx",
            "files": [_REPORT_DOCUMENT_EXAMPLE],
        },
    ],
    "webhook_deliveries": [FLOW_RUN_WEBHOOK_DELIVERY_STATE_EXAMPLE],
    "evidence_access": FLOW_RUN_EVIDENCE_ACCESS_PUBLIC_EXAMPLE,
}


class FlowRunDetailPublic(FlowRunPublic):
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={"example": FLOW_RUN_DETAIL_PUBLIC_EXAMPLE},
    )

    webhook_deliveries: list[FlowRunWebhookDeliveryStatePublic] = Field(
        description=(
            "Secret-free outbound HTTP delivery attempts for this run. The field is always "
            "present and is empty unless the flow's final step was authored with outbound "
            "HTTP delivery. Eneo has no inbound webhook subscription surface, so this "
            "reports deliveries the flow author configured, never callbacks a client "
            "registered."
        ),
    )
    # The detail narrows the error to its subclass with guidance; responses are
    # never written to, so the override cannot be misused.
    error: FlowRunErrorPublic | None = Field(  # pyright: ignore[reportIncompatibleVariableOverride]
        default=None,
        description=(
            "Structured terminal run error, with the error taxonomy's `user_action` "
            "and `consumer_action` for its code. API consumers should branch on "
            "`error.code`; null means the run has no terminal run-level error."
        ),
    )
    evidence_access: FlowRunEvidenceAccessPublic = Field(
        description=(
            "What this caller may do with the run's evidence (read the trace, export "
            "it redacted or raw), so a client offers only what the evidence routes "
            "would allow instead of approximating their rules. Computed for the "
            "caller when the detail is read."
        ),
    )


class FlowRunReviewCheckpointPublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_RUN_REVIEW_CHECKPOINT_PUBLIC_EXAMPLE}
    )

    id: UUID
    tenant_id: UUID
    flow_id: UUID
    flow_run_id: UUID
    step_id: UUID
    step_order: int
    attempt_no: int
    state: FlowRunReviewCheckpointState
    revision: int
    schema_version: int = Field(
        description=(
            "Version of the persisted checkpoint payload contract. Clients must "
            "treat unsupported versions as non-editable."
        ),
    )
    original_payload_json: dict[str, Any] | None = None
    current_payload_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Current reviewed step output as it is persisted. For a `text` step "
            "`text` is the output itself; for a `json` step `structured` is the "
            "output and conforms to `output_contract`, while `text` is the "
            "server-derived rendering of it. Other keys are runtime-owned "
            "metadata. Edits submit the output value alone, never this object."
        ),
    )
    step_label: str | None = Field(
        default=None,
        description=(
            "Immutable snapshot of the reviewed step label. Null when the step had no label."
        ),
    )
    review_mode: FlowStepReviewMode = Field(
        description="Immutable snapshot of the reviewed step's review mode.",
    )
    output_type: FlowOutputType = Field(
        description="Immutable snapshot of the reviewed step's output type.",
    )
    output_contract: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Immutable snapshot of the reviewed step's output contract. Null means "
            "the step had no output contract."
        ),
    )
    citation_summary: FlowCitationSummaryPublic | None = None
    next_step_ids: list[UUID] | None = None
    requester_user_id: UUID | None = None
    requester_service_principal: FlowServicePrincipalActorPublic | None = None
    requester_principal_type: PrincipalType
    decided_by_user_id: UUID | None = None
    decided_by_service_principal: FlowServicePrincipalActorPublic | None = None
    decided_by_principal_type: PrincipalType | None = None
    edited_at: datetime | None = None
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    resumed_at: datetime | None = None
    cancelled_at: datetime | None = None
    expires_at: datetime | None = Field(
        default=None,
        description=(
            "Review submission deadline for this unresolved review checkpoint. "
            "Mutating the checkpoint after this timestamp returns `400` with code "
            "`flow_review_expired`; the active-checkpoint endpoint may briefly show "
            "the checkpoint until the background reconciler cancels the run. "
            "Approved checkpoints can still be resumed after this timestamp because "
            "the human decision was already persisted. Null only for legacy "
            "checkpoints created before review expiry was persisted."
        ),
    )
    expired_at: datetime | None = Field(
        default=None,
        description=(
            "Set when the platform terminalized this unresolved checkpoint because "
            "the review deadline passed. Null while the checkpoint is still active, "
            "approved, rejected, cancelled for another reason, or from legacy data "
            "without persisted expiry state."
        ),
    )
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_principal_actors(self) -> Self:
        _validate_public_principal_actor_shape(
            label="requester",
            principal_type=self.requester_principal_type,
            user_id=self.requester_user_id,
            service_principal=self.requester_service_principal,
            required=True,
        )
        _validate_public_principal_actor_shape(
            label="decider",
            principal_type=self.decided_by_principal_type,
            user_id=self.decided_by_user_id,
            service_principal=self.decided_by_service_principal,
            required=False,
        )
        return self


class FlowRunReviewCheckpointEditRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_RUN_REVIEW_CHECKPOINT_EDIT_REQUEST_EXAMPLE},
    )

    expected_checkpoint_revision: int = Field(
        ge=1,
        description=(
            "Checkpoint revision observed by the reviewer. Stale values return "
            "`400` with code `flow_review_stale_revision`."
        ),
    )
    edited_value: str | dict[str, JsonValue] | list[JsonValue] = Field(
        description=(
            "The corrected step output itself, not a payload envelope and not a JSON "
            "Patch document. Send a string for a `text` output step and a JSON object "
            "or array for a `json` output step; the other shape returns `400` with code "
            "`typed_io_validation_failed`. For a JSON step the value must satisfy the "
            "checkpoint `output_contract` when one exists, and the persisted `text` "
            "rendering is derived from it, so the two can never disagree. Runtime-owned "
            "payload metadata is preserved from the stored checkpoint and is never "
            "accepted from the client. Only checkpoints whose `review_mode` is `edit` "
            "accept this request, and an output already stored as a generated file "
            "cannot be edited: both return `400` with code "
            "`flow_review_edit_not_allowed` and "
            "`flow_review_edit_file_backed_unsupported` respectively. A value whose "
            "text rendering exceeds the inline UTF-8 output limit returns "
            "`flow_review_edit_output_too_large`."
        )
    )


class FlowRunReviewCheckpointApproveRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": FLOW_RUN_REVIEW_CHECKPOINT_APPROVE_REQUEST_EXAMPLE
        },
    )

    expected_checkpoint_revision: int = Field(
        ge=1,
        description=(
            "Checkpoint revision observed by the approver. Stale values return "
            "`400` with code `flow_review_stale_revision`."
        ),
    )


class FlowRunReviewCheckpointRejectRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": FLOW_RUN_REVIEW_CHECKPOINT_REJECT_REQUEST_EXAMPLE
        },
    )

    expected_checkpoint_revision: int = Field(
        ge=1,
        description=(
            "Checkpoint revision observed by the reviewer. Stale values return "
            "`400` with code `flow_review_stale_revision`."
        ),
    )
    reason: str = Field(
        min_length=1,
        max_length=FLOW_REVIEW_REJECT_REASON_MAX_LENGTH,
        description=(
            "Human-readable rejection reason stored with the run audit trail. "
            "Surrounding whitespace is trimmed before the reason is checked and "
            "stored. Blank reasons return `400` with code "
            "`flow_review_reject_reason_required`; reasons longer than 1024 "
            "characters (Unicode code points) after trimming return `400` with "
            "code `flow_review_reject_reason_too_long` and "
            "`context.max_length`."
        ),
        examples=["The summary names the wrong case number."],
    )

    @field_validator("reason", mode="before")
    @classmethod
    def _normalize_reason(cls, value: object) -> object:
        # Before the length constraints, so a refusal keeps the flow's own
        # `400` codes instead of a generic validation error.
        if isinstance(value, str):
            return normalize_review_reject_reason(value)
        return value


class FlowRunReviewCheckpointResumeRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": FLOW_RUN_REVIEW_CHECKPOINT_RESUME_REQUEST_EXAMPLE
        },
    )

    expected_checkpoint_revision: int = Field(
        ge=1,
        description=(
            "Approved checkpoint revision to resume from. Use the latest revision "
            "returned by approve or active-checkpoint polling."
        ),
    )


class FlowRunReviewCheckpointResumeResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": FLOW_RUN_REVIEW_CHECKPOINT_RESUME_RESPONSE_EXAMPLE
        }
    )

    checkpoint: FlowRunReviewCheckpointPublic
    run: FlowRunPublic


class FlowStepDiagnosticPublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "code": "runtime_input_consumed",
                "message": "Uploaded audio file was used.",
                "severity": "info",
            }
        },
    )

    code: str = Field(description="Stable diagnostic code.")
    message: str = Field(description="Human-readable diagnostic message.")
    severity: StepDiagnosticSeverity = Field(
        default="warning",
        description="Diagnostic severity.",
    )


def _empty_runtime_input_file_ids() -> list[UUID]:
    return []


class FlowRunStepInputFilePublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "file_id": "00000000-0000-0000-0000-000000000701",
                "name": "annual-review.mp3",
                "mimetype": "audio/mpeg",
            }
        },
    )

    file_id: UUID = Field(
        description=(
            "The file's id, as listed in `runtime_input_file_ids`. Download it "
            "with the run's input-file signed URL endpoint."
        ),
    )
    name: str = Field(description="The file's name as it was uploaded.")
    mimetype: str | None = Field(
        description="The file's MIME type, or null when none was recorded.",
    )
    has_text: bool | None = Field(
        default=None,
        description=(
            "Whether this attempt found any non-blank text in this document. "
            "True does not imply every page was readable. Null for other input "
            "formats or when the result is unknown, including older workbooks "
            "where the filename alone could count as text."
        ),
    )


class FlowRunStepPublic(BaseModel):
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={"example": FLOW_RUN_STEP_PUBLIC_EXAMPLE},
    )

    id: UUID | None = None
    flow_run_id: UUID
    flow_id: UUID
    tenant_id: UUID
    step_id: UUID
    step_order: int
    assistant_id: UUID | None = None
    status: FlowStepResultStatus
    input_payload_json: dict[str, Any] | None = None
    document_text_missing: bool = Field(
        default=False,
        description=(
            "True only when this attempt failed because the step required text "
            "from each uploaded document and at least one had none. The failure "
            "remains recorded even after files are removed."
        ),
    )
    runtime_input_file_ids: list[UUID] = Field(
        default_factory=_empty_runtime_input_file_ids,
        description=(
            "Remaining runtime input file IDs for the current attempt, in submission order."
        ),
    )
    runtime_input_files: list[FlowRunStepInputFilePublic] | None = Field(
        default=None,
        description=(
            "Name, MIME type and available text evidence for each file in "
            "`runtime_input_file_ids`, in the "
            "same order, for files in the run's tenant. Read by the step outputs "
            "endpoint. Null in evidence reads, where the original metadata may "
            "be available in `input_payload_json.runtime_input.files`. The legacy "
            "`runtime_input.extracted_text_length` can include source headings, "
            "file names and placeholders."
        ),
    )
    runtime_input_files_removed_at: datetime | None = Field(
        default=None,
        description=(
            "Time of the first input file removal for this step, or null before any removal. "
            "Historical input may retain file names, other metadata and extracted text."
        ),
    )
    runtime_input_single_recording: bool = Field(
        default=False,
        description=(
            "Whether the run submitted this step's files as the parts of one "
            "recording (`single_recording`). Send it again when starting a new "
            "run with the same files, where the run contract offers it."
        ),
    )
    runtime_input_streamed: bool = Field(
        default=False,
        description=(
            "Whether the run submitted this step's audio as streamed while it was "
            "recorded (`streamed`). Send it again when starting a new run with "
            "the same files. Read by the step outputs endpoint; false in evidence "
            "reads, whose run input payload holds it."
        ),
    )
    runtime_input_live_transcript_id: UUID | None = Field(
        default=None,
        description=(
            "The live transcript the run submitted for this step "
            "(`live_transcript_id`), whether or not it could be used. Send it "
            "again beside `streamed` when starting a new run with the same files "
            "in the same order. Read by the step outputs endpoint; null in "
            "evidence reads."
        ),
    )
    transcript_origin: Literal["live", "batch"] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "transcript_origin",
            AliasPath("input_payload_json", "transcription", "transcript_origin"),
        ),
        description=(
            "Who wrote the step's transcript, once it is written: `live` for the "
            "text streamed while the audio was recorded, `batch` for the "
            "transcription model. Null for a step that transcribed nothing or has "
            "not finished transcribing."
        ),
    )
    live_fallback_reason: LiveFallbackReason | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "live_fallback_reason",
            AliasPath("input_payload_json", "transcription", "live_fallback_reason"),
        ),
        description=(
            "Why the transcription model transcribes audio that was streamed "
            "(`streamed`) instead of using its live text. Set as soon as the step "
            "decides, so a running, failed or cancelled step has it too. "
            "`not_received`: the run named no live transcript. `not_found`, "
            "`already_bound`, `files_mismatch`: the run could not bind it to the "
            "files, as it was missing or expired, bound to other files, or not one "
            "file or every part in order. `unavailable`: the model that streamed it "
            "is no longer available to the flow. `no_timing`: the live text has no "
            "timing. `duration_mismatch`: the files are not the length of the audio "
            "the session heard. Null when the audio was not streamed or its live "
            "text was used."
        ),
    )
    transcript_model_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "transcript_model_name",
            AliasPath("input_payload_json", "transcription", "model"),
        ),
        description=(
            "Name of the model that wrote the step's transcript, or that the step "
            "chose to write it when `live_fallback_reason` is set."
        ),
    )
    output_payload_json: dict[str, Any] | None = None
    current_attempt_no: int | None = None
    citation_summary: FlowCitationSummaryPublic | None = None
    result_files: list[FlowRunStepResultFile] = Field(
        default_factory=lambda: cast(list[FlowRunStepResultFile], [])
    )
    effective_prompt: str | None = None
    effective_prompt_truncated: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "effective_prompt_truncated",
            AliasPath("input_payload_json", "effective_prompt_truncated"),
        ),
        description=(
            "When true, only a UTF-8 prefix is stored. The complete prompt is not persisted: "
            "the flow revision holds the template and the input aliases hold the material identities."
        ),
    )
    model_parameters_json: dict[str, Any] | None = None
    long_material: LongMaterialCoverage | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "long_material",
            AliasPath("input_payload_json", "long_material"),
        ),
        description=(
            "Set when the step read input larger than its model's capacity in "
            "parts (`input_config.long_material`): what the digest covered, why "
            "anything was left out and which sources. Partial coverage either "
            "failed the step or, on a step with a review, is the reviewer's to "
            "judge. Token counts of the step include every digest call."
        ),
    )
    num_tokens_input: int | None = None
    num_tokens_output: int | None = None
    error_code: NullablePublicTerminalErrorCode = Field(
        default=None,
        description=(
            "Stable machine-readable step failure code. Clients should branch on "
            "this code when present and treat error_message as technical detail."
        ),
    )
    error_message: str | None = None
    flow_step_execution_hash: str | None = None
    diagnostics: list[FlowStepDiagnosticPublic] = Field(
        default_factory=lambda: cast(list[FlowStepDiagnosticPublic], [])
    )
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def runtime_input_file_removal_status(
        self,
    ) -> Literal["none", "partial", "complete"]:
        """Whether retention has removed none, some or all of the step's input files."""
        if self.runtime_input_files_removed_at is None:
            return "none"
        return "partial" if self.runtime_input_file_ids else "complete"

    @computed_field
    @property
    def input_text_aliases(self) -> tuple[StepMaterialReference, ...]:
        return parse_step_text_aliases(
            (self.input_payload_json or {}).get("material_aliases")
        )


class FlowRunRedispatchRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {"expected_dispatch_exhausted_at": "2026-07-22T08:30:00Z"}
        },
    )

    expected_dispatch_exhausted_at: datetime | None = Field(
        default=None,
        description=(
            "Dispatch-exhaustion timestamp observed on the run. Send this value when "
            "redriving accepted-delivery exhaustion so a retried request cannot rearm "
            "a later exhausted dispatch epoch. Omit it for ordinary due queued "
            "redispatch."
        ),
    )


class FlowRunWebhookRedeliveryRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {"expected_dead_lettered_at": "2026-07-22T08:30:00Z"}
        },
    )

    expected_dead_lettered_at: AwareDatetime = Field(
        description=(
            "The delivery's `dead_lettered_at` as read from the run. Only that "
            "dead letter is reset, so a retried request cannot reset a later one."
        ),
    )


class FlowRunRedispatchResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_RUN_REDISPATCH_RESPONSE_EXAMPLE}
    )

    run: FlowRunPublic
    redispatched_count: int


class FlowRunDebugIoTypes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: str | None = None
    output: str | None = None


class FlowRunDebugInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str | None = None
    type: str | None = None


class FlowRunDebugOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: str | None = None
    type: str | None = None


class FlowRunDebugRagReference(RetrievedSource):
    """A retrieved source as served, with read-time display names added.

    Inherits the recorded retrieval contract so the served shape cannot drift
    from what the runtime writes.
    """

    model_config = ConfigDict(extra="forbid")

    display_title: str | None = None
    source_container_display_name: str | None = None


class FlowRunDebugRagTracking(BaseModel):
    retrieval_tracked: bool = True
    prompt_context_inclusion_tracked: bool = False
    citation_tracked: bool = False
    material_influence_tracked: bool = False
    selection_basis: str | None = None
    note: str | None = None


class FlowRunDebugRagPromptContextGroup(BaseModel):
    source_id: str | None = None
    source_title: str | None = None
    start_chunk: int | None = None
    end_chunk: int | None = None
    chunk_count: int | None = None
    relevance_score: float | None = None


class FlowRunDebugRagPromptContext(BaseModel):
    tracked: bool = True
    version: int | None = None
    selection_basis: str | None = None
    raw_source_count: int | None = None
    raw_chunk_count: int | None = None
    included_source_count: int | None = None
    not_included_source_count: int | None = None
    included_chunk_count: int | None = None
    knowledge_tokens: int | None = None
    truncated_by_token_budget: bool | None = None
    included_source_ids: list[str] = Field(default_factory=list)
    not_included_source_ids: list[str] = Field(default_factory=list)
    included_source_titles: list[str] = Field(default_factory=list)
    included_source_display_names: list[str] = Field(default_factory=list)
    included_groups: list[FlowRunDebugRagPromptContextGroup] = Field(
        default_factory=lambda: cast(list[FlowRunDebugRagPromptContextGroup], [])
    )
    summary: dict[str, Any] | None = None


class FlowRunDebugRagEmbeddingModel(BaseModel):
    """Embedding model retrieval ran against, absent when it cannot be named."""

    id: str | None = None
    name: str | None = None


class FlowRunDebugRag(BaseModel):
    attempted: bool | None = None
    status: str | None = None
    version: int | None = None
    timeout_seconds: int | None = None
    include_info_blobs: bool | None = None
    chunks_retrieved: int | None = None
    raw_chunks_count: int | None = None
    deduped_chunks_count: int | None = None
    unique_sources: int | None = None
    source_ids: list[str] | None = None
    source_ids_short: list[str] | None = None
    error_code: str | None = None
    retrieval_duration_ms: int | None = None
    retrieval_error_type: str | None = None
    retrieval_error_reason: str | None = Field(
        default=None,
        description=(
            "Why retrieval failed: the error code and message, with credentials "
            "and URLs redacted and the text bounded. Set only when it failed."
        ),
    )
    references: list[FlowRunDebugRagReference] | None = None
    knowledge_evidence_version: int | None = None
    sources_with_recorded_passages: int | None = Field(
        default=None,
        description=(
            "Retrieved sources that carry passage text. Compare with "
            "unique_sources to state how many sources have recorded detail."
        ),
    )
    passages_recorded: int | None = None
    passages_truncated: int | None = None
    passages_withheld: int | None = Field(
        default=None,
        description=(
            "Recorded passages whose text this reader is not shown. The source "
            "and its counts stay visible."
        ),
    )
    recorded_passage_bytes: int | None = None
    passages_released_to_step_budget: int | None = None
    passage_bytes_released_to_step_budget: int | None = None
    recorded_passage_content: RecordedPassageContent | None = Field(
        default=None,
        description=(
            "Declares that recorded passages hold verbatim source-document text."
        ),
    )
    embedding_model: FlowRunDebugRagEmbeddingModel | None = None
    embedding_model_status: str | None = None
    execution_mode: str | None = Field(
        default=None,
        description=(
            "Present when the step fanned out; each provider call records its "
            "own retrieval evidence under items or sources."
        ),
    )
    mapped_calls_complete: bool | None = Field(
        default=None,
        description=(
            "False when the fan-out failed partway: the calls below are the "
            "ones that completed, not the full fan-out the step intended. Only "
            "present on a mapped step."
        ),
    )
    sources_total: int | None = Field(
        default=None,
        description="Retrieved sources across every call of a mapped step.",
    )
    items: list["FlowRunDebugRag"] | None = None
    sources: list["FlowRunDebugRag"] | None = None
    source_names: list[str] | None = None
    source_display_names: list[str] | None = None
    has_named_sources: bool | None = None
    tracking: FlowRunDebugRagTracking | None = None
    prompt_context: FlowRunDebugRagPromptContext | None = None


class FlowRunDebugAttempt(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "attempt_no": 1,
                "status": "completed",
                "duration_ms": 5240,
                "requested_model": "gpt-4.1",
                "response_model": "gpt-4.1-mini",
                "provider": "openai",
                "finish_reason": "stop",
                "provider_response_id": "resp_123",
                "num_tokens_input": 321,
                "num_tokens_output": 118,
            }
        },
    )

    attempt_no: int
    status: str | None = None
    duration_ms: int | None = None
    error_code: str | None = None
    requested_model: str | None = Field(
        default=None,
        description=(
            "The completion model the step was about to ask. It is not proof "
            "that the model was called; `models_used` lists the models that "
            "answered. Absent for a step that calls no completion model."
        ),
    )
    response_model: str | None = Field(
        default=None,
        description=(
            "The model recorded for the answer the attempt ended on: the "
            "configured model's name for a completed attempt, and the identity "
            "the provider reported for an answer that was rejected. The "
            "provider-call receipts hold the reported identity of every call."
        ),
    )
    provider: str | None = None
    finish_reason: str | None = None
    provider_response_id: str | None = None
    num_tokens_input: int | None = None
    num_tokens_output: int | None = None


class FlowRunDebugStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str | None = None
    step_order: int | None = None
    assistant_id: str | None = None
    status: str | None = None
    io_types: FlowRunDebugIoTypes
    input: FlowRunDebugInput
    output: FlowRunDebugOutput
    rag: DebugRagSummary | None = None
    models_used: list[str] = Field(
        default_factory=list, description=STEP_MODELS_USED_DESCRIPTION
    )
    attempts: list[FlowRunDebugAttempt] = Field(
        default_factory=lambda: cast(list[FlowRunDebugAttempt], [])
    )


class FlowRunStepKnowledgeTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_order: int
    rag: FlowRunDebugRag


def _empty_int_list() -> list[int]:
    return []


class FlowRunDebugKnowledgeEvidenceView(BaseModel):
    """How this response narrowed retained knowledge evidence to a bounded view.

    Counts cover attempts the bounded repository read did not load, including
    corruption-caused exclusions, and passage text trimmed from admitted
    attempts. The evidence remains retained; exports are never quietly narrowed
    this way. When ``count_truncated`` is true, attempt-derived counts are lower
    bounds and the step-order list is the known subset observed inside the
    bounded candidate window.
    """

    byte_budget: int
    returned_passage_bytes: int
    passages_omitted: int
    passage_bytes_omitted: int
    attempts_with_omitted_passages: int
    count_truncated: bool = Field(
        description=(
            "Whether the repository stopped after its limit-plus-one "
            "candidate sentinel. When true, attempts_not_loaded, "
            "corrupt_passage_aggregates, and current_attempts_not_loaded are "
            "lower bounds, and current_step_orders_not_loaded is only the "
            "known subset observed in that bounded window."
        )
    )
    attempts_not_loaded: int = Field(
        default=0,
        ge=0,
        description=(
            "Attempts this bounded response did not load. This count is a "
            "lower bound when count_truncated is true. Current attempts are "
            "prioritized; excluded evidence remains retained and available "
            "for export when export limits permit."
        ),
    )
    corrupt_passage_aggregates: int = Field(
        default=0,
        ge=0,
        description=(
            "Attempts excluded from the budgeted view because their recorded "
            "passage-size evidence is unreadable; they are included in "
            "attempts_not_loaded. This count is a lower bound when "
            "count_truncated is true, and exports refuse until the stored "
            "evidence is repaired."
        ),
    )
    current_attempts_not_loaded: int = Field(
        default=0,
        ge=0,
        description=(
            "How many of those unloaded rows are a step's CURRENT attempt. "
            "This count is a lower bound when count_truncated is true. "
            "Nonzero means some steps show no retrieval evidence in this "
            "response even though evidence is retained for them."
        ),
    )
    current_step_orders_not_loaded: list[int] = Field(
        default_factory=_empty_int_list,
        description=(
            "Step orders whose CURRENT attempt this response did not load. "
            "When count_truncated is true, this is the known subset observed "
            "inside the bounded candidate window. An empty knowledge trace "
            "for these steps means 'not loaded here', never 'never retrieved'."
        ),
    )


class FlowRunDebugRunSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps_count: int
    completed_steps: int
    failed_steps: int
    not_run_steps: int
    attempts_count: int
    artifacts_count: int
    duration_ms: int | None = None
    models_used: list[str] = Field(
        default_factory=list, description=MODELS_USED_DESCRIPTION
    )
    token_usage: FlowRunTokenUsagePublic | None = None
    transcription_usage: FlowRunTranscriptionUsagePublic | None = None
    knowledge_evidence_view: FlowRunDebugKnowledgeEvidenceView | None = Field(
        default=None,
        description=(
            "Present when the interactive view narrowed retained knowledge "
            "evidence by not loading attempts or trimming recorded passage "
            "text, including corruption-caused attempt exclusion. Absent on "
            "exports and when the view returned all retained knowledge evidence."
        ),
    )
    omissions: list[RunViewEvidenceOmission] = Field(
        default_factory=lambda: cast(list[RunViewEvidenceOmission], []),
        description=(
            "Sections narrowed in this interactive response, including how many "
            "rows remain retained and whether the row or logical-byte bound applied."
        ),
    )


class FlowRunDebugRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    flow_id: str
    flow_version: int
    trace_id: str | None = None
    status: str
    summary: FlowRunDebugRunSummary | None = None


class FlowPublishedDefinitionIntegrityPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: PublishedDefinitionIntegrityStatus = Field(
        description=(
            "Whether the persisted raw definition snapshot matches its recorded "
            "checksum and passes canonical published-definition parsing."
        )
    )
    expected_checksum: str = Field(
        description="Checksum recorded when the immutable version was published."
    )
    current_checksum: str = Field(
        description=(
            "Checksum computed from the persisted raw snapshot before evidence "
            "redaction."
        )
    )


class FlowRunDebugDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow_id: str
    version: int
    checksum: str
    steps_count: int


class FlowRunDebugSecurity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_included: Literal[False]
    redaction_applied: bool
    classification_field: str
    masked_fields_count: int | None = None


class FlowRunDebugExport(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "schema_version": "eneo.flow.debug-export.v3",
                "generated_at": "2026-03-31T12:00:00Z",
                "run": {
                    "run_id": "a8f5f167-f44f-4d5b-9c06-8ef0db6d7f3b",
                    "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
                    "flow_version": 3,
                    "trace_id": "52907745-7678-40a8-9d1c-18af6b1a9fd8",
                    "status": "completed",
                    "summary": {
                        "steps_count": 1,
                        "completed_steps": 1,
                        "failed_steps": 0,
                        "not_run_steps": 0,
                        "attempts_count": 1,
                        "artifacts_count": 0,
                        "duration_ms": 5240,
                        "models_used": ["gpt-4.1-mini"],
                    },
                },
                "definition": {
                    "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
                    "version": 3,
                    "checksum": "sha256:example",
                    "steps_count": 1,
                },
                "steps": [],
                "security": {
                    "content_included": False,
                    "redaction_applied": True,
                    "classification_field": "output_classification_override",
                    "masked_fields_count": 2,
                },
            }
        },
    )

    schema_version: Literal["eneo.flow.debug-export.v3"]
    generated_at: datetime
    run: FlowRunDebugRun
    definition: FlowRunDebugDefinition
    steps: list[FlowRunDebugStep]
    security: FlowRunDebugSecurity


FLOW_RUN_DEBUG_EXPORT_EXAMPLE: dict[str, Any] = {
    "schema_version": "eneo.flow.debug-export.v3",
    "generated_at": "2026-03-31T12:00:00Z",
    "run": {
        "run_id": "00000000-0000-0000-0000-000000000301",
        "flow_id": "00000000-0000-0000-0000-000000000001",
        "flow_version": 3,
        "trace_id": "00000000-0000-0000-0000-000000000302",
        "status": "completed",
        "summary": {
            "steps_count": 1,
            "completed_steps": 1,
            "failed_steps": 0,
            "not_run_steps": 0,
            "attempts_count": 1,
            "artifacts_count": 0,
            "duration_ms": 5240,
            "models_used": ["gpt-4.1-mini"],
        },
    },
    "definition": {
        "flow_id": "00000000-0000-0000-0000-000000000001",
        "version": 3,
        "checksum": FLOW_PUBLISHED_DEFINITION_EXAMPLE_CHECKSUM,
        "steps_count": 1,
    },
    "steps": [
        {
            "step_id": "00000000-0000-0000-0000-000000000101",
            "step_order": 1,
            "assistant_id": "00000000-0000-0000-0000-000000000201",
            "io_types": {"input": "audio", "output": "text"},
            "input": {"source": "flow_input", "type": "audio"},
            "output": {"mode": "transcribe_only", "type": "text"},
            "attempts": [{"attempt_no": 1, "status": "completed"}],
        }
    ],
    "security": {
        "content_included": False,
        "redaction_applied": True,
        "classification_field": "output_classification_override",
        "masked_fields_count": 2,
    },
}


FLOW_RUN_RESULT_FILE_EXAMPLE: dict[str, Any] = {
    "flow_run_id": "a8f5f167-f44f-4d5b-9c06-8ef0db6d7f3b",
    "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
    "tenant_id": "1f73af48-76fb-4a26-85ee-17f20b722808",
    "step_result_id": "00000000-0000-0000-0000-000000000401",
    "step_id": "00000000-0000-0000-0000-000000000101",
    "step_order": 1,
    "attempt_no": 1,
    "file_id": "00000000-0000-0000-0000-000000000501",
    "ordinal": 0,
    "source": "declared_artifact",
    "name": "case-summary.pdf",
    "checksum": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "size": 14012,
    "mimetype": "application/pdf",
    "file_type": "document",
    "availability": "available",
}


class FlowStepAttemptPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    flow_run_id: UUID
    flow_id: UUID
    tenant_id: UUID
    step_id: UUID
    step_order: int
    attempt_no: int
    dispatch_task_id: str | None = None
    status: FlowStepAttemptStatus
    error_code: NullablePublicTerminalErrorCode = Field(
        default=None,
        description="Stable machine-readable attempt failure code.",
    )
    error_message: str | None = None
    requested_model: str | None = None
    response_model: str | None = None
    provider: str | None = None
    finish_reason: str | None = None
    provider_response_id: str | None = None
    num_tokens_input: int | None = None
    num_tokens_output: int | None = None
    provenance_json: dict[str, Any] | None = None
    input_payload_json: FlowStepAttemptInput | None = None
    resolved_input_lineage: FlowResolvedInputLineage
    started_at: datetime
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("input_payload_json", mode="before")
    @classmethod
    def _read_attempt_input(cls, value: object) -> FlowStepAttemptInput | None:
        if isinstance(value, FlowStepAttemptInput):
            return value
        return parse_flow_step_attempt_input(value).attempt_input

    @computed_field
    @property
    def input_text_aliases(self) -> tuple[StepMaterialReference, ...]:
        resolved = (
            self.input_payload_json.resolved_input if self.input_payload_json else None
        )
        return parse_step_text_aliases((resolved or {}).get("material_aliases"))

    @computed_field(
        description=(
            "How the attempt's MCP tool call ended, read from "
            "`input_payload_json.tool_call_start` and `tool_call_result`: "
            "`answered` or `failed` from the stored result; `in_progress` "
            "while the attempt is open and the call has no result; "
            "`interrupted` when the attempt closed before the result was "
            "stored, so whether the server acted is unknown. Null when the "
            "attempt recorded no tool call."
        )
    )
    @property
    def tool_call_state(self) -> FlowAttemptToolCallState | None:
        return attempt_tool_call_state(
            self.input_payload_json,
            attempt_open=self.status in OPEN_FLOW_STEP_ATTEMPT_STATUSES,
        )


class FlowRunReviewCheckpointEditPublic(FlowRunReviewCheckpointEdit):
    edited_by_service_principal: FlowServicePrincipalActorPublic | None = None


class FlowTranscriptCorrectionRevisionPublic(FlowTranscriptCorrectionRevision):
    edited_by_service_principal: FlowServicePrincipalActorPublic | None = None


class FlowRunReviewCheckpointEditBaselinePublic(BaseModel):
    revision: int
    payload_json: dict[str, Any] | None
    payload_sha256: str


class FlowTranscriptCorrectionRevisionBaselinePublic(BaseModel):
    revision: int
    occurrences_json: list[dict[str, Any]]
    speaker_edits_json: list[dict[str, Any]]
    speaker_names: dict[str, str | None]


FLOW_RUN_REVIEW_CHECKPOINT_EDIT_PAGE_EXAMPLE: dict[str, Any] = {
    "baseline": {
        "revision": 1,
        "payload_json": {"text": '{"answer": "Original answer."}'},
        "payload_sha256": "5c2d1f0e4b6a7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d",
    },
    "items": [
        {
            "id": "00000000-0000-0000-0000-000000000901",
            "tenant_id": "00000000-0000-0000-0000-000000000010",
            "flow_id": "00000000-0000-0000-0000-000000000001",
            "flow_run_id": "00000000-0000-0000-0000-000000000301",
            "checkpoint_id": "00000000-0000-0000-0000-000000000501",
            "revision": 2,
            "cause": "reviewer_edit",
            "corrections_revision_id": None,
            "correction_set_id": None,
            "corrections_revision": None,
            "payload_json": {"text": '{"answer": "Edited answer."}'},
            "payload_sha256_before": "5c2d1f0e4b6a7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d",
            "payload_sha256_after": "9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b",
            "edited_by_user_id": "00000000-0000-0000-0000-000000000042",
            "edited_by_service_id": None,
            "edited_by_principal_type": "user",
            "created_at": "2026-09-15T10:15:00Z",
            "edited_by_service_principal": None,
        }
    ],
    "next_after_revision": None,
    "truncated": False,
}


class FlowRunReviewCheckpointEditPagePublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_RUN_REVIEW_CHECKPOINT_EDIT_PAGE_EXAMPLE}
    )

    baseline: FlowRunReviewCheckpointEditBaselinePublic
    items: list[FlowRunReviewCheckpointEditPublic]
    next_after_revision: int | None
    truncated: bool


FLOW_TRANSCRIPT_CORRECTION_REVISION_PAGE_EXAMPLE: dict[str, Any] = {
    "baseline": {
        "revision": 1,
        "occurrences_json": [],
        "speaker_edits_json": [],
        "speaker_names": {},
    },
    "items": [
        {
            "id": "00000000-0000-0000-0000-000000000911",
            "tenant_id": "00000000-0000-0000-0000-000000000010",
            "correction_set_id": "00000000-0000-0000-0000-000000000801",
            "flow_id": "00000000-0000-0000-0000-000000000001",
            "flow_run_id": "00000000-0000-0000-0000-000000000301",
            "step_id": "00000000-0000-0000-0000-000000000101",
            "revision": 2,
            "occurrences_json": [
                {"segment_index": 3, "start": 12, "end": 17, "replacement": "Sundsvall"}
            ],
            "speaker_edits_json": [],
            "speaker_names": {"SPEAKER_00": "Anna Svensson"},
            "segments_hash": "3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f",
            "edited_by_user_id": "00000000-0000-0000-0000-000000000042",
            "edited_by_service_id": None,
            "edited_by_principal_type": "user",
            "created_at": "2026-09-15T10:15:00Z",
            "edited_by_service_principal": None,
        }
    ],
    "next_after_revision": None,
    "truncated": False,
}


class FlowTranscriptCorrectionRevisionPagePublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_TRANSCRIPT_CORRECTION_REVISION_PAGE_EXAMPLE}
    )

    baseline: FlowTranscriptCorrectionRevisionBaselinePublic
    items: list[FlowTranscriptCorrectionRevisionPublic]
    next_after_revision: int | None
    truncated: bool


class FlowRunReviewCheckpointEvidencePublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_RUN_REVIEW_CHECKPOINT_EVIDENCE_EXAMPLE}
    )

    id: UUID
    tenant_id: UUID
    flow_id: UUID
    flow_run_id: UUID
    step_id: UUID
    step_order: int
    attempt_no: int
    state: FlowRunReviewCheckpointState
    revision: int
    schema_version: int
    original_payload_json: dict[str, Any] | None = None
    edits: list[FlowRunReviewCheckpointEditPublic] = Field(
        default_factory=list[FlowRunReviewCheckpointEditPublic]
    )
    current_payload_json: dict[str, Any] | None = None
    step_label: str | None = Field(
        default=None,
        description=(
            "Immutable snapshot of the reviewed step label. Null when the step had no label."
        ),
    )
    review_mode: FlowStepReviewMode = Field(
        description="Immutable snapshot of the reviewed step's review mode.",
    )
    output_type: FlowOutputType = Field(
        description="Immutable snapshot of the reviewed step's output type.",
    )
    output_contract: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Immutable snapshot of the reviewed step's output contract. Null means "
            "the step had no output contract."
        ),
    )
    decision: Literal["approved", "rejected", "cancelled"] | None = None
    next_step_ids: list[UUID] | None = None
    resume_key_present: bool
    # Evidence is tenant/run-authorized, so reviewer IDs follow run ownership exposure.
    requester_user_id: UUID | None = None
    requester_service_principal: FlowServicePrincipalActorPublic | None = None
    requester_principal_type: PrincipalType
    decided_by_user_id: UUID | None = None
    decided_by_service_principal: FlowServicePrincipalActorPublic | None = None
    decided_by_principal_type: PrincipalType | None = None
    edited_at: datetime | None = None
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    resumed_at: datetime | None = None
    cancelled_at: datetime | None = None
    expires_at: datetime | None = None
    expired_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_principal_actors(self) -> Self:
        _validate_public_principal_actor_shape(
            label="requester",
            principal_type=self.requester_principal_type,
            user_id=self.requester_user_id,
            service_principal=self.requester_service_principal,
            required=True,
        )
        _validate_public_principal_actor_shape(
            label="decider",
            principal_type=self.decided_by_principal_type,
            user_id=self.decided_by_user_id,
            service_principal=self.decided_by_service_principal,
            required=False,
        )
        return self


class FlowRunEvidenceResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "run": FLOW_RUN_PUBLIC_EXAMPLE,
                "definition_integrity": {
                    "status": "verified",
                    "expected_checksum": FLOW_PUBLISHED_DEFINITION_EXAMPLE_CHECKSUM,
                    "current_checksum": FLOW_PUBLISHED_DEFINITION_EXAMPLE_CHECKSUM,
                },
                "definition_snapshot": FLOW_PUBLISHED_DEFINITION_EXAMPLE,
                "step_results": [FLOW_RUN_EVIDENCE_STEP_EXAMPLE],
                "step_attempts": [],
                "result_files": [FLOW_RUN_RESULT_FILE_EXAMPLE],
                "review_checkpoints": [FLOW_RUN_REVIEW_CHECKPOINT_EVIDENCE_EXAMPLE],
                "webhook_deliveries": [FLOW_RUN_WEBHOOK_DELIVERY_EXAMPLE],
                "provider_calls": PROVIDER_CALL_EVIDENCE_PAGE_EXAMPLE,
                "debug_export": FLOW_RUN_DEBUG_EXPORT_EXAMPLE,
            }
        }
    )

    run: FlowRunPublic
    definition_integrity: FlowPublishedDefinitionIntegrityPublic
    definition_snapshot: dict[str, Any]
    step_results: list[FlowRunStepPublic]
    step_attempts: list[FlowStepAttemptPublic]
    result_files: list[FlowRunStepResultFile]
    review_checkpoints: list[FlowRunReviewCheckpointEvidencePublic]
    transcript_correction_revisions: list[FlowTranscriptCorrectionRevisionPublic] = (
        Field(default_factory=list[FlowTranscriptCorrectionRevisionPublic])
    )
    webhook_deliveries: list[FlowRunWebhookDeliveryPublic]
    provider_calls: ProviderCallEvidencePage
    debug_export: FlowRunDebugExport
    knowledge_traces: list[FlowRunStepKnowledgeTrace] = Field(
        default_factory=list[FlowRunStepKnowledgeTrace],
        description=(
            "Current-attempt retrieved-source evidence for authorized review. "
            "May include source names and disclosed passages; excluded from debug_export."
        ),
    )


FLOW_RUN_EVIDENCE_EXPORT_BUNDLE_EXAMPLE: dict[str, Any] = {
    # The bundle carries the persisted run, which names its
    # principal by id only.
    "run": {
        key: value
        for key, value in FLOW_RUN_PUBLIC_EXAMPLE.items()
        if key not in {"started_by", "deliverables"}
    },
    "definition_integrity": {
        "status": "verified",
        "expected_checksum": FLOW_PUBLISHED_DEFINITION_EXAMPLE_CHECKSUM,
        "current_checksum": FLOW_PUBLISHED_DEFINITION_EXAMPLE_CHECKSUM,
    },
    "definition_snapshot": FLOW_PUBLISHED_DEFINITION_EXAMPLE,
    "step_results": [FLOW_RUN_EVIDENCE_STEP_EXAMPLE],
    "step_attempts": [],
    "result_files": [FLOW_RUN_RESULT_FILE_EXAMPLE],
    "review_checkpoints": [FLOW_RUN_REVIEW_CHECKPOINT_EVIDENCE_EXAMPLE],
    "webhook_deliveries": [FLOW_RUN_WEBHOOK_DELIVERY_EXAMPLE],
    "provider_calls": PROVIDER_CALL_EVIDENCE_PAGE_EXAMPLE,
    "debug_export": FLOW_RUN_DEBUG_EXPORT_EXAMPLE,
}


def _without_null_members(value: object) -> object:
    if isinstance(value, Mapping):
        members = cast(Mapping[str, object], value)
        return {
            key: _without_null_members(item)
            for key, item in members.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_without_null_members(item) for item in cast(list[object], value)]
    return value


# The published OpenAPI document drops null members from examples, so the
# example hash covers the bundle as a reader of the document sees it.
FLOW_RUN_EVIDENCE_EXPORT_BUNDLE_EXAMPLE_CONTENT_HASH = canonical_json_hash(
    _without_null_members(FLOW_RUN_EVIDENCE_EXPORT_BUNDLE_EXAMPLE)
)


class FlowRunEvidenceExportResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "schema_version": "flow-evidence-export.v18",
                "generated_at": "2026-03-31T12:00:00Z",
                "content_hash": FLOW_RUN_EVIDENCE_EXPORT_BUNDLE_EXAMPLE_CONTENT_HASH,
                "manifest": {
                    "schema_version": "flow-evidence-export.v18",
                    "app_version": "DEV",
                    "provenance_schema_version_min": "flow-attempt-provenance.v3",
                    "provenance_schema_version_current": "flow-attempt-provenance.v3",
                    "provenance_persisted_version_status": "not_tracked",
                    "run_id": "a8f5f167-f44f-4d5b-9c06-8ef0db6d7f3b",
                    "tenant_id": "1f73af48-76fb-4a26-85ee-17f20b722808",
                    "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
                    "trace_id": "52907745-7678-40a8-9d1c-18af6b1a9fd8",
                    "flow_version": 3,
                    "content_hash": FLOW_RUN_EVIDENCE_EXPORT_BUNDLE_EXAMPLE_CONTENT_HASH,
                    "content_hash_input": "redacted",
                    "exported_at": "2026-03-31T12:00:00Z",
                    "actor": {
                        "type": "user",
                        "user_id": "00000000-0000-0000-0000-000000000030",
                    },
                    "export_reason": "support_debug",
                    "detail_mode": "redacted",
                    "redaction_applied": True,
                    "masked_fields_count": 2,
                    "redaction_policy_version": "flow-evidence-redaction.v4",
                    "retention_state_summary": {
                        "tracking_state": "not_tracked",
                        "note": (
                            "Deleted evidence is not tracked separately; missing "
                            "rows remain indistinguishable from never-recorded evidence."
                        ),
                    },
                    "artifact_availability_summary": {
                        "tracking_state": "tracked",
                        "artifact_count": 1,
                        "available_count": 1,
                        "content_purged_count": 0,
                        "total_size_bytes": 14012,
                        "artifacts": [FLOW_RUN_RESULT_FILE_EXAMPLE],
                        "note": "Artifact availability is derived from result-file rows joined to file metadata.",
                    },
                    "review_checkpoint_summary": {
                        "count": 1,
                        "by_state": {
                            "awaiting_review": 0,
                            "edited": 0,
                            "approved": 0,
                            "rejected": 0,
                            "resumed": 1,
                            "cancelled": 0,
                            "expired": 0,
                        },
                        "any_edited": True,
                        "any_resumed": True,
                        "active_checkpoint_id": None,
                        "active_checkpoint_conflict": False,
                    },
                },
                "summary": {
                    "status": "completed",
                    "trace_id": "52907745-7678-40a8-9d1c-18af6b1a9fd8",
                    "steps_count": 1,
                    "completed_steps": 1,
                    "failed_steps": 0,
                    "not_run_steps": 0,
                    "attempts_count": 1,
                    "artifacts_count": 1,
                    "artifact_names": ["case-summary.pdf"],
                    "artifact_details": [
                        {
                            "flow_run_id": "a8f5f167-f44f-4d5b-9c06-8ef0db6d7f3b",
                            "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
                            "tenant_id": "1f73af48-76fb-4a26-85ee-17f20b722808",
                            "file_id": "00000000-0000-0000-0000-000000000501",
                            "step_id": "00000000-0000-0000-0000-000000000101",
                            "step_result_id": "00000000-0000-0000-0000-000000000401",
                            "step_order": 1,
                            "attempt_no": 1,
                            "ordinal": 0,
                            "source": "declared_artifact",
                            "name": "case-summary.pdf",
                            "mimetype": "application/pdf",
                            "size": 14012,
                            "checksum": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
                            "file_type": "document",
                            "availability": "available",
                        }
                    ],
                    "duration_ms": 5240,
                    "models_used": ["gpt-4.1-mini"],
                    "rag_sources_count": 1,
                    "rag_source_names": ["Municipality policy guide"],
                    "rag_source_display_names": ["Municipality policy guide"],
                    "rag_sources": [
                        {
                            "id": "source-1",
                            "name": "Municipality policy guide",
                            "display_name": "Municipality policy guide",
                            "source_url": "https://example.se/policy-guide",
                            "source_kind": "website",
                            "source_container_kind": "website",
                            "source_container_name": "Municipality knowledge base",
                            "source_container_display_name": "Municipality knowledge base",
                            "source_container_id": "website-1",
                            "usage_state": "inserted_into_prompt",
                        }
                    ],
                    "rag_usage_tracking": {
                        "retrieval_tracked": True,
                        "prompt_context_inclusion_tracked": True,
                        "citation_tracked": False,
                        "material_influence_tracked": False,
                        "selection_basis": "semantic_search_ranked_chunks_grouped_by_source",
                        "note": (
                            "References record retrieved candidates and exact prompt inclusion. "
                            "Citations and material influence are not currently tracked."
                        ),
                    },
                    "citations": {
                        "tracking_mode": "inline_inref_sidecar",
                        "citation_tracked": True,
                        "cited_source_ids": ["source-1"],
                        "cited_source_count": 1,
                        "unknown_citation_ids": [],
                        "uncited_inserted_source_ids": [],
                    },
                    "review_checkpoints": {
                        "count": 1,
                        "by_state": {
                            "awaiting_review": 0,
                            "edited": 0,
                            "approved": 0,
                            "rejected": 0,
                            "resumed": 1,
                            "cancelled": 0,
                            "expired": 0,
                        },
                        "any_edited": True,
                        "any_resumed": True,
                        "active_checkpoint_id": None,
                        "active_checkpoint_conflict": False,
                    },
                    "final_output": {
                        "kind": "mixed",
                        "text_present": True,
                        "text_preview": {
                            "preview": "Decision support generated.",
                            "truncated": False,
                            "byte_size": 27,
                            "sha256": "69c2b1d5990f8f1cd6c9eaf0d6f20bc6f3ddc31a58496a49f4158a709c27a53d",
                        },
                        "structured_present": False,
                        "artifact_count": 1,
                        "artifact_names": ["case-summary.pdf"],
                        "artifact_details": [
                            {
                                "flow_run_id": "a8f5f167-f44f-4d5b-9c06-8ef0db6d7f3b",
                                "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
                                "tenant_id": "1f73af48-76fb-4a26-85ee-17f20b722808",
                                "file_id": "00000000-0000-0000-0000-000000000501",
                                "step_id": "00000000-0000-0000-0000-000000000101",
                                "step_result_id": "00000000-0000-0000-0000-000000000401",
                                "step_order": 1,
                                "attempt_no": 1,
                                "ordinal": 0,
                                "source": "declared_artifact",
                                "name": "case-summary.pdf",
                                "mimetype": "application/pdf",
                                "size": 14012,
                                "checksum": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
                                "file_type": "document",
                                "availability": "available",
                            }
                        ],
                    },
                    "step_overview": [
                        {
                            "step_order": 1,
                            "step_id": "step-1",
                            "user_description": "Draft the decision support summary",
                            "status": "completed",
                            "attempts_count": 1,
                            "retries": 0,
                            "duration_ms": 5240,
                            "models_used": ["gpt-4.1-mini"],
                            "knowledge_sources_count": 1,
                            "knowledge_usage_state": "inserted_into_prompt",
                            "knowledge_retrieval": {
                                "status": "success",
                                "attempted": True,
                                "retrieval_duration_ms": 182,
                                "unique_sources": 1,
                                "sources_with_recorded_passages": 1,
                                "passages_recorded": 2,
                                "passages_truncated": 0,
                                "passages_withheld": 0,
                                "embedding_model": {
                                    "id": "6f1c1e1e-0000-0000-0000-000000000001",
                                    "name": "text-embedding-3-large",
                                },
                                "embedding_model_status": "recorded",
                                "reference_metadata_status": "success",
                                "retrieval_error_type": None,
                                "error_code": None,
                                "source_names": ["Municipality policy guide"],
                                "source_display_names": ["Municipality policy guide"],
                                "prompt_context": {
                                    "tracked": True,
                                    "included_source_count": 1,
                                    "not_included_source_count": 0,
                                    "included_chunk_count": 2,
                                    "knowledge_tokens": 248,
                                    "truncated_by_token_budget": False,
                                    "included_source_ids": ["source-1"],
                                    "included_source_titles": [
                                        "Municipality policy guide"
                                    ],
                                    "included_source_display_names": [
                                        "Municipality policy guide"
                                    ],
                                    "summary": {
                                        "total_sources": 1,
                                        "total_chunks": 2,
                                        "truncated_by_token_budget": False,
                                        "top_ranked_sources": [
                                            {
                                                "source_id": "source-1",
                                                "display_name": "Municipality policy guide",
                                                "source_kind": "website",
                                                "included_group_count": 1,
                                                "included_chunk_count": 2,
                                                "best_score": 0.91,
                                                "rank": 1,
                                            }
                                        ],
                                    },
                                },
                            },
                            "citations": {
                                "tracking_mode": "inline_inref_sidecar",
                                "citation_tracked": True,
                                "cited_source_ids": ["source-1"],
                                "cited_source_count": 1,
                                "unknown_citation_ids": [],
                                "uncited_inserted_source_ids": [],
                            },
                            "artifact_names": ["case-summary.pdf"],
                            "artifact_details": [
                                {
                                    "flow_run_id": "a8f5f167-f44f-4d5b-9c06-8ef0db6d7f3b",
                                    "flow_id": "f6f2d8fa-2d47-4d08-a7a9-2fef0b37c5ec",
                                    "tenant_id": "1f73af48-76fb-4a26-85ee-17f20b722808",
                                    "file_id": "00000000-0000-0000-0000-000000000501",
                                    "step_id": "00000000-0000-0000-0000-000000000101",
                                    "step_result_id": "00000000-0000-0000-0000-000000000401",
                                    "step_order": 1,
                                    "attempt_no": 1,
                                    "ordinal": 0,
                                    "source": "declared_artifact",
                                    "name": "case-summary.pdf",
                                    "mimetype": "application/pdf",
                                    "size": 14012,
                                    "checksum": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
                                    "file_type": "document",
                                    "availability": "available",
                                }
                            ],
                            "result_output_kind": "mixed",
                            "output_summary": {
                                "preview": "Decision support generated.",
                                "truncated": False,
                                "byte_size": 27,
                                "sha256": "69c2b1d5990f8f1cd6c9eaf0d6f20bc6f3ddc31a58496a49f4158a709c27a53d",
                            },
                            "input_lineage": {
                                "input_source": "previous_step",
                                "used_question_binding": True,
                                "uses_runtime_input": True,
                                "runtime_input_format": "document",
                                "runtime_file_count": 1,
                                "runtime_file_ids": ["file-1"],
                                "runtime_file_names": ["underlag.pdf"],
                                "runtime_file_checksums": ["input-checksum"],
                                "runtime_files": [
                                    {
                                        "id": "file-1",
                                        "name": "underlag.pdf",
                                        "checksum": "input-checksum",
                                        "size": 2048,
                                        "mimetype": "application/pdf",
                                        "file_type": "document",
                                        "text_size_bytes": 1024,
                                        "has_text": True,
                                        "has_transcription": False,
                                    }
                                ],
                                "question_binding_references_runtime_input": True,
                                "question_binding_expressions": [
                                    "step_1.output.text",
                                    "step_input.text",
                                ],
                                "upstream_step_orders": [1],
                                "upstream_step_labels": ["Collect the source document"],
                            },
                            "configured_input_type": "text",
                            "configured_output_type": "pdf",
                            "review_impact": {
                                "checkpoint_count": 1,
                                "any_edited": True,
                                "any_resumed": True,
                                "any_output_changed": True,
                                "last_event": {
                                    "checkpoint_id": "00000000-0000-0000-0000-000000000701",
                                    "state": "resumed",
                                    "decision": "approved",
                                    "edited": True,
                                    "resumed": True,
                                    "attempt_no": 1,
                                    "revision": 2,
                                    "output_changed": True,
                                },
                                "events": [
                                    {
                                        "checkpoint_id": "00000000-0000-0000-0000-000000000701",
                                        "state": "resumed",
                                        "decision": "approved",
                                        "edited": True,
                                        "resumed": True,
                                        "attempt_no": 1,
                                        "revision": 2,
                                        "output_changed": True,
                                    }
                                ],
                            },
                        }
                    ],
                },
                "redaction": {
                    "applied": True,
                    "policy_version": "flow-evidence-redaction.v4",
                    "masked_fields_count": 2,
                    "masked_paths": [
                        "bundle.run.input_payload_json.api_key",
                        "bundle.definition_snapshot.steps[0].output_config.headers.Authorization",
                    ],
                    "masked_fields": [
                        {
                            "path": "bundle.run.input_payload_json.api_key",
                            "key": "api_key",
                            "reason": "sensitive_key",
                        }
                    ],
                },
                "bundle": FLOW_RUN_EVIDENCE_EXPORT_BUNDLE_EXAMPLE,
            }
        }
    )

    schema_version: Literal["flow-evidence-export.v18"]
    generated_at: datetime
    content_hash: str
    manifest: EvidenceExportManifest
    summary: EvidenceExportSummary
    redaction: dict[str, Any]
    bundle: dict[str, Any] = Field(
        description=(
            "Open evidence object preserved exactly as hashed; use "
            "FlowRunEvidenceResponse for the typed read-model endpoint."
        )
    )


FLOW_TRANSCRIPT_CORRECTION_OCCURRENCE_EXAMPLE: dict[str, Any] = {
    "segment_index": 4,
    "char_start": 27,
    "char_end": 33,
    "original": "sugary",
    "corrected": "Çagri",
}

FLOW_TRANSCRIPT_SPEAKER_EDIT_EXAMPLE: dict[str, Any] = {
    "segment_index": 12,
    "char_start": None,
    "char_end": None,
    "original": None,
    "original_speaker": "SPEAKER_00",
    "speaker": "SPEAKER_01",
}

FLOW_TRANSCRIPT_CORRECTIONS_PUBLIC_EXAMPLE: dict[str, Any] = {
    "flow_run_id": "00000000-0000-0000-0000-000000000301",
    "step_id": "00000000-0000-0000-0000-000000000101",
    "occurrences": [FLOW_TRANSCRIPT_CORRECTION_OCCURRENCE_EXAMPLE],
    "speaker_edits": [FLOW_TRANSCRIPT_SPEAKER_EDIT_EXAMPLE],
    "speaker_names": {"SPEAKER_00": "Anna Svensson", "SPEAKER_01": None},
    "revision": 2,
    "stale": False,
    "edited_by_principal_type": "user",
    "created_at": "2026-03-17T10:12:00Z",
    "updated_at": "2026-03-17T10:14:30Z",
}

FLOW_TRANSCRIPT_CORRECTIONS_EDIT_REQUEST_EXAMPLE: dict[str, Any] = {
    "segments_hash": "a" * 64,
    "expected_revision": 1,
    "occurrences": [FLOW_TRANSCRIPT_CORRECTION_OCCURRENCE_EXAMPLE],
    "speaker_edits": [FLOW_TRANSCRIPT_SPEAKER_EDIT_EXAMPLE],
    "speaker_names": {"SPEAKER_00": "Anna Svensson", "SPEAKER_01": None},
}


class TranscriptCorrectionOccurrencePublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_TRANSCRIPT_CORRECTION_OCCURRENCE_EXAMPLE},
    )

    segment_index: int = Field(
        ge=0,
        description=(
            "Index into the transcription step's stored `transcription.segments` "
            "array (the same array the steps listing returns)."
        ),
    )
    char_start: int = Field(
        ge=0,
        description="Inclusive Unicode code-point offset into the segment's `text`.",
    )
    char_end: int = Field(
        ge=1,
        description="Exclusive Unicode code-point offset; must be greater than `char_start`.",
    )
    original: str = Field(
        min_length=1,
        description=(
            "The exact text currently at `[char_start, char_end)`. A mismatch "
            "returns `400` with code "
            "`flow_transcript_corrections_invalid_occurrence`."
        ),
    )
    corrected: str = Field(
        description="Replacement text; an empty string deletes the span.",
    )

    @model_validator(mode="after")
    def validate_char_range(self) -> Self:
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be greater than char_start")
        return self


class TranscriptSpeakerEditPublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_TRANSCRIPT_SPEAKER_EDIT_EXAMPLE},
    )

    segment_index: int = Field(
        ge=0,
        description=(
            "Index into the transcription step's stored `transcription.segments` "
            "array (the same array the steps listing returns)."
        ),
    )
    char_start: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Inclusive Unicode code-point offset into the segment's raw `text`, or null "
            "for a whole-segment reassignment."
        ),
    )
    char_end: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Exclusive Unicode code-point offset; must be greater than `char_start`. "
            "Null for a whole-segment reassignment."
        ),
    )
    original: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "The exact raw text at `[char_start, char_end)`, or null for a "
            "whole-segment reassignment. A mismatch returns `400` with code "
            "`flow_transcript_corrections_invalid_speaker_edit`."
        ),
    )
    original_speaker: str | None = Field(
        pattern=r"^SPEAKER_\d{2,}$",
        description=(
            "The segment's stored speaker label the edit anchors to. A "
            "mismatch returns `400` with code "
            "`flow_transcript_corrections_invalid_speaker_edit`."
        ),
    )
    speaker: str | None = Field(
        pattern=r"^SPEAKER_\d{2,}$",
        description=(
            "The label the content is reassigned to. A label not present in "
            "the transcript is allowed (splitting a merged speaker). A "
            "speaker-mapping step that runs after the split names it like any "
            "other label; while its review is open, the reviewer can name it "
            "in that review."
        ),
    )

    decision: Literal["confirmed", "unresolved"] = "confirmed"

    @model_validator(mode="after")
    def validate_span_shape(self) -> Self:
        if (self.decision == "confirmed") != (self.speaker is not None):
            raise ValueError("confirmed requires a speaker; unresolved requires null")
        span_fields = (self.char_start, self.char_end, self.original)
        nulls = [field is None for field in span_fields]
        if any(nulls) and not all(nulls):
            raise ValueError(
                "char_start, char_end and original must be all null "
                "(whole-segment) or all present (span)"
            )
        if (
            self.char_start is not None
            and self.char_end is not None
            and self.char_end <= self.char_start
        ):
            raise ValueError("char_end must be greater than char_start")
        return self


class FlowTranscriptCorrectionsPublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_TRANSCRIPT_CORRECTIONS_PUBLIC_EXAMPLE},
    )

    schema_version: int = 3
    segments_hash: str | None = None
    flow_run_id: UUID
    step_id: UUID
    occurrences: list[TranscriptCorrectionOccurrencePublic]
    speaker_edits: list[TranscriptSpeakerEditPublic] = Field(
        default_factory=list[TranscriptSpeakerEditPublic],
        description=(
            "Speaker reassignments stored with the set; empty for sets saved "
            "before speaker edits existed."
        ),
    )
    speaker_names: dict[str, str | None] = Field(
        description=(
            "A person's name per speaker label, shown in place of the label "
            "once the corrections are applied. A name overrides the one a "
            "speaker-naming step gave, null is explicitly no name (it clears "
            "that step's name), and a label left out keeps it. Empty when "
            "nobody has named a speaker."
        ),
    )
    revision: int = Field(
        description=(
            "Compare token for the next edit. Send it back as "
            "`expected_revision`; a stale value returns `400` with code "
            "`flow_transcript_corrections_stale_revision`."
        ),
    )
    stale: bool = Field(
        description=(
            "True when the step's stored transcript changed after these "
            "corrections were written (re-run or re-transcription). Stale "
            "corrections anchor to text that no longer exists and must not be "
            "applied."
        ),
    )
    edited_by_principal_type: PrincipalType
    created_at: datetime
    updated_at: datetime


class FlowTranscriptCorrectionsEditRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": FLOW_TRANSCRIPT_CORRECTIONS_EDIT_REQUEST_EXAMPLE},
    )

    schema_version: Literal[2, 3] = 2
    segments_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_version(self) -> Self:
        if self.schema_version < 3 and any(
            edit.decision != "confirmed"
            or edit.speaker == edit.original_speaker
            or edit.original_speaker is None
            for edit in self.speaker_edits
        ):
            raise ValueError("Review decisions require schema_version 3")
        return self

    expected_revision: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Revision observed by the editor, or null when creating the step's "
            "first correction set. Stale values return `400` with code "
            "`flow_transcript_corrections_stale_revision`."
        ),
    )
    occurrences: list[TranscriptCorrectionOccurrencePublic] = Field(
        max_length=2000,
        description=(
            "The full replacement list for this step (replace-style). An empty "
            "list clears the step's corrections while keeping the revision "
            "history monotonic."
        ),
    )
    speaker_edits: list[TranscriptSpeakerEditPublic] = Field(
        default_factory=list[TranscriptSpeakerEditPublic],
        max_length=2000,
        description=(
            "The full replacement list of speaker reassignments for this step "
            "(replace-style, like `occurrences`). Omit or send an empty list "
            "to clear them."
        ),
    )
    speaker_names: dict[str, str | None] | None = Field(
        default=None,
        description=(
            "The step's speaker names (replace-style): at most 100, each keyed "
            "by a label of the stored segments or a `speaker` this request's "
            "`speaker_edits` assign. A name is trimmed and must be one line of "
            "at most 120 characters; an empty name becomes null, which is "
            "explicitly no name. Omit the field or send null to keep the "
            "stored names; names of split labels the saved `speaker_edits` no "
            "longer assign are then dropped. Names change only on a completed "
            "run. Refusals return `400` with code "
            "`flow_transcript_corrections_invalid_speaker_edit` and `reason` "
            "`unknown_speaker_label`, `invalid_speaker_name`, "
            "`too_many_speaker_names` or `run_not_completed`."
        ),
    )


FLOW_TRANSCRIPT_WORD_EXAMPLE: dict[str, Any] = {
    "word": "Çagri",
    "start": 1.42,
    "end": 1.93,
    "probability": 0.87,
}

FLOW_TRANSCRIPT_WORDS_PUBLIC_EXAMPLE: dict[str, Any] = {
    "flow_run_id": "00000000-0000-0000-0000-000000000301",
    "step_id": "00000000-0000-0000-0000-000000000101",
    "segments_hash": "3b8f2c0d9e5a4b7c1f6d0e2a9c8b7d6e5f4a3b2c1d0e9f8a7b6c5d4e3f2a1b0c",
    "alignment": "forced",
    "stale": False,
    "segments": [
        {
            "segment_index": 4,
            "words": [
                {"word": "Vi", "start": 0.12, "end": 0.31, "probability": 0.99},
                {"word": "frågade", "start": 0.35, "end": 0.9, "probability": 0.97},
                FLOW_TRANSCRIPT_WORD_EXAMPLE,
            ],
        }
    ],
    "created_at": "2026-03-17T10:12:00Z",
    "updated_at": "2026-03-17T10:12:00Z",
}


class TranscriptWordPublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_TRANSCRIPT_WORD_EXAMPLE},
    )

    word: str
    start: float = Field(
        description="Seconds from the start of the segment's audio file."
    )
    end: float = Field(
        description="Seconds from the start of the segment's audio file."
    )
    probability: float | None = Field(
        default=None,
        description=(
            "Placement confidence as the service reported it, or null. On the "
            "`forced` alignment rung exactly `0.0` means the word was "
            "interpolated over its window, not found in the audio."
        ),
    )


class TranscriptSegmentWordsPublic(BaseModel):
    speaker_attribution: str | None = Field(
        default=None,
        description=(
            "The segment's `speaker_attribution` from the transcript source "
            "(`provisional` when overlapping speech made the speaker uncertain), "
            "or null when the speaker service did not mark it."
        ),
    )
    overlap_ids: list[str] = Field(
        default_factory=list,
        description=(
            "The segment's `overlap_ids` from the transcript source: overlaps "
            "in its speaker review the segment falls in."
        ),
    )

    segment_index: int = Field(
        ge=0,
        description="Index into the step's stored `transcription.segments` array.",
    )
    words: list[TranscriptWordPublic]


class FlowTranscriptWordsPublic(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": FLOW_TRANSCRIPT_WORDS_PUBLIC_EXAMPLE},
    )

    flow_run_id: UUID
    step_id: UUID
    segments_hash: str = Field(
        description="Content hash of the segment array these words anchor to."
    )
    alignment: str | None = Field(
        description=(
            "How the service placed words in time (`provider_words`, `forced`, "
            "`segment_split`, `segment_only`), or null when unknown."
        ),
    )
    stale: bool = Field(
        description=(
            "True when the step's stored transcript changed after these words "
            "were written (re-run or re-transcription). Stale words anchor to "
            "text that no longer exists and must not be used."
        ),
    )
    segments: list[TranscriptSegmentWordsPublic] = Field(
        description=(
            "Words per stored segment, in segment order; segments the service "
            "returned without words are absent."
        ),
    )
    created_at: datetime
    updated_at: datetime


class FlowRunRetryPublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"example": FLOW_RUN_RETRY_PUBLIC_EXAMPLE}
    )

    run: FlowRunPublic
    created: bool
    source_run_id: UUID
    first_executed_step_order: int
    reused_step_orders: list[int]
