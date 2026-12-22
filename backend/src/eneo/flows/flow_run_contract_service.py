from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from eneo.flows.api.flow_live_transcription_models import (
    FlowLiveTranscriptionAvailabilityPublic,
)
from eneo.flows.api.flow_run_contract_models import (
    FlowDeliverableContractPublic,
    FlowFinalOutputContractPublic,
    FlowJsonInputKey,
    FlowJsonInputPublic,
    FlowJsonInputStepPublic,
    FlowMaxSpeakersOptionPublic,
    FlowReviewStepContractPublic,
    FlowRunContractDeliverable,
    FlowRunContractPublic,
    FlowRunDeliverable,
    FlowRunDeliverablePublic,
    FlowRunOutputContract,
    FlowRunTextDeliverablePublic,
    FlowRuntimeInputContractPublic,
    FlowSecurityClassificationPublic,
    FlowSpeakerLabelsOptionPublic,
    FlowTemplateReadinessPublic,
    FlowTextDeliverableContractPublic,
    FlowTextProcessingStepPublic,
    FlowTranscriptionContractPublic,
    FormFieldPublic,
    default_runtime_upload_policy_public,
)
from eneo.flows.domain.flow import Flow, FlowPersistedJsonObject, FlowTemplateAsset
from eneo.flows.domain.run_deliverables import (
    StepDeliverableFacts,
    deliverable_positions,
)
from eneo.flows.domain.runtime import RuntimeStep
from eneo.flows.domain.runtime_input import build_runtime_input_config
from eneo.flows.domain.speaker_mapping_config import (
    speaker_mapping_participants_field,
    speaker_mapping_speaker_count_field,
    steps_require_speaker_labels,
)
from eneo.flows.domain.step_kinds import FILE_INPUT_TYPES
from eneo.flows.domain.step_mapped_execution import single_mapped_array_key
from eneo.flows.domain.text_processing import text_processing_config
from eneo.flows.enums import (
    FlowInputSource,
    FlowOutputDelivery,
    FlowOutputMode,
    FlowOutputType,
    FlowRunStatus,
    FlowRuntimeInputFormat,
    FlowTemplateAssetStatus,
    final_output_delivery,
    final_step_output_type,
    step_delivers_artifact,
)
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_api_exceptions import FlowValidationException
from eneo.flows.flow_input_limits import flow_audio_decode_limits
from eneo.flows.flow_metadata import form_field_display_position
from eneo.flows.flow_review_expiry_policy import FLOW_REVIEW_EXPIRY_DEFAULT_SECONDS
from eneo.flows.flow_run_input_envelope import build_initial_run_input_envelope
from eneo.flows.flow_run_payload_validation import inline_payload_size
from eneo.flows.flow_run_step_inputs import (
    RuntimeStepInputSpec,
    aggregate_runtime_file_limit,
)
from eneo.flows.flow_run_step_result_file import FlowRunStepResultFile
from eneo.flows.flow_variable_definitions import (
    FLOW_INPUT_ALIAS_PAYLOAD_KEYS,
    FLOW_INPUT_JSON_ALIAS,
    PRIMARY_FLOW_INPUT_KEYS,
)
from eneo.flows.http_transport.step_configs import sends_run_result
from eneo.flows.published_definition import (
    PublishedFlowDefinition,
)
from eneo.flows.published_runtime import (
    FlowRuntimeFlowSource,
    FlowRuntimePublicationIntent,
    FlowRuntimeSettingsSource,
    FlowRuntimeVersionSource,
    PublishedRuntimeInputs,
    load_published_runtime_inputs,
)
from eneo.flows.runtime.live_transcription.admission import resolve_live_transcription
from eneo.flows.step_lineage import build_step_ref_mapping, step_form_field_reads
from eneo.flows.transcription_config import (
    FlowTranscriptionConfig,
    FlowTranscriptionConfigError,
    SpeakerServiceGap,
    parse_transcription_config,
    resolve_speaker_service,
)
from eneo.main.exceptions import BadRequestException, NotFoundException
from eneo.main.models import NOT_PROVIDED, NotProvided

if TYPE_CHECKING:
    from eneo.main.config import Settings
    from eneo.spaces.space import Space

logger = logging.getLogger(__name__)


