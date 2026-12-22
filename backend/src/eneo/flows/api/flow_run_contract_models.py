from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypeAlias, cast
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    ValidationError,
    model_validator,
    with_config,
)
from typing_extensions import TypedDict

from eneo.database.tables.flow_tables import FlowOutboxDeliveryStatus
from eneo.flows.api.flow_live_transcription_models import (
    FlowLiveTranscriptionAvailabilityPublic,
)
from eneo.flows.domain.text_processing import TextProcessingMode
from eneo.flows.enums import (
    FlowOutputDelivery,
    FlowOutputMode,
    FlowOutputType,
    FlowRuntimeInputFormat,
    FlowTemplateAssetStatus,
)
from eneo.flows.flow_input_limits import (
    FlowRuntimeUploadPolicy,
    effective_runtime_upload_policy,
)
from eneo.flows.flow_metadata import FlowFormFieldRole, FlowFormFieldType
from eneo.flows.flow_review_expiry_policy import FLOW_REVIEW_EXPIRY_DEFAULT_SECONDS
from eneo.flows.flow_review_policy import FlowStepReviewMode
from eneo.flows.flow_run_step_result_file import FlowRunStepResultFile
from eneo.flows.transcription_config import SpeakerServiceGap
from eneo.json_types import JsonObject, JsonValue

FlowCitationSummaryStatus: TypeAlias = Literal[
    "unavailable",
    "citations_on_without_sources",
    "observed",
    "missing_required_citations",
    "unknown_citation_ids_present",
]


class FlowCitationSourcePublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identity_resolved: bool
    display_name: str | None
    container_label: str | None


class FlowCitationSummaryPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: FlowCitationSummaryStatus
    sources: list[FlowCitationSourcePublic]
    matched_cited_source_count: int = Field(ge=0)
    sources_truncated: bool
    stale_after_edit: bool


FLOW_RUN_CONTRACT_PUBLIC_EXAMPLE: dict[str, Any] = {
    "flow_id": "00000000-0000-0000-0000-000000000001",
    "published_flow_version": 3,
    "uses_flow_input": True,
    "requires_text_input": False,
    "requires_json_input": False,
    "tool_step_orders": [2],
    "final_output": {
        "step_id": "00000000-0000-0000-0000-000000000104",
        "step_order": 4,
        "label": "Create Word report",
        "output_type": "docx",
        "output_mode": "pass_through",
        "delivery": "artifact",
        "output_contract": None,
    },
    "deliverables": [
        {
            "kind": "artifact",
            "step_id": "00000000-0000-0000-0000-000000000102",
            "step_order": 2,
            "label": "Summary",
            "output_type": "pdf",
            "output_mode": "render_verbatim",
            "delivery": "artifact",
        },
        {
            "kind": "artifact",
            "step_id": "00000000-0000-0000-0000-000000000104",
            "step_order": 4,
            "label": "Report",
            "output_type": "docx",
            "output_mode": "pass_through",
            "delivery": "artifact",
        },
    ],
    "form_fields": [
        {
            "name": "employee_name",
            "type": "text",
            "label": "Employee name",
            "required": True,
        }
    ],
    "steps_requiring_input": [
        {
            "step_id": "00000000-0000-0000-0000-000000000101",
            "step_order": 1,
            "label": "Upload audio",
            "description": "Provide the recorded review conversation.",
            "required": True,
            "input_format": "audio",
            "max_files": 1,
            "max_file_size_bytes": 52428800,
            "max_duration_seconds": 18000,
            "accepted_mimetypes": ["audio/wav", "audio/mpeg"],
        }
    ],
    "runtime_upload_policy": {
        "min_timeout_seconds": 120,
        "seconds_per_mebibyte": 8,
        "max_timeout_seconds": 600,
        "idle_timeout_seconds": 120,
        "response_timeout_seconds": 960,
    },
    "steps_requiring_review": [
        {
            "step_id": "00000000-0000-0000-0000-000000000103",
            "step_order": 3,
            "label": "Review transcription",
            "review_mode": "edit",
            "output_type": "json",
            "expires_after_seconds": FLOW_REVIEW_EXPIRY_DEFAULT_SECONDS,
            "output_contract": {
                "type": "object",
                "properties": {"transcription": {"type": "string"}},
            },
        }
    ],
    "aggregate_max_files": 1,
    "template_readiness": [],
    "transcription": {
        "live": {"available": True, "reason": None},
        "speaker_labels": {"selectable": True, "required": False, "default": True},
    },
    "security_classification": {
        "name": "Open information",
        "description": "Do not upload personal data.",
        "security_level": 0,
    },
}


