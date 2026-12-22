from __future__ import annotations

import pytest

from eneo.flows.flow_run_input_envelope import FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS
from eneo.flows.flow_variable_definitions import (
    FLOW_INPUT_ALIASES,
    RESERVED_FORM_FIELD_INPUT_KEYS,
    RESERVED_RUNTIME_VARIABLES,
    RUNTIME_VARIABLE_SHAPES,
    STEP_INPUT_KEY_SHAPES,
    VariableShape,
    flow_input_alias_source,
    is_reserved_form_field_input_key,
    variable_path_segments,
)
from eneo.flows.variable_resolver import FlowVariableResolver


def test_runtime_variables_include_datum() -> None:
    assert "datum" in RESERVED_RUNTIME_VARIABLES
    assert RUNTIME_VARIABLE_SHAPES["datum"] is VariableShape.SCALAR


def test_step_input_key_shapes_are_explicit() -> None:
    assert STEP_INPUT_KEY_SHAPES["text"] is VariableShape.SCALAR
    assert STEP_INPUT_KEY_SHAPES["file_ids"] is VariableShape.SEQUENCE
    assert STEP_INPUT_KEY_SHAPES["input_format"] is VariableShape.SCALAR


def test_reserved_form_field_input_keys_include_run_envelope_keys() -> None:
    assert FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS <= RESERVED_FORM_FIELD_INPUT_KEYS
    assert is_reserved_form_field_input_key("expected_flow_version") is True
    assert is_reserved_form_field_input_key("step_inputs") is True
    assert is_reserved_form_field_input_key("case_id") is False


def test_every_run_input_alias_is_a_reserved_runtime_variable() -> None:
    assert FLOW_INPUT_ALIASES == {"indata_text", "indata_json"}
    assert FLOW_INPUT_ALIASES <= RESERVED_RUNTIME_VARIABLES


@pytest.mark.parametrize(
    ("alias", "payload", "source"),
    [
        ("indata_text", {"text": "Hej"}, ("text", "Hej")),
        ("indata_text", {"text": "  "}, None),
        ("indata_text", {"text": 5}, None),
        ("indata_text", {"json": {"a": 1}}, None),
        ("indata_json", {"json": {"a": 1}}, ("json", {"a": 1})),
        ("indata_json", {"json": None, "structured": [1]}, ("structured", [1])),
        ("indata_json", {"json": {"a": 1}, "structured": [1]}, ("json", {"a": 1})),
        # A present but unusable json value does not fall back to structured.
        ("indata_json", {"json": "x", "structured": {"a": 1}}, None),
        ("indata_json", {"text": "Hej"}, None),
    ],
)
def test_a_run_defines_an_alias_only_from_a_usable_payload_value(
    alias: str, payload: dict[str, object], source: tuple[str, object] | None
) -> None:
    assert flow_input_alias_source(alias, payload) == source


def test_the_resolver_and_the_owner_walk_a_path_by_the_same_segments() -> None:
    assert variable_path_segments("flow . input.x") == ["flow", "input", "x"]
    assert variable_path_segments("a..b") == ["a", "", "b"]
    context = FlowVariableResolver().build_context({"text": "hej", "namn": "Ada"}, [])
    assert FlowVariableResolver().resolve_path(context, "flow . input . text") == "hej"