class _FlowTemplateAssetRepositoryProtocol(Protocol):
    async def get(self, *, asset_id: UUID, tenant_id: UUID) -> FlowTemplateAsset: ...


@dataclass(frozen=True)
class FlowRunContractService:
    flow_service: FlowRuntimeFlowSource
    settings_service: FlowRuntimeSettingsSource
    flow_version_repo: FlowRuntimeVersionSource
    template_asset_repo: _FlowTemplateAssetRepositoryProtocol
    settings: Settings

    async def get_run_contract(
        self,
        *,
        flow_id: UUID,
        space: Space,
        can_inspect: Callable[[Flow], bool] | None = None,
    ) -> FlowRunContractPublic:
        """``space`` is the flow's space the caller was authorized in."""
        runtime_inputs = await load_published_runtime_inputs(
            flow_service=self.flow_service,
            flow_version_repo=self.flow_version_repo,
            settings_source=self.settings_service,
            flow_id=flow_id,
            intent=FlowRuntimePublicationIntent.RUN_CONTRACT,
        )
        published = runtime_inputs.published
        outputs = build_run_output_contract(runtime_inputs.steps)
        inputs = _published_inputs(runtime_inputs.steps, runtime_inputs.definition)

        return FlowRunContractPublic(
            flow_id=published.flow_id,
            published_flow_version=published.published_version,
            uses_flow_input=inputs.uses_flow_input,
            requires_json_input=bool(inputs.json_steps),
            json_input=inputs.json_contract(
                runtime_inputs, self.settings.flow_max_inline_text_bytes
            ),
            json_input_steps=(
                inputs.json_steps
                if inputs.json_steps and can_inspect and can_inspect(published.flow)
                else []
            ),
            tool_step_orders=sorted(
                step.step_order
                for step in runtime_inputs.steps
                if step.input_source == FlowInputSource.TOOL.value
            ),
            text_processing_steps=_text_processing_contracts(runtime_inputs.steps),
            final_output=outputs.final_output if outputs is not None else None,
            deliverables=list(outputs.deliverables) if outputs is not None else [],
            form_fields=inputs.fields,
            steps_requiring_input=_runtime_input_contracts(
                runtime_inputs.input_specs,
                audio_max_duration_seconds=flow_audio_decode_limits(
                    runtime_inputs.limits, self.settings
                ).longest_audio_seconds,
            ),
            runtime_upload_policy=default_runtime_upload_policy_public(),
            steps_requiring_review=_review_step_contracts(runtime_inputs.steps),
            aggregate_max_files=aggregate_runtime_file_limit(
                specs=runtime_inputs.input_specs
            ),
            template_readiness=await self._template_readiness(
                flow=published.flow,
                flow_id=published.flow_id,
                published_version=published.published_version,
                steps=runtime_inputs.steps,
            ),
            transcription=self._transcription(runtime_inputs, space),
            security_classification=_security_classification(space),
        )

    def _transcription(
        self, runtime_inputs: PublishedRuntimeInputs, space: Space
    ) -> FlowTranscriptionContractPublic | None:
        wizard_metadata = runtime_inputs.definition.metadata().wizard
        service_gap = speaker_service_gap_in_space(wizard_metadata, space)
        speaker_labels = speaker_labels_option(
            runtime_inputs.steps,
            wizard_metadata=wizard_metadata,
            service_gap=service_gap,
        )
        audio_step = _audio_input_step(runtime_inputs.steps)
        if speaker_labels is None or audio_step is None:
            return None
        live = resolve_live_transcription(
            wizard_metadata=wizard_metadata,
            space=space,
            step=audio_step,
        )
        return FlowTranscriptionContractPublic(
            live=FlowLiveTranscriptionAvailabilityPublic(
                available=live.available, reason=live.reason
            ),
            speaker_labels=speaker_labels,
            max_speakers=max_speakers_option(
                runtime_inputs.steps,
                wizard_metadata=wizard_metadata,
                speaker_labels=speaker_labels,
                service_gap=service_gap,
            ),
            # Eneo takes the parts of one recording together whatever labels them.
            single_recording=True,
        )

    async def _template_readiness(
        self,
        *,
        flow: Flow,
        flow_id: UUID,
        published_version: int,
        steps: Sequence[RuntimeStep],
    ) -> list[FlowTemplateReadinessPublic]:
        items: list[FlowTemplateReadinessPublic] = []
        for step in steps:
            if step.output_mode != FlowOutputMode.TEMPLATE_FILL.value or not isinstance(
                step.output_config, dict
            ):
                continue
            items.append(
                await self._template_readiness_for_step(
                    flow=flow,
                    flow_id=flow_id,
                    published_version=published_version,
                    step=step,
                )
            )
        return items

    async def _template_readiness_for_step(
        self,
        *,
        flow: Flow,
        flow_id: UUID,
        published_version: int,
        step: RuntimeStep,
    ) -> FlowTemplateReadinessPublic:
        output_config = step.output_config or {}
        asset_id_raw = output_config.get("template_asset_id")
        template_name = _string_or_none(output_config.get("template_name"))
        template_file_id: UUID | None = None
        checksum = _string_or_none(output_config.get("template_checksum"))
        published_checksum = checksum if checksum else None
        asset_id: UUID | None = None
        asset_status = FlowTemplateAssetStatus.UNAVAILABLE
        message_code: str | None = None

        if asset_id_raw is not None:
            asset_id = _uuid_or_none(asset_id_raw)
            if asset_id is not None:
                try:
                    asset = await self.template_asset_repo.get(
                        asset_id=asset_id,
                        tenant_id=flow.tenant_id,
                    )
                    asset_status = FlowTemplateAssetStatus.READY
                    template_name = asset.name
                    template_file_id = asset.file_id
                    checksum = asset.checksum
                except NotFoundException:
                    logger.info(
                        "Published flow template asset is not accessible.",
                        extra={
                            "flow_id": str(flow_id),
                            "step_id": str(step.step_id),
                            "template_asset_id": str(asset_id_raw),
                        },
                    )

        if (
            asset_status is FlowTemplateAssetStatus.READY
            and published_checksum is not None
            and checksum != published_checksum
        ):
            asset_status = FlowTemplateAssetStatus.NEEDS_ACTION
            message_code = FlowApiErrorCode.TYPED_IO_TEMPLATE_CHECKSUM_MISMATCH.value
        if message_code is None and asset_status is not FlowTemplateAssetStatus.READY:
            message_code = FlowApiErrorCode.TEMPLATE_NOT_ACCESSIBLE.value

        return FlowTemplateReadinessPublic(
            step_id=step.step_id,
            template_asset_id=asset_id,
            template_file_id=template_file_id,
            template_name=template_name,
            checksum=checksum,
            published_flow_version=published_version,
            status=asset_status,
            can_edit=False,
            can_download=asset_id is not None,
            message_code=message_code,
        )


