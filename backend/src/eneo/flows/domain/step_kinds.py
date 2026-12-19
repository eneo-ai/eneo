"""The kinds of step an author adds to a flow, and the configuration each
starts with at its place.

A kind is a starting configuration, not a stored property: a saved step has
only its configuration, and the step rules judge that. A kind's
configuration depends on its place: a step that reads the run's input does so
only as step 1, and a later one reads the step before it with a type that step
can give. Whether a kind may stand at a place is never decided here; the save's
own rules decide it (see ``flows.application.flow_step_kinds``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from eneo.flows.domain.contract_from_example import contract_from_example
from eneo.flows.domain.flow import FlowPersistedJsonObject, FlowStep
from eneo.flows.domain.long_material import LONG_MATERIAL_KEY, LongMaterialConfig
from eneo.flows.enums import (
    FlowInputSource,
    FlowInputType,
    FlowOutputMode,
    FlowOutputType,
)
from eneo.flows.flow_capability_manifest import is_chain_compatible
from eneo.flows.flow_review_policy import (
    FlowStepReviewPolicy,
    dump_flow_step_review_policy,
)
from eneo.flows.http_transport.authored_config import HTTP_CONFIG_KEYS
from eneo.main.exceptions import BadRequestException


class FlowStepKind(StrEnum):
    """What a new step does, as the editor's add dialog offers it."""

    AI = "ai"
    STRUCTURED = "structured"
    COMPOSE = "compose"
    DOCUMENT = "document"
    TEMPLATE = "template"
    TRANSCRIBE = "transcribe"
    SPEAKERS = "speakers"
    REVIEW = "review"
    FETCH_HTTP = "fetch_http"
    TOOL = "tool"
    SEND_HTTP = "send_http"
    SEND_RUN_RESULT = "send_run_result"


# The input types whose content is uploaded files; only step 1 reads them.
FILE_INPUT_TYPES: Final = frozenset(
    {FlowInputType.DOCUMENT, FlowInputType.FILE, FlowInputType.AUDIO}
)


# What each kind does, in one line.
STEP_KIND_DESCRIPTIONS: Final[Mapping[FlowStepKind, str]] = {
    FlowStepKind.AI: "a model writes text",
    FlowStepKind.STRUCTURED: "a model writes JSON",
    FlowStepKind.COMPOSE: "text from form answers, nested JSON paths or earlier results without AI",
    FlowStepKind.DOCUMENT: (
        "text rendered as a Word document; `pdf` is the other output type it takes"
    ),
    FlowStepKind.TEMPLATE: "a Word template filled in",
    FlowStepKind.TRANSCRIBE: "an uploaded recording transcribed",
    FlowStepKind.SPEAKERS: (
        "the speakers of the transcript before it named, confirmed by a person"
    ),
    FlowStepKind.REVIEW: ("a person reviews and may edit what the step before it gave"),
    FlowStepKind.FETCH_HTTP: "text fetched with an HTTP GET",
    FlowStepKind.TOOL: "an MCP tool's answer",
    FlowStepKind.SEND_HTTP: "the result sent with an HTTP POST",
    FlowStepKind.SEND_RUN_RESULT: (
        "the finished run's result sent with an HTTP POST once the run has "
        "completed; only last, after a step"
    ),
}


