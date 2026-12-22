"""What steps read and who reads them, for the flow chat.

The chat's read of a flow lists, per step, the earlier results the step
reads and the later steps that read its result, in the reference forms the
chat and the editor use, so a change to one step can reach the steps that
depend on it. The reads are those of ``step_lineage`` through the suggestion
analyzer's view of the draft (``DraftReads``): the same facts the
suggestions and the publish rules are judged on, computed once per read.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from pydantic import ValidationError

from eneo.flows.application.flow_run_input_requirements import published_run_inputs
from eneo.flows.application.flow_suggestion_service import suggestion_flow
from eneo.flows.domain.canonical_json_hash import json_values_differ
from eneo.flows.domain.flow import Flow
from eneo.flows.domain.flow_suggestion_model import (
    DraftReads,
    SuggestionStep,
    describe_site,
)
from eneo.flows.flow_metadata import FlowFormSchemaParseMode, parse_flow_form_schema
from eneo.flows.flow_run_contract_service import run_form_json_keys
from eneo.flows.flow_validators_template import (
    orphaned_template_bindings,
    unbound_template_fields,
)
from eneo.flows.flow_variable_definitions import (
    FLOW_INPUT_ALIAS_PAYLOAD_KEYS,
    FLOW_INPUT_JSON_ALIAS,
)
from eneo.flows.http_transport.authored_config import (
    HTTP_CONFIG_KEYS,
    HttpAuthApiKey,
    HttpAuthBasicAuth,
    HttpAuthBearer,
    HttpAuthoredConfig,
    is_secret_sentinel,
)
from eneo.flows.infrastructure.flow_repo import StoredAssistantPrompt
from eneo.flows.step_lineage import FormFieldRead, StepRead
from eneo.main.exceptions import BadRequestException

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import ModelKwargs
    from eneo.completion_models.domain import CompletionModel
    from eneo.flows.published_definition import PublishedFlowDefinition


def _json_reads(reads: Sequence[FormFieldRead]) -> list[str]:
    # An alias may resolve through multiple keys. Show each expression once.
    return list(
        dict.fromkeys(read.json_expression for read in reads if read.json_expression)
    )


def published_json_summary(
    definition: PublishedFlowDefinition, version: int
) -> dict[str, Any]:
    """Only the versioned reads. A saved draft can have different steps and paths."""
    inputs = published_run_inputs(
        definition.runtime_steps(), form_schema=definition.metadata().form_schema
    )
    checkable = inputs.checks_json_references(definition)
    return {
        "published_version": version,
        "check_references": checkable,
        "check_keys": run_form_json_keys(inputs.required_keys) if checkable else [],
        "steps": [
            {"step_order": order, "json_reads": paths}
            for order, reads in inputs.reads.items()
            if (paths := _json_reads(reads))
        ],
    }


def read_reference(read: StepRead) -> str:
    """The reference the flow resolves for ``read``: the text of the step's
    result, its whole structured value or a path into it."""
    tail = ".".join(read.selector) or "text"
    return f"{{{{step_{read.step_order}.output.{tail}}}}}"


def _read_item(read: StepRead, *, step: SuggestionStep | None, reader: SuggestionStep):
    return {
        "step_order": read.step_order,
        "name": step.user_description if step is not None else None,
        "value": read_reference(read),
        "where": describe_site(read.site, reader),
    }


def step_reads_summary(
    flow: Flow, prompts: Mapping[UUID, StoredAssistantPrompt]
) -> dict[int, dict[str, Any]]:
    """By step order: ``reads`` (the earlier results the step reads, with the
    reference and where it is written), ``readers`` (the later steps that
    read this step's result, the same way), ``form_fields`` (the run form
    fields the step reads), explicit JSON paths and, for a step whose
    configuration cannot be read, ``unreadable``."""
    draft = DraftReads.of(
        suggestion_flow(flow, prompts=prompts),
        extra_input_keys=FLOW_INPUT_ALIAS_PAYLOAD_KEYS[FLOW_INPUT_JSON_ALIAS],
    )
    fields = set(draft.form_fields)
    by_order = {step.step_order: step for step in draft.steps}
    summary: dict[int, dict[str, Any]] = {}
    for step in draft.steps:
        reads = [
            _read_item(read, step=by_order.get(read.step_order), reader=step)
            for read in draft.reads[step.step_order]
        ]
        readers = [
            {
                "step_order": reader.step_order,
                "name": reader.user_description,
                "value": read_reference(read),
                "where": describe_site(read.site, reader),
            }
            for reader, read in draft.readers_of(step.step_order)
        ]
        input_reads = draft.form_field_reads[step.step_order]
        form_fields = [
            {"field": read.field, "where": describe_site(read.site, step)}
            for read in input_reads
            if read.field in fields
        ]
        item: dict[str, Any] = {
            "reads": reads,
            "readers": readers,
            "form_fields": form_fields,
        }
        if paths := _json_reads(input_reads):
            item["json_reads"] = paths
        if step.step_order in draft.unreadable:
            item["unreadable"] = True
        summary[step.step_order] = item
    return summary


def step_model_choice(model: CompletionModel, saved: ModelKwargs) -> dict[str, Any]:
    """Settings, filtered values and any missing limits that prevent a run."""
    supported = model.get_supported_model_kwargs()
    settings = {
        name: capability.model_dump(
            include={"control", "minimum", "maximum", "step", "options"},
            exclude_none=True,
        )
        for name, capability in supported
        if capability.supported
    }
    sendable = saved.filter_unsupported(supported)
    omitted = [
        name
        for name, value in saved
        if value is not None and getattr(sendable, name) is None
    ]
    choice = {
        "id": model.id,
        "name": (model.nickname or "").strip() or model.name,
        "settings": settings,
        "omitted_saved_settings": omitted,
    }
    # Classification alone does not ensure the model can run. Declared limits
    # are not a promise that a particular input will fit.
    if missing := model.capacity.missing_dimensions():
        choice["cannot_run_without"] = list(missing)
    return choice


def transcription_offer(space: Any) -> dict[str, Any]:
    """What a flow in ``space`` can be transcribed with, by name and never by
    id: the models that write the text, with those that can stream while
    someone records marked, and the services that time the words and label
    the speakers. ``default`` marks the one a flow gets by itself. The chat
    reads it so that it offers a flow only what its space has."""
    from eneo.transcription_models.domain.realtime import streams_live

    models = [model for model in space.transcription_models if model.can_access]
    default_model = space.get_marked_default_transcription_model()
    services = space.usable_transcription_services
    default_service = space.default_transcription_service
    return {
        "transcription_models": [
            {
                "name": model.nickname or model.name,
                "streams_live": streams_live(model),
                "default": default_model is not None and model.id == default_model.id,
            }
            for model in models
        ],
        "speaker_services": [
            {
                "name": service.name,
                "default": default_service is not None
                and service.id == default_service.id,
            }
            for service in services
        ],
    }


def run_form_fields(metadata_json: Mapping[str, object] | None) -> list[dict[str, Any]]:
    """The run form's fields as saved, in short: name, type, label, required,
    the options of a choice and the role of a field that names or dates the
    run. Empty when the form cannot be read."""
    try:
        schema = parse_flow_form_schema(
            metadata_json, mode=FlowFormSchemaParseMode.PERSISTED_READ
        )
    except BadRequestException:
        return []
    if schema is None:
        return []
    fields: list[dict[str, Any]] = []
    for field in schema.fields:
        item: dict[str, Any] = {
            "name": field.name,
            "type": field.type.value,
            "required": field.required,
        }
        if field.label:
            item["label"] = field.label
        if field.options:
            item["options"] = field.options
        if field.role:
            item["role"] = field.role
        fields.append(item)
    return fields


def _mapping(value: object) -> Mapping[str, Any]:
    """``value`` as a mapping, or an empty one."""
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def _credential_state(value: object) -> str:
    """``stored`` for a kept credential (its sentinel, or a value on its way
    to being stored), ``missing`` for none."""
    if is_secret_sentinel(value):
        return "stored"
    return "stored" if isinstance(value, str) and value else "missing"


def _http_connection(
    config: Mapping[str, Any] | None, *, direction: str, field: str
) -> dict[str, Any]:
    item: dict[str, Any] = {"kind": "http", "direction": direction, "field": field}
    try:
        http = HttpAuthoredConfig.model_validate(
            {
                key: value
                for key, value in (config or {}).items()
                if key in HTTP_CONFIG_KEYS
            }
        )
    except ValidationError:
        return {**item, "unreadable": True}
    auth = http.auth
    if isinstance(auth, HttpAuthBearer):
        credential = _credential_state(auth.token)
    elif isinstance(auth, HttpAuthApiKey):
        credential = _credential_state(auth.key)
    elif isinstance(auth, HttpAuthBasicAuth):
        credential = _credential_state(auth.password)
    else:
        credential = "none"
    secret_headers = [
        header for header in http.custom_headers if header.secret and header.sent
    ]
    headers_stored = all(
        _credential_state(header.value) == "stored" for header in secret_headers
    )
    # The address without its query, which may carry a key.
    item.update(url=http.url.split("?", 1)[0], auth_mode=auth.mode)
    # The public half of the auth, which the chat may set; never the secret.
    if isinstance(auth, HttpAuthApiKey):
        item["header_name"] = auth.header_name
    elif isinstance(auth, HttpAuthBasicAuth):
        item["username"] = auth.username
    return {
        **item,
        "credential": credential,
        "secret_headers": len(secret_headers),
        "configured": bool(http.url.strip())
        and credential != "missing"
        and headers_stored,
    }


def step_connections(step: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The services a step talks to, without their secrets: an HTTP source
    (``http_get`` input) or delivery (``http_post`` output) with its address,
    auth mode and whether the credential is stored, and an MCP tool with its
    server and tool. ``field`` names the editor field where the person
    configures it. ``step`` is the step as read_flow dumps it."""
    items: list[dict[str, Any]] = []
    input_config = _mapping(step.get("input_config"))
    output_config = _mapping(step.get("output_config"))
    if step.get("input_source") == "http_get":
        items.append(
            _http_connection(input_config, direction="input", field="input_config.http")
        )
    if step.get("input_source") == "tool":
        tool = _mapping(input_config.get("tool"))
        items.append(
            {
                "kind": "mcp",
                "direction": "input",
                "field": "input_config.tool",
                "mcp_server_id": tool.get("mcp_server_id"),
                "tool_id": tool.get("tool_id"),
            }
        )
    if step.get("output_mode") == "http_post":
        items.append(
            _http_connection(
                output_config, direction="output", field="output_config.http"
            )
        )
    return items