FLOW_RUNTIME_UPLOAD_POLICY_DESCRIPTION = (
    "Client-side timeout policy for runtime file uploads. Consumers should "
    "calculate each upload's initial timeout from the actual file size: "
    "`clamp(min_timeout_seconds, max_timeout_seconds, "
    "ceil(file_size_mib * seconds_per_mebibyte))`, then keep a progressing "
    "upload alive until `idle_timeout_seconds` passes without progress, and wait "
    "`response_timeout_seconds` for the response once every byte is sent."
)


class FlowRuntimeUploadPolicyPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_timeout_seconds: int = Field(
        gt=0,
        description="Minimum wall-clock timeout clients should allow for each runtime file upload.",
    )
    seconds_per_mebibyte: int = Field(
        gt=0,
        description=(
            "Multiplier clients should apply to the actual file size when calculating "
            "a per-file upload timeout."
        ),
    )
    max_timeout_seconds: int = Field(
        gt=0,
        description="Cap on the initial no-progress timeout for each runtime file upload.",
    )
    idle_timeout_seconds: int = Field(
        gt=0,
        description="Timeout clients should allow after the latest upload progress event.",
    )
    response_timeout_seconds: int = Field(
        gt=0,
        description=(
            "Time clients should allow for the response once every byte is sent: the "
            "server measures audio and extracts PDF text before it answers."
        ),
    )

    @classmethod
    def from_domain(
        cls, policy: FlowRuntimeUploadPolicy
    ) -> "FlowRuntimeUploadPolicyPublic":
        return cls(
            min_timeout_seconds=policy.min_timeout_seconds,
            seconds_per_mebibyte=policy.seconds_per_mebibyte,
            max_timeout_seconds=policy.max_timeout_seconds,
            idle_timeout_seconds=policy.idle_timeout_seconds,
            response_timeout_seconds=policy.response_timeout_seconds,
        )


def default_runtime_upload_policy_public() -> FlowRuntimeUploadPolicyPublic:
    return FlowRuntimeUploadPolicyPublic.from_domain(effective_runtime_upload_policy())


class FlowRuntimeInputContractPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: UUID
    step_order: int
    label: str | None = Field(
        default=None,
        description=(
            "The heading the flow's author gave this upload. Null when the "
            "author gave none: name the upload after its step."
        ),
    )
    description: str | None = None
    required: bool = Field(
        description=(
            "True when the run needs at least one file for this step. This includes "
            "steps that read one file at a time and have no other input."
        ),
    )
    input_format: FlowRuntimeInputFormat
    requires_text_per_document: bool = Field(
        default=False,
        description=(
            "True when this step needs text from every submitted document, "
            "including when it reads each file separately. Check required to "
            "decide whether the upload can be omitted. False "
            "does not guarantee that another kind of step can use an empty file."
        ),
    )
    max_files: int | None = None
    max_file_size_bytes: int | None = None
    max_duration_seconds: int | None = Field(
        default=None,
        description=(
            "Audio length, in whole seconds rounded down, that one file of this "
            "input can hold and still be transcribed: the tighter of Eneo's duration "
            "and decoded-size limits. Set only for audio inputs."
        ),
    )
    max_recording_seconds: int | None = Field(
        default=None,
        description=(
            "The longest recording this input takes when its files are sent as "
            "the parts of one recording (`single_recording`): the parts' lengths "
            "together, overlaps included, in whole seconds. A tenant admin sets "
            "it on the flow-settings page. Stop recording before it. Set only "
            "for audio inputs."
        ),
    )
    recording_part_seconds: int | None = Field(
        default=None,
        description=(
            "How long each part of a recording should be for the input's file "
            "slots (`max_files`) to hold a recording of `max_recording_seconds`: "
            "start a new part at this length, or earlier when a part nears "
            "`max_duration_seconds` or `max_file_size_bytes`. Set only for audio "
            "inputs."
        ),
    )
    accepted_mimetypes: list[str] = Field(default_factory=list)


class FlowReviewStepContractPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: UUID
    step_order: int
    label: str | None = Field(
        default=None,
        description="Published step label to show before a run reaches review.",
    )
    review_mode: FlowStepReviewMode = Field(
        description="Review behavior the runtime will use when this step completes.",
    )
    output_type: FlowOutputType = Field(
        description="Published output type of the step that can pause for review.",
    )
    expires_after_seconds: int = Field(
        default=FLOW_REVIEW_EXPIRY_DEFAULT_SECONDS,
        description=(
            "Effective review window in seconds, starting when this checkpoint "
            "opens. This value is already resolved from the step policy and the "
            "platform default, so clients can prepare review deadlines before the "
            "run reaches awaiting_review."
        ),
    )
    output_contract: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Published output contract for the step, when one is configured. "
            "This is useful for prebuilding review forms before the run starts."
        ),
    )


class FlowFinalOutputContractPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: UUID = Field(
        description="Published step id that produces the run's terminal output.",
    )
    step_order: int = Field(
        description="Published order of the step that produces the terminal output.",
    )
    label: str | None = Field(
        default=None,
        description="Published label of the step that produces the terminal output.",
    )
    output_type: FlowOutputType = Field(
        description=(
            "Terminal output type clients should expect after a successful run. "
            "Read `FlowRunPublic.result.kind`: text is either exact `inline_text` "
            "or `file_backed_text`, JSON is `structured`, and `docx` or `pdf` "
            "is an `artifact` for generated file download."
        ),
    )
    output_mode: FlowOutputMode = Field(
        description=(
            "Terminal output mode configured for the published final step. This "
            "helps clients distinguish ordinary document generation from "
            "template-fill flows."
        ),
    )
    delivery: FlowOutputDelivery = Field(
        description=(
            "How clients should retrieve or present the terminal result. For "
            "`payload`, read `FlowRunPublic.result.kind` and handle exact "
            "`inline_text` separately from `file_backed_text`; `artifact` means "
            "offer a generated file download, and `outbound_http` means the step "
            "sends its result to the configured HTTP endpoint."
        ),
    )
    output_contract: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Published terminal output contract when the final step is structured. "
            "Null means the final output is unstructured text or a generated document."
        ),
    )


_DELIVERABLE_KIND_DESCRIPTION = (
    "Discriminator: `artifact` is a document to download, `text` is text the "
    "step wrote. Other kinds may be added later; a client should skip one it "
    "does not know."
)


class FlowDeliverableContractPublic(BaseModel):
    """A document every successful run of this version delivers."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["artifact"] = Field(description=_DELIVERABLE_KIND_DESCRIPTION)
    step_id: UUID = Field(
        description=(
            "Published step that produces the document. Unique in the list; it "
            "matches `FlowRunPublic.deliverables[].step_id` and the step of each "
            "file in `result_files`."
        ),
    )
    step_order: int = Field(description="Published order of the step, from 1.")
    label: str | None = Field(
        default=None,
        description=(
            "What a client calls the document: the label the author gave it, or "
            "for the last step without one, the step's name. Null when the last "
            "step has no name."
        ),
    )
    output_type: FlowOutputType = Field(description="`docx` or `pdf`.")
    output_mode: FlowOutputMode = Field(
        description="Output mode of the step, as for `final_output`."
    )
    delivery: FlowOutputDelivery = Field(
        description=(
            "How a client receives the document. Always `artifact`: a file "
            "downloaded from the run."
        ),
    )


class FlowTextDeliverableContractPublic(BaseModel):
    """A text every successful run of this version delivers."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["text"] = Field(description=_DELIVERABLE_KIND_DESCRIPTION)
    step_id: UUID = Field(
        description=(
            "Published step that writes the text. Unique in the list; it "
            "matches `FlowRunPublic.deliverables[].step_id`."
        ),
    )
    step_order: int = Field(description="Published order of the step, from 1.")
    label: str | None = Field(
        default=None,
        description=(
            "What a client calls the text: the label the author gave it, or for "
            "the last step without one, the step's name. Null when the last "
            "step has no name."
        ),
    )
    output_type: FlowOutputType = Field(description="`text`.")
    output_mode: FlowOutputMode = Field(
        description="Output mode of the step, as for `final_output`."
    )
    delivery: Literal["payload"] = Field(
        description=(
            "`payload`: the text is the step's output, not a file. A run result "
            "sent to a receiver carries it whole."
        ),
    )