class StepKindUpload(BaseModel):
    """A step's upload, in the words of its saved input_config.runtime_input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_format: Literal["document", "file"] = Field(
        description="document: a text document read as text; file: any file."
    )
    max_files: StrictInt | None = Field(
        default=None,
        gt=0,
        description="Upper limit on files in this field, not a required count. Run policy can lower it.",
    )
    required: bool = Field(
        default=True,
        description=(
            "false when the run may go without it (a text field of the run "
            "form then carries the material)."
        ),
    )
    enabled: Literal[True] = Field(
        default=True,
        description="Always true: an upload that is given is on.",
    )

    @field_validator("enabled", mode="before")
    @classmethod
    def _on_when_given(cls, value: object) -> object:
        # A saved upload has enabled true, so true is taken and says nothing
        # more. A step without an upload is one that is given no upload.
        if value is not True:
            raise ValueError(
                "An upload that is given is on, so enabled takes only true: "
                "leave upload out for a step without an upload."
            )
        return value


class StepKindValues(BaseModel):
    """What a new step of a kind needs. Each kind takes only its own values;
    a value it does not use is refused, never ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    instruction: str | None = Field(
        default=None, description="What the step's model is told to do."
    )
    example: str | dict[str, Any] | None = Field(
        default=None,
        description=(
            "The complete result as an object, not one row of a list. "
            "Keys become required fields typed by their example values."
        ),
    )
    output_contract: dict[str, Any] | None = Field(
        default=None,
        description=(
            "JSON Schema instead of example. Declare the root type as object or array, "
            "never null. Use an array directly for a list. "
            "The required list controls field presence. Include null in the type "
            "of each nullable field, even a required field, "
            'e.g. {"type":["string","null"]}.'
        ),
    )
    input_bindings: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Omit for the run input at step 1 or the full previous result, including JSON nulls. "
            "For selected fields use the update_step binding shape. A compose step's "
            "question can read {{ flow_input.json.rows.0.count }} directly as text. "
            "Nulls render as blanks."
        ),
    )
    review: FlowStepReviewPolicy | None = Field(
        default=None,
        description="A person reviews the step's result before the run goes on.",
    )
    upload: StepKindUpload | None = Field(
        default=None,
        description=(
            "For ai and structured, first step only. Omit input_bindings to read "
            "the upload automatically. Compose accepts document uploads at any "
            "position. Only compose can use {{ step_input.document_text }} in "
            "input_bindings.question to omit source headers."
        ),
    )
    long_material: LongMaterialConfig | None = Field(
        default=None,
        description=(
            "How the step reads input larger than its model's window, as "
            "input_config.long_material is saved."
        ),
    )
    format: Literal["docx", "pdf"] | None = Field(
        default=None,
        description="The file the document step gives; docx when left out.",
    )
    template_asset_id: UUID | None = Field(
        default=None,
        description=(
            "A Word template the flow has (word_templates in read_flow); left "
            "out, the flow's only template is used, and when it has none the "
            "person uploads one in the step."
        ),
    )
    bindings: dict[str, str] | None = Field(
        default=None,
        description="Per field of the template, the one reference it reads.",
    )
    participants_field: str | None = Field(
        default=None,
        description=(
            "A run form field (list, multiselect or text) naming who took part."
        ),
    )
    speaker_count_field: str | None = Field(
        default=None,
        description="A run form number field with how many speak.",
    )
    infer_names: bool | None = Field(
        default=None,
        description="Let the model propose names and roles from the conversation.",
    )
    url: str = Field(default="", description="The HTTPS address.")
    http: dict[str, Any] | None = Field(
        default=None,
        description=(
            "The rest of the request besides url: auth (its mode, with the "
            "credential left out), timeout_seconds, body, custom_headers, "
            "response_format."
        ),
    )
    tool: dict[str, Any] | None = Field(
        default=None,
        description="The tool: mcp_server_id, tool_id and arguments.",
    )

    @field_validator("output_contract")
    @classmethod
    def _structured_result_root(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        # Only the new explicit creation path requires a declared shape.
        # The editor still validates the whole schema before saving.
        if value is not None:
            root = value.get("type")
            types = cast(list[object], root) if isinstance(root, list) else [root]
            if not types or any(t not in ("array", "object") for t in types):
                raise ValueError(
                    "Declare the output_contract root type as object or array."
                )
        return value

    @field_validator("review", mode="before")
    @classmethod
    def _review_with_the_default_mode(cls, value: object) -> object:
        """A review asked for without a mode ({}, true or {"enabled": true})
        is the review a review step has. The saved step's own policy is left
        as strict as it is: this is the kinds' reading of the value. Anything
        else that names no mode is told the shape, never what was sent."""
        if value is None or isinstance(value, FlowStepReviewPolicy):
            return value
        if value is True or value in ({}, {"enabled": True}):
            return {"mode": "edit"}
        if isinstance(value, Mapping) and "mode" in value:
            return cast(object, value)
        raise ValueError(
            'review takes an object with a mode: {"mode": "edit"} lets the '
            'reviewer edit the result, {"mode": "view"} only approve it. '
            "Left out, an ai or structured step has no review."
        )


_CONTRACT_CHOICES: Final = ("example", "output_contract")

# The values each kind takes, those it cannot do without first.
STEP_KIND_VALUES: Final[Mapping[FlowStepKind, tuple[str, ...]]] = {
    FlowStepKind.AI: (
        "instruction",
        "input_bindings",
        "review",
        "upload",
        "long_material",
    ),
    FlowStepKind.STRUCTURED: (
        "instruction",
        *_CONTRACT_CHOICES,
        "input_bindings",
        "review",
        "upload",
        "long_material",
    ),
    FlowStepKind.COMPOSE: ("input_bindings", "upload"),
    FlowStepKind.DOCUMENT: ("input_bindings", "format"),
    FlowStepKind.TEMPLATE: ("template_asset_id", "bindings"),
    FlowStepKind.TRANSCRIBE: (),
    FlowStepKind.SPEAKERS: (
        "participants_field",
        "speaker_count_field",
        "infer_names",
    ),
    FlowStepKind.REVIEW: ("review",),
    FlowStepKind.FETCH_HTTP: ("url", "http"),
    FlowStepKind.TOOL: ("tool",),
    FlowStepKind.SEND_HTTP: ("url", "http", "instruction"),
    FlowStepKind.SEND_RUN_RESULT: ("url",),
}
STEP_KIND_REQUIRED_VALUES: Final[Mapping[FlowStepKind, tuple[str, ...]]] = {
    FlowStepKind.AI: ("instruction",),
    FlowStepKind.STRUCTURED: ("instruction",),
    FlowStepKind.FETCH_HTTP: ("url",),
    FlowStepKind.TOOL: ("tool",),
    FlowStepKind.SEND_HTTP: ("url",),
    FlowStepKind.SEND_RUN_RESULT: ("url",),
}

# What http takes: the request besides its address, which is the value url.
_HTTP_VALUE_KEYS: Final = HTTP_CONFIG_KEYS - {"url"}


def step_kind_value_names(
    kind: FlowStepKind,
) -> tuple[list[str], list[str], list[str]]:
    """Required values, alternatives (exactly one), and optional values."""
    needs: list[str] = list(STEP_KIND_REQUIRED_VALUES.get(kind, ()))
    choices: list[str] = (
        list(_CONTRACT_CHOICES) if kind is FlowStepKind.STRUCTURED else []
    )
    optional = [name for name in STEP_KIND_VALUES[kind] if name not in needs + choices]
    return needs, choices, optional


def step_kind_takes(kind: FlowStepKind) -> str:
    """The sentence a refusal of ``kind``'s values starts with."""
    takes = STEP_KIND_VALUES[kind]
    return f"A {kind.value} step takes " + (
        ", ".join(takes) + "." if takes else "no values."
    )


def check_step_kind_values(kind: FlowStepKind, values: StepKindValues) -> None:
    """Refuse values ``kind`` does not use and values it cannot do without."""

    if (
        kind is FlowStepKind.COMPOSE
        and values.upload is not None
        and values.upload.input_format != "document"
    ):
        raise BadRequestException(
            "A compose step accepts only documents. Set upload.input_format to 'document'.",
            code="flow_step_kind_values_invalid",
        )

    takes = STEP_KIND_VALUES[kind]
    unused = sorted(
        name
        for name in values.model_fields_set
        if name not in takes and getattr(values, name) is not None
    )
    needs, choices, _ = step_kind_value_names(kind)
    missing = [name for name in needs if getattr(values, name) in (None, "")]
    invalid_choice = (
        bool(choices)
        and sum(getattr(values, name) is not None for name in choices) != 1
    )
    stray = sorted(set(values.http or {}) - _HTTP_VALUE_KEYS) if "http" in takes else []
    if not unused and not missing and not invalid_choice and not stray:
        return
    message = step_kind_takes(kind)
    if unused:
        message += f" It does not use {', '.join(unused)}: leave it out."
    if missing:
        message += f" It needs {', '.join(missing)}."
    if invalid_choice:
        message += f" Give exactly one of {', '.join(choices)}."
    if stray:
        message += (
            f" http takes {', '.join(sorted(_HTTP_VALUE_KEYS))}, not {', '.join(stray)}"
            " (the address is the value url)."
        )
    raise BadRequestException(message, code="flow_step_kind_values_invalid")


def step_kind_configuration(
    kind: FlowStepKind,
    *,
    previous_output_type: FlowOutputType | None,
    values: StepKindValues = StepKindValues(),
) -> dict[str, object]:
    """The configuration a step of ``kind`` starts with, after a step that
    gives ``previous_output_type`` (None at step 1), with the ``values`` the
    kind takes laid on it. Every configuration column is named, so the same
    configuration replaces a saved step's. An ``example`` that gives no
    contract raises ``ExampleProblemError``."""

    configuration = _kind_configuration(
        kind, previous_output_type=previous_output_type, values=values
    )
    takes = STEP_KIND_VALUES[kind]

    def given(name: str) -> Any:
        return getattr(values, name) if name in takes else None

    if (bindings := given("input_bindings")) is not None:
        # Named reads are read as text, whatever the step before it gives.
        configuration["input_bindings"] = bindings
        configuration["input_type"] = FlowInputType.TEXT
    if (review := given("review")) is not None:
        configuration["review_policy"] = dump_flow_step_review_policy(review)
    # An upload and long material are keys of one input_config: each is laid
    # beside the other, and the save's rules judge what goes together.
    input_config: FlowPersistedJsonObject = {}
    if (upload := given("upload")) is not None:
        # Compose always assembles text. The upload belongs to this step,
        # independently of the position that supplies its default input.
        if kind is not FlowStepKind.COMPOSE:
            configuration["input_type"] = FlowInputType(upload.input_format)
        input_config["runtime_input"] = upload.model_dump(exclude_none=True)
    if (long_material := given("long_material")) is not None:
        input_config[LONG_MATERIAL_KEY] = long_material.model_dump(mode="json")
    if input_config:
        configuration["input_config"] = input_config
    if (example := given("example")) is not None:
        text = example if isinstance(example, str) else json.dumps(example)
        configuration["output_contract"] = contract_from_example(text).contract
    elif (contract := given("output_contract")) is not None:
        configuration["output_contract"] = contract
    if given("format") == "pdf":
        configuration["output_type"] = FlowOutputType.PDF
    template_asset_id, template_bindings = (
        given("template_asset_id"),
        given("bindings"),
    )
    if template_asset_id is not None or template_bindings is not None:
        configuration["output_config"] = {
            **(
                {"template_asset_id": str(template_asset_id)}
                if template_asset_id is not None
                else {}
            ),
            "bindings": template_bindings or {},
        }
    if kind is FlowStepKind.SPEAKERS:
        configuration["output_config"] = {
            "speaker_mapping": {
                "participants_field": values.participants_field,
                "speaker_count_field": values.speaker_count_field,
                "infer_names": bool(values.infer_names),
            }
        }
    if (http := given("http")) is not None:
        key = "input_config" if kind is FlowStepKind.FETCH_HTTP else "output_config"
        request = cast(FlowPersistedJsonObject, configuration[key])
        configuration[key] = {**request, **http, "url": values.url}
    return configuration


def _kind_configuration(
    kind: FlowStepKind,
    *,
    previous_output_type: FlowOutputType | None,
    values: StepKindValues,
) -> dict[str, object]:
    # The run's input at step 1, else the step before with a type it gives.
    source, read_type = (
        (FlowInputSource.FLOW_INPUT, FlowInputType.TEXT)
        if previous_output_type is None
        else (
            FlowInputSource.PREVIOUS_STEP,
            FlowInputType.JSON
            if previous_output_type is FlowOutputType.JSON
            else FlowInputType.TEXT,
        )
    )
    match kind:
        case FlowStepKind.AI | FlowStepKind.STRUCTURED:
            return _configuration(
                input_source=source,
                input_type=read_type,
                output_mode=FlowOutputMode.PASS_THROUGH,
                output_type=(
                    FlowOutputType.JSON
                    if kind is FlowStepKind.STRUCTURED
                    else FlowOutputType.TEXT
                ),
            )
        case FlowStepKind.COMPOSE:
            return _configuration(
                input_source=source,
                input_type=FlowInputType.TEXT,
                output_mode=FlowOutputMode.COMPOSE_TEXT,
                output_type=FlowOutputType.TEXT,
            )
        case FlowStepKind.DOCUMENT:
            return _configuration(
                input_source=source,
                input_type=FlowInputType.TEXT,
                output_mode=FlowOutputMode.RENDER_VERBATIM,
                output_type=FlowOutputType.DOCX,
            )
        case FlowStepKind.TEMPLATE:
            return _configuration(
                input_source=source,
                input_type=FlowInputType.TEXT,
                output_mode=FlowOutputMode.TEMPLATE_FILL,
                output_type=FlowOutputType.DOCX,
            )
        case FlowStepKind.TRANSCRIBE:
            return _configuration(
                input_source=FlowInputSource.FLOW_INPUT,
                input_type=FlowInputType.AUDIO,
                input_config={
                    "runtime_input": {
                        "enabled": True,
                        "required": True,
                        "input_format": "audio",
                    }
                },
                output_mode=FlowOutputMode.TRANSCRIBE_ONLY,
                output_type=FlowOutputType.TEXT,
            )
        case FlowStepKind.SPEAKERS:
            # The mapping reads the transcript of the step before it and is
            # always confirmed by a person.
            return _configuration(
                input_source=FlowInputSource.PREVIOUS_STEP,
                input_type=FlowInputType.TEXT,
                output_mode=FlowOutputMode.SPEAKER_MAPPING,
                output_type=FlowOutputType.JSON,
                output_config={
                    "speaker_mapping": {
                        "participants_field": None,
                        "speaker_count_field": None,
                        "infer_names": False,
                    }
                },
                review_policy={"mode": "edit"},
            )
        case FlowStepKind.REVIEW:
            # A person reviews and may edit what the step before it gave.
            json = previous_output_type is FlowOutputType.JSON
            return _configuration(
                input_source=FlowInputSource.PREVIOUS_STEP,
                input_type=FlowInputType.JSON if json else FlowInputType.TEXT,
                output_mode=(
                    FlowOutputMode.COPY_INPUT if json else FlowOutputMode.COMPOSE_TEXT
                ),
                output_type=FlowOutputType.JSON if json else FlowOutputType.TEXT,
                review_policy={"mode": "edit"},
            )
        case FlowStepKind.FETCH_HTTP:
            return _configuration(
                input_source=FlowInputSource.HTTP_GET,
                input_type=FlowInputType.TEXT,
                input_config=_http_config(values.url, direction="input"),
                output_mode=FlowOutputMode.COMPOSE_TEXT,
                output_type=FlowOutputType.TEXT,
            )
        case FlowStepKind.TOOL:
            return _configuration(
                input_source=FlowInputSource.TOOL,
                input_type=FlowInputType.TEXT,
                input_config=(
                    {"tool": dict(values.tool)} if values.tool is not None else None
                ),
                output_mode=FlowOutputMode.COMPOSE_TEXT,
                output_type=FlowOutputType.TEXT,
            )
        case FlowStepKind.SEND_HTTP:
            return _configuration(
                input_source=source,
                input_type=read_type,
                output_mode=FlowOutputMode.HTTP_POST,
                output_type=FlowOutputType.TEXT,
                output_config=_http_config(values.url, direction="output"),
            )
        case FlowStepKind.SEND_RUN_RESULT:
            # It reads the step before it, so the save refuses it first; what
            # it sends is the run's result, not its input. Text is a type every
            # step's output feeds, so no step put before it is refused for it.
            return _configuration(
                input_source=FlowInputSource.PREVIOUS_STEP,
                input_type=FlowInputType.TEXT,
                output_mode=FlowOutputMode.HTTP_POST,
                output_type=FlowOutputType.TEXT,
                output_config={
                    **_http_config(values.url, direction="output"),
                    "body": {"mode": "run_result"},
                },
            )


def run_input_hand_over(
    first: FlowStep, *, new_output_type: FlowOutputType
) -> dict[str, object] | None:
    """The change that turns the first step, when it reads the run's input,
    to reading a step put before it that gives ``new_output_type``; None when
    it does not read the run's input. A type that step cannot read becomes
    the one it can, except a file input type: only the first step takes
    such a type, so the step keeps it and the rules judge it."""

    if first.input_source != FlowInputSource.FLOW_INPUT:
        return None
    changes: dict[str, object] = {"input_source": FlowInputSource.PREVIOUS_STEP}
    input_type = FlowInputType(first.input_type)
    if input_type not in FILE_INPUT_TYPES and not is_chain_compatible(
        output_type=new_output_type, input_type=input_type
    ):
        changes["input_type"] = (
            FlowInputType.JSON
            if new_output_type is FlowOutputType.JSON
            else FlowInputType.TEXT
        )
    return changes


def _http_config(url: str, *, direction: str) -> FlowPersistedJsonObject:
    return {
        "url": url,
        "auth": {"mode": "none"},
        "timeout_seconds": 30,
        "body": {"mode": "auto" if direction == "output" else "none"},
        "custom_headers": [],
        "response_format": "text" if direction == "input" else None,
    }


def _configuration(
    *,
    input_source: FlowInputSource,
    input_type: FlowInputType,
    output_mode: FlowOutputMode,
    output_type: FlowOutputType,
    input_config: FlowPersistedJsonObject | None = None,
    output_config: FlowPersistedJsonObject | None = None,
    review_policy: FlowPersistedJsonObject | None = None,
) -> dict[str, object]:
    return {
        "input_source": input_source,
        "input_type": input_type,
        "input_contract": None,
        "output_mode": output_mode,
        "output_type": output_type,
        "output_contract": None,
        "input_bindings": None,
        "input_config": input_config,
        "output_config": output_config,
        "review_policy": review_policy,
    }