def build_run_output_contract(
    steps: Sequence[RuntimeStep],
) -> FlowRunOutputContract | None:
    """What a run of ``steps`` returns: the last step's output, and in step
    order the steps ``deliverable_positions`` chooses. None for no steps."""
    output_type = final_step_output_type([step.output_type for step in steps])
    if output_type is None:
        return None
    final_step = steps[-1]
    output_mode = FlowOutputMode(final_step.output_mode)
    final_output = FlowFinalOutputContractPublic(
        step_id=final_step.step_id,
        step_order=final_step.step_order,
        label=final_step.user_description,
        output_type=output_type,
        output_mode=output_mode,
        delivery=final_output_delivery(
            output_type=output_type, output_mode=output_mode
        ),
        output_contract=final_step.output_contract,
    )
    positions = deliverable_positions(
        [
            StepDeliverableFacts(
                output_type=step.output_type,
                output_mode=step.output_mode,
                marked=step.deliverable is not None,
                sends_run_result=sends_run_result(step.output_mode, step.output_config),
            )
            for step in steps
        ]
    )
    deliverables = tuple(
        _deliverable_contract(steps[position]) for position in positions
    )
    return FlowRunOutputContract(final_output=final_output, deliverables=deliverables)


def _deliverable_contract(step: RuntimeStep) -> FlowRunContractDeliverable:
    label = (
        step.deliverable.label
        if step.deliverable is not None
        else step.user_description
    )
    if step_delivers_artifact(
        output_type=step.output_type, output_mode=step.output_mode
    ):
        return FlowDeliverableContractPublic(
            kind="artifact",
            step_id=step.step_id,
            step_order=step.step_order,
            label=label,
            output_type=FlowOutputType(step.output_type),
            output_mode=FlowOutputMode(step.output_mode),
            delivery=FlowOutputDelivery.ARTIFACT,
        )
    return FlowTextDeliverableContractPublic(
        kind="text",
        step_id=step.step_id,
        step_order=step.step_order,
        label=label,
        output_type=FlowOutputType(step.output_type),
        output_mode=FlowOutputMode(step.output_mode),
        delivery="payload",
    )