def _value(item: object) -> object:
    return item.value if isinstance(item, Enum) else item


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 1)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


RESULT_PREVIEW_CHARS = 400


def _result_summary(result: Any) -> dict[str, Any] | None:
    """A run's final result in short: its kind and the start of its text."""
    if result is None:
        return None
    text = getattr(result, "text", None) or getattr(result, "preview", None)
    item: dict[str, Any] = {"kind": _value(getattr(result, "kind", None))}
    if isinstance(text, str):
        item["preview"] = text[:RESULT_PREVIEW_CHARS]
        item["preview_truncated"] = len(text) > RESULT_PREVIEW_CHARS
    return item


_OPEN_REVIEW_STATES = frozenset({"awaiting_review", "edited"})
"""The checkpoint states in which a review still waits for a decision."""


def run_summary(
    detail: Any,
    steps: Sequence[Any],
    labels: Mapping[int, str],
    checkpoints: Sequence[Any],
    *,
    draft_orders: Mapping[UUID, int],
) -> dict[str, Any]:
    """The compact view of one run the chat reasons from: the run's status,
    timing, tokens, error and result in short, and each step in one line
    (status, duration, tokens, whether its prompt was cut, its long-material
    coverage, its diagnostics, its error, its review's latest outcome), so the
    chat can say which step costs or failed and why. ``open_review`` names the
    checkpoint still waiting for a decision, and whether its step's review
    lets the result be edited: that is the one place a run's content can
    still be corrected. ``detail`` is the run's audited detail, ``steps`` its
    step results, ``labels`` the step names of the run's version by order and
    ``checkpoints`` its review checkpoints. Only the step id links a run to
    this draft. Names and positions can be reused after a deletion."""
    reviews: dict[int, Any] = {}
    open_review: dict[str, Any] | None = None
    for checkpoint in checkpoints:
        # Ordered by step and attempt: the last one is the step's latest.
        reviews[checkpoint.step_order] = checkpoint
        if _value(checkpoint.state) in _OPEN_REVIEW_STATES:
            open_review = {
                "step_order": checkpoint.step_order,
                "checkpoint_id": str(checkpoint.id),
                "editable": _value(getattr(checkpoint, "review_mode", None)) == "edit",
            }
    tokens = getattr(detail, "token_usage", None)
    error = getattr(detail, "error", None)
    items: list[dict[str, Any]] = []
    for step in sorted(steps, key=lambda item: item.step_order):
        order = step.step_order
        diagnostics = [
            {"code": item.code, "severity": _value(item.severity)}
            for item in cast(list[Any], getattr(step, "diagnostics", None) or [])
        ]
        coverage = getattr(step, "long_material", None)
        review = reviews.get(order)
        item: dict[str, Any] = {
            "step_order": order,
            "draft_step_order": draft_orders.get(step.step_id),
            "name": labels.get(order) or f"Steg {order}",
            "status": _value(step.status),
            "attempts": getattr(step, "current_attempt_no", None),
            "duration_seconds": _seconds(step.started_at, step.finished_at),
            "tokens": {
                "input": step.num_tokens_input,
                "output": step.num_tokens_output,
            },
            "prompt_truncated": bool(
                getattr(step, "effective_prompt_truncated", False)
            ),
            "coverage": _value(coverage.coverage) if coverage is not None else None,
            "diagnostics": diagnostics,
            "error": (
                {"code": _value(step.error_code), "message": step.error_message}
                if step.error_code or step.error_message
                else None
            ),
            "review": (
                {
                    "state": _value(review.state),
                    "attempt": review.attempt_no,
                    "mode": _value(getattr(review, "review_mode", None)),
                    "open": _value(review.state) in _OPEN_REVIEW_STATES,
                }
                if review is not None
                else None
            ),
        }
        items.append(item)
    return {
        "run_id": str(detail.id),
        "status": _value(detail.status),
        "flow_version": detail.flow_version,
        "purpose": _value(getattr(detail, "purpose", None)),
        "started_at": _iso(detail.started_at),
        "finished_at": _iso(detail.finished_at),
        "duration_seconds": _seconds(detail.started_at, detail.finished_at),
        "tokens": (
            {
                "input": tokens.num_tokens_input,
                "output": tokens.num_tokens_output,
                "total": tokens.num_tokens_total,
                "complete": tokens.input_completeness == "complete"
                and tokens.output_completeness == "complete",
            }
            if tokens is not None
            else None
        ),
        "error": (
            {
                "code": _value(error.code),
                "message": error.message,
                "step_order": getattr(error, "step_order", None),
                "retryable": getattr(error, "retryable", None),
                "user_action": getattr(error, "user_action", None),
            }
            if error is not None
            else None
        ),
        "result": _result_summary(getattr(detail, "result", None)),
        "open_review": open_review,
        "steps": items,
    }


