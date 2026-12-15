from __future__ import annotations

import json

import pytest

from eneo.flows.enums import FlowOutputType
from eneo.flows.runtime.document_rendering.guidance import (
    document_markdown_guidance,
    section_markdown_guidance,
)
from eneo.flows.runtime.output_formats import OUTPUT_FORMAT_SPECS, resolve_format_spec
from eneo.flows.runtime.output_formats.base import append_output_format_instructions
from eneo.main.exceptions import TypedIOValidationException


def _prompt_for(
    *,
    output_type: str,
    output_contract: dict[str, object] | None,
    prompt: str,
) -> str:
    spec = resolve_format_spec(output_type)
    return append_output_format_instructions(
        prompt, spec.prompt_instructions(output_contract)
    )


def test_output_format_registry_is_total_for_flow_output_types() -> None:
    assert set(OUTPUT_FORMAT_SPECS) == set(FlowOutputType), (
        "runtime/output_formats.OUTPUT_FORMAT_SPECS is the canonical output_type "
        "policy owner. Add one spec entry for every FlowOutputType instead of "
        "branching in generic runtime code."
    )
    for output_type in FlowOutputType:
        assert (
            resolve_format_spec(output_type.value) is OUTPUT_FORMAT_SPECS[output_type]
        )


def test_resolve_format_spec_rejects_unknown_output_type() -> None:
    with pytest.raises(TypedIOValidationException) as exc_info:
        resolve_format_spec("presentation")

    assert str(exc_info.value) == "Unsupported flow output type: presentation"
    assert exc_info.value.code == "flow_unsupported_output_type"
    assert exc_info.value.context == {"output_type": "presentation"}


@pytest.mark.parametrize("prompt", ["", "Foo", "Foo\n", "Foo bar"])
def test_empty_output_format_instructions_keep_prompt_byte_identical(
    prompt: str,
) -> None:
    assert append_output_format_instructions(prompt, ()) == prompt


def test_output_format_instructions_match_current_empty_prompt_behavior() -> None:
    assert append_output_format_instructions("", ("x", "y")) == "x\ny"
    assert append_output_format_instructions("   ", ("x", "y")) == "x\ny"
    assert append_output_format_instructions("Prompt", ("x", "y")) == "Prompt\n\nx\ny"


def test_text_output_appends_no_prompt_instructions() -> None:
    assert (
        _prompt_for(
            output_type="text",
            output_contract={"type": "object"},
            prompt="Analyze the text",
        )
        == "Analyze the text"
    )


def test_json_output_prompt_without_schema_matches_current_instructions() -> None:
    prompt = _prompt_for(
        output_type="json",
        output_contract=None,
        prompt="Analyze the text",
    )

    assert prompt == "\n".join(
        [
            "Analyze the text",
            "",
            "Return ONLY valid JSON.",
            "Do not include markdown code fences, commentary, or any surrounding text.",
            "The top-level JSON value must be an object or array.",
        ]
    )


@pytest.mark.parametrize("output_type", ["json", "docx", "pdf"])
@pytest.mark.parametrize("root", ["array", ["array"]])
def test_array_contract_requires_the_array_itself(output_type, root) -> None:
    schema = {"type": root, "items": {"type": "object"}}
    prompt = _prompt_for(
        output_type=output_type, output_contract=schema, prompt="Extract records."
    )

    assert "top-level JSON array" in prompt
    assert "Do not wrap it in an object" in prompt
    assert "object or array" not in prompt
    assert prompt.endswith(json.dumps(schema, ensure_ascii=False, sort_keys=True))


@pytest.mark.parametrize("schema", [{"type": ["array", "object"]}, {"items": {}}])
def test_ambiguous_contract_keeps_both_root_shapes(schema) -> None:
    prompt = _prompt_for(output_type="json", output_contract=schema, prompt="")
    assert "object or array" in prompt


def test_json_output_prompt_with_schema_matches_current_instructions() -> None:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    schema_json = json.dumps(schema, ensure_ascii=False, sort_keys=True)

    prompt = _prompt_for(
        output_type="json",
        output_contract=schema,
        prompt="Analyze the text",
    )

    assert prompt == "\n".join(
        [
            "Analyze the text",
            "",
            "Return ONLY valid JSON.",
            "Do not include markdown code fences, commentary, or any surrounding text.",
            "The top-level JSON value must be an object.",
            "Follow this JSON Schema exactly:",
            schema_json,
        ]
    )


@pytest.mark.parametrize(
    ("output_type", "artifact_name"),
    [(FlowOutputType.PDF.value, "PDF"), (FlowOutputType.DOCX.value, "DOCX")],
)
def test_document_output_prompt_without_schema_matches_current_instructions(
    output_type: str, artifact_name: str
) -> None:
    prompt = _prompt_for(
        output_type=output_type,
        output_contract=None,
        prompt="Generate report",
    )

    assert prompt == "\n".join(
        [
            "Generate report",
            "",
            *document_markdown_guidance(artifact_name=artifact_name),
            "For PDF output specifically, do not start the response with %PDF-.",
        ]
    )
    assert "begin with the document title as a level-1 heading" in prompt
    assert "Never write bracketed placeholders" in prompt
    assert "fenced code block marked chart" in prompt


def test_a_template_section_is_not_told_about_charts() -> None:
    assert "chart" not in section_markdown_guidance()


@pytest.mark.parametrize(
    ("output_type", "artifact_name"),
    [(FlowOutputType.PDF.value, "PDF"), (FlowOutputType.DOCX.value, "DOCX")],
)
def test_document_output_prompt_with_schema_matches_current_instructions(
    output_type: str, artifact_name: str
) -> None:
    schema = {"type": "object", "properties": {"body": {"type": "string"}}}
    schema_json = json.dumps(schema, ensure_ascii=False, sort_keys=True)

    prompt = _prompt_for(
        output_type=output_type,
        output_contract=schema,
        prompt="Return report data",
    )

    assert prompt == "\n".join(
        [
            "Return report data",
            "",
            f"The system will validate your JSON and render it into a {artifact_name} file after you respond.",
            "Return ONLY valid JSON.",
            "Do not include markdown code fences, commentary, or any surrounding text.",
            "The top-level JSON value must be an object.",
            "Use plain text for JSON string values; do not include Markdown formatting markers inside strings.",
            "Follow this JSON Schema exactly:",
            schema_json,
        ]
    )


@pytest.mark.parametrize(
    ("schema", "json_expected", "document_expected"),
    [
        (None, True, False),
        ({"type": "object"}, True, True),
        ({"type": "array"}, True, True),
        ({"type": ["object", "null"]}, True, True),
        ({"type": ["object", "array"]}, True, True),
        ({"properties": {"name": {"type": "string"}}}, True, True),
        ({"items": {"type": "string"}}, True, True),
        ({}, True, True),
    ],
)
def test_structured_output_request_matches_format(
    schema: dict[str, object] | None,
    json_expected: bool,
    document_expected: bool,
) -> None:
    assert (
        resolve_format_spec("json").requests_structured_output(schema) is json_expected
    )
    assert (
        resolve_format_spec("pdf").requests_structured_output(schema)
        is document_expected
    )
    assert (
        resolve_format_spec("docx").requests_structured_output(schema)
        is document_expected
    )
    assert resolve_format_spec("text").requests_structured_output(schema) is False