def project_run_deliverables(
    *,
    status: FlowRunStatus,
    outputs: FlowRunOutputContract | None,
    result_files: Sequence[FlowRunStepResultFile],
) -> list[FlowRunDeliverable]:
    """The texts and documents a run delivered, each document with the
    document files of its step in ``result_files``, which hold each step's
    current attempt. Only a completed run delivers: any other gives none,
    whatever its version's contract says. A deliverable before the last step
    may have no file; the last step's missing file is ``result``'s error to
    report."""
    if status is not FlowRunStatus.COMPLETED or outputs is None:
        return []
    return [
        FlowRunTextDeliverablePublic(
            kind="text",
            step_id=deliverable.step_id,
            step_order=deliverable.step_order,
            label=deliverable.label,
            output_type=deliverable.output_type,
            delivery="payload",
        )
        if deliverable.kind == "text"
        else FlowRunDeliverablePublic(
            kind="artifact",
            step_id=deliverable.step_id,
            step_order=deliverable.step_order,
            label=deliverable.label,
            output_type=deliverable.output_type,
            files=[
                result_file
                for result_file in result_files
                if result_file.step_id == deliverable.step_id
                and result_file.source == "declared_artifact"
            ],
        )
        for deliverable in outputs.deliverables
    ]


def current_attempt_result_file_records(
    result_files: Sequence[Mapping[str, object]],
    step_results: Sequence[Mapping[str, object]],
) -> list[Mapping[str, object]]:
    """The result file records of each step's current attempt, as a run's
    detail reads them, from evidence that holds every attempt's files. A step
    result without a current attempt keeps none."""
    current = {
        str(step_result.get("id")): step_result.get("current_attempt_no")
        for step_result in step_results
    }
    return [
        record
        for record in result_files
        if record.get("attempt_no") is not None
        and current.get(str(record.get("step_result_id"))) == record.get("attempt_no")
    ]


def speaker_service_gap_in_space(
    wizard_metadata: FlowPersistedJsonObject | None, space: Space
) -> SpeakerServiceGap | None:
    """Why no connected service would label this flow's speakers in ``space``,
    whatever the flow's own labels default: a run may switch labels on. None
    when one would. A flow that transcribes nothing, or whose transcription
    choice is unreadable, never asks its space and reads as having chosen no
    service."""
    config = _transcription_choice(wizard_metadata)
    if config is None:
        return SpeakerServiceGap.NOT_CHOSEN
    return resolve_speaker_service(config, space).gap


async def speaker_service_gap(
    wizard_metadata: FlowPersistedJsonObject | None,
    *,
    load_space: Callable[[], Awaitable[Space]],
) -> SpeakerServiceGap | None:
    """``speaker_service_gap_in_space`` for a caller that has not loaded the
    space: it is read only when the flow chose a speaker service, the one case
    the answer depends on it."""
    config = _transcription_choice(wizard_metadata)
    if config is None or config.speaker_service_id is None:
        return SpeakerServiceGap.NOT_CHOSEN
    return resolve_speaker_service(config, await load_space()).gap


async def speakers_identifiable(
    wizard_metadata: FlowPersistedJsonObject | None,
    *,
    load_space: Callable[[], Awaitable[Space]],
) -> bool:
    """Whether a connected service would label this flow's speakers
    (``speaker_service_gap``)."""
    return await speaker_service_gap(wizard_metadata, load_space=load_space) is None


def _transcription_choice(
    wizard_metadata: FlowPersistedJsonObject | None,
) -> FlowTranscriptionConfig | None:
    """The flow's transcription choice; None when it transcribes nothing or
    the choice is unreadable."""
    try:
        config = parse_transcription_config({"wizard": wizard_metadata})
    except FlowTranscriptionConfigError:
        return None
    return config if config.enabled else None