CHANGE_PREVIEW_CHARS = 240
"""How much of a changed value the model reads back in a change's result."""
CHANGE_CARD_CHARS = 4000
"""How much of a changed value the chat's change card keeps for "Visa hela"."""
MAX_CHANGED_FIELDS = 12


def _shown(value: object, *, card: bool = False) -> object:
    """A value as a change shows it: a scalar as it is, text cut short, a
    structure as compact JSON cut short. For the ``card`` a structure that
    fits stays a structure, which the card says in the editor's words."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    limit = CHANGE_CARD_CHARS if card else CHANGE_PREVIEW_CHARS
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    )
    if card and not isinstance(value, str) and len(text) <= limit:
        return value
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _model_id(value: object) -> object:
    if isinstance(value, Mapping):
        return cast(Mapping[str, object], value).get("id")
    return None


def _assistant_value(field: str, value: object) -> object:
    """An assistant field by what a person reads of it: a prompt by its
    text, a model by its name."""
    if not isinstance(value, Mapping):
        return value
    mapping = cast(Mapping[str, object], value)
    if field == "prompt":
        return mapping.get("text")
    if field == "completion_model":
        return mapping.get("name") or mapping.get("id")
    return mapping


def step_changes(
    saved: Mapping[str, object],
    changes: Mapping[str, object] | None,
    assistant_before: Mapping[str, object] | None,
    assistant_changes: Mapping[str, object] | None,
    *,
    card: bool = False,
) -> list[dict[str, Any]]:
    """Each field a change sets to something else, with its value before and
    after as short text (``card``: as the change card shows it): the step's
    own fields by name, its assistant's as ``assistant.<field>``. ``saved``
    and ``assistant_before`` are the API's own reads, so a credential is a
    stored sentinel there, never the secret. A field that keeps its value is
    left out."""
    fields: list[dict[str, Any]] = []
    for name, after in (changes or {}).items():
        before = saved.get(name)
        if json_values_differ(before, after):
            fields.append(
                {
                    "field": name,
                    "before": _shown(before, card=card),
                    "after": _shown(after, card=card),
                }
            )
    for name, value in (assistant_changes or {}).items():
        original = (assistant_before or {}).get(name)
        before = _assistant_value(name, original)
        after = _assistant_value(name, value)
        # A display name alone can hide a switch between two deployments.
        if name == "completion_model" and before == after:
            old_id, new_id = _model_id(original), _model_id(value)
            if old_id and new_id and old_id != new_id:
                before, after = f"{before} ({old_id})", f"{after} ({new_id})"
        if json_values_differ(before, after):
            fields.append(
                {
                    "field": f"assistant.{name}",
                    "before": _shown(before, card=card),
                    "after": _shown(after, card=card),
                }
            )
    return fields


def saved_change_fields(
    before: Flow,
    after: Flow,
    previous_prompts: Mapping[UUID, StoredAssistantPrompt],
    current_prompts: Mapping[UUID, StoredAssistantPrompt],
    step_fields: Sequence[str],
    reported: Mapping[UUID, set[str]],
    *,
    order_reported: bool = False,
) -> list[dict[str, Any]]:
    """Name changes not in the primary receipt, including rewritten readers.
    Only compare domain data here. Never expose raw configuration or prompts."""
    changes: list[dict[str, Any]] = []
    settings = [
        key
        for key in ("name", "description", "metadata_json")
        if json_values_differ(getattr(before, key), getattr(after, key))
    ]
    if settings:
        changes.append({"settings": settings})
    # Renumbering many steps must not crowd a rewritten reader out of the receipt.
    compared = list(step_fields)
    if not order_reported:
        compared.append("step_order")
    compared.append("assistant_id")
    current = {step.id: step for step in after.steps}
    for old in before.steps:
        if old.id is None:
            continue
        step = current.pop(old.id, None)
        if step is None:
            if not order_reported:
                changes.append({"removed_step_order": old.step_order})
            continue
        fields = [
            key
            for key in compared
            if json_values_differ(getattr(old, key), getattr(step, key))
        ]
        if previous_prompts.get(old.assistant_id) != current_prompts.get(
            step.assistant_id
        ):
            fields.append("assistant.prompt")
        shown = reported.get(old.id, set())
        remaining = [name for name in fields if name not in shown]
        if remaining:
            changes.append({"step_order": step.step_order, "fields": remaining})
    if not order_reported:
        changes.extend(
            {"added_step_order": step.step_order} for step in current.values()
        )
    return changes


def output_fields(output_contract: Mapping[str, object] | None) -> list[str] | None:
    """The names of the fields a JSON step's contract declares at its top
    level; None without a contract."""
    if not output_contract:
        return None
    properties = output_contract.get("properties")
    if not isinstance(properties, Mapping):
        return []
    return [str(name) for name in properties]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def word_fields(output_config: Mapping[str, object] | None) -> dict[str, Any]:
    """A Word step's fields as its draft saves them: each field of the
    uploaded template with what it reads (its reference, "" when it is left
    empty on purpose, None when nothing binds it), and, when there are any,
    the bindings that name no field of the template
    (``bindings_without_field``). The comparison is publish's
    (``unbound_template_fields``); no template, no fields."""
    config = _mapping(output_config)
    raw_names = config.get("placeholders")
    names = (
        [name for name in cast(list[object], raw_names) if isinstance(name, str)]
        if isinstance(raw_names, list)
        else []
    )
    bindings = dict(_mapping(config.get("bindings")))
    unbound = set(unbound_template_fields(names, bindings))
    result: dict[str, Any] = {
        "fields": [
            {"name": name, "reads": None if name in unbound else bindings[name]}
            for name in names
        ]
    }
    orphaned = orphaned_template_bindings(names, bindings)
    if orphaned:
        result["bindings_without_field"] = orphaned
    return result
