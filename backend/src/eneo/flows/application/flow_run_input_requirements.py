"""Run form requirements derived from the same reads at publish and admission."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from eneo.flows.domain.flow import FlowPersistedJsonObject
from eneo.flows.domain.flow_step_validation import FlowStepValidationView
from eneo.flows.domain.runtime import RuntimeStep
from eneo.flows.domain.runtime_input import build_runtime_input_config
from eneo.flows.domain.step_kinds import FILE_INPUT_TYPES
from eneo.flows.enums import FlowInputSource
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_api_exceptions import FlowBadRequestException
from eneo.flows.flow_run_input_envelope import FLOW_INPUT_TRANSCRIPTION_KEY
from eneo.flows.flow_variable_definitions import (
    FLOW_INPUT_ALIAS_PAYLOAD_KEYS,
    FLOW_INPUT_JSON_ALIAS,
    PRIMARY_FLOW_INPUT_KEYS,
    flow_input_alias_source,
    variable_path_segments,
)
from eneo.flows.http_transport.step_configs import step_calls_completion_model
from eneo.flows.step_lineage import (
    FormFieldRead,
    build_step_ref_mapping,
    step_form_field_reads,
)
from eneo.flows.variable_resolver import FlowVariableResolver
from eneo.main.exceptions import TypedIOValidationException

if TYPE_CHECKING:
    from eneo.flows.flow_metadata import FlowFormSchema
    from eneo.flows.published_definition import PublishedFlowDefinition

JSON_KEYS = FLOW_INPUT_ALIAS_PAYLOAD_KEYS[FLOW_INPUT_JSON_ALIAS]
_INLINE_KEYS = {"text", *JSON_KEYS}


@dataclass(frozen=True, slots=True)
class RunInputRequirements:
    reads: dict[int, tuple[FormFieldRead, ...]]
    required_keys: set[str]
    json_alias: bool
    field_names: set[str]
    has_upload: bool
    unsupported_step: int | None
    json_paths: tuple[tuple[str, str], ...]

    @property
    def mixed(self) -> bool:
        return (bool(self.field_names) or self.has_upload) and (
            self.json_alias or bool(self.required_keys)
        )

    def checks_json_references(self, definition: PublishedFlowDefinition) -> bool:
        # v1 checked only combinations with form fields or uploads.
        return (
            bool(self.json_paths)
            and self.unsupported_step is None
            and definition.mixed_input_version() >= (1 if self.mixed else 2)
        )


def _nested_json_path(read: FormFieldRead) -> tuple[str, str] | None:
    """Return the source and path below it. An alias chooses its key at run time."""
    if not read.json_expression:
        return None
    parts = variable_path_segments(read.json_expression)
    if not read.via_alias:
        # Drop the flow.input or flow_input prefix, leaving the payload key.
        parts = parts[2:] if parts[0] == "flow" else parts[1:]
    return (parts[0], ".".join(parts[1:])) if len(parts) > 1 else None


def analyze_run_inputs(
    steps: Sequence[RuntimeStep | FlowStepValidationView],
    *,
    field_names: set[str],
    step_refs: dict[str, int],
) -> RunInputRequirements:
    """Only direct reads introduce inline requirements. Form fields keep
    their declared optionality and an alias does not require both JSON keys."""
    reads: dict[int, tuple[FormFieldRead, ...]] = {}
    required: set[str] = set()
    json_paths: dict[tuple[str, str], None] = {}
    json_alias = False
    has_upload = False
    has_transcript = False
    unsupported = None
    names = PRIMARY_FLOW_INPUT_KEYS | field_names
    for step in sorted(steps, key=lambda step: step.step_order):
        upload = build_runtime_input_config(step.input_config)
        has_upload |= upload.enabled
        if (
            step.input_source == FlowInputSource.FLOW_INPUT
            and step.input_type in FILE_INPUT_TYPES
            and not upload.enabled
        ):
            unsupported = unsupported or step.step_order
        instructions = (
            (step.assistant_snapshot or {}).get("instructions")
            if isinstance(step, RuntimeStep)
            else step.prompt_template
        )
        reads[step.step_order] = step_form_field_reads(
            input_source=step.input_source,
            step_order=step.step_order,
            input_bindings=step.input_bindings,
            prompt_template=(
                instructions
                if isinstance(instructions, str)
                and step_calls_completion_model(step.output_mode, step.output_config)
                else None
            ),
            output_mode=step.output_mode,
            input_config=step.input_config,
            output_config=step.output_config,
            step_ref_mapping=step_refs,
            form_field_names=names,
        )
        for read in reads[step.step_order]:
            if read.whole_input or read.field in field_names:
                continue
            if has_transcript and read.field == FLOW_INPUT_TRANSCRIPTION_KEY:
                continue
            if path := _nested_json_path(read):
                json_paths[path] = None
            if read.via_alias and read.field in JSON_KEYS:
                json_alias = True
            elif read.field in _INLINE_KEYS:
                required.add(read.field)
            else:
                unsupported = unsupported or step.step_order
        # A required audio upload supplies the transcript to later steps.
        if upload.enabled and upload.required and upload.input_format == "audio":
            has_transcript = True
    return RunInputRequirements(
        reads=reads,
        required_keys=required,
        json_alias=json_alias,
        field_names=field_names,
        has_upload=has_upload,
        unsupported_step=unsupported,
        json_paths=tuple(json_paths),
    )


def published_run_inputs(
    steps: Sequence[RuntimeStep], *, form_schema: FlowFormSchema | None
) -> RunInputRequirements:
    field_names: set[str] = (
        {field.name for field in form_schema.fields} if form_schema else set()
    )
    return analyze_run_inputs(
        steps, field_names=field_names, step_refs=build_step_ref_mapping(steps)
    )


def validate_run_inputs(
    requirements: RunInputRequirements,
    definition: PublishedFlowDefinition,
    payload: FlowPersistedJsonObject | None,
    *,
    json_only: bool = False,
) -> None:
    check_paths = requirements.checks_json_references(definition)
    if json_only and not check_paths:
        raise FlowBadRequestException(
            "The run contract does not offer a JSON reference check.",
            code=FlowApiErrorCode.TYPED_IO_VALIDATION_FAILED,
        )
    if not requirements.mixed and not check_paths:
        return

    values = payload or {}
    if requirements.mixed:
        required = requirements.required_keys
        if json_only:
            required = required.intersection(JSON_KEYS)
        needs_alias = requirements.json_alias
    else:
        # Without a form or upload, an API client can bind scalars, send
        # extra keys or omit text. Only a nested read requires a container.
        required = {source for source, _ in requirements.json_paths}
        needs_alias = FLOW_INPUT_JSON_ALIAS in required
        required.discard(FLOW_INPUT_JSON_ALIAS)

    _validate_required_fields(required, values)
    alias_key = _require_json_alias(values) if needs_alias else None
    if requirements.mixed:
        # Do not silently forward extra API arguments to whole-input consumers.
        allowed = set(required) if json_only else requirements.field_names | required
        if requirements.json_alias:
            allowed.update(JSON_KEYS)
        if values.keys() - allowed:
            raise FlowBadRequestException(
                "Supply only the input fields declared by this flow.",
                code=FlowApiErrorCode.TYPED_IO_VALIDATION_FAILED,
            )

    # Mixed snapshots already checked every nested read at start, even if a
    # different input prevents the run form from offering a separate check.
    if requirements.json_paths:
        _validate_json_paths(requirements, values, alias_key)


def _validate_required_fields(
    required: set[str], values: FlowPersistedJsonObject
) -> None:
    for key in sorted(required):
        value = values.get(key)
        if value is None:
            raise FlowBadRequestException(
                f"Missing required input field '{key}'.",
                code=FlowApiErrorCode.INPUT_REQUIRED_FIELD_MISSING,
                context={"field_name": key},
            )
        if key == "text" and isinstance(value, str):
            if value.strip():
                continue
            raise FlowBadRequestException(
                "Field 'text' cannot be empty.",
                code=FlowApiErrorCode.INPUT_REQUIRED_FIELD_EMPTY,
                context={"field_name": key},
            )
        if key in JSON_KEYS and isinstance(value, (dict, list)):
            continue
        raise FlowBadRequestException(
            f"Invalid input type for '{key}'.",
            code=FlowApiErrorCode.INPUT_TYPE_MISMATCH,
            context={"field_name": key},
        )


def _require_json_alias(values: FlowPersistedJsonObject) -> str:
    alias_source = flow_input_alias_source(FLOW_INPUT_JSON_ALIAS, values)
    if alias_source is None:
        present = next((key for key in JSON_KEYS if values.get(key) is not None), None)
        raise FlowBadRequestException(
            "Supply a JSON object or array in 'json' or 'structured'.",
            code=FlowApiErrorCode.INPUT_TYPE_MISMATCH
            if present
            else FlowApiErrorCode.INPUT_REQUIRED_FIELD_MISSING,
            context={"field_name": present or "json"},
        )
    return alias_source[0]


def _validate_json_paths(
    requirements: RunInputRequirements,
    values: FlowPersistedJsonObject,
    alias_key: str | None,
) -> None:
    # Deduplicate after choosing the alias source. Explicit and aliased
    # reads may name the same path or two distinct payload keys.
    resolver = FlowVariableResolver()
    checked: set[tuple[str, str]] = set()
    for source, path in requirements.json_paths:
        field_name = alias_key if source == FLOW_INPUT_JSON_ALIAS else source
        assert field_name is not None
        if (field_name, path) in checked:
            continue
        checked.add((field_name, path))
        try:
            resolver.resolve_path(values, f"{field_name}.{path}", suggest_keys=False)
        except TypedIOValidationException:
            raise FlowBadRequestException(
                "The JSON input is missing a value required by the flow.",
                code=FlowApiErrorCode.INPUT_REQUIRED_FIELD_MISSING,
                context={"field_name": field_name},
            ) from None