FlowRunContractDeliverable: TypeAlias = Annotated[
    FlowDeliverableContractPublic | FlowTextDeliverableContractPublic,
    Field(discriminator="kind"),
]


class FlowRunDeliverablePublic(BaseModel):
    """A document the run delivered, with its files."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["artifact"] = Field(description=_DELIVERABLE_KIND_DESCRIPTION)
    step_id: UUID = Field(
        description=(
            "Published step that produced the document. Unique in the list: "
            "several files from one step are listed under one entry."
        ),
    )
    step_order: int = Field(description="Published order of the step, from 1.")
    label: str | None = Field(
        default=None,
        description=(
            "What a client calls the document, as in the run contract's "
            "`deliverables`. Null when an unmarked step has no name."
        ),
    )
    output_type: FlowOutputType = Field(description="`docx` or `pdf`.")
    files: list[FlowRunStepResultFile] = Field(
        description=(
            "The document files of the step's current attempt "
            "(`source` `declared_artifact`), never a transcript or text written "
            "beside them. Download one with its `file_id` through the run's "
            "signed-url endpoint while its `availability` is `available`. Empty "
            "when the step produced no document file."
        ),
    )


class FlowRunTextDeliverablePublic(BaseModel):
    """A text the run delivered. Only what names it: the text is the step's
    output."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["text"] = Field(description=_DELIVERABLE_KIND_DESCRIPTION)
    step_id: UUID = Field(
        description="Published step that wrote the text. Unique in the list."
    )
    step_order: int = Field(description="Published order of the step, from 1.")
    label: str | None = Field(
        default=None,
        description=(
            "What a client calls the text, as in the run contract's "
            "`deliverables`. Null when an unmarked step has no name."
        ),
    )
    output_type: FlowOutputType = Field(description="`text`.")
    delivery: Literal["payload"] = Field(
        description=(
            "`payload`: the text is the step's output, read with the step's "
            "result. A run result sent to a receiver carries it whole."
        ),
    )


FlowRunDeliverable: TypeAlias = Annotated[
    FlowRunDeliverablePublic | FlowRunTextDeliverablePublic,
    Field(discriminator="kind"),
]


@dataclass(frozen=True, slots=True)
class FlowRunOutputContract:
    """What a published version's runs return: the final output, and the
    documents they deliver in step order. One value, so no reader can carry
    one without the other."""

    final_output: FlowFinalOutputContractPublic
    deliverables: tuple[FlowRunContractDeliverable, ...]


def final_step_delivery_status(
    outputs: FlowRunOutputContract | None,
    deliveries: Iterable[tuple[UUID, int, FlowOutboxDeliveryStatus]],
) -> FlowOutboxDeliveryStatus | None:
    """Where a run's sent result stands: the status of the final step's
    highest-numbered delivery attempt, from the run's ``(step_id,
    attempt_no, status)`` deliveries in any order. None when the final step
    sends nothing or has no delivery yet. Every read of a run decides it
    here: its detail, its evidence and the runs other endpoints answer with."""
    final_output = outputs.final_output if outputs is not None else None
    if final_output is None or final_output.delivery is not (
        FlowOutputDelivery.OUTBOUND_HTTP
    ):
        return None
    latest = max(
        (
            (attempt_no, status)
            for step_id, attempt_no, status in deliveries
            if step_id == final_output.step_id
        ),
        key=lambda attempt: attempt[0],
        default=None,
    )
    return latest[1] if latest is not None else None