def speaker_labels_option(
    steps: Sequence[RuntimeStep],
    *,
    wizard_metadata: FlowPersistedJsonObject | None,
    service_gap: SpeakerServiceGap | None,
) -> FlowSpeakerLabelsOptionPublic | None:
    """The speaker-label choice a run gets; None when the flow transcribes no audio.

    Only the service the flow chose labels speakers, so without it
    (``service_gap``) there is nothing to choose and a run transcribes without
    labels; a step that maps speakers to names needs the labels whatever the
    flow chose.

    A chosen service the space may no longer use is reported whenever the flow
    asks for labels: a step requires them, or the flow's own setting is on. A
    flow that chose none is reported only when a step requires the labels.
    Publishing refuses that state, so only a version published before that
    rule reaches it. Otherwise a flow without a choice simply transcribes, and
    there is nothing to tell anyone.
    """
    if _audio_input_step(steps) is None:
        return None
    try:
        config = parse_transcription_config({"wizard": wizard_metadata})
    except FlowTranscriptionConfigError:
        return None
    if not config.enabled:
        return None
    required = steps_require_speaker_labels(steps)
    identifiable = service_gap is None
    reported = required or (
        config.diarization and service_gap is SpeakerServiceGap.PICKED_UNAVAILABLE
    )
    return FlowSpeakerLabelsOptionPublic(
        selectable=identifiable and not required,
        required=required,
        default=config.diarization and identifiable,
        unavailable_reason=service_gap if reported else None,
    )


def max_speakers_option(
    steps: Sequence[RuntimeStep],
    *,
    wizard_metadata: FlowPersistedJsonObject | None,
    speaker_labels: FlowSpeakerLabelsOptionPublic | None,
    service_gap: SpeakerServiceGap | None,
) -> FlowMaxSpeakersOptionPublic | None:
    """Whether a run may bound the speaker count: whenever a connected service
    labels speakers for the flow, whether the run chooses the labels or a
    speaker-mapping step requires them."""
    if speaker_labels is None or service_gap is not None:
        return None
    mapping_config = _speaker_mapping_config(steps)
    return FlowMaxSpeakersOptionPublic(
        form_field=speaker_mapping_speaker_count_field(mapping_config),
        participants_field=speaker_mapping_participants_field(mapping_config),
        default=_flow_max_speakers(wizard_metadata),
    )


def settle_max_speakers(
    choice: int | None | NotProvided,
    *,
    steps: Sequence[RuntimeStep],
    wizard_metadata: FlowPersistedJsonObject | None,
    speaker_labels: bool | None,
    service_gap: SpeakerServiceGap | None,
    form_input: FlowPersistedJsonObject | None,
) -> int | None | NotProvided:
    """The run's upper bound on speakers, settled once at admission.

    The run's own choice wins, null meaning automatic; else the value of the
    form's speaker-count field; else the flow's default; else automatic
    (None). NOT_PROVIDED when the run labels no speakers. Never derived from
    the participant names: a bound below the real count would merge unlisted
    voices into one person.
    """
    option = speaker_labels_option(
        steps,
        wizard_metadata=wizard_metadata,
        service_gap=service_gap,
    )
    labels = (
        option is not None
        and service_gap is None
        and (
            option.required
            or (option.default if speaker_labels is None else speaker_labels)
        )
    )
    if not labels:
        if isinstance(choice, int):
            raise FlowValidationException(
                "This run labels no speakers, so it cannot bound their count. "
                "Read transcription.max_speakers in the run contract.",
                code=FlowApiErrorCode.RUN_MAX_SPEAKERS_NOT_AVAILABLE,
            )
        return NOT_PROVIDED
    if not isinstance(choice, NotProvided):
        return choice
    field = speaker_mapping_speaker_count_field(_speaker_mapping_config(steps))
    value = (form_input or {}).get(field) if field is not None else None
    if value is None:
        return _flow_max_speakers(wizard_metadata)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise BadRequestException(
            f"Field '{field}' must be a whole number of at least 1.",
            code=FlowApiErrorCode.INPUT_INVALID_NUMBER.value,
            context={"field_name": field, "field_type": "number"},
        )
    return value


def _flow_max_speakers(wizard_metadata: FlowPersistedJsonObject | None) -> int | None:
    """The flow's default bound; malformed metadata is the validators' concern."""
    try:
        return parse_transcription_config({"wizard": wizard_metadata}).max_speakers
    except FlowTranscriptionConfigError:
        return None


def _speaker_mapping_config(steps: Sequence[RuntimeStep]) -> object:
    """The first speaker-mapping step's output config, if any."""
    for step in sorted(steps, key=lambda item: item.step_order):
        if step.output_mode == FlowOutputMode.SPEAKER_MAPPING.value:
            return step.output_config
    return None


def _audio_input_step(steps: Sequence[RuntimeStep]) -> RuntimeStep | None:
    for step in sorted(steps, key=lambda item: item.step_order):
        runtime_input = build_runtime_input_config(step.input_config)
        if (
            runtime_input.enabled
            and runtime_input.input_format is FlowRuntimeInputFormat.AUDIO
        ):
            return step
    return None


def _security_classification(space: Space) -> FlowSecurityClassificationPublic | None:
    # The space settings' rule: a classification shows only while the
    # organization has security classifications turned on.
    classification = space.security_classification
    if classification is None or not classification.security_enabled:
        return None
    return FlowSecurityClassificationPublic(
        name=classification.name,
        description=classification.description,
        security_level=classification.security_level,
    )


@dataclass(frozen=True, slots=True)
class _PublishedInputs:
    uses_flow_input: bool
    fields: list[FormFieldPublic]
    json_steps: list[FlowJsonInputStepPublic]
    required_keys: set[str]

    def json_contract(
        self, runtime: PublishedRuntimeInputs, inline_limit: int
    ) -> FlowJsonInputPublic | None:
        if not self.json_steps or self.fields or runtime.input_specs:
            return None
        # Do not offer a partial form if another step needs API input such
        # as file IDs or a transcript.
        if not self.required_keys.issubset({"json", "structured", "text"}):
            return None
        # Older definitions can declare files without a runtime upload spec.
        if any(
            step.input_source == FlowInputSource.FLOW_INPUT
            and step.input_type in FILE_INPUT_TYPES
            for step in runtime.steps
        ):
            return None

        # The alias accepts either key. Reuse an explicit key across all steps,
        # defaulting to json only when no step names a key.
        keys: list[FlowJsonInputKey] = []
        if "json" in self.required_keys or "structured" not in self.required_keys:
            keys.append("json")
        if "structured" in self.required_keys:
            keys.append("structured")
        requires_text = "text" in self.required_keys
        # Reserve exactly the bytes admission adds to a nonempty payload.
        minimum: FlowPersistedJsonObject = {key: [] for key in keys}
        if requires_text:
            minimum["text"] = "x"
        envelope = build_initial_run_input_envelope(
            normalized_inline_payload=minimum,
            flow_version=runtime.published.published_version,
        )
        remaining = inline_limit - inline_payload_size(envelope)
        if remaining < 0:
            return None
        return FlowJsonInputPublic(
            keys=keys,
            requires_text=requires_text,
            max_bytes=inline_payload_size(minimum) + remaining,
        )


def _published_inputs(
    steps: Sequence[RuntimeStep], definition: PublishedFlowDefinition
) -> _PublishedInputs:
    """Whole-input reads accept text and do not imply a specific field or JSON requirement."""
    fields = _published_form_fields(definition)
    by_name = {field.name: field for field in fields}
    json_keys = FLOW_INPUT_ALIAS_PAYLOAD_KEYS[FLOW_INPUT_JSON_ALIAS]
    json_steps: list[FlowJsonInputStepPublic] = []
    required_keys: set[str] = set()
    uses_input = False
    field_names = PRIMARY_FLOW_INPUT_KEYS | by_name.keys()
    step_refs = build_step_ref_mapping(steps)
    for step in sorted(steps, key=lambda step: step.step_order):
        reads = step_form_field_reads(
            input_source=step.input_source,
            step_order=step.step_order,
            input_bindings=step.input_bindings,
            prompt_template=(
                _string_or_none((step.assistant_snapshot or {}).get("instructions"))
                if step.may_call_completion_provider
                else None
            ),
            output_mode=step.output_mode,
            input_config=step.input_config,
            output_config=step.output_config,
            step_ref_mapping=step_refs,
            form_field_names=field_names,
        )
        if not reads:
            continue
        uses_input = True
        direct = {read.field for read in reads if not read.whole_input}
        requests = {
            read.field for read in reads if read.in_request and not read.whole_input
        }
        # Only the JSON alias leaves the choice of key to the caller.
        required_keys.update(
            read.field
            for read in reads
            if not read.whole_input and not (read.via_alias and read.field in json_keys)
        )
        if direct.intersection(json_keys):
            json_steps.append(
                FlowJsonInputStepPublic(
                    step_id=step.step_id,
                    step_order=step.step_order,
                    in_request=bool(requests.intersection(json_keys)),
                )
            )
        for name in direct.intersection(by_name):
            by_name[name].used_by_steps.append(step.step_order)
            if name in requests:
                by_name[name].request_steps.append(step.step_order)
    return _PublishedInputs(uses_input, fields, json_steps, required_keys)