class FlowRunInlineTextResultPublic(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["inline_text"] = Field(
        description="Discriminator for an inline terminal text result."
    )
    text: str = Field(
        description="Exact terminal text produced by the published final step."
    )


class FlowRunFileBackedTextResultPublic(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["file_backed_text"] = Field(
        description="Discriminator for terminal text stored in a result file."
    )
    preview: str = Field(
        description=(
            "Bounded, incomplete, non-authoritative prefix of the terminal text. "
            "When `file.availability` is `content_purged`, this incomplete preview "
            "is the only remaining text and must not be treated as the full result."
        )
    )
    file: FlowRunStepResultFile = Field(
        description=(
            "Current-attempt generated output containing the complete terminal "
            "text. Download only when `availability` is `available`; "
            "`content_purged` means the content is gone and download returns 410."
        )
    )


class FlowRunStructuredResultPublic(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["structured"] = Field(
        description="Discriminator for an authored structured terminal result."
    )
    value: JsonValue = Field(
        description=(
            "Opaque authored JSON value produced by the published final step. "
            "Interpret it with `output_contract` and the enclosing run's `flow_version`."
        )
    )
    output_contract: JsonObject | None = Field(
        description=(
            "Historical published output contract for this run version. Null when "
            "the published structured step did not declare a contract."
        )
    )


class FlowRunArtifactResultPublic(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["artifact"] = Field(
        description="Discriminator for a terminal file-artifact result."
    )
    files: list[FlowRunStepResultFile] = Field(
        min_length=1,
        description=(
            "Current-attempt artifacts produced by the published final step. File "
            "content remains behind the authorized run-artifact download endpoint."
        ),
    )


# Every outbox status by its member, so the schema stays an enum of strings
# instead of a reference to the enum.
OutboundHttpDeliveryStatus: TypeAlias = Literal[
    FlowOutboxDeliveryStatus.PENDING,
    FlowOutboxDeliveryStatus.DELIVERED,
    FlowOutboxDeliveryStatus.DEAD_LETTERED,
]


class FlowRunOutboundHttpResultPublic(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["outbound_http"] = Field(
        description=(
            "A result sent to an outbound HTTP receiver; `delivery_status` says "
            "where the delivery stands."
        )
    )
    delivery_status: OutboundHttpDeliveryStatus = Field(
        description=(
            "Where the run's outbound delivery stands. A step that sends the run "
            "result is sent when the run has completed, so a completed run can "
            "still be `pending`, or `dead_lettered` when every attempt failed. "
            "Destination configuration and request payload are never exposed."
        ),
    )


FlowRunResultPublic: TypeAlias = Annotated[
    FlowRunInlineTextResultPublic
    | FlowRunFileBackedTextResultPublic
    | FlowRunStructuredResultPublic
    | FlowRunArtifactResultPublic
    | FlowRunOutboundHttpResultPublic,
    Field(discriminator="kind"),
]


class FlowTemplateReadinessPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: UUID
    template_asset_id: UUID | None = None
    template_file_id: UUID | None = None
    template_name: str | None = None
    checksum: str | None = None
    published_flow_version: int | None = None
    status: FlowTemplateAssetStatus
    can_edit: bool = False
    can_download: bool = False
    message_code: str | None = None


FlowJsonInputKey: TypeAlias = Literal["json", "structured"]


@with_config(ConfigDict(extra="forbid"))
class FlowRunJsonCheckPayload(TypedDict, total=False):
    json: JsonObject | list[JsonValue]
    structured: JsonObject | list[JsonValue]


class FlowRunJsonCheckRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "expected_flow_version": 3,
                "input_payload_json": {"json": {"records": [{"count": 0}]}},
            }
        },
    )

    expected_flow_version: int = Field(
        strict=True,
        ge=1,
        description="Use the run contract's `published_flow_version` for both this check and run creation.",
    )
    input_payload_json: FlowRunJsonCheckPayload = Field(
        description=(
            "Send only the objects or arrays for `json_input.keys` in this "
            "`check-json` request. Include form fields, text and `step_inputs` "
            "only when creating the run."
        ),
    )

    @model_validator(mode="wrap")
    @classmethod
    def _hide_input_locations(
        cls, value: object, handler: ModelWrapValidatorHandler[FlowRunJsonCheckRequest]
    ) -> FlowRunJsonCheckRequest:
        # Validation locations are logged and returned. Even an unexpected
        # key or a nested JSON property name can contain sensitive data.
        try:
            return handler(value)
        except ValidationError:
            raise ValueError("Invalid JSON check request.") from None


class FlowJsonInputPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keys: list[FlowJsonInputKey] = Field(
        min_length=1,
        description=(
            "Keys for the browser's JSON fields. Each field takes an object or array. "
            "These keys alone do not describe the value types accepted at run creation."
        ),
    )
    requires_text: bool = Field(
        description="Also supply nonblank text under input_payload_json.text."
    )
    check_references: bool = Field(
        default=False,
        description="Use check_flow_run_json to check nested JSON references before uploading files. Run creation checks them again.",
    )
    max_bytes: int = Field(
        gt=0,
        description="UTF-8 byte limit for compact input_payload_json after reserving the version. Normalized fields and additional run metadata also count toward this limit.",
    )


class FlowJsonInputStepPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: UUID
    step_order: int = Field(ge=1)
    in_request: bool = Field(
        description="A configured HTTP request or fixed tool argument directly reads JSON input."
    )


class FormFieldPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    used_by_steps: list[int] = Field(
        default_factory=lambda: cast(list[int], []),
        description="Published step numbers that reference this field directly. Excludes whole-input and indirect reads.",
    )
    request_steps: list[int] = Field(
        default_factory=lambda: cast(list[int], []),
        description="Subset of used_by_steps with a direct reference in a configured HTTP request or fixed tool argument.",
    )
    name: str = Field(
        description=(
            "Runtime input key clients send in `input_payload_json`. This is also "
            "available to prompts as `{{flow_input.<name>}}`."
        ),
    )
    type: FlowFormFieldType = Field(
        description=(
            "Send `text` as a string, `number` as a finite number, `date` as "
            "YYYY-MM-DD and `select` as one option string. Send `multiselect` "
            "and `list` as arrays of strings. For `list`, Eneo trims each item "
            "and removes blanks and duplicates, keeping the first occurrence."
        ),
    )
    role: FlowFormFieldRole | None = Field(
        default=None,
        description="Whether this published field supplies the run name or date. An explicit run_label takes precedence.",
    )
    label: str | None = Field(
        default=None,
        description="Human-readable label to show in the run form. Falls back to `name` when null.",
    )
    required: bool = Field(
        default=False,
        description="Whether run creation requires a value for this input field.",
    )
    options: list[str] | None = Field(
        default=None,
        description=(
            "Allowed choices for select and multiselect fields. Absent for list "
            "fields, which accept any strings."
        ),
    )
    order: int | None = Field(
        default=None,
        description="Display order for generated run forms.",
    )


class FlowRunCapacityPublic(BaseModel):
    """How many more concurrent runs the caller's tenant may start right now.

    Clients that submit batches read this before the first run instead of
    discovering the ceiling as a rejected `create_run`.
    """

    model_config = ConfigDict(
        extra="forbid",
        from_attributes=True,
        json_schema_extra={
            "example": {
                "tenant_id": "00000000-0000-0000-0000-000000000010",
                "active_runs": 3,
                "max_concurrent_runs": 10,
                "available_slots": 7,
            }
        },
    )

    tenant_id: UUID = Field(description="Tenant the capacity is measured for.")
    active_runs: int = Field(
        description=(
            "Runs currently occupying tenant concurrency: those `queued` or "
            "`running`. Includes work from other clients. A run paused at "
            "`awaiting_review` is not terminal but holds no slot, so it is "
            "not counted here."
        )
    )
    max_concurrent_runs: int = Field(
        description=(
            "Effective limit on queued and running runs: the administrator's "
            "max concurrent flow runs when set, otherwise the server capacity. "
            "`create_run` rejects a run once `active_runs` reaches it."
        )
    )
    available_slots: int = Field(
        description=(
            "`max_concurrent_runs` minus `active_runs`, never negative. A "
            "snapshot, not a reservation: another client can consume a slot "
            "between this call and `create_run`."
        )
    )


class FlowTextProcessingStepPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: UUID
    step_order: int = Field(ge=1)
    mode: TextProcessingMode
    output_array_key: str
    item_schema: dict[str, Any]


class FlowSpeakerLabelsOptionPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selectable: bool = Field(
        description=(
            "Whether a run may choose with `speaker_labels` on run creation. False "
            "when the flow has no speaker identification service it can use in "
            "its space, or the flow requires labels."
        )
    )
    required: bool = Field(
        description="Whether the flow needs speaker labels, because a step maps speakers to names."
    )
    default: bool = Field(
        description=(
            "What a run gets when it makes no choice: the flow's own speaker-label "
            "setting, or false while the flow has no speaker identification "
            "service it can use in its space."
        )
    )
    unavailable_reason: SpeakerServiceGap | None = Field(
        description=(
            "Why the speaker labels this flow asks for cannot be produced, or "
            "null. `picked_unavailable`: the speaker identification service the "
            "flow chose cannot be used in its space now (it was taken from the "
            "space, switched off, or is below the space's security "
            "classification); reported while the flow asks for labels, that is "
            "`required` is true or the flow's own speaker-label setting is on. "
            "`not_chosen`: the flow chose no service although a step needs "
            "labels; reported only while `required` is true. Null otherwise: a "
            "flow that chose no service and requires no labels simply "
            "transcribes. A service is never chosen on the flow's behalf. When "
            "this is set and `required` is true, do not record or upload: the "
            "run would fail its transcription step with "
            "`typed_io_speaker_service_unavailable`. When this is set and "
            "`required` is false, the run goes on without speaker labels, so "
            "say so and let the person continue."
        )
    )


class FlowMaxSpeakersOptionPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    form_field: str | None = Field(
        description=(
            "The form field that already asks for the speaker count (a "
            "speaker-mapping step's count field), or null. When set, a client "
            "should not offer a second count control; a run's `max_speakers` "
            "still overrides the field."
        )
    )
    participants_field: str | None = Field(
        description=(
            "The form field that lists the people expected to speak (a "
            "speaker-mapping step's participants field), or null. A client may "
            "offer the number of names as a visible, editable prefill for "
            "`max_speakers`. Eneo itself never derives the bound from the names: "
            "a bound below the real count would merge unlisted voices into one "
            "person."
        )
    )
    default: int | None = Field(
        description=(
            "The bound a run uses when it sends no `max_speakers` and the form "
            "field is empty: the flow's default, or null to let the service "
            "count the speakers."
        )
    )


class FlowTranscriptionContractPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    live: FlowLiveTranscriptionAvailabilityPublic = Field(
        description=(
            "Whether the audio step can stream: show the text while someone "
            "records and use it as the run's transcript."
        )
    )
    speaker_labels: FlowSpeakerLabelsOptionPublic
    max_speakers: FlowMaxSpeakersOptionPublic | None = Field(
        default=None,
        description=(
            "Whether a run may bound the speaker count with `max_speakers`: "
            "present whenever a speaker identification service labels speakers "
            "for the flow, including when a speaker-mapping step requires labels. "
            "Null when the space has no service it can use."
        ),
    )
    single_recording: bool = Field(
        default=False,
        description=(
            "Whether a run may mark an audio step's files as the parts of one "
            "recording with the step input's `single_recording`: the parts then take "
            "the step's `max_recording_seconds` together, and a transcription service "
            "that labels speakers labels them once across the parts. Send the flag "
            "only when this is true."
        ),
    )


class FlowSecurityClassificationPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        description="The classification's name as the organization set it, to show users."
    )
    description: str | None = Field(
        default=None,
        description=(
            "What information the classification allows, as the organization "
            "wrote it. Null when it has no description."
        ),
    )
    security_level: int = Field(
        description=(
            "The classification's rank among the organization's classifications. "
            "A higher level allows more sensitive information."
        )
    )


class FlowRunContractPublic(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"example": FLOW_RUN_CONTRACT_PUBLIC_EXAMPLE}
    )

    flow_id: UUID
    published_flow_version: int
    uses_flow_input: bool = Field(
        default=True,
        description="Whether any published step reads the flow input supplied at run start.",
    )
    requires_text_input: bool = Field(
        default=False,
        description="Supply nonblank input_payload_json.text when a step explicitly reads it. Whole-input reads alone do not require text.",
    )
    requires_json_input: bool = Field(
        default=False,
        description="Whether a published step explicitly reads a json or structured payload key at run start. Free text alone cannot supply it.",
    )
    json_input: FlowJsonInputPublic | None = Field(
        default=None,
        description="Supply JSON alongside any declared form fields and step uploads. When absent and requires_json_input is true, the run form cannot collect all required inputs.",
    )
    json_input_steps: list[FlowJsonInputStepPublic] = Field(
        default_factory=lambda: cast(list[FlowJsonInputStepPublic], []),
        description="Published steps requiring JSON input, in order. Only available to editors using a user session. Empty for API keys.",
    )
    whole_input_in_request: bool = Field(
        default=False,
        description="A configured HTTP request or fixed tool argument references the entire run input. Does not identify the destination or imply the call ran.",
    )
    tool_step_orders: list[int] = Field(
        default_factory=lambda: cast(list[int], []),
        description=(
            "Step numbers, in order from 1, whose input comes from a fixed tool "
            "in this published version. Empty when no step uses a tool as input."
        ),
    )
    text_processing_steps: list[FlowTextProcessingStepPublic] = Field(
        default_factory=lambda: cast(list[FlowTextProcessingStepPublic], []),
        description="Steps that emit one ordered record per text section, with a persisted section manifest.",
    )
    final_output: FlowFinalOutputContractPublic | None = Field(
        default=None,
        description=(
            "Published terminal output contract for this flow version. API consumers "
            "should use this before starting a run to decide whether their app will "
            "display output or offer a generated file download. After success, "
            "branch on `FlowRunPublic.result.kind`, including exact `inline_text` "
            "and `file_backed_text` for terminal text."
        ),
    )
    deliverables: list[FlowRunContractDeliverable] = Field(
        default_factory=lambda: cast(list[FlowRunContractDeliverable], []),
        description=(
            "Texts and documents a successful run delivers, in step order: each "
            "step the author marked as a deliverable, and the last step when its "
            "output is text or a document (the step before it when the last step "
            "sends the run's result). Branch on `kind`: an `artifact` is a "
            "file, a `text` has no `files`. Use it to show everything a run "
            "returns, each with its label; read `final_output` and "
            "`FlowRunPublic.result` for the terminal output alone. Empty when the "
            "flow delivers nothing."
        ),
    )
    form_fields: list[FormFieldPublic] = Field(
        default_factory=lambda: cast(list[FormFieldPublic], [])
    )
    steps_requiring_input: list[FlowRuntimeInputContractPublic] = Field(
        default_factory=lambda: cast(list[FlowRuntimeInputContractPublic], [])
    )
    runtime_upload_policy: FlowRuntimeUploadPolicyPublic = Field(
        default_factory=default_runtime_upload_policy_public,
        description=FLOW_RUNTIME_UPLOAD_POLICY_DESCRIPTION,
    )
    steps_requiring_review: list[FlowReviewStepContractPublic] = Field(
        default_factory=lambda: cast(list[FlowReviewStepContractPublic], []),
        description=(
            "Published steps that can pause the run for human review. API consumers "
            "can use this before starting a run to decide whether their app needs "
            "review screens, then use the active checkpoint endpoint once the run "
            "status becomes `awaiting_review`. An empty list means this published "
            "flow version will not pause for human-in-the-loop review."
        ),
    )
    aggregate_max_files: int | None = Field(
        default=None,
        description=(
            "Total number of files a caller may attach across all runtime-input "
            "steps for this published flow version. `0` means no published steps "
            "currently require runtime files. `null` means at least one runtime "
            "file-input step is intentionally unbounded, so clients should enforce "
            "the per-step limits in `steps_requiring_input` instead."
        ),
    )
    template_readiness: list[FlowTemplateReadinessPublic] = Field(
        default_factory=lambda: cast(list[FlowTemplateReadinessPublic], [])
    )
    transcription: FlowTranscriptionContractPublic | None = Field(
        default=None,
        description=(
            "Options for a flow that transcribes recorded audio: whether the audio "
            "step can stream live text, and whether a run may choose "
            "speaker labels with `speaker_labels` on run creation. Null when the "
            "flow transcribes no audio."
        ),
    )
    security_classification: FlowSecurityClassificationPublic | None = Field(
        default=None,
        description=(
            "The security classification of the flow's space, which tells users "
            "what information the flow may take. Null when the space has none or "
            "the organization has turned security classifications off."
        ),
    )