def _published_form_fields(
    published_definition: PublishedFlowDefinition,
) -> list[FormFieldPublic]:
    form_schema = published_definition.metadata().form_schema
    if form_schema is None:
        return []
    shown = sorted(
        enumerate(form_schema.fields),
        key=lambda item: form_field_display_position(item[1].order, item[0]),
    )
    # `order` is published as the display position, so a client that sorts by it
    # again shows the same sequence.
    return [
        FormFieldPublic(
            name=field.name,
            type=field.type,
            role=field.role,
            label=field.label,
            required=field.required,
            options=field.options,
            order=position,
        )
        for position, (_, field) in enumerate(shown, start=1)
    ]


def _runtime_input_contracts(
    specs: Mapping[UUID, RuntimeStepInputSpec],
    *,
    audio_max_duration_seconds: int,
) -> list[FlowRuntimeInputContractPublic]:
    return [
        _runtime_input_contract(spec, audio_max_duration_seconds)
        for spec in sorted(
            specs.values(),
            key=lambda item: (item.step.step_order, str(item.step.step_id)),
        )
    ]


def _runtime_input_contract(
    spec: RuntimeStepInputSpec, audio_max_duration_seconds: int
) -> FlowRuntimeInputContractPublic:
    audio = spec.runtime_input.input_format is FlowRuntimeInputFormat.AUDIO
    # One limit per file and for a recording's parts together: the decoder
    # refuses longer audio either way.
    longest = audio_max_duration_seconds if audio else None
    return FlowRuntimeInputContractPublic(
        step_id=spec.step.step_id,
        step_order=spec.step.step_order,
        label=spec.runtime_input.label,
        description=spec.runtime_input.description,
        required=spec.runtime_input.required,
        input_format=spec.runtime_input.input_format,
        max_files=spec.max_files,
        max_file_size_bytes=spec.max_file_size_bytes,
        max_duration_seconds=longest,
        max_recording_seconds=longest,
        # Parts that spread the recording over every file slot.
        recording_part_seconds=(
            -(-longest // spec.max_files) if longest and spec.max_files else longest
        ),
        accepted_mimetypes=spec.accepted_mimetypes,
    )


def _text_processing_contracts(
    steps: Sequence[RuntimeStep],
) -> list[FlowTextProcessingStepPublic]:
    result: list[FlowTextProcessingStepPublic] = []
    for step in sorted(steps, key=lambda item: item.step_order):
        processing = text_processing_config(step.input_config)
        if processing is None:
            continue
        array_key = single_mapped_array_key(step.output_contract)
        if array_key is None or step.output_contract is None:
            raise ValueError(
                "Published section processing step lacks an array contract."
            )
        result.append(
            FlowTextProcessingStepPublic(
                step_id=step.step_id,
                step_order=step.step_order,
                mode=processing.mode,
                output_array_key=array_key,
                item_schema=step.output_contract["properties"][array_key]["items"],
            )
        )
    return result


def _review_step_contracts(
    steps: Sequence[RuntimeStep],
) -> list[FlowReviewStepContractPublic]:
    return [
        FlowReviewStepContractPublic(
            step_id=step.step_id,
            step_order=step.step_order,
            label=step.user_description,
            review_mode=step.review_policy.mode,
            output_type=FlowOutputType(step.output_type),
            expires_after_seconds=(
                step.review_policy.expires_after_seconds
                if step.review_policy.expires_after_seconds is not None
                else FLOW_REVIEW_EXPIRY_DEFAULT_SECONDS
            ),
            output_contract=step.output_contract,
        )
        for step in steps
        if step.review_policy is not None
    ]


def _uuid_or_none(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            return None
    return None


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None
