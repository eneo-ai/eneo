from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Any, cast
from uuid import UUID

import pytest
from fastapi.routing import APIRoute
from jsonschema import Draft202012Validator
from pydantic import ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from starlette.routing import compile_path

from eneo.authentication.auth_models import (
    FLOW_EVIDENCE_SERVICE_KEY_PERMISSION_RECIPE,
)
from eneo.flows.api.flow_models import (
    FLOW_RUN_REDISPATCH_RESPONSE_EXAMPLE,
    FLOW_RUN_STEP_PUBLIC_EXAMPLE,
    FlowCreateRequest,
    FlowRunRedispatchRequest,
    FlowRunRedispatchResponse,
    FlowRunStepPublic,
    FlowStepCreateRequest,
)
from eneo.flows.api.flow_run_status_capability_models import (
    flow_run_status_capabilities_public,
)
from eneo.flows.api.flow_runtime_endpoint_registry import (
    flow_runtime_endpoint_operation_ids,
    flow_runtime_path_field_operations,
)
from eneo.flows.api.flow_runtime_paths import (
    FlowReviewCheckpointRuntimePathsPublic,
    FlowRuntimePathsPublic,
    build_flow_runtime_paths,
)
from eneo.flows.api.flow_security_classification_models import (
    FlowSecurityClassificationAssistantCandidate,
)
from eneo.flows.flow_api_error_code import (
    FLOW_RUN_TERMINAL_ERROR_CODES,
    FlowApiErrorCode,
)
from eneo.flows.flow_authoring_spec import (
    MAX_FLOW_AUTHORING_REQUEST_BYTES,
    MAX_FLOW_AUTHORING_STEPS,
)
from eneo.flows.flow_metadata import FlowFormFieldType
from eneo.flows.flow_run_error import FlowRunDispatchErrorKind
from eneo.flows.published_definition import parse_verified_published_definition
from eneo.main.exceptions import ErrorCodes
from eneo.server.main import get_application
from eneo.settings.setting_service import FLOW_SETTINGS_INVALID_PAYLOAD_CODE
from tests.unit.api_key_test_utils import flatten_routes

FLOW_SETTINGS_PATH_PREFIX = "/api/v1/settings/flow-"


def test_a_live_transcript_that_cannot_be_bound_does_not_refuse_the_run(openapi_spec):
    operation = openapi_spec["paths"]["/api/v1/flows/{id}/runs/"]["post"]
    assert "409" not in operation["responses"]
    step = openapi_spec["components"]["schemas"]["FlowRunStepPublic"]["properties"]
    assert "not_received" in str(step["live_fallback_reason"])


def test_a_space_edit_declares_the_busy_flow_retention_lock(openapi_spec):
    """Changing a space's time waits for an open Flow history deletion and can
    answer 409 `flow_retention_lock_busy`."""
    operation = openapi_spec["paths"]["/api/v1/spaces/{id}/"]["patch"]
    assert "409" in operation["responses"]


def test_both_retention_time_writers_can_name_the_time_they_replace(openapi_spec):
    """A space's and a Flow's time take the time the caller saw beside the new
    one, and answer 409 `retention_time_changed` when it has been replaced."""
    schemas = openapi_spec["components"]["schemas"]
    for schema, field in (
        ("PartialUpdateSpaceRequest", "expected_data_retention_days"),
        ("FlowRunRetentionPolicyReplaceRequest", "expected_effective_days"),
        ("FlowRunRetentionPolicyReplaceRequest", "expected_inherited_days"),
    ):
        assert _schema_allows_null(schemas[schema]["properties"][field])
        assert field not in schemas[schema].get("required", [])
    for path, method in (
        ("/api/v1/spaces/{id}/", "patch"),
        ("/api/v1/settings/flow-run-retention-policy/flows/{flow_id}", "put"),
    ):
        response = openapi_spec["paths"][path][method]["responses"]["409"]
        examples = response["content"]["application/json"]["examples"]
        assert {
            (example["value"]["code"], example["value"]["eneo_error_code"])
            for example in examples.values()
        } == {
            ("flow_retention_lock_busy", int(ErrorCodes.CONFLICT)),
            ("retention_time_changed", 9087),
        }


def test_text_processing_contract_fields_are_typed(openapi_spec):
    schemas = openapi_spec["components"]["schemas"]
    config = schemas["FlowStepUpdateRequest"]["properties"]["input_config"]["anyOf"][0]
    config_schema = schemas[config["$ref"].split("/")[-1]]
    processing = config_schema["properties"]["text_processing"]["anyOf"][0]
    processing_schema = schemas[processing["$ref"].split("/")[-1]]
    mode = processing_schema["properties"]["mode"]
    assert schemas[mode["$ref"].split("/")[-1]]["enum"] == [
        "process_each_section",
        "summarize",
    ]
    projection = schemas["FlowRunContractPublic"]["properties"]["text_processing_steps"]
    assert projection["type"] == "array"
    item = schemas[projection["items"]["$ref"].split("/")[-1]]
    assert {"step_id", "step_order", "mode", "output_array_key", "item_schema"} <= item[
        "properties"
    ].keys()


def test_material_alias_schema_discriminates_inline_and_file_sources(openapi_spec):
    schemas = openapi_spec["components"]["schemas"]
    for name in ("FlowRunStepPublic", "FlowStepAttemptPublic"):
        reference = schemas[name]["properties"]["input_text_aliases"]["items"]
        assert reference["discriminator"]["propertyName"] == "kind"
        assert set(reference["discriminator"]["mapping"]) == {
            "file_backed_step_text",
            "inline_step_text",
        }
    inline = schemas["InlineStepTextReference"]["properties"]
    assert {
        "source_step_id",
        "source_attempt_no",
        "selector",
        "selection",
    } <= inline.keys()
    assert "text" not in inline and "preview" not in inline


def test_text_processing_request_preserves_other_input_configuration():
    values = {
        "assistant_id": "00000000-0000-0000-0000-000000000001",
        "step_order": 1,
        "input_source": "flow_input",
        "input_type": "text",
        "output_mode": "pass_through",
        "output_type": "json",
        "input_config": {
            "text_processing": {"mode": "process_each_section"},
            "runtime_input": {"enabled": False},
        },
    }
    request = FlowStepCreateRequest.model_validate(values)
    assert request.model_dump(mode="json")["input_config"] == values["input_config"]
    values["input_config"]["text_processing"]["mode"] = "summarize"
    assert FlowStepCreateRequest.model_validate(values).input_config is not None
    values["input_config"]["text_processing"]["mode"] = "automatic"
    with pytest.raises(ValidationError):
        FlowStepCreateRequest.model_validate(values)


def test_summarization_evidence_and_refusal_fields_are_public(openapi_spec):
    schemas = openapi_spec["components"]["schemas"]
    details = schemas["FlowRunErrorDetails"]["properties"]
    for name in (
        "summarization_rounds",
        "summarization_records",
        "summarization_bytes",
    ):
        assert {"type": "integer", "minimum": 0} in details[name]["anyOf"]
    evidence = schemas["ProviderCallEvidence"]["properties"]["summarization_input"]
    assert any(
        item.get("$ref", "").endswith("/SummarizationCallInput")
        for item in evidence["anyOf"]
    )
    assert {
        "record_ids",
        "input_bytes",
        "input_sha256",
        "max_provider_calls",
        "max_input_tokens",
    } <= set(schemas["SummarizationCallInput"]["required"])
    assert {"records", "execution_input"}.isdisjoint(
        schemas["SummarizationCallInput"]["properties"]
    )
    assert "flow_summarization_non_convergent" in FLOW_RUN_TERMINAL_ERROR_CODES


def test_retry_failed_run_contract(openapi_spec):
    operation = openapi_spec["paths"]["/api/v1/flows/{id}/runs/{run_id}/retry/"]["post"]
    assert operation["operationId"] == "retry_flow_run_from_failed_step"
    assert {"200", "201", "400", "403", "404", "409", "422", "429", "503"} <= set(
        operation["responses"]
    )
    header = next(p for p in operation["parameters"] if p["name"] == "Idempotency-Key")
    assert header["in"] == "header"
    assert header["required"] is True
    response = _resolve_component_ref(
        openapi_spec,
        operation["responses"]["201"]["content"]["application/json"]["schema"],
    )
    assert set(response["required"]) == {
        "run",
        "created",
        "source_run_id",
        "first_executed_step_order",
        "reused_step_orders",
    }


def test_live_transcription_refusal_types_its_reason(openapi_spec):
    """The 409 reason is a closed set clients can switch on, not a free dict."""
    path = _path_for_operation_id(
        openapi_spec, "create_flow_live_transcription_session"
    )
    operation = _get_operation(openapi_spec, path, "post")
    body = _resolve_component_ref(
        openapi_spec,
        operation["responses"]["409"]["content"]["application/json"]["schema"],
    )
    context = _resolve_component_ref(openapi_spec, body["properties"]["context"])

    assert _extract_enum_values(openapi_spec, context["properties"]["reason"]) == {
        "transcription_disabled",
        "model_unavailable",
        "live_model_unavailable",
        "model_not_realtime",
    }


def test_live_transcription_recording_identity_is_an_optional_validated_body(
    openapi_spec,
):
    path = _path_for_operation_id(
        openapi_spec, "create_flow_live_transcription_session"
    )
    operation = _get_operation(openapi_spec, path, "post")
    request = operation["requestBody"]
    assert not request.get("required", False)
    body_schema = request["content"]["application/json"]["schema"]
    body = _resolve_component_ref(openapi_spec, body_schema["anyOf"][0])
    recording = body["properties"]["recording_id"]
    assert recording["anyOf"][0] == {
        "type": "string",
        "pattern": "^[A-Za-z0-9_-]{8,64}$",
    }
    assert "recording_id" not in body.get("required", [])


def _is_flow_related_path(path: str) -> bool:
    return path.startswith("/api/v1/flows") or path.startswith(
        FLOW_SETTINGS_PATH_PREFIX
    )


@pytest.fixture(scope="module")
def openapi_spec() -> dict:
    app = get_application()
    return app.openapi()


@pytest.fixture(scope="module")
def flow_route_operations() -> dict[tuple[str, str], str]:
    app = get_application()
    operations: dict[tuple[str, str], str] = {}
    for route in flatten_routes(list(app.routes)):
        if not isinstance(route.route, APIRoute):
            continue
        if not _is_flow_related_path(route.path):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            operations[(route.path, method.lower())] = route.operation_id or ""
    return operations


def test_flow_run_capacity_is_not_captured_by_the_flow_id_route() -> None:
    """`/flows/{id}/` is registered first, so a sibling literal must not collide.

    A colliding path would resolve through the dynamic route and fail UUID
    validation instead of returning capacity.
    """
    app = get_application()
    requested = "/api/v1/flows/runs/capacity/"
    matched = [
        route.route.operation_id
        for route in flatten_routes(list(app.routes))
        if isinstance(route.route, APIRoute)
        and "GET" in (route.route.methods or set())
        and compile_path(route.path)[0].match(requested)
    ]

    assert matched, f"no route serves {requested}"
    assert matched[0] == "get_flow_run_capacity"


def _resolve_component_ref(openapi_spec: dict, schema: dict) -> dict:
    ref = schema.get("$ref")
    if not isinstance(ref, str):
        return schema

    prefix = "#/components/schemas/"
    if not ref.startswith(prefix):
        pytest.fail(f"Unsupported OpenAPI $ref path: {ref}")

    component_name = ref.removeprefix(prefix)
    component = (
        openapi_spec.get("components", {}).get("schemas", {}).get(component_name)
    )
    assert isinstance(component, dict), (
        f"Missing OpenAPI component schema: {component_name}"
    )
    return component


def _extract_enum_values(openapi_spec: dict, schema: dict) -> set[str]:
    resolved = _resolve_component_ref(openapi_spec, schema)
    if "enum" in resolved:
        return {str(item) for item in resolved["enum"]}
    if "const" in resolved:
        return {str(resolved["const"])}

    values: set[str] = set()
    for composition_key in ("anyOf", "oneOf", "allOf"):
        options = resolved.get(composition_key, [])
        if not isinstance(options, list):
            continue
        for option in options:
            if not isinstance(option, dict):
                continue
            option_schema = _resolve_component_ref(openapi_spec, option)
            enum_values = option_schema.get("enum", [])
            if isinstance(enum_values, list):
                values.update(str(item) for item in enum_values)
    return values


def _get_operation(openapi_spec: dict, path: str, method: str) -> dict:
    return openapi_spec.get("paths", {}).get(path, {}).get(method, {})


def _error_example_values(
    operation: dict,
    *,
    status_code: str,
) -> dict[str, dict[str, object]]:
    examples = (
        operation.get("responses", {})
        .get(status_code, {})
        .get("content", {})
        .get("application/json", {})
        .get("examples", {})
    )
    assert isinstance(examples, dict)
    values: dict[str, dict[str, object]] = {}
    for code, example in examples.items():
        assert isinstance(example, dict), f"{code} example wrapper must be an object"
        value = example.get("value", {})
        assert isinstance(value, dict), f"{code} example value must be an object"
        values[str(code)] = value
    return values


def _schema_allows_null(schema: dict) -> bool:
    options = schema.get("anyOf") or schema.get("oneOf") or []
    return any(
        isinstance(option, dict) and option.get("type") == "null" for option in options
    )


def _assert_required_uuid_property(schema: dict, field_name: str) -> None:
    assert field_name in schema.get("required", [])
    property_schema = schema.get("properties", {}).get(field_name, {})
    assert property_schema.get("type") == "string"
    assert property_schema.get("format") == "uuid"
    assert not _schema_allows_null(property_schema)


def _path_for_operation_id(openapi_spec: dict, operation_id: str) -> str:
    for path, methods in openapi_spec.get("paths", {}).items():
        for operation in methods.values():
            if (
                isinstance(operation, dict)
                and operation.get("operationId") == operation_id
            ):
                return path
    pytest.fail(f"Missing OpenAPI operationId: {operation_id}")


def _path_for_operation_id_and_method(
    openapi_spec: dict,
    *,
    operation_id: str,
    method: str,
) -> str:
    for path, methods in openapi_spec.get("paths", {}).items():
        operation = methods.get(method)
        if isinstance(operation, dict) and operation.get("operationId") == operation_id:
            return path
    pytest.fail(f"Missing OpenAPI {method.upper()} operationId: {operation_id}")


def _iter_flow_operations(
    openapi_spec: dict,
) -> Iterator[tuple[str, str, dict]]:
    for path, methods in openapi_spec.get("paths", {}).items():
        if not _is_flow_related_path(path):
            continue
        for method, operation in methods.items():
            if method not in {"delete", "get", "patch", "post", "put"}:
                continue
            if isinstance(operation, dict):
                yield path, method, operation


def _schema_has_example(openapi_spec: dict, schema: dict, *, depth: int = 0) -> bool:
    if depth > 6:
        return False
    resolved = _resolve_component_ref(openapi_spec, schema)
    if "example" in resolved or "examples" in resolved:
        return True
    items = resolved.get("items")
    if isinstance(items, dict) and _schema_has_example(
        openapi_spec, items, depth=depth + 1
    ):
        return True
    for composition_key in ("anyOf", "oneOf", "allOf"):
        options = resolved.get(composition_key, [])
        if not isinstance(options, list):
            continue
        for option in options:
            if isinstance(option, dict) and _schema_has_example(
                openapi_spec, option, depth=depth + 1
            ):
                return True
    return False


def _content_has_example(openapi_spec: dict, content: dict) -> bool:
    for media_object in content.values():
        if not isinstance(media_object, dict):
            continue
        if media_object.get("example") or media_object.get("examples"):
            return True
        schema = media_object.get("schema")
        if isinstance(schema, dict) and _schema_has_example(openapi_spec, schema):
            return True
    return False


def _iter_explicit_openapi_examples(
    content: dict,
) -> Iterator[tuple[str, dict, object]]:
    for media_type, media_object in content.items():
        if not isinstance(media_object, dict):
            continue
        schema = media_object.get("schema")
        if not isinstance(schema, dict):
            continue
        if "example" in media_object:
            yield f"{media_type}.example", schema, media_object["example"]
        examples = media_object.get("examples", {})
        if not isinstance(examples, dict):
            continue
        for example_name, example_object in examples.items():
            if not isinstance(example_object, dict) or "value" not in example_object:
                continue
            yield (
                f"{media_type}.examples.{example_name}",
                schema,
                example_object["value"],
            )


def _openapi_registry(openapi_spec: dict) -> Registry:
    return Registry().with_resource(
        "urn:openapi",
        Resource.from_contents(openapi_spec, default_specification=DRAFT202012),
    )


def _with_absolute_openapi_refs(value: object) -> object:
    if isinstance(value, dict):
        rewritten: dict[object, object] = {}
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str) and item.startswith("#/"):
                rewritten[key] = f"urn:openapi{item}"
            else:
                rewritten[key] = _with_absolute_openapi_refs(item)
        return rewritten
    if isinstance(value, list):
        return [_with_absolute_openapi_refs(item) for item in value]
    return value


def _validate_openapi_example(
    *,
    openapi_spec: dict,
    schema: dict,
    example: object,
) -> list[str]:
    rewritten_schema = _with_absolute_openapi_refs(schema)
    assert isinstance(rewritten_schema, dict)
    validator = Draft202012Validator(
        rewritten_schema,
        registry=_openapi_registry(openapi_spec),
    )
    return [error.message for error in validator.iter_errors(example)]


def _find_parameter(operation: dict, *, name: str, location: str) -> dict:
    for parameter in operation.get("parameters", []):
        if not isinstance(parameter, dict):
            continue
        if parameter.get("name") == name and parameter.get("in") == location:
            return parameter
    pytest.fail(
        f"Missing OpenAPI parameter {location}:{name} on operation "
        f"{operation.get('operationId', '<unknown>')}"
    )


REQUIRED_PATHS: dict[str, set[str]] = {
    "/api/v1/flows/{id}/published/": {"get"},
    "/api/v1/flows/{id}/run-contract/": {"get"},
    "/api/v1/flows/{id}/run-contract/check-json/": {"post"},
    "/api/v1/flows/{id}/steps/{step_id}/runtime-files/": {"post"},
    "/api/v1/flows/{id}/runtime-files/{file_id}/": {"delete"},
    "/api/v1/flows/{id}/template-files/": {"post"},
    "/api/v1/flows/{id}/template-files/{file_id}/": {"delete"},
    "/api/v1/flows/{id}/template-inspect/": {"get"},
    "/api/v1/flows/{id}/security-classification/preview": {"post"},
    "/api/v1/flows/{id}/tool-options": {"get"},
    "/api/v1/flows/{id}/runs/": {"get", "post"},
    "/api/v1/flows/{id}/runs/{run_id}/": {"get"},
    "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/": {"get"},
    "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/": {"patch"},
    "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve/": {
        "post"
    },
    "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/": {
        "post"
    },
    "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/resume/": {
        "post"
    },
    "/api/v1/flows/{id}/runs/{run_id}/cancel/": {"post"},
    "/api/v1/flows/{id}/runs/{run_id}/redispatch/": {"post"},
    "/api/v1/flows/runs/status-capabilities/": {"get"},
    "/api/v1/flows/{id}/runs/{run_id}/evidence/": {"get"},
    "/api/v1/flows/{id}/runs/{run_id}/evidence/export": {"get"},
    "/api/v1/flows/{id}/runs/{run_id}/steps/": {"get"},
    "/api/v1/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/": {"post"},
    "/api/v1/flows/{id}/runs/{run_id}/input-files/{file_id}/signed-url/": {"post"},
    "/api/v1/settings/flow-input-limits": {"get", "patch"},
    "/api/v1/settings/flow-mapped-execution-policy": {"get", "patch"},
    "/api/v1/settings/flow-document-render-limits": {"get", "patch"},
    "/api/v1/settings/flow-runtime-policy": {"get", "patch"},
    "/api/v1/settings/flow-evidence-policy": {"get", "patch"},
    "/api/v1/settings/flow-retention-policy": {"get", "patch"},
    "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}": {"get", "put"},
    "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files": {"put"},
    "/api/v1/settings/flow-run-retention-policy/purge": {"post"},
    "/api/v1/settings/flow-run-retention-policy/spaces/{space_id}/purge": {"post"},
    "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/purge": {"post"},
}

RUNTIME_PATH_FIELD_OPERATIONS = flow_runtime_path_field_operations()


def _runtime_path_field_paths() -> set[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    for field_name in FlowRuntimePathsPublic.model_fields:
        if field_name == "review_checkpoints":
            paths.update(
                ("review_checkpoints", review_field)
                for review_field in FlowReviewCheckpointRuntimePathsPublic.model_fields
            )
            continue
        paths.add((field_name,))
    return paths


def _runtime_path_value(
    runtime_paths: dict[str, object],
    field_path: tuple[str, ...],
) -> str:
    value: object = runtime_paths
    for field_name in field_path:
        assert isinstance(value, dict)
        value = value[field_name]
    assert isinstance(value, str)
    return value


REQUIRED_SCHEMAS = {
    "FlowRuntimePublic",
    "FlowReviewCheckpointRuntimePathsPublic",
    "FlowRunContractPublic",
    "FlowRunReviewCheckpointPublic",
    "FlowRunReviewCheckpointEditRequest",
    "FlowRunReviewCheckpointApproveRequest",
    "FlowRunReviewCheckpointRejectRequest",
    "FlowRunReviewCheckpointResumeRequest",
    "FlowRunReviewCheckpointResumeResponse",
    "FlowRunReviewCheckpointEvidencePublic",
    "FlowServicePrincipalActorPublic",
    "FlowRunEvidenceResponse",
    "EvidenceExportUserActor",
    "EvidenceExportServiceKeyActor",
    "FlowFinalOutputContractPublic",
    "FlowOutputDelivery",
    "FlowRuntimeUploadPolicyPublic",
    "FormFieldPublic",
    "FlowRuntimeInputContractPublic",
    "FlowReviewStepContractPublic",
    "FlowRunStepPublic",
    "FlowStepDiagnosticPublic",
    "FlowRunStatusCapabilitiesPublic",
    "FlowRunStatusCapabilityPublic",
    "FlowInputLimitsPublic",
    "FlowMappedExecutionPolicyPublic",
    "FlowMappedExecutionPolicyUpdate",
    "FlowRetentionPolicyPublic",
    "FlowRetentionPolicyUpdate",
    "FlowRunRetentionPolicy",
    "FlowRunRetentionPolicyReplaceRequest",
    "FlowRunRetentionPolicySettings",
    "FlowTemplateAssetPublic",
    "FlowTemplateReadinessPublic",
    "FlowTemplateInspectionPublic",
}

RUNTIME_REQUIRED_OPERATION_IDS = flow_runtime_endpoint_operation_ids(
    api_prefix="/api/v1"
)

NON_RUNTIME_REQUIRED_OPERATION_IDS: dict[tuple[str, str], str] = {
    ("/api/v1/flows/", "post"): "create_flow",
    ("/api/v1/flows/", "get"): "list_flows",
    ("/api/v1/flows/{id}/", "get"): "get_flow",
    ("/api/v1/flows/{id}/", "patch"): "update_flow",
    ("/api/v1/flows/{id}/", "delete"): "delete_flow",
    ("/api/v1/flows/{id}/publish/", "post"): "publish_flow",
    ("/api/v1/flows/{id}/unpublish/", "post"): "unpublish_flow",
    ("/api/v1/flows/{id}/assistants/", "post"): "create_flow_assistant",
    ("/api/v1/flows/{id}/assistants/{assistant_id}/", "get"): "get_flow_assistant",
    ("/api/v1/flows/{id}/assistants/{assistant_id}/", "patch"): "update_flow_assistant",
    (
        "/api/v1/flows/{id}/assistants/{assistant_id}/",
        "delete",
    ): "delete_flow_assistant",
    ("/api/v1/flows/{id}/template-files/", "post"): "upload_flow_template_file",
    ("/api/v1/flows/{id}/template-files/{file_id}/", "delete"): (
        "delete_flow_template_file"
    ),
    ("/api/v1/flows/{id}/template-inspect/", "get"): "inspect_flow_template",
    (
        "/api/v1/flows/{id}/security-classification/preview",
        "post",
    ): "preview_flow_security_classification",
    ("/api/v1/flows/{id}/tool-options", "get"): "list_flow_tool_options",
    ("/api/v1/flows/{id}/step-kinds/", "get"): "get_flow_step_kinds",
    ("/api/v1/settings/flow-input-limits", "get"): "get_flow_input_limits",
    ("/api/v1/settings/flow-input-limits", "patch"): "update_flow_input_limits",
    (
        "/api/v1/settings/flow-mapped-execution-policy",
        "get",
    ): "get_mapped_execution_policy",
    (
        "/api/v1/settings/flow-mapped-execution-policy",
        "patch",
    ): "update_mapped_execution_policy",
    (
        "/api/v1/settings/flow-document-render-limits",
        "get",
    ): "get_flow_document_render_limits",
    (
        "/api/v1/settings/flow-document-render-limits",
        "patch",
    ): "update_flow_document_render_limits",
    ("/api/v1/settings/flow-runtime-policy", "get"): "get_flow_runtime_policy",
    ("/api/v1/settings/flow-runtime-policy", "patch"): "update_flow_runtime_policy",
    ("/api/v1/settings/flow-evidence-policy", "get"): "get_flow_evidence_policy",
    (
        "/api/v1/settings/flow-evidence-policy",
        "patch",
    ): "update_flow_evidence_policy",
    ("/api/v1/settings/flow-retention-policy", "get"): "get_flow_retention_policy",
    (
        "/api/v1/settings/flow-retention-policy",
        "patch",
    ): "update_flow_retention_policy",
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        "get",
    ): "get_flow_run_retention_policy",
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        "put",
    ): "replace_flow_run_retention_policy",
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files",
        "put",
    ): "replace_flow_run_input_file_retention",
}

REQUIRED_OPERATION_IDS: dict[tuple[str, str], str] = {
    **NON_RUNTIME_REQUIRED_OPERATION_IDS,
    **RUNTIME_REQUIRED_OPERATION_IDS,
    (
        "/api/v1/settings/flow-run-retention-policy/purge",
        "post",
    ): "purge_organization_flow_run_history",
    (
        "/api/v1/settings/flow-run-retention-policy/spaces/{space_id}/purge",
        "post",
    ): "purge_space_flow_run_history",
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/purge",
        "post",
    ): "purge_flow_run_history",
}


def test_flow_runtime_operation_ids_are_owned_by_endpoint_registry() -> None:
    assert set(NON_RUNTIME_REQUIRED_OPERATION_IDS).isdisjoint(
        RUNTIME_REQUIRED_OPERATION_IDS
    )
    assert set(NON_RUNTIME_REQUIRED_OPERATION_IDS.values()).isdisjoint(
        RUNTIME_REQUIRED_OPERATION_IDS.values()
    )


REQUIRED_ERROR_RESPONSES: dict[tuple[str, str], set[str]] = {
    ("/api/v1/flows/{id}/run-contract/check-json/", "post"): {
        "400",
        "403",
        "404",
        "422",
    },
    (
        "/api/v1/flows/{id}/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/step-kinds/",
        "get",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/published/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/run-contract/",
        "get",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/steps/{step_id}/runtime-files/",
        "post",
    ): {"400", "403", "404", "413", "415", "422", "503"},
    (
        "/api/v1/flows/{id}/runtime-files/{file_id}/",
        "delete",
    ): {"400", "403", "404", "409", "422"},
    (
        "/api/v1/flows/{id}/template-files/",
        "post",
    ): {"400", "403", "404", "413", "415", "422"},
    (
        "/api/v1/flows/{id}/template-files/{file_id}/",
        "delete",
    ): {"403", "404", "409", "422"},
    (
        "/api/v1/flows/{id}/template-inspect/",
        "get",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/flows/{id}/security-classification/preview",
        "post",
    ): {"400", "403", "404"},
    ("/api/v1/flows/{id}/tool-options", "get"): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/",
        "post",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/steps/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/cancel/",
        "post",
    ): {"403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/",
        "get",
    ): {"403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/",
        "patch",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve/",
        "post",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/",
        "post",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/resume/",
        "post",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/redispatch/",
        "post",
    ): {"403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/evidence/",
        "get",
    ): {"403", "404", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
        "get",
    ): {"400", "403", "404", "422", "503"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/",
        "post",
    ): {"403", "404", "410", "422"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/input-files/{file_id}/signed-url/",
        "post",
    ): {"403", "404", "410", "422"},
    (
        "/api/v1/settings/flow-input-limits",
        "get",
    ): {"403"},
    (
        "/api/v1/settings/flow-input-limits",
        "patch",
    ): {"400", "403", "422"},
    (
        "/api/v1/settings/flow-document-render-limits",
        "get",
    ): {"403"},
    (
        "/api/v1/settings/flow-document-render-limits",
        "patch",
    ): {"400", "403", "422"},
    (
        "/api/v1/settings/flow-runtime-policy",
        "get",
    ): {"403"},
    (
        "/api/v1/settings/flow-runtime-policy",
        "patch",
    ): {"400", "403", "422"},
    (
        "/api/v1/settings/flow-evidence-policy",
        "get",
    ): {"403"},
    (
        "/api/v1/settings/flow-evidence-policy",
        "patch",
    ): {"400", "403", "422"},
    (
        "/api/v1/settings/flow-retention-policy",
        "get",
    ): {"403"},
    (
        "/api/v1/settings/flow-retention-policy",
        "patch",
    ): {"400", "403", "422"},
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        "get",
    ): {"403", "404", "422"},
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        "put",
    ): {"400", "403", "404", "422"},
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files",
        "put",
    ): {"400", "403", "404", "422"},
}

FLOW_SETTINGS_INVALID_PAYLOAD_MESSAGES: dict[str, str] = {
    "/api/v1/settings/flow-input-limits": (
        "At least one flow input limit field must be provided."
    ),
    "/api/v1/settings/flow-document-render-limits": (
        "At least one flow document render limit field must be provided."
    ),
    "/api/v1/settings/flow-runtime-policy": (
        "At least one flow runtime policy field must be provided."
    ),
    "/api/v1/settings/flow-evidence-policy": (
        "At least one flow evidence policy field must be provided."
    ),
    "/api/v1/settings/flow-retention-policy": (
        "At least one flow retention policy field must be provided."
    ),
}

REQUIRED_TYPED_ERROR_CODES: dict[tuple[str, str], set[str]] = {
    ("/api/v1/flows/{id}/run-contract/check-json/", "post"): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/published/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/run-contract/",
        "get",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/steps/{step_id}/runtime-files/",
        "post",
    ): {"400", "403", "404", "413", "415", "503"},
    (
        "/api/v1/flows/{id}/runtime-files/{file_id}/",
        "delete",
    ): {"400", "403", "404", "409"},
    (
        "/api/v1/flows/{id}/template-files/",
        "post",
    ): {"400", "403", "404", "413", "415"},
    (
        "/api/v1/flows/{id}/template-files/{file_id}/",
        "delete",
    ): {"403", "404", "409"},
    (
        "/api/v1/flows/{id}/template-inspect/",
        "get",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/runs/",
        "post",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/steps/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/cancel/",
        "post",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/",
        "patch",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve/",
        "post",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/",
        "post",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/resume/",
        "post",
    ): {"400", "403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/redispatch/",
        "post",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/evidence/",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
        "get",
    ): {"400", "403", "404", "503"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/",
        "post",
    ): {"403", "404", "410"},
    (
        "/api/v1/flows/{id}/runs/{run_id}/input-files/{file_id}/signed-url/",
        "post",
    ): {"403", "404", "410"},
    ("/api/v1/settings/flow-input-limits", "get"): {"403"},
    ("/api/v1/settings/flow-input-limits", "patch"): {"400", "403"},
    ("/api/v1/settings/flow-document-render-limits", "get"): {"403"},
    (
        "/api/v1/settings/flow-document-render-limits",
        "patch",
    ): {"400", "403"},
    ("/api/v1/settings/flow-runtime-policy", "get"): {"403"},
    ("/api/v1/settings/flow-runtime-policy", "patch"): {"400", "403"},
    ("/api/v1/settings/flow-evidence-policy", "get"): {"403"},
    ("/api/v1/settings/flow-evidence-policy", "patch"): {"400", "403"},
    ("/api/v1/settings/flow-retention-policy", "get"): {"403"},
    ("/api/v1/settings/flow-retention-policy", "patch"): {"400", "403"},
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        "get",
    ): {"403", "404"},
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        "put",
    ): {"400", "403", "404"},
    (
        "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files",
        "put",
    ): {"400", "403", "404"},
}


def test_openapi_flow_consumer_paths_present(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    for path, methods in REQUIRED_PATHS.items():
        assert path in paths, f"Missing path {path}"
        available = {method.lower() for method in paths[path].keys()}
        missing = {method.lower() for method in methods} - available
        assert not missing, f"Missing methods for {path}: {sorted(missing)}"


def test_openapi_flow_operation_ids_are_pinned(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    for (path, method), expected_operation_id in REQUIRED_OPERATION_IDS.items():
        operation = paths[path][method]
        assert operation.get("operationId") == expected_operation_id


def test_openapi_flow_operation_ids_do_not_use_alias_suffix(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    alias_operation_ids = sorted(
        f"{method.upper()} {path}: {operation.get('operationId')}"
        for path, methods in paths.items()
        if isinstance(path, str) and path.startswith("/api/v1/flows/")
        for method, operation in methods.items()
        if isinstance(operation, dict)
        and str(operation.get("operationId", "")).endswith("_alias")
    )

    assert alias_operation_ids == []


def test_flow_routes_register_pinned_operation_ids(
    flow_route_operations: dict[tuple[str, str], str],
) -> None:
    missing = sorted(
        f"{method.upper()} {path}"
        for path, method in REQUIRED_OPERATION_IDS
        if (path, method) not in flow_route_operations
    )
    assert missing == []

    for route_key, expected_operation_id in REQUIRED_OPERATION_IDS.items():
        assert flow_route_operations[route_key] == expected_operation_id


def test_flow_routes_removed_flow_file_upload_route_absent(
    flow_route_operations: dict[tuple[str, str], str],
) -> None:
    removed_route = ("/api/v1/flows/{id}/files/", "post")
    removed_operation_id = "upload_flow" + "_file"

    assert removed_route not in flow_route_operations
    assert removed_operation_id not in set(flow_route_operations.values())


def test_openapi_legacy_flow_run_paths_absent(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    legacy_paths = sorted(
        path for path in paths if path.startswith("/api/v1/flow-runs")
    )
    assert not legacy_paths, f"Legacy flow-run paths must be absent: {legacy_paths}"


def test_openapi_removed_runtime_policy_surface_absent(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    # Keep removed public-surface tokens split so the strict absence grep catches
    # accidental real references while this test still guards the old names.
    removed_path = "/api/v1/flows/{id}/input" + "-policy/"
    removed_schema = "FlowInput" + "PolicyPublic"
    removed_field = "input" + "_policy"

    assert removed_path not in paths
    assert removed_schema not in schemas
    runtime_paths = schemas.get("FlowRuntimePathsPublic", {})
    assert removed_field not in runtime_paths.get("properties", {})


def test_flow_routes_removed_runtime_policy_route_absent(
    flow_route_operations: dict[tuple[str, str], str],
) -> None:
    removed_path = "/api/v1/flows/{id}/input" + "-policy/"
    assert (removed_path, "get") not in flow_route_operations


def test_openapi_flow_consumer_operations_have_docs(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    for path, methods in REQUIRED_PATHS.items():
        for method in methods:
            operation = paths[path][method.lower()]
            summary = operation.get("summary")
            description = operation.get("description")
            assert isinstance(summary, str) and summary.strip(), (
                f"{method.upper()} {path} is missing summary"
            )
            assert isinstance(description, str) and description.strip(), (
                f"{method.upper()} {path} is missing description"
            )


def test_openapi_all_flow_operations_have_reviewable_dx_docs(
    openapi_spec: dict,
) -> None:
    short_descriptions: list[str] = []
    for path, method, operation in _iter_flow_operations(openapi_spec):
        description = str(operation.get("description") or "").strip()
        if len(description) < 150:
            short_descriptions.append(
                f"{method.upper()} {path} ({operation.get('operationId')})"
            )

    assert short_descriptions == []


def test_openapi_flow_status_and_history_document_content_boundary(
    openapi_spec: dict,
) -> None:
    for path in (
        "/api/v1/flows/{id}/runs/",
        "/api/v1/flows/{id}/runs/{run_id}/status/",
    ):
        description = str(_get_operation(openapi_spec, path, "get").get("description"))
        assert "terminal errors" in description


def test_openapi_flow_run_status_names_where_the_result_delivery_stands(
    openapi_spec: dict,
) -> None:
    path = "/api/v1/flows/{id}/runs/{run_id}/status/"
    operation = _get_operation(openapi_spec, path, "get")
    assert "`result_delivery`" in str(operation.get("description"))
    schema = _resolve_component_ref(
        openapi_spec,
        operation["responses"]["200"]["content"]["application/json"]["schema"],
    )
    delivery = _resolve_component_ref(
        openapi_spec,
        next(
            option
            for option in schema["properties"]["result_delivery"]["anyOf"]
            if "$ref" in option
        ),
    )
    assert delivery["properties"]["state"]["enum"] == [
        "sending",
        "retry_scheduled",
        "delivered",
        "dead_lettered",
    ]
    assert {"url", "headers", "body", "payload_ref"}.isdisjoint(delivery["properties"])


def test_openapi_result_redelivery_declares_the_integrity_refusal(
    openapi_spec: dict,
) -> None:
    path = _path_for_operation_id(openapi_spec, "redeliver_flow_run_webhook_delivery")
    response = _get_operation(openapi_spec, path, "post")["responses"]["400"]
    example = response["content"]["application/json"]["example"]
    assert example["code"] == "flow_definition_checksum_mismatch"


def test_openapi_step_kinds_name_the_step_that_sends_the_run_result(
    openapi_spec: dict,
) -> None:
    option = openapi_spec["components"]["schemas"]["FlowStepKindOptionPublic"]
    kind = _resolve_component_ref(openapi_spec, option["properties"]["kind"])
    assert "send_run_result" in kind["enum"]
    assert "`send_run_result` (the finished run's result" in str(
        option["properties"]["kind"].get("description")
    )


def test_openapi_flow_run_list_filters_to_the_callers_own_runs(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "get")
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
    mine = parameters["mine"]
    assert mine["in"] == "query"
    assert mine.get("required", False) is False
    assert mine["schema"]["type"] == "boolean"
    assert mine["schema"]["default"] is False
    assert "module session" in mine["description"]


def test_openapi_all_flow_request_bodies_have_examples(
    openapi_spec: dict,
) -> None:
    missing_examples: list[str] = []
    for path, method, operation in _iter_flow_operations(openapi_spec):
        request_body = operation.get("requestBody", {})
        if not isinstance(request_body, dict):
            continue
        content = request_body.get("content", {})
        if not isinstance(content, dict) or "application/json" not in content:
            continue
        json_content = {"application/json": content["application/json"]}
        if not _content_has_example(openapi_spec, json_content):
            missing_examples.append(
                f"{method.upper()} {path} ({operation.get('operationId')})"
            )

    assert missing_examples == []


def test_openapi_flow_error_examples_follow_openapi_media_object_rules(
    openapi_spec: dict,
) -> None:
    invalid_media_objects: list[str] = []
    for path, method, operation in _iter_flow_operations(openapi_spec):
        for status_code, response in operation.get("responses", {}).items():
            if not isinstance(response, dict):
                continue
            content = response.get("content", {})
            if not isinstance(content, dict):
                continue
            for media_type, media_object in content.items():
                if not isinstance(media_object, dict):
                    continue
                if "example" in media_object and "examples" in media_object:
                    invalid_media_objects.append(
                        f"{method.upper()} {path} {status_code} {media_type}"
                    )

    assert invalid_media_objects == []


def test_openapi_flow_settings_invalid_payload_examples_match_runtime_code(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    for path, expected_message in FLOW_SETTINGS_INVALID_PAYLOAD_MESSAGES.items():
        response = paths[path]["patch"]["responses"]["400"]
        media_object = response["content"]["application/json"]
        example = media_object["example"]
        assert example["message"] == expected_message
        assert example["code"] == FLOW_SETTINGS_INVALID_PAYLOAD_CODE


def test_openapi_flow_settings_update_requests_reject_unknown_fields(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    strict_request_schemas = {
        "FlowDocumentRenderLimitsUpdate",
        "FlowEvidencePolicyUpdate",
        "FlowInputLimitsUpdate",
        "FlowRetentionPolicyUpdate",
        "FlowRunRetentionPolicyReplaceRequest",
        "FlowRuntimePolicyUpdate",
    }

    missing_strict_contract = [
        schema_name
        for schema_name in sorted(strict_request_schemas)
        if schemas.get(schema_name, {}).get("additionalProperties") is not False
    ]

    assert missing_strict_contract == []


def test_openapi_flow_input_audio_count_separates_effective_response_from_reset(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    public_schema = schemas["FlowInputLimitsPublic"]
    update_schema = schemas["FlowInputLimitsUpdate"]

    public_audio_count = public_schema["properties"]["audio_max_files_per_run"]
    assert "audio_max_files_per_run" in public_schema["required"]
    assert public_audio_count["type"] == "integer"
    assert public_audio_count["minimum"] == 1
    assert public_audio_count["maximum"] == 100
    assert not _schema_allows_null(public_audio_count)

    update_audio_count = update_schema["properties"]["audio_max_files_per_run"]
    assert "audio_max_files_per_run" not in update_schema.get("required", [])
    assert _schema_allows_null(update_audio_count)
    assert "use the default audio ceiling" in update_audio_count["description"]


def test_openapi_tenant_update_public_does_not_expose_raw_flow_settings(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    schema = schemas.get("TenantUpdatePublic", {})

    assert "flow_settings" not in schema.get("properties", {})
    assert schema.get("additionalProperties") is False


def test_openapi_flow_evidence_policy_update_rejects_null_flags(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    schema = schemas.get("FlowEvidencePolicyUpdate", {})

    assert schema.get("additionalProperties") is False
    required_fields = set(schema.get("required", []))
    properties = schema.get("properties", {})
    flag_fields = (
        "allow_space_admin_raw_export_class3",
        "allow_run_owner_raw_export_class3",
        "allow_service_key_raw_export_class3",
    )

    for field_name in flag_fields:
        property_schema = properties.get(field_name, {})
        assert field_name not in required_fields
        assert property_schema.get("type") == "boolean"
        assert property_schema.get("nullable") is not True
        assert not _schema_allows_null(property_schema)
        assert "default" not in property_schema

    example = schema.get("example", {})
    assert example
    assert all(value is not None for value in example.values())


def test_openapi_flow_retention_policy_is_default_off_and_strictly_bounded(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    public_schema = schemas["FlowRetentionPolicyPublic"]
    update_schema = schemas["FlowRetentionPolicyUpdate"]
    public_properties = public_schema["properties"]
    update_properties = update_schema["properties"]

    assert set(public_properties) == {
        "run_debug_evidence_days",
        "flow_runtime_upload_abandonment_days",
    }
    assert set(update_properties) == {
        "run_debug_evidence_days",
        "flow_runtime_upload_abandonment_days",
    }
    assert set(public_schema["required"]) == set(public_properties)
    assert update_schema.get("additionalProperties") is False
    assert update_schema.get("required", []) == []

    for field_name in (
        "run_debug_evidence_days",
        "flow_runtime_upload_abandonment_days",
    ):
        for properties in (public_properties, update_properties):
            property_schema = properties[field_name]
            integer_schema = next(
                option
                for option in property_schema["anyOf"]
                if option.get("type") == "integer"
            )
            assert integer_schema["minimum"] == 1
            assert integer_schema["maximum"] == 2555
            assert _schema_allows_null(property_schema)
        assert "default" not in property_schema

    policy_schema = schemas["FlowRunRetentionPolicy"]
    assert policy_schema.get("additionalProperties") is False
    assert set(policy_schema["required"]) == {"days"}
    assert set(policy_schema["properties"]) == {"days"}
    assert policy_schema["properties"]["days"]["minimum"] == 1
    assert policy_schema["properties"]["days"]["maximum"] == 2555

    replace_schema = schemas["FlowRunRetentionPolicyReplaceRequest"]
    assert replace_schema.get("additionalProperties") is False
    assert replace_schema["required"] == ["policy"]
    assert _schema_allows_null(replace_schema["properties"]["policy"])


def test_openapi_flow_retention_descriptions_require_explicit_admin_purge(
    openapi_spec: dict,
) -> None:
    operations = (
        _get_operation(openapi_spec, "/api/v1/settings/flow-retention-policy", "get"),
        _get_operation(openapi_spec, "/api/v1/settings/flow-retention-policy", "patch"),
        _get_operation(
            openapi_spec,
            "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
            "get",
        ),
        _get_operation(
            openapi_spec,
            "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
            "put",
        ),
    )
    descriptions = "\n".join(
        str(operation.get("description", "")) for operation in operations
    )
    normalized = descriptions.lower()

    assert "caps every flow" in normalized
    assert "shorter" in normalized
    assert "explicit administrator" in normalized
    assert "saving" in normalized
    assert "never deletes" in normalized or "never schedules deletion" in normalized
    assert "automatic deletion" not in normalized
    assert "scheduled pass" not in normalized

    schemas = openapi_spec["components"]["schemas"]
    for schema_name in ("FlowRetentionPolicyPublic", "FlowRetentionPolicyUpdate"):
        properties = schemas[schema_name]["properties"]
        for field_name in (
            "run_debug_evidence_days",
            "flow_runtime_upload_abandonment_days",
        ):
            assert "purge eligibility" in properties[field_name]["description"].lower()

    projection_descriptions = [
        schemas[schema_name]["properties"]["run_history_retention"]["description"]
        for schema_name in ("FlowSparsePublic", "FlowPublic")
    ]
    for description in projection_descriptions:
        normalized_description = description.lower()
        assert "explicit administrator purge" in normalized_description
        assert "automatic flow run-history deletion" not in normalized_description
        assert "matching classification" not in normalized_description
        assert "minimum/no-purge" not in normalized_description

    flow_update_description = _get_operation(
        openapi_spec, "/api/v1/flows/{id}/", "patch"
    )["description"].lower()
    assert "operational retention is managed separately" in flow_update_description

    for schema_name in (
        "FlowCreateRequest",
        "PartialFlowUpdateRequest",
        "FlowSparsePublic",
        "FlowPublic",
    ):
        assert "data_retention_days" not in schemas[schema_name]["properties"]

    template_delete_description = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/template-files/{file_id}/",
        "delete",
    )["description"].lower()
    assert "administrator-requested purge" in template_delete_description
    assert "reclaimed by retention" not in template_delete_description


def test_openapi_flow_retention_preview_and_confirmation_are_exact_contracts(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    assert "FlowRetentionOrganizationPreviewRequest" not in schemas
    assert "FlowRetentionChangeConfirmationPublic" not in schemas
    assert "FlowRetentionImpactPreviewPublic" not in schemas


def test_openapi_flow_retention_surfaces_are_disambiguated(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    organization_retention = paths["/api/v1/settings/flow-retention-policy"]["get"]
    organization_description = str(
        organization_retention.get("description", "")
    ).lower()
    assert "debug evidence" in organization_description
    assert "space's time" in organization_description
    assert "/api/v1/settings/flow-run-retention-policy" not in paths
    assert "wi-19" not in organization_description
    assert "/api/v1/settings/flow-retention-policy/preview" not in paths
    assert "/api/v1/settings/flow-classification-retention-policies" not in paths


def test_openapi_flow_retention_has_no_review_queue_or_mode(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec["paths"]
    assert not [path for path in paths if path.endswith("/review-queue")]
    assert "/api/v1/settings/flow-run-retention-policy/spaces/{space_id}" not in paths
    schemas = openapi_spec["components"]["schemas"]
    assert "FlowRunRetentionReviewPage" not in schemas
    assert "FlowRunRetentionMode" not in schemas


def test_openapi_flow_classification_retention_policy_contract(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    assert "FlowClassificationRetentionPolicyPublic" not in schemas
    assert "FlowClassificationRetentionPoliciesPublic" not in schemas
    assert "FlowClassificationRetentionPolicyUpdate" not in schemas


def test_openapi_all_flow_success_responses_have_examples(
    openapi_spec: dict,
) -> None:
    missing_examples: list[str] = []
    for path, method, operation in _iter_flow_operations(openapi_spec):
        for status_code, response in operation.get("responses", {}).items():
            if not str(status_code).startswith("2"):
                continue
            if not isinstance(response, dict):
                continue
            content = response.get("content", {})
            if not isinstance(content, dict) or not content:
                continue
            if not _content_has_example(openapi_spec, content):
                missing_examples.append(
                    f"{method.upper()} {path} {status_code} "
                    f"({operation.get('operationId')})"
                )

    assert missing_examples == []


def test_openapi_all_flow_error_responses_have_examples(
    openapi_spec: dict,
) -> None:
    missing_examples: list[str] = []
    for path, method, operation in _iter_flow_operations(openapi_spec):
        for status_code, response in operation.get("responses", {}).items():
            if str(status_code).startswith("2") or str(status_code) == "422":
                continue
            if not isinstance(response, dict):
                continue
            content = response.get("content", {})
            if not isinstance(content, dict) or not content:
                continue
            if not _content_has_example(openapi_spec, content):
                missing_examples.append(
                    f"{method.upper()} {path} {status_code} "
                    f"({operation.get('operationId')})"
                )

    assert missing_examples == []


def test_openapi_flow_explicit_examples_validate_against_schemas(
    openapi_spec: dict,
) -> None:
    failures: list[str] = []
    for path, method, operation in _iter_flow_operations(openapi_spec):
        request_body = operation.get("requestBody", {})
        if isinstance(request_body, dict):
            for example_name, schema, example in _iter_explicit_openapi_examples(
                request_body.get("content", {})
            ):
                errors = sorted(
                    _validate_openapi_example(
                        openapi_spec=openapi_spec,
                        schema=schema,
                        example=example,
                    )
                )
                failures.extend(
                    f"{method.upper()} {path} request {example_name}: {message}"
                    for message in errors
                )

        for status_code, response in operation.get("responses", {}).items():
            if not isinstance(response, dict):
                continue
            for example_name, schema, example in _iter_explicit_openapi_examples(
                response.get("content", {})
            ):
                errors = sorted(
                    _validate_openapi_example(
                        openapi_spec=openapi_spec,
                        schema=schema,
                        example=example,
                    )
                )
                failures.extend(
                    f"{method.upper()} {path} response {status_code} "
                    f"{example_name}: {message}"
                    for message in errors
                )

    assert failures == []


def test_openapi_flow_schema_examples_validate_against_schemas(
    openapi_spec: dict,
) -> None:
    failures: list[str] = []
    for schema_name, schema in (
        openapi_spec.get("components", {}).get("schemas", {}).items()
    ):
        if not isinstance(schema_name, str) or not schema_name.startswith("Flow"):
            continue
        if not isinstance(schema, dict):
            continue
        if "example" not in schema:
            continue
        errors = sorted(
            _validate_openapi_example(
                openapi_spec=openapi_spec,
                schema=schema,
                example=schema["example"],
            )
        )
        failures.extend(f"{schema_name}: {message}" for message in errors)

    assert failures == []


def test_openapi_flow_run_control_paths_include_flow_and_run_ids(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    targets = (
        ("/api/v1/flows/{id}/runs/{run_id}/cancel/", "post"),
        ("/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/", "get"),
        (
            "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/",
            "patch",
        ),
        (
            "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve/",
            "post",
        ),
        (
            "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/",
            "post",
        ),
        (
            "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/resume/",
            "post",
        ),
        ("/api/v1/flows/{id}/runs/{run_id}/redispatch/", "post"),
        ("/api/v1/flows/{id}/runs/{run_id}/evidence/", "get"),
    )
    for path, method in targets:
        operation = paths[path][method]
        params = operation.get("parameters", [])
        names = {param.get("name") for param in params if isinstance(param, dict)}
        assert {"id", "run_id"} <= names, (
            f"{method.upper()} {path} must declare path params id and run_id"
        )
        if "{step_id}" in path:
            assert "step_id" in names, (
                f"{method.upper()} {path} must declare path param step_id"
            )
        if "{checkpoint_id}" in path:
            assert "checkpoint_id" in names, (
                f"{method.upper()} {path} must declare path param checkpoint_id"
            )


def test_openapi_flow_consumer_error_contracts(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    for (path, method), expected_codes in REQUIRED_ERROR_RESPONSES.items():
        responses = paths[path][method].get("responses", {})
        missing = expected_codes - set(responses.keys())
        assert not missing, (
            f"{method.upper()} {path} missing response codes: {sorted(missing)}"
        )


def test_openapi_flow_consumer_typed_error_schemas(openapi_spec: dict) -> None:
    paths = openapi_spec.get("paths", {})
    for (path, method), expected_codes in REQUIRED_TYPED_ERROR_CODES.items():
        responses = paths[path][method].get("responses", {})
        for code in expected_codes:
            payload = responses.get(code, {})
            content = payload.get("content", {})
            app_json = content.get("application/json", {})
            schema = app_json.get("schema", {})
            resolved = _resolve_component_ref(openapi_spec, schema)
            assert schema, f"{method.upper()} {path} {code} must include JSON schema"
            assert resolved.get("title") == "GeneralError", (
                f"{method.upper()} {path} {code} should use GeneralError schema"
            )


def test_openapi_flow_request_validation_responses_use_general_error(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    checked: list[str] = []
    for (path, method), expected_codes in REQUIRED_ERROR_RESPONSES.items():
        if "422" not in expected_codes:
            continue
        response = paths[path][method].get("responses", {}).get("422", {})
        schema = (
            response.get("content", {}).get("application/json", {}).get("schema", {})
        )
        resolved = _resolve_component_ref(openapi_spec, schema)
        assert schema, f"{method.upper()} {path} 422 must include JSON schema"
        assert resolved.get("title") == "GeneralError", (
            f"{method.upper()} {path} 422 should use GeneralError schema"
        )
        checked.append(f"{method.upper()} {path}")

    assert checked


def test_openapi_flow_consumer_schemas_present(openapi_spec: dict) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    missing = REQUIRED_SCHEMAS - set(schemas.keys())
    assert not missing, f"Missing OpenAPI schemas: {sorted(missing)}"


def test_openapi_flow_review_checkpoint_schema_is_public_contract(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowRunReviewCheckpointPublic", {})
    )
    properties = schema.get("properties", {})

    assert {
        "id",
        "tenant_id",
        "flow_id",
        "flow_run_id",
        "step_id",
        "step_order",
        "attempt_no",
        "state",
        "revision",
        "schema_version",
        "original_payload_json",
        "current_payload_json",
        "step_label",
        "review_mode",
        "output_type",
        "output_contract",
        "next_step_ids",
        "requester_user_id",
        "requester_principal_type",
        "requester_service_principal",
        "decided_by_user_id",
        "decided_by_principal_type",
        "decided_by_service_principal",
        "edited_at",
        "approved_at",
        "rejected_at",
        "resumed_at",
        "cancelled_at",
        "expires_at",
        "expired_at",
        "created_at",
        "updated_at",
    } <= set(properties)
    assert "requester_service_id" not in properties
    assert "decided_by_service_id" not in properties
    assert "step_snapshot_available" not in properties
    assert "resume_idempotency_key" not in properties
    assert {"review_mode", "output_type"} <= set(schema.get("required", []))


def test_openapi_flow_review_checkpoint_schema_documents_consumer_snapshot(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowRunReviewCheckpointPublic", {})
    )
    properties = schema.get("properties", {})

    output_contract = properties.get("output_contract", {})
    expires_at = properties.get("expires_at", {})
    assert "step_snapshot_available" not in properties
    assert "step_snapshot_available" not in output_contract.get("description", "")
    assert "legacy checkpoint" not in output_contract.get("description", "")
    assert "output contract" in output_contract.get("description", "").lower()
    assert "submission deadline" in expires_at.get("description", "")
    assert "background reconciler" in expires_at.get("description", "")
    assert "Approved checkpoints" in expires_at.get("description", "")


def test_openapi_run_contract_guides_consumer_forms_uploads_and_review(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/run-contract/",
        "get",
    )
    description = operation.get("description", "")
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_contract = schemas.get("FlowRunContractPublic", {}).get("properties", {})
    final_output = schemas.get("FlowFinalOutputContractPublic", {}).get(
        "properties", {}
    )
    form_field = schemas.get("FormFieldPublic", {}).get("properties", {})
    review_step = schemas.get("FlowReviewStepContractPublic", {}).get("properties", {})
    upload_policy = schemas.get("FlowRuntimeUploadPolicyPublic", {}).get(
        "properties", {}
    )

    assert "step_inputs[step_id].file_ids" in description
    assert "actual file size" in description
    assert "progress events continue" in description
    assert "terminal output type" in description
    assert "steps_requiring_review" in description
    assert "expires_after_seconds" in description
    assert "awaiting_review" in description
    assert "generated file download" in run_contract["final_output"]["description"]
    assert "actual file size" in run_contract["runtime_upload_policy"]["description"]
    assert "without progress" in run_contract["runtime_upload_policy"]["description"]
    assert "artifact" in final_output["delivery"]["description"]
    assert "generated file download" in final_output["output_type"]["description"]
    assert "input_payload_json" in form_field["name"]["description"]
    form_field_type_values = _extract_enum_values(openapi_spec, form_field["type"])
    assert form_field_type_values == {
        field_type.value for field_type in FlowFormFieldType
    }
    assert form_field_type_values == {
        "text",
        "multiselect",
        "number",
        "date",
        "select",
        "list",
    }
    assert "review screens" in run_contract["steps_requiring_review"]["description"]
    assert "empty list" in run_contract["steps_requiring_review"]["description"]
    assert "Review behavior" in review_step["review_mode"]["description"]
    assert "output contract" in review_step["output_contract"]["description"]
    assert "expires_after_seconds" in review_step
    assert (
        "Effective review window" in review_step["expires_after_seconds"]["description"]
    )
    assert (
        "before the run reaches awaiting_review"
        in review_step["expires_after_seconds"]["description"]
    )
    assert "timeout" in upload_policy["min_timeout_seconds"]["description"].lower()
    assert "actual file size" in upload_policy["seconds_per_mebibyte"]["description"]
    assert "no-progress timeout" in upload_policy["max_timeout_seconds"]["description"]
    assert "progress" in upload_policy["idle_timeout_seconds"]["description"]


def test_openapi_distinguishes_mixed_run_inputs_from_json_check(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec["components"]["schemas"]
    create = schemas["FlowRunCreateRequest"]["properties"]
    check = schemas["FlowRunJsonCheckRequest"]["properties"]
    contract = _get_operation(openapi_spec, "/api/v1/flows/{id}/run-contract/", "get")
    start = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")

    for description in (
        contract["description"],
        start["description"],
        create["input_payload_json"]["description"],
    ):
        for key in (
            "form_fields",
            "requires_text_input",
            "json_input.keys",
            "step_inputs",
        ):
            assert key in description
    assert "steps_requiring_input" in create["step_inputs"]["description"]
    assert "step_inputs[step_id].file_ids" in create["step_inputs"]["description"]
    assert "check-json/" in start["description"]
    assert "json_input.check_references" in start["description"]
    assert "published_flow_version" in check["expected_flow_version"]["description"]
    assert "json_input.keys" in check["input_payload_json"]["description"]
    assert "only" in check["input_payload_json"]["description"]
    assert set(check) == {"expected_flow_version", "input_payload_json"}


def test_openapi_run_submission_documents_missing_credentials(
    openapi_spec: dict,
) -> None:
    for method, path in (
        ("get", "/api/v1/flows/{id}/run-contract/"),
        ("post", "/api/v1/flows/{id}/run-contract/check-json/"),
        ("post", "/api/v1/flows/{id}/steps/{step_id}/runtime-files/"),
        ("post", "/api/v1/flows/{id}/runs/"),
    ):
        responses = _get_operation(openapi_spec, path, method)["responses"]
        example = responses["401"]["content"]["application/json"]["example"]
        assert example["code"] == "authentication_error"
        assert example["eneo_error_code"] == ErrorCodes.AUTHENTICATION_ERROR.value


def test_openapi_run_input_errors_name_the_field_or_step(openapi_spec: dict) -> None:
    for path in (
        "/api/v1/flows/{id}/runs/",
        "/api/v1/flows/{id}/run-contract/check-json/",
    ):
        operation = _get_operation(openapi_spec, path, "post")
        description = operation["responses"]["400"]["description"]
        assert "flow_run_stale_version" in description
        assert "flow_input_required_field_missing" in description
        assert "context.field_name" in description
    start = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")
    description = start["responses"]["400"]["description"]
    assert "`context.step_id`" in description
    assert "`context.step_ids`" in description
    assert "flow_run_input_payload_too_large" in description
    assert "flow_run_input_exceeds_limit" in description
    assert "context.max_inline_text_bytes" in description
    assert "context.ceiling" in description


def test_openapi_run_contract_response_schemas_are_closed(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_contract_schemas = {
        "FlowFinalOutputContractPublic",
        "FlowLiveTranscriptionAvailabilityPublic",
        "FlowJsonInputStepPublic",
        "FlowReviewStepContractPublic",
        "FlowRunContractPublic",
        "FlowRuntimeInputContractPublic",
        "FlowRuntimeUploadPolicyPublic",
        "FlowSecurityClassificationPublic",
        "FlowSpeakerLabelsOptionPublic",
        "FlowTemplateReadinessPublic",
        "FlowTranscriptionContractPublic",
        "FormFieldPublic",
    }

    missing_closed_schema = [
        schema_name
        for schema_name in sorted(run_contract_schemas)
        if schemas.get(schema_name, {}).get("additionalProperties") is not False
    ]

    assert missing_closed_schema == []


def test_openapi_run_contract_documents_the_spaces_security_classification(
    openapi_spec: dict,
) -> None:
    field = openapi_spec["components"]["schemas"]["FlowRunContractPublic"][
        "properties"
    ]["security_classification"]
    classification = _resolve_component_ref(openapi_spec, _non_null_schema(field))

    assert _schema_allows_null(field)
    assert set(classification["properties"]) == {
        "name",
        "description",
        "security_level",
    }
    assert set(classification["required"]) == {"name", "security_level"}
    assert "turned security classifications off" in field["description"]


def test_openapi_documents_transcription_options_and_the_run_speaker_choice(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec["components"]["schemas"]
    transcription = _resolve_component_ref(
        openapi_spec,
        _non_null_schema(
            schemas["FlowRunContractPublic"]["properties"]["transcription"]
        ),
    )
    live = schemas["FlowLiveTranscriptionAvailabilityPublic"]["properties"]
    speaker_choice = schemas["FlowRunCreateRequest"]["properties"]["speaker_labels"]
    speaker_bound = schemas["FlowRunCreateRequest"]["properties"]["max_speakers"]
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")
    unprocessable = operation["responses"]["422"]["content"]["application/json"]

    assert set(transcription["properties"]) == {
        "live",
        "speaker_labels",
        "max_speakers",
        "single_recording",
    }
    assert (
        "Send the flag only when"
        in transcription["properties"]["single_recording"]["description"]
    )
    assert set(schemas["FlowMaxSpeakersOptionPublic"]["properties"]) == {
        "form_field",
        "participants_field",
        "default",
    }
    assert {
        (option.get("type"), option.get("minimum")) for option in speaker_bound["anyOf"]
    } == {("integer", 1), ("null", None)}
    assert "upper bound" in speaker_bound["description"]
    assert set(live) == {"available", "reason"}
    assert _extract_enum_values(openapi_spec, _non_null_schema(live["reason"])) == {
        "transcription_disabled",
        "model_unavailable",
        "live_model_unavailable",
        "model_not_realtime",
    }
    speaker_labels = schemas["FlowSpeakerLabelsOptionPublic"]
    assert set(speaker_labels["properties"]) == set(speaker_labels["required"])
    assert set(speaker_labels["properties"]) == {
        "selectable",
        "required",
        "default",
        "unavailable_reason",
    }
    assert _extract_enum_values(
        openapi_spec,
        _non_null_schema(speaker_labels["properties"]["unavailable_reason"]),
    ) == {"not_chosen", "picked_unavailable"}
    assert {option.get("type") for option in speaker_choice["anyOf"]} == {
        "boolean",
        "null",
    }
    assert "run contract" in speaker_choice["description"]
    assert "flow_run_speaker_labels_not_selectable" in operation["description"]
    assert "flow_run_max_speakers_not_available" in operation["description"]
    assert unprocessable["schema"] == {"$ref": "#/components/schemas/GeneralError"}


def test_openapi_flow_run_status_capabilities_guides_consumer_lifecycle(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/runs/status-capabilities/",
        "get",
    )
    description = operation.get("description", "")
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    capability_schema = schemas.get("FlowRunStatusCapabilitiesPublic", {})
    capabilities = capability_schema.get("properties", {})
    row_component = schemas.get("FlowRunStatusCapabilityPublic", {})
    row_schema = row_component.get("properties", {})

    assert capability_schema.get("additionalProperties") is False
    assert row_component.get("additionalProperties") is False
    assert capability_schema.get(
        "example"
    ) == flow_run_status_capabilities_public().model_dump(mode="json")
    assert "canonical Flow run status capability table" in description
    assert "should_poll" in description
    assert "can_request_redispatch" in description
    assert "redispatched_count: 0" in description
    assert "hard-coding status groups" in capabilities["statuses"]["description"]
    assert (
        "Recommended status filter order" in capabilities["filter_order"]["description"]
    )
    assert "continue polling" in row_schema["should_poll"]["description"]
    assert "cancel endpoint" in row_schema["is_cancellable"]["description"]
    assert (
        "server-gated by staleness"
        in row_schema["can_request_redispatch"]["description"]
    )


def test_openapi_flow_step_review_policy_documents_authoring_contract(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    request_schema = schemas.get("FlowStepUpdateRequest", {}).get("properties", {})
    public_schema = schemas.get("FlowStepPublic", {}).get("properties", {})
    review_policy_schema = schemas.get("FlowStepReviewPolicy", {}).get("properties", {})

    request_description = str(request_schema["review_policy"].get("description", ""))
    public_description = str(public_schema["review_policy"].get("description", ""))
    mode_description = str(review_policy_schema["mode"].get("description", ""))
    expiry_description = str(
        review_policy_schema["expires_after_seconds"].get("description", "")
    )

    for description in (request_description, public_description):
        assert "human-in-the-loop checkpoint" in description
        assert "`view`" in description
        assert "`edit`" in description
        assert "downstream steps continue" in description
        assert "outbound delivery output modes" in description

    assert "`view` pauses the run" in mode_description
    assert "replace the output used by downstream steps" in mode_description
    assert "14 days" in expiry_description


def test_flow_step_retrieval_policy_is_typed_at_request_and_openapi_boundary(
    openapi_spec: dict,
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        FlowStepCreateRequest.model_validate(
            {
                "assistant_id": "00000000-0000-0000-0000-000000000001",
                "step_order": 1,
                "input_source": "flow_input",
                "input_type": "text",
                "output_mode": "http_post",
                "output_type": "text",
                "output_config": {
                    "url": "https://example.test/delivery",
                    "retrieval_policy": {"version": "1", "mode": "fail_closed"},
                },
            }
        )

    assert any(error["loc"] == ("output_config",) for error in exc_info.value.errors())

    schemas = openapi_spec.get("components", {}).get("schemas", {})
    output_config = schemas["FlowStepUpdateRequest"]["properties"]["output_config"]
    object_schema = next(
        option
        for option in output_config["anyOf"]
        if isinstance(option, dict) and option.get("type") == "object"
    )
    assert object_schema["additionalProperties"] is True
    retrieval_policy = object_schema["properties"]["retrieval_policy"]
    assert retrieval_policy["additionalProperties"] is False
    assert set(retrieval_policy["required"]) == {"version", "mode"}
    assert retrieval_policy["properties"]["version"]["const"] == 1
    assert set(retrieval_policy["properties"]["mode"]["enum"]) == {
        "best_effort",
        "fail_closed",
    }


def test_openapi_flow_create_takes_no_steps(openapi_spec: dict) -> None:
    # Each step runs an assistant the flow owns, which exists only once the
    # flow does: a new flow is created empty and its steps set by an update.
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    create_schema = schemas["FlowCreateRequest"]
    assert "steps" not in create_schema["properties"]
    assert create_schema["additionalProperties"] is False
    with pytest.raises(ValidationError):
        FlowCreateRequest.model_validate(
            {
                "space_id": "00000000-0000-0000-0000-000000000001",
                "name": "x",
                "steps": [],
            }
        )


def test_openapi_flow_step_update_uses_step_update_request_schema(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    update_schema = schemas.get("FlowStepUpdateRequest", {})
    partial_update_schema = schemas.get("PartialFlowUpdateRequest", {})

    update_id = update_schema.get("properties", {}).get("id", {})
    assert any(
        isinstance(option, dict) and option.get("format") == "uuid"
        for option in update_id.get("anyOf", [])
    )
    assert _schema_allows_null(update_id)

    steps_schema = partial_update_schema.get("properties", {}).get("steps", {})
    step_items: dict | None = None
    for option in steps_schema.get("anyOf", []):
        if isinstance(option, dict) and option.get("type") == "array":
            items = option.get("items", {})
            if isinstance(items, dict):
                step_items = items
                break
    assert step_items is not None
    assert step_items.get("$ref") == "#/components/schemas/FlowStepUpdateRequest"


def test_openapi_runtime_paths_expose_review_checkpoint_templates(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    runtime_paths = schemas.get("FlowRuntimePathsPublic", {}).get("properties", {})

    review_paths_ref = runtime_paths["review_checkpoints"]
    review_paths = _resolve_component_ref(openapi_spec, review_paths_ref)
    review_properties = review_paths.get("properties", {})

    assert review_paths.get("title") == "FlowReviewCheckpointRuntimePathsPublic"
    assert {
        "active_template",
        "edit_template",
        "approve_template",
        "reject_template",
        "resume_template",
        "approve_and_continue_template",
    } <= set(review_properties)
    assert "{run_id}" in review_properties["active_template"]["description"]
    assert "{checkpoint_id}" in review_properties["edit_template"]["description"]
    assert "{checkpoint_id}" in review_properties["approve_template"]["description"]
    assert "{checkpoint_id}" in review_properties["reject_template"]["description"]
    assert "{checkpoint_id}" in review_properties["resume_template"]["description"]
    assert "`edited_value`" in review_properties["edit_template"]["description"]
    assert (
        "expected_checkpoint_revision"
        in review_properties["approve_template"]["description"]
    )
    assert (
        "expected_checkpoint_revision"
        in review_properties["resume_template"]["description"]
    )
    assert (
        "Idempotency-Key"
        in review_properties["approve_and_continue_template"]["description"]
    )
    assert "upload_flow_file" not in runtime_paths
    assert (
        "step_inputs[step_id].file_ids"
        in runtime_paths["upload_step_runtime_file_template"]["description"]
    )
    assert (
        "same file id"
        in runtime_paths["upload_step_runtime_file_template"]["description"]
    )
    assert "{file_id}" in runtime_paths["delete_runtime_file_template"]["description"]
    assert (
        "409 conflict" in runtime_paths["delete_runtime_file_template"]["description"]
    )
    assert "committed before" in runtime_paths["create_run"]["description"]
    assert "immediately poll" in runtime_paths["create_run"]["description"]
    assert "{run_id}" in runtime_paths["cancel_run_template"]["description"]
    assert "{run_id}" in runtime_paths["redispatch_run_template"]["description"]
    assert (
        FLOW_EVIDENCE_SERVICE_KEY_PERMISSION_RECIPE
        in runtime_paths["evidence_template"]["description"]
    )
    assert "{run_id}" in runtime_paths["export_evidence_template"]["description"]
    assert "reason" in runtime_paths["export_evidence_template"]["description"]
    assert (
        "POST template" in runtime_paths["artifact_signed_url_template"]["description"]
    )
    assert (
        "SignedURLRequest"
        in runtime_paths["artifact_signed_url_template"]["description"]
    )
    assert (
        "runtime_input_file_ids"
        in runtime_paths["input_file_signed_url_template"]["description"]
    )


def test_openapi_signed_url_request_bounds_expiry(openapi_spec: dict) -> None:
    expires_in = openapi_spec["components"]["schemas"]["SignedURLRequest"][
        "properties"
    ]["expires_in"]

    assert type(expires_in["exclusiveMinimum"]) in (int, float)
    assert {
        key: value for key, value in expires_in.items() if key != "description"
    } == {
        "default": 3600,
        "exclusiveMinimum": 0,
        "maximum": 86400,
        "title": "Expires In",
        "type": "integer",
    }
    assert "seconds" in expires_in["description"]


def test_openapi_runtime_paths_example_matches_operation_paths(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    runtime_schema = schemas.get("FlowRuntimePublic", {})
    example = runtime_schema.get("example", {})
    assert isinstance(example, dict)
    flow_id = str(example["id"])
    runtime_paths = example.get("runtime_paths", {})
    assert isinstance(runtime_paths, dict)

    assert runtime_paths == build_flow_runtime_paths(
        flow_id,
        api_prefix="/api/v1",
    ).model_dump(mode="json")
    assert _runtime_path_field_paths() == set(RUNTIME_PATH_FIELD_OPERATIONS)

    for field_path, operation in RUNTIME_PATH_FIELD_OPERATIONS.items():
        openapi_path = _path_for_operation_id_and_method(
            openapi_spec,
            operation_id=operation.operation_id,
            method=operation.method,
        )
        expected_path = openapi_path.replace("{id}", flow_id)
        if operation.query_suffix is not None:
            expected_path = f"{expected_path}{operation.query_suffix}"
        assert _runtime_path_value(runtime_paths, field_path) == expected_path


def test_openapi_flow_evidence_403_documents_service_key_permission_layers(
    openapi_spec: dict,
) -> None:
    for path in (
        "/api/v1/flows/{id}/runs/{run_id}/evidence/",
        "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
    ):
        operation = _get_operation(openapi_spec, path, "get")
        forbidden = operation.get("responses", {}).get("403", {})
        description = forbidden.get("description", "")

        assert FLOW_EVIDENCE_SERVICE_KEY_PERMISSION_RECIPE in description
        assert "insufficient_scope" in description
        assert "insufficient_resource_permission" in description
        assert "flow_run_evidence_forbidden" in description


def test_openapi_evidence_export_documents_the_flow_s_own_switch(
    openapi_spec: dict,
) -> None:
    export = _get_operation(
        openapi_spec, "/api/v1/flows/{id}/runs/{run_id}/evidence/export", "get"
    )
    view = _get_operation(
        openapi_spec, "/api/v1/flows/{id}/runs/{run_id}/evidence/", "get"
    )

    assert "metadata_json.evidence_policy.allow_export" in export["description"]
    assert (
        "flow_run_evidence_export_disabled" in export["responses"]["403"]["description"]
    )
    # Viewing evidence is not an export: the switch does not refuse it.
    assert (
        "flow_run_evidence_export_disabled"
        not in view["responses"]["403"]["description"]
    )


def test_openapi_runtime_discovery_response_schemas_are_closed(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    runtime_discovery_schemas = {
        "FlowReviewCheckpointRuntimePathsPublic",
        "FlowRuntimePathsPublic",
        "FlowRuntimePublic",
    }

    missing_closed_schema = [
        schema_name
        for schema_name in sorted(runtime_discovery_schemas)
        if schemas.get(schema_name, {}).get("additionalProperties") is not False
    ]

    assert missing_closed_schema == []


def test_openapi_review_checkpoint_endpoint_docs_guide_human_in_loop_clients(
    openapi_spec: dict,
) -> None:
    active_operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/",
        "get",
    )
    edit_operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/",
        "patch",
    )
    resume_operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/resume/",
        "post",
    )
    approve_operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve/",
        "post",
    )
    reject_operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/",
        "post",
    )
    active_description = active_operation.get("description", "")
    edit_description = edit_operation.get("description", "")
    approve_description = approve_operation.get("description", "")
    reject_description = reject_operation.get("description", "")
    resume_description = resume_operation.get("description", "")

    assert "status` is `awaiting_review`" in active_description
    assert "step_snapshot_available" not in active_description
    assert "legacy checkpoint" not in active_description
    assert "without reading the mutable flow draft" in active_description
    assert "service-owned `sk_` key" in active_description
    assert "resource_permissions.flows = write" in active_description
    assert "rather than auto-approve" in active_description
    assert "same key" in active_description
    assert "submission deadline" in active_description
    assert "flow_review_expired" in active_description
    assert "background reconciler" in active_description
    assert "approval happens before `expires_at`" in active_description
    assert (
        "the corrected step output itself, not the payload envelope" in edit_description
    )
    assert "flow_review_edit_not_allowed" in edit_description
    assert "typed_io_contract_violation" in edit_description
    assert "payload_field" in edit_description
    assert "flow_review_stale_revision" in edit_description
    assert "resource_permissions.flows = write" in edit_description
    assert "before the checkpoint `expires_at` deadline" in edit_description
    assert "committed before the response" in edit_description
    assert "returned id or revision" in edit_description
    assert "resume remains valid" in approve_description
    assert "before the checkpoint `expires_at` deadline" in reject_description
    assert "202 Accepted" in resume_description
    assert "Idempotency-Key" in resume_description
    assert "approved checkpoint revision" in resume_description
    assert "after the original `expires_at`" in resume_description
    assert "flow_run_abandoned" in resume_description
    assert "flow_review_cancelled" in resume_description
    assert "writes no terminal" in resume_description
    assert "resource_permissions.flows = write" in resume_description
    assert "committed before the response" in resume_description

    edit_400 = edit_operation["responses"]["400"]
    edit_400_text = str(edit_400)
    assert "typed_io_contract_violation" in edit_400_text
    assert "context.step_id" in edit_400_text
    assert "context.payload_field" in edit_400_text
    edit_400_examples = edit_400["content"]["application/json"]["examples"]
    assert (
        edit_400_examples["typed_io_contract_violation"]["value"]["code"]
        == "typed_io_contract_violation"
    )
    assert (
        edit_400_examples["flow_review_stale_revision"]["value"]["code"]
        == "flow_review_stale_revision"
    )
    assert (
        "current_checkpoint_revision"
        in edit_400_examples["flow_review_stale_revision"]["value"]["context"]
    )
    expired_context = edit_400_examples["flow_review_expired"]["value"]["context"]
    assert "checkpoint_id" in expired_context
    assert expired_context["state"] == "awaiting_review"
    assert "expires_at" in expired_context

    edit_200_example = edit_operation["responses"]["200"]["content"][
        "application/json"
    ]["example"]
    assert edit_200_example["state"] == "edited"
    assert edit_200_example["revision"] == 2
    assert edit_200_example["edited_at"] is not None
    assert edit_200_example["current_payload_json"] == {
        "text": '{"answer": "Edited answer."}',
        "structured": {"answer": "Edited answer."},
    }

    approve_200_example = approve_operation["responses"]["200"]["content"][
        "application/json"
    ]["example"]
    assert approve_200_example["state"] == "approved"
    assert approve_200_example["revision"] == 3
    assert approve_200_example["approved_at"] is not None

    reject_200_example = reject_operation["responses"]["200"]["content"][
        "application/json"
    ]["example"]
    assert reject_200_example["state"] == "rejected"
    assert reject_200_example["revision"] == 3
    assert reject_200_example["rejected_at"] is not None

    resume_request_example = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowRunReviewCheckpointResumeRequest", {})
        .get("example", {})
    )
    resume_202_example = resume_operation["responses"]["202"]["content"][
        "application/json"
    ]["example"]
    assert resume_request_example["expected_checkpoint_revision"] == 3
    assert resume_202_example["checkpoint"]["state"] == "resumed"
    assert resume_202_example["checkpoint"]["revision"] == 4
    assert resume_202_example["checkpoint"]["approved_at"] is not None
    assert resume_202_example["checkpoint"]["resumed_at"] is not None
    assert resume_202_example["run"]["status"] == "queued"


def test_openapi_active_review_checkpoint_response_is_nullable(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/",
        "get",
    )
    response_schema = (
        operation.get("responses", {})
        .get("200", {})
        .get("content", {})
        .get("application/json", {})
        .get("schema", {})
    )
    options = response_schema.get("anyOf") or response_schema.get("oneOf") or []

    assert any(
        option.get("$ref") == "#/components/schemas/FlowRunReviewCheckpointPublic"
        for option in options
        if isinstance(option, dict)
    )
    assert any(
        option.get("type") == "null" for option in options if isinstance(option, dict)
    )


def test_openapi_resume_review_checkpoint_uses_idempotency_header(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/resume/",
        "post",
    )
    parameters = operation.get("parameters", [])
    idempotency_parameters = [
        parameter
        for parameter in parameters
        if isinstance(parameter, dict)
        and parameter.get("name") == "Idempotency-Key"
        and parameter.get("in") == "header"
    ]

    assert len(idempotency_parameters) == 1
    parameter = idempotency_parameters[0]
    assert parameter.get("required") is True
    assert parameter.get("schema", {}).get("type") == "string"
    description = parameter.get("description", "")
    assert description.startswith("Required caller-supplied idempotency key")
    # The length bound and both rejection codes are typed errors, not schema
    # constraints, so the description is the only place a client can learn them.
    assert "1 to 255 characters" in description
    assert "flow_review_idempotency_key_required" in description
    assert "flow_run_invalid_idempotency_key" in description
    for path_parameter_name in ("id", "run_id", "checkpoint_id"):
        path_parameter = _find_parameter(
            operation, name=path_parameter_name, location="path"
        )
        assert path_parameter.get("required") is True


def test_openapi_flow_public_run_and_step_expose_result_files(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    for component_name in ("FlowRunPublic", "FlowRunStepPublic"):
        properties = schemas.get(component_name, {}).get("properties", {})
        result_files = _resolve_component_ref(
            openapi_spec, properties.get("result_files", {})
        )
        items = _resolve_component_ref(openapi_spec, result_files.get("items", {}))

        assert result_files.get("type") == "array"
        assert items.get("title") == "FlowRunStepResultFile"

    evidence_properties = schemas.get("FlowRunEvidenceResponse", {}).get(
        "properties", {}
    )
    assert "result_files" in evidence_properties


def test_openapi_flow_run_result_is_closed_and_exhaustively_discriminated(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_properties = schemas.get("FlowRunPublic", {}).get("properties", {})
    assert "output_payload_json" not in run_properties

    result_schema = run_properties.get("result", {})
    result_options = result_schema.get("anyOf", [])
    discriminated = next(
        option
        for option in result_options
        if isinstance(option, dict) and isinstance(option.get("oneOf"), list)
    )
    expected_variants = {
        "artifact": "FlowRunArtifactResultPublic",
        "file_backed_text": "FlowRunFileBackedTextResultPublic",
        "inline_text": "FlowRunInlineTextResultPublic",
        "outbound_http": "FlowRunOutboundHttpResultPublic",
        "structured": "FlowRunStructuredResultPublic",
    }
    discriminator = discriminated.get("discriminator", {})
    assert discriminator.get("propertyName") == "kind"
    assert discriminator.get("mapping") == {
        kind: f"#/components/schemas/{component}"
        for kind, component in expected_variants.items()
    }
    assert {
        str(option.get("$ref", "")).removeprefix("#/components/schemas/")
        for option in discriminated["oneOf"]
        if isinstance(option, dict)
    } == set(expected_variants.values())

    for kind, component_name in expected_variants.items():
        component = schemas.get(component_name, {})
        assert component.get("additionalProperties") is False
        assert "kind" in component.get("required", [])
        assert _extract_enum_values(
            openapi_spec,
            component.get("properties", {}).get("kind", {}),
        ) == {kind}

    structured_properties = schemas["FlowRunStructuredResultPublic"]["properties"]
    assert structured_properties["value"].get("$ref") == (
        "#/components/schemas/JsonValue"
    )
    outbound_properties = schemas["FlowRunOutboundHttpResultPublic"]["properties"]
    assert set(outbound_properties) == {"kind", "delivery_status"}
    assert _extract_enum_values(
        openapi_spec,
        outbound_properties["delivery_status"],
    ) == {"pending", "delivered", "dead_lettered"}


def test_openapi_file_backed_text_describes_result_kind_and_availability(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_contract = schemas["FlowRunContractPublic"]["properties"]
    final_output = schemas["FlowFinalOutputContractPublic"]["properties"]
    file_backed = schemas["FlowRunFileBackedTextResultPublic"]["properties"]

    for description in (
        run_contract["final_output"]["description"],
        final_output["output_type"]["description"],
        final_output["delivery"]["description"],
    ):
        assert "FlowRunPublic.result.kind" in description
        assert "inline_text" in description
        assert "file_backed_text" in description

    preview_description = file_backed["preview"]["description"]
    file_description = file_backed["file"]["description"]
    assert "incomplete" in preview_description
    assert "content_purged" in preview_description
    assert "available" in file_description
    assert "content_purged" in file_description
    assert "410" in file_description


def test_openapi_flow_run_public_exposes_structured_error(openapi_spec: dict) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_properties = schemas.get("FlowRunPublic", {}).get("properties", {})
    assert "error_message" not in run_properties

    error_property = run_properties.get("error", {})
    error_options = error_property.get("anyOf") or error_property.get("oneOf") or []
    structured_error_ref = next(
        option
        for option in error_options
        if isinstance(option, dict) and option.get("type") != "null"
    )
    error_schema = _resolve_component_ref(openapi_spec, structured_error_ref)

    assert error_schema.get("title") == "FlowRunError"
    assert {"code", "message", "retryable"}.issubset(
        set(error_schema.get("required", []))
    )
    assert error_schema.get("additionalProperties") is False
    assert "Clients should branch on `code`" in error_schema.get("description", "")

    retryable_schema = error_schema.get("properties", {}).get("retryable", {})
    assert retryable_schema.get("type") == "boolean"
    assert retryable_schema.get("readOnly") is True
    assert "new logical run" in retryable_schema.get("description", "")
    assert "automatically" in retryable_schema.get("description", "")

    code_schema = _resolve_component_ref(
        openapi_spec,
        error_schema.get("properties", {}).get("code", {}),
    )
    assert _extract_enum_values(openapi_spec, code_schema) == {
        code.value for code in FLOW_RUN_TERMINAL_ERROR_CODES
    }
    assert "pattern" not in code_schema
    assert "Stable machine-readable run error code" in code_schema.get(
        "description", ""
    )

    details_property = error_schema.get("properties", {}).get("details", {})
    details_options = (
        details_property.get("anyOf") or details_property.get("oneOf") or []
    )
    structured_details_ref = next(
        option
        for option in details_options
        if isinstance(option, dict) and option.get("type") != "null"
    )
    details_schema = _resolve_component_ref(openapi_spec, structured_details_ref)
    assert details_schema.get("title") == "FlowRunErrorDetails"
    assert details_schema.get("additionalProperties") is False
    assert set(details_schema.get("properties", {})) == {
        "recovery",
        "abandonment",
        "step_description",
        "provider_call_evidence_gap",
        # Step-timeout facts: where the budget ran out and what had finished.
        "phase",
        "completed_items",
        "total_items",
        "provider_work_may_have_completed",
        "transcription_failure_kind",
        "transcription_service_reason",
        "transcription_stage",
        "transcription_queue_position",
        # The level that refuses a step's tool, what a tool said when it
        # answered that it failed, and that a tool may have been called before
        # an error whose code alone would be retryable.
        "tool_refusal",
        "tool_error_text",
        "tool_call_possible",
        # Why no speaker identification service could label the run's speakers.
        "speaker_service_gap",
        "summarization_rounds",
        "summarization_records",
        "summarization_bytes",
        # Budget facts from an admission or structured-output refusal.
        "measured_bytes",
        "ceiling_bytes",
        # Where and which rule a value broke in a step's input or output contract.
        "contract_violation",
        # Which Word template field could not be filled, from which step, and why.
        "template_fill",
        # The status and host an HTTP step's service answered with.
        "http_status",
        "http_host",
    }
    violation_ref = next(
        option
        for option in details_schema["properties"]["contract_violation"]["anyOf"]
        if option.get("type") != "null"
    )
    violation_schema = _resolve_component_ref(openapi_spec, violation_ref)
    assert violation_schema.get("additionalProperties") is False
    assert set(violation_schema["required"]) == {"side", "schema_rule", "json_pointer"}
    violation_properties = violation_schema["properties"]
    assert set(violation_properties) == {"side", "schema_rule", "json_pointer"}
    assert violation_properties["side"]["enum"] == ["input", "output"]
    assert violation_properties["schema_rule"]["maxLength"] == 80
    assert violation_properties["schema_rule"]["pattern"]
    assert violation_properties["json_pointer"]["maxLength"] == 400
    assert violation_properties["json_pointer"]["pattern"]
    recovery_ref = next(
        option
        for option in details_schema["properties"]["recovery"]["anyOf"]
        if option.get("type") != "null"
    )
    recovery_schema = _resolve_component_ref(openapi_spec, recovery_ref)
    assert set(recovery_schema["required"]) == {"reason", "heartbeat_at", "expires_at"}
    assert (
        recovery_schema["properties"]["reason"]["const"]
        == "execution_heartbeat_expired"
    )
    for field in ("heartbeat_at", "expires_at"):
        assert recovery_schema["properties"][field]["format"] == "date-time"
    stalled_example = next(
        example
        for example in error_schema["examples"]
        if example["code"] == "flow_worker_stalled"
    )
    from eneo.flows.flow_run_error import FlowRunError

    stalled_error = FlowRunError.model_validate(stalled_example)
    assert stalled_error.details.recovery.reason == "execution_heartbeat_expired"
    assert stalled_error.retryable is False
    abandonment_schema = _resolve_component_ref(
        openapi_spec,
        next(
            option
            for option in details_schema["properties"]["abandonment"]["anyOf"]
            if option.get("type") != "null"
        ),
    )
    assert set(abandonment_schema["required"]) == {"wait", "anchor_at", "deadline"}
    assert _extract_enum_values(
        openapi_spec, abandonment_schema["properties"]["wait"]
    ) == {
        "approved_review",
        "exhausted_dispatch",
    }
    for field in ("anchor_at", "deadline"):
        assert abandonment_schema["properties"][field]["format"] == "date-time"
    abandoned_error = FlowRunError.model_validate(
        next(
            example
            for example in error_schema["examples"]
            if example["code"] == "flow_run_abandoned"
        )
    )
    assert abandoned_error.details.abandonment.wait == "approved_review"
    assert abandoned_error.details.abandonment.checkpoint_id is not None
    assert abandoned_error.retryable is False
    phase_property = details_schema["properties"]["phase"]
    assert openapi_spec["components"]["schemas"]["TranscriptionFailureKind"][
        "enum"
    ] == ["input", "capacity", "provider", "internal", "cancelled"]
    for example in error_schema["examples"]:
        from eneo.flows.flow_run_error import FlowRunError

        assert FlowRunError.model_validate(example).retryable is False
    phase_options = phase_property.get("anyOf") or phase_property.get("oneOf") or []
    phase_ref = next(
        option
        for option in phase_options
        if isinstance(option, dict) and option.get("type") != "null"
    )
    phase_schema = _resolve_component_ref(openapi_spec, phase_ref)
    assert phase_schema.get("title") == "FlowStepPhase"
    assert set(phase_schema.get("enum", [])) == {
        "input_resolution",
        "transcription",
        "retrieval",
        "provider_request",
        "mapped_item",
        "finalization",
        "step_execution",
    }
    for field in ("measured_bytes", "ceiling_bytes", "completed_items", "total_items"):
        assert field not in details_schema.get("required", [])
        assert details_schema["properties"][field]["anyOf"] == [
            {"minimum": 0, "type": "integer"},
            {"type": "null"},
        ]

    gap_property = details_schema["properties"]["provider_call_evidence_gap"]
    gap_options = gap_property.get("anyOf") or gap_property.get("oneOf") or []
    gap_ref = next(
        option
        for option in gap_options
        if isinstance(option, dict) and option.get("type") != "null"
    )
    gap_schema = _resolve_component_ref(openapi_spec, gap_ref)
    assert gap_schema.get("title") == "ProviderCallEvidenceGap"
    assert gap_schema.get("additionalProperties") is False
    assert set(gap_schema.get("properties", {})) == {
        "call_id",
        "ordinal",
        "provider_request_hash",
        "provider_response_id",
        "outcome",
        "num_tokens_input",
        "num_tokens_output",
    }
    assert set(gap_schema.get("required", [])) == {"outcome"}


def test_openapi_provider_call_evidence_is_typed_and_cursor_paginated(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/provider-calls/",
        "get",
    )
    assert operation.get("operationId") == "list_flow_run_provider_calls"

    parameters = {
        parameter["name"]: parameter for parameter in operation.get("parameters", [])
    }
    limit_schema = parameters["limit"]["schema"]
    assert limit_schema.get("default") == 100
    assert limit_schema.get("minimum") == 1
    assert limit_schema.get("maximum") == 500
    assert parameters["after_event_id"]["in"] == "query"
    assert parameters["attempt_id"]["in"] == "query"

    response_schema = operation["responses"]["200"]["content"]["application/json"][
        "schema"
    ]
    page_schema = _resolve_component_ref(openapi_spec, response_schema)
    assert page_schema.get("additionalProperties") is False
    assert set(page_schema.get("required", [])) == {
        "items",
        "count",
        "total_count",
        "has_more",
        "next_after_event_id",
    }

    item_ref = page_schema["properties"]["items"]["items"]
    item_schema = _resolve_component_ref(openapi_spec, item_ref)
    assert item_schema.get("additionalProperties") is False
    assert "evidence_source" not in item_schema["properties"]
    assert "mapped_source_id" in item_schema.get("required", [])
    assert "requested_capabilities" in item_schema.get("required", [])
    assert item_schema["properties"]["request_schema_version"]["const"] == 2
    assert item_schema["properties"]["requested_model"]["minLength"] == 1
    assert any(
        branch.get("minLength") == 1
        for branch in item_schema["properties"]["provider"]["anyOf"]
    )
    capability_property = item_schema["properties"]["requested_capabilities"]
    assert _extract_enum_values(
        openapi_spec,
        capability_property["items"],
    ) == {"image_input", "reasoning", "structured_output", "tool_calling"}
    capability_description = capability_property.get("description", "")
    assert "request intent" in capability_description
    assert "not proof of provider support" in capability_description
    assert "[] means none were requested" in capability_description
    assert _extract_enum_values(
        openapi_spec,
        item_schema["properties"]["status"],
    ) == {"started", "completed", "rejected", "outcome_unknown"}
    assert _extract_enum_values(
        openapi_spec,
        item_schema["properties"]["mapped_execution_mode"],
    ) == {"per_item", "per_source"}


def test_openapi_flow_run_public_exposes_strict_dispatch_lifecycle(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_schema = schemas.get("FlowRunPublic", {})
    run_properties = run_schema.get("properties", {})
    dispatch_fields = {
        "dispatch_pending_since",
        "dispatch_attempt_count",
        "dispatch_last_attempt_at",
        "dispatch_last_error",
        "dispatch_next_attempt_at",
        "dispatched_at",
        "dispatch_exhausted_at",
    }

    assert dispatch_fields.issubset(set(run_properties))
    assert "dispatch_attempt_count" in set(run_schema.get("required", []))
    assert not (dispatch_fields - {"dispatch_attempt_count"}).intersection(
        set(run_schema.get("required", []))
    )
    assert run_properties["dispatch_attempt_count"].get("type") == "integer"
    assert run_properties["dispatch_attempt_count"].get("minimum") == 0
    for field_name in dispatch_fields - {"dispatch_attempt_count"}:
        options = (
            run_properties[field_name].get("anyOf")
            or run_properties[field_name].get("oneOf")
            or []
        )
        assert any(option.get("type") == "null" for option in options)

    error_options = (
        run_properties["dispatch_last_error"].get("anyOf")
        or run_properties["dispatch_last_error"].get("oneOf")
        or []
    )
    error_ref = next(option for option in error_options if "$ref" in option)
    error_schema = _resolve_component_ref(openapi_spec, error_ref)
    error_properties = error_schema.get("properties", {})

    assert error_schema.get("title") == "FlowRunDispatchError"
    assert error_schema.get("additionalProperties") is False
    assert set(error_schema.get("required", [])) == {
        "kind",
        "code",
        "retryable",
        "message",
    }
    assert _extract_enum_values(openapi_spec, error_properties["kind"]) == {
        kind.value for kind in FlowRunDispatchErrorKind
    }
    assert _extract_enum_values(openapi_spec, error_properties["code"]) == {
        FlowApiErrorCode.RUN_DISPATCH_FAILED.value,
        FlowApiErrorCode.RUN_MISSING_PRINCIPAL.value,
    }
    assert error_properties["schema_version"].get("const") == 1
    assert error_properties["message"].get("maxLength") == 512
    assert "never a raw broker" in error_properties["message"].get("description", "")

    redispatch_schema = schemas.get("FlowRunRedispatchResponse", {})
    redispatch_example = FlowRunRedispatchResponse.model_validate(
        FLOW_RUN_REDISPATCH_RESPONSE_EXAMPLE
    )
    assert redispatch_schema.get("example") == redispatch_example.model_dump(
        mode="json",
        exclude_none=True,
    )
    redispatch_run = FLOW_RUN_REDISPATCH_RESPONSE_EXAMPLE["run"]
    assert redispatch_run["status"] == "queued"
    assert redispatch_run["dispatch_attempt_count"] == 1
    assert redispatch_run["dispatch_last_attempt_at"] is not None
    assert redispatch_run["dispatched_at"] is not None
    assert redispatch_run["dispatch_next_attempt_at"] is not None

    request_schema = schemas.get("FlowRunRedispatchRequest", {})
    assert request_schema.get("additionalProperties") is False
    assert request_schema.get("required", []) == []
    expected_exhaustion = request_schema.get("properties", {}).get(
        "expected_dispatch_exhausted_at", {}
    )
    assert "retried request cannot rearm" in expected_exhaustion.get("description", "")
    assert FlowRunRedispatchRequest().expected_dispatch_exhausted_at is None

    redispatch_operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/redispatch/",
        "post",
    )
    conflict_examples = _error_example_values(
        redispatch_operation,
        status_code="409",
    )
    assert conflict_examples[FlowApiErrorCode.RUN_REDISPATCH_CONFLICT.value][
        "code"
    ] == (FlowApiErrorCode.RUN_REDISPATCH_CONFLICT.value)
    assert conflict_examples[FlowApiErrorCode.RUN_REDISPATCH_CONFLICT.value][
        "eneo_error_code"
    ] == int(ErrorCodes.CONFLICT)
    audit_unavailable_examples = _error_example_values(
        redispatch_operation,
        status_code="503",
    )
    assert (
        audit_unavailable_examples[
            FlowApiErrorCode.RUN_REDISPATCH_AUDIT_UNAVAILABLE.value
        ]["code"]
        == FlowApiErrorCode.RUN_REDISPATCH_AUDIT_UNAVAILABLE.value
    )


def test_openapi_flow_run_public_does_not_expose_legacy_user_mirror(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    run_properties = schemas.get("FlowRunPublic", {}).get("properties", {})

    assert "user_id" not in run_properties


def test_openapi_flow_pagination_response_shape_is_current(
    openapi_spec: dict,
) -> None:
    targets = {
        "/api/v1/flows/": ("OffsetPaginatedResponse_FlowSparsePublic_", set()),
        "/api/v1/flows/{id}/runs/": ("FlowRunListPublic", {"status_counts"}),
    }
    schemas = openapi_spec.get("components", {}).get("schemas", {})

    for path, (expected_component, extra_fields) in targets.items():
        operation = _get_operation(openapi_spec, path, "get")
        response_schema = (
            operation.get("responses", {})
            .get("200", {})
            .get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        assert response_schema.get("$ref") == (
            f"#/components/schemas/{expected_component}"
        )
        component = schemas.get(expected_component, {})
        assert set(component.get("properties", {})) == {
            "items",
            "count",
            "has_more",
            *extra_fields,
        }
        assert set(component.get("required", [])) == {
            "items",
            "count",
            "has_more",
            *extra_fields,
        }

    assert "PaginatedResponse_FlowSparsePublic_" not in schemas
    assert "PaginatedResponse_FlowRunSummaryPublic_" not in schemas


def test_openapi_flow_run_list_counts_by_default_and_says_null_when_asked_not_to(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "get")
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
    option = parameters["include_status_counts"]
    assert option["in"] == "query"
    assert option.get("required", False) is False
    assert option["schema"]["type"] == "boolean"
    assert option["schema"]["default"] is True

    component = openapi_spec["components"]["schemas"]["FlowRunListPublic"]
    # Still always present, so a client reads the key without guessing; null
    # only for a caller that asked not to count.
    assert "status_counts" in component["required"]
    assert component["properties"]["status_counts"]["anyOf"] == [
        {"$ref": "#/components/schemas/FlowRunStatusCountsPublic"},
        {"type": "null"},
    ]


def test_openapi_flow_run_create_schema_has_request_example(openapi_spec: dict) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowRunCreateRequest", {})
    )
    example = schema.get("example")
    assert isinstance(example, dict), (
        "FlowRunCreateRequest schema must include an example"
    )
    assert "input_payload_json" in example


def test_openapi_flow_run_create_example_shape_is_consumer_valid(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowRunCreateRequest", {})
    )
    example = schema.get("example", {})
    assert isinstance(example, dict), (
        "FlowRunCreateRequest example must be a JSON object"
    )
    assert set(example.keys()) <= {
        "expected_flow_version",
        "input_payload_json",
        "step_inputs",
    }

    assert isinstance(example.get("expected_flow_version"), int)

    input_payload_json = example.get("input_payload_json")
    assert isinstance(input_payload_json, dict), (
        "FlowRunCreateRequest.example.input_payload_json must be a JSON object"
    )
    step_inputs = example.get("step_inputs")
    assert isinstance(step_inputs, dict)
    assert step_inputs, (
        "FlowRunCreateRequest.example.step_inputs must include at least one step"
    )


def test_openapi_flow_run_create_schema_removes_top_level_file_ids(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowRunCreateRequest", {})
    )
    properties = schema.get("properties", {})
    assert "file_ids" not in properties
    assert "step_inputs" in properties


def test_openapi_flow_run_create_schema_documents_step_file_routing(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    create_properties = schemas.get("FlowRunCreateRequest", {}).get("properties", {})
    step_run_input = schemas.get("StepRunInput", {}).get("properties", {})

    assert set(step_run_input) == {
        "file_ids",
        "live_transcript_id",
        "single_recording",
        "streamed",
    }
    assert "streamed" in step_run_input["live_transcript_id"]["description"]
    assert "one recording" in step_run_input["single_recording"]["description"]
    assert {"type": "string", "format": "uuid"} in step_run_input["live_transcript_id"][
        "anyOf"
    ]
    assert "run contract" in create_properties["expected_flow_version"]["description"]
    assert "form_fields" in create_properties["input_payload_json"]["description"]
    assert "Per-step runtime inputs" in create_properties["step_inputs"]["description"]
    assert "route uploads" in create_properties["step_inputs"]["description"]
    assert "specific step" in step_run_input["file_ids"]["description"]


def _non_null_schema(schema: dict) -> dict:
    for option in schema.get("anyOf", []) or []:
        if isinstance(option, dict) and option.get("type") != "null":
            return option
    return schema


def test_openapi_http_test_schema_uses_typed_transport_contract(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    request_properties = schemas["HttpTestRequest"]["properties"]
    response_properties = schemas["HttpTestResponse"]["properties"]

    assert request_properties["config"] == {
        "$ref": "#/components/schemas/HttpAuthoredConfig"
    }
    assert set(_extract_enum_values(openapi_spec, request_properties["method"])) == {
        "GET",
        "POST",
    }

    preview_schema = _resolve_component_ref(
        openapi_spec, _non_null_schema(response_properties["request_preview"])
    )
    assert set(preview_schema["required"]) == {
        "body_preview",
        "headers",
        "method",
        "url",
    }
    assert set(
        _extract_enum_values(openapi_spec, preview_schema["properties"]["method"])
    ) == {
        "GET",
        "POST",
    }

    error_values = _extract_enum_values(openapi_spec, response_properties["error_code"])
    assert "HTTP_INVALID_URL" in error_values
    assert "HTTP_VARIABLE_RESOLUTION_FAILED" in error_values
    assert "HTTP_UNRESOLVED_STORED_SECRET" in error_values
    assert "INVALID_CONFIG" not in error_values
    assert "HTTP_SSRF_BLOCKED" not in error_values

    bearer_token_schema = schemas["HttpAuthBearer"]["properties"]["token"]
    secret_options = [
        _resolve_component_ref(openapi_spec, option)
        for option in bearer_token_schema.get("anyOf", [])
        if isinstance(option, dict)
    ]
    assert any(
        option.get("properties", {}).get("$secret", {}).get("const") == "stored"
        for option in secret_options
    )
    assert set(
        _extract_enum_values(
            openapi_spec, schemas["HttpAuthoredConfig"]["properties"]["response_format"]
        )
    ) == {"text", "json"}


def test_openapi_security_classification_preview_is_a_closed_typed_contract(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/security-classification/preview",
        "post",
    )
    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert request_schema == {
        "$ref": "#/components/schemas/FlowSecurityClassificationPreviewRequest"
    }
    request = schemas["FlowSecurityClassificationPreviewRequest"]
    assert request["additionalProperties"] is False
    steps = _non_null_schema(request["properties"]["steps"])
    assert steps["items"] == {"$ref": "#/components/schemas/FlowStepUpdateRequest"}
    # The service owns the step limit and its documented refusal; a typed
    # bound would answer with a generic 422 first.
    assert "maxItems" not in steps
    # A flow of the largest size uses at most that many assistants.
    assert request["properties"]["assistants"]["maxItems"] == MAX_FLOW_AUTHORING_STEPS
    candidate = schemas["FlowSecurityClassificationAssistantCandidate"]
    assert candidate["properties"]["update"] == {
        "$ref": "#/components/schemas/FlowAssistantUpdateRequest"
    }
    # A preview writes nothing, so its candidates carry no revision fence.
    assert (
        "expected_revision" not in schemas["FlowAssistantUpdateRequest"]["properties"]
    )
    with pytest.raises(ValidationError):
        FlowSecurityClassificationAssistantCandidate.model_validate(
            {
                "assistant_id": "00000000-0000-4000-8000-000000000001",
                "update": {"expected_revision": 0},
            }
        )

    violation = schemas["FlowStepSecurityClassificationViolationPublic"]["properties"]
    assert _extract_enum_values(openapi_spec, violation["code"]) == {
        "flow_step_tool_arguments_classification_write_down",
        "flow_step_security_classification_mismatch",
        "flow_step_output_classification_write_down",
    }
    assert _extract_enum_values(openapi_spec, violation["cause"]) == {
        "reads",
        "external_source",
        "knowledge",
        "space",
    }
    step = schemas["FlowStepSecurityClassificationPublic"]
    assert {
        "step_order",
        "reads",
        "input_level",
        "external_source_level",
        "knowledge_level",
        "required_model_level",
        "model_level",
        "qualifying_model_ids",
        "effective_output_level",
        "output_floor",
        "violation",
    } <= set(step["properties"])
    too_large = operation["responses"]["413"]["content"]["application/json"]["example"]
    assert too_large["code"] == "flow_request_body_too_large"
    assert too_large["context"] == {"max_bytes": MAX_FLOW_AUTHORING_REQUEST_BYTES}
    response = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert response == {
        "$ref": "#/components/schemas/FlowSecurityClassificationPreviewPublic"
    }
    description = str(operation["description"])
    assert "does not save" in description
    assert "writes no audit" in description


def test_openapi_flow_runtime_mutation_requests_reject_unknown_fields(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    strict_request_schemas = {
        "FlowAssistantCreateRequest",
        "FlowCreateRequest",
        "FlowStepUpdateRequest",
        "HttpTestRequest",
        "PartialFlowUpdateRequest",
        "FlowRunCreateRequest",
        "FlowRunReviewCheckpointApproveRequest",
        "FlowRunReviewCheckpointEditRequest",
        "FlowRunReviewCheckpointRejectRequest",
        "FlowRunReviewCheckpointResumeRequest",
        "StepRunInput",
    }

    missing_strict_contract = [
        schema_name
        for schema_name in sorted(strict_request_schemas)
        if schemas.get(schema_name, {}).get("additionalProperties") is not False
    ]

    assert missing_strict_contract == []


def _integer_schema_option(schema: dict) -> dict:
    if schema.get("type") == "integer":
        return schema
    for option in schema.get("anyOf", []) or []:
        if isinstance(option, dict) and option.get("type") == "integer":
            return option
    pytest.fail(f"Schema does not expose an integer option: {schema}")


def test_openapi_flow_retention_days_documents_public_range(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})

    policy_schema = schemas["FlowRunRetentionPolicy"]
    integer_schema = _integer_schema_option(policy_schema["properties"]["days"])
    assert integer_schema.get("minimum") == 1
    assert integer_schema.get("maximum") == 2555
    assert (
        "eligibility alone never deletes data"
        in str(integer_schema.get("description", "")).lower()
    )

    for schema_name in (
        "FlowCreateRequest",
        "PartialFlowUpdateRequest",
        "FlowSparsePublic",
        "FlowPublic",
    ):
        assert schema_name in schemas
        properties = schemas[schema_name].get("properties", {})
        assert "data_retention_days" not in properties


def test_openapi_flow_draft_revision_round_trips_through_update(
    openapi_spec: dict,
) -> None:
    # The editor reads `draft_revision` from FlowPublic and returns it as
    # `expected_revision` on PATCH, so the write is fenced on what the editor
    # saw rather than on what the server read at request start.
    schemas = openapi_spec["components"]["schemas"]
    public_properties = schemas["FlowPublic"]["properties"]
    assert public_properties["draft_revision"]["type"] == "integer"
    assert "draft_revision" in schemas["FlowPublic"]["required"]

    update_properties = schemas["PartialFlowUpdateRequest"]["properties"]
    expected_revision = update_properties["expected_revision"]
    assert _schema_allows_null(expected_revision)
    assert any(
        isinstance(option, dict) and option.get("type") == "integer"
        for option in expected_revision.get("anyOf", [])
    )
    assert "stale_revision" in expected_revision["description"]


def test_openapi_flow_read_models_expose_discriminated_retention_projection(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})

    for schema_name in ("FlowSparsePublic", "FlowPublic"):
        flow_schema = schemas[schema_name]
        assert "run_history_retention" in flow_schema.get("required", [])
        files_time = flow_schema["properties"]["run_input_file_retention_hours"]
        assert _schema_allows_null(files_time)
        assert "flow_run_input_file_retention_hours" not in flow_schema["properties"]
        projection = flow_schema["properties"]["run_history_retention"]
        assert projection["discriminator"] == {
            "propertyName": "state",
            "mapping": {
                "configured": "#/components/schemas/FlowRunRetentionConfigured",
                "off": "#/components/schemas/FlowRunRetentionOff",
            },
        }
        assert {option["$ref"] for option in projection["oneOf"]} == {
            "#/components/schemas/FlowRunRetentionConfigured",
            "#/components/schemas/FlowRunRetentionOff",
        }

    off = schemas["FlowRunRetentionOff"]
    configured = schemas["FlowRunRetentionConfigured"]
    contributors = schemas["FlowRunRetentionContributors"]
    assert set(off["required"]) == {"contributors"}
    assert set(configured["required"]) == {
        "effective_days",
        "source",
        "contributors",
    }
    assert off["properties"]["state"]["const"] == "off"
    assert off["properties"]["effective_days"]["type"] == "null"
    assert configured["properties"]["state"]["const"] == "configured"
    assert configured["properties"]["effective_days"]["type"] == "integer"
    assert set(contributors["required"]) == {"space", "flow"}
    assert set(configured["properties"]["source"]["enum"]) == {"space", "flow"}


def test_openapi_create_flow_run_documents_top_level_file_ids_error(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")
    bad_request_response = operation.get("responses", {}).get("400", {})
    description = str(bad_request_response.get("description", ""))
    operation_description = str(operation.get("description", ""))

    assert "flow_run_top_level_file_ids_not_supported" in description
    assert "flow_run_top_level_file_ids_not_supported" in operation_description
    assert "step_inputs[step_id].file_ids" in operation_description


def test_openapi_create_flow_run_documents_concurrency_limit(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")
    response = operation.get("responses", {}).get("429", {})
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    resolved = _resolve_component_ref(openapi_spec, schema)
    example = response.get("content", {}).get("application/json", {}).get("example", {})
    retry_after = response.get("headers", {}).get("Retry-After", {})

    assert resolved.get("title") == "GeneralError"
    assert example == {
        "message": "Concurrent flow run limit reached.",
        "eneo_error_code": 9007,
        "code": "flow_run_concurrency_limit_reached",
        "context": {"max_concurrent_runs": 10, "retry_after_seconds": 60},
    }
    assert retry_after.get("schema", {}).get("type") == "integer"
    assert retry_after.get("schema", {}).get("example") == 60


def test_openapi_flow_step_request_schema_exposes_enum_constraints(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowStepUpdateRequest", {})
    )
    properties = schema.get("properties", {})
    for field in (
        "input_source",
        "input_type",
        "output_mode",
        "output_type",
    ):
        field_schema = properties.get(field, {})
        enum_values = _extract_enum_values(openapi_spec, field_schema)
        assert enum_values, f"{field} must include enum-constrained OpenAPI values"


def test_openapi_flow_step_request_enum_values_match_contract(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowStepUpdateRequest", {})
    )
    properties = schema.get("properties", {})
    expected = {
        "input_source": {
            "flow_input",
            "previous_step",
            "all_previous_steps",
            "http_get",
            "tool",
        },
        "input_type": {"text", "json", "image", "audio", "document", "file", "any"},
        "output_mode": {
            "pass_through",
            "http_post",
            "transcribe_only",
            "template_fill",
        },
        "output_type": {"text", "json", "pdf", "docx"},
    }
    for field, expected_values in expected.items():
        enum_values = _extract_enum_values(openapi_spec, properties.get(field, {}))
        missing = expected_values - enum_values
        assert not missing, f"{field} missing enum values: {sorted(missing)}"


def test_openapi_flow_contract_does_not_advertise_mcp_or_policy(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})

    for schema_name in (
        "FlowStepUpdateRequest",
        "FlowStepPublic",
        "FlowAssistantPublic",
        "FlowAssistantUpdatePublic",
        "FlowAssistantUpdateRequest",
        "FlowAssistantPatchRequest",
    ):
        assert schema_name in schemas
        properties = schemas[schema_name].get("properties", {})
        assert "mcp_policy" not in properties
        assert "mcp_servers" not in properties
        assert "mcp_tools" not in properties

    assert "FlowMcpPolicy" not in schemas
    assert "AssistantPublic" in schemas
    standalone_assistant_properties = schemas["AssistantPublic"].get("properties", {})
    assert "mcp_servers" in standalone_assistant_properties
    assert "mcp_tools" in standalone_assistant_properties

    for path, method, schema_name in (
        ("/api/v1/flows/{id}/assistants/", "post", "FlowAssistantPublic"),
        ("/api/v1/flows/{id}/assistants/{assistant_id}/", "get", "FlowAssistantPublic"),
        (
            "/api/v1/flows/{id}/assistants/{assistant_id}/",
            "patch",
            "FlowAssistantUpdatePublic",
        ),
    ):
        response_schema = openapi_spec["paths"][path][method]["responses"][
            "200" if method != "post" else "201"
        ]["content"]["application/json"]["schema"]
        assert response_schema == {"$ref": f"#/components/schemas/{schema_name}"}
    # An assistant update is a write to the flow's draft: it is fenced on, and
    # returns, the draft revision.
    patch_body = openapi_spec["paths"]["/api/v1/flows/{id}/assistants/{assistant_id}/"][
        "patch"
    ]["requestBody"]["content"]["application/json"]["schema"]
    assert patch_body == {"$ref": "#/components/schemas/FlowAssistantPatchRequest"}
    assert "expected_revision" in schemas["FlowAssistantPatchRequest"]["properties"]
    assert "draft_revision" in schemas["FlowAssistantUpdatePublic"]["required"]


def test_openapi_flow_package_mcp_import_example_matches_runtime_rejection(
    openapi_spec: dict,
) -> None:
    import_examples = _error_example_values(
        _get_operation(
            openapi_spec,
            "/api/v1/spaces/{id}/flow-packages/imports/",
            "post",
        ),
        status_code="400",
    )
    import_example = import_examples["mcp_unsupported"]
    assert import_example["message"] == (
        "Flow packages do not support MCP fields or resources."
    )
    assert import_example["context"] == {}


def test_openapi_excludes_http_post_input_and_retains_http_post_output(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {})
        .get("schemas", {})
        .get("FlowStepUpdateRequest", {})
    )
    properties = schema.get("properties", {})

    input_sources = _extract_enum_values(
        openapi_spec, properties.get("input_source", {})
    )
    output_modes = _extract_enum_values(openapi_spec, properties.get("output_mode", {}))

    assert input_sources == {
        "flow_input",
        "previous_step",
        "all_previous_steps",
        "http_get",
        "tool",
    }
    assert "http_post" in output_modes


def test_openapi_runtime_file_upload_multipart_schema_uses_upload_file_field(
    openapi_spec: dict,
) -> None:
    targets = ("/api/v1/flows/{id}/steps/{step_id}/runtime-files/",)
    for path in targets:
        request_schema = (
            openapi_spec.get("paths", {})
            .get(path, {})
            .get("post", {})
            .get("requestBody", {})
            .get("content", {})
            .get("multipart/form-data", {})
            .get("schema", {})
        )
        resolved = _resolve_component_ref(openapi_spec, request_schema)
        properties = resolved.get("properties", {})
        required = set(resolved.get("required", []))
        assert "upload_file" in properties
        assert "upload_file" in required


def test_openapi_runtime_file_upload_explains_declared_mime_contract(
    openapi_spec: dict,
) -> None:
    operation = (
        openapi_spec.get("paths", {})
        .get("/api/v1/flows/{id}/steps/{step_id}/runtime-files/", {})
        .get("post", {})
    )

    description = operation.get("description", "")
    assert "accepted_mimetypes" in description
    assert "multipart file part's `Content-Type`" in description


def test_openapi_document_readiness_preserves_unknown_extraction(
    openapi_spec: dict,
) -> None:
    upload = openapi_spec["paths"]["/api/v1/flows/{id}/steps/{step_id}/runtime-files/"][
        "post"
    ]
    response = upload["responses"]["201"]["content"]["application/json"]["schema"]
    schemas = openapi_spec["components"]["schemas"]
    for model in (
        _resolve_component_ref(openapi_spec, response),
        schemas["FlowRunStepInputFilePublic"],
    ):
        assert "has_text" not in model.get("required", [])
        assert {item["type"] for item in model["properties"]["has_text"]["anyOf"]} == {
            "boolean",
            "null",
        }
    assert "has_text" not in schemas["FilePublic"]["properties"]
    for model, name in (
        ("FlowRuntimeInputContractPublic", "requires_text_per_document"),
        ("FlowRunStepPublic", "document_text_missing"),
    ):
        assert name not in schemas[model].get("required", [])
        field = schemas[model]["properties"][name]
        assert field["type"] == "boolean"
        assert field["default"] is False


def test_openapi_flow_consumer_request_response_schemas(openapi_spec: dict) -> None:
    run_post = (
        openapi_spec.get("paths", {})
        .get("/api/v1/flows/{id}/runs/", {})
        .get("post", {})
    )
    run_request_schema = (
        run_post.get("requestBody", {})
        .get("content", {})
        .get("application/json", {})
        .get("schema", {})
    )
    run_request_resolved = _resolve_component_ref(openapi_spec, run_request_schema)
    assert run_request_resolved.get("title") == "FlowRunCreateRequest"

    run_response_schema = (
        run_post.get("responses", {})
        .get("201", {})
        .get("content", {})
        .get("application/json", {})
        .get("schema", {})
    )
    run_response_resolved = _resolve_component_ref(openapi_spec, run_response_schema)
    assert run_response_resolved.get("title") == "FlowRunPublic"

    upload_paths = ("/api/v1/flows/{id}/steps/{step_id}/runtime-files/",)
    for upload_path in upload_paths:
        files_post = openapi_spec.get("paths", {}).get(upload_path, {}).get("post", {})
        files_request_schema = (
            files_post.get("requestBody", {})
            .get("content", {})
            .get("multipart/form-data", {})
            .get("schema", {})
        )
        files_request_resolved = _resolve_component_ref(
            openapi_spec, files_request_schema
        )
        upload_file_schema = files_request_resolved.get("properties", {}).get(
            "upload_file", {}
        )
        assert upload_file_schema.get("type") == "string"
        assert upload_file_schema.get("format") == "binary"
        assert "contentMediaType" not in upload_file_schema


def test_openapi_flow_runtime_step_identity_fields_are_required(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    step_result = schemas.get("FlowRunStepPublic", {})
    step_attempt = schemas.get("FlowStepAttemptPublic", {})

    for field_name in ("flow_run_id", "flow_id", "tenant_id", "step_id"):
        _assert_required_uuid_property(step_result, field_name)
    _assert_required_uuid_property(step_attempt, "step_id")


def test_openapi_flow_attempt_exposes_discriminated_resolved_input_lineage(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    step_attempt = schemas.get("FlowStepAttemptPublic", {})
    lineage = step_attempt.get("properties", {}).get("resolved_input_lineage", {})

    assert "resolved_input_lineage" in step_attempt.get("required", [])
    assert lineage.get("discriminator", {}).get("propertyName") == "status"
    variants = [
        _resolve_component_ref(openapi_spec, variant)
        for variant in lineage.get("oneOf", [])
    ]
    variants_by_status = {
        next(
            iter(
                _extract_enum_values(
                    openapi_spec,
                    variant.get("properties", {}).get("status", {}),
                )
            )
        ): variant
        for variant in variants
    }
    assert set(variants_by_status) == {
        "tracked",
        "not_tracked",
        "corrupt",
    }
    assert set(variants_by_status["tracked"].get("required", [])) == {
        "status",
        "schema_version",
        "edges",
    }
    assert (
        variants_by_status["tracked"]
        .get("properties", {})
        .get("edges", {})
        .get("maxItems")
        == 2048
    )
    assert "edges" not in variants_by_status["corrupt"].get("properties", {})


def test_openapi_flow_run_step_public_database_id_stays_nullable(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    step_result = schemas.get("FlowRunStepPublic", {})
    id_property = step_result.get("properties", {}).get("id", {})

    assert "id" not in step_result.get("required", [])
    assert _schema_allows_null(id_property)


def test_step_removal_status_uses_current_bindings_and_first_removal():
    step = FlowRunStepPublic.model_validate(FLOW_RUN_STEP_PUBLIC_EXAMPLE)
    assert step.model_dump()["runtime_input_file_removal_status"] == "none"
    partial = FlowRunStepPublic.model_validate(
        {
            **FLOW_RUN_STEP_PUBLIC_EXAMPLE,
            "runtime_input_files_removed_at": "2026-12-07T08:30:00Z",
        }
    )
    assert partial.model_dump()["runtime_input_file_removal_status"] == "partial"
    complete = partial.model_copy(update={"runtime_input_file_ids": []})
    assert complete.model_dump()["runtime_input_file_removal_status"] == "complete"


def test_openapi_flow_run_step_public_exposes_runtime_input_file_ids(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    step_result = schemas.get("FlowRunStepPublic", {})
    runtime_input_file_ids = step_result.get("properties", {}).get(
        "runtime_input_file_ids", {}
    )
    items = runtime_input_file_ids.get("items", {})

    assert "runtime_input_file_ids" not in step_result.get("required", [])
    assert runtime_input_file_ids.get("type") == "array"
    assert runtime_input_file_ids.get("description") == (
        "Remaining runtime input file IDs for the current attempt, in submission order."
    )
    assert items.get("type") == "string"
    assert items.get("format") == "uuid"
    single_recording = step_result["properties"]["runtime_input_single_recording"]
    assert single_recording["type"] == "boolean"
    assert "one recording" in single_recording["description"]
    streamed = step_result["properties"]["runtime_input_streamed"]
    assert streamed["type"] == "boolean"
    assert "`streamed`" in streamed["description"]
    live_transcript_id = step_result["properties"]["runtime_input_live_transcript_id"]
    assert {"type": "string", "format": "uuid"} in live_transcript_id["anyOf"]
    assert "`live_transcript_id`" in live_transcript_id["description"]
    runtime_input_files = step_result["properties"]["runtime_input_files"]
    assert "runtime_input_files" not in step_result.get("required", [])
    assert "same order" in runtime_input_files["description"]
    file_schema = schemas["FlowRunStepInputFilePublic"]
    assert set(file_schema["required"]) == {"file_id", "name", "mimetype"}
    assert file_schema.get("additionalProperties") is False


@pytest.mark.parametrize(
    ("component_name", "field_name", "description_fragment"),
    [
        (
            "FlowRunStepPublic",
            "error_code",
            "Clients should branch on this code",
        ),
        (
            "FlowStepAttemptPublic",
            "error_code",
            "Stable machine-readable attempt failure code",
        ),
    ],
)
def test_openapi_public_flow_failure_code_fields_are_nullable_terminal_enums(
    openapi_spec: dict,
    component_name: str,
    field_name: str,
    description_fragment: str,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    component_schema = schemas.get(component_name, {})
    error_code = component_schema.get("properties", {}).get(field_name, {})

    assert field_name not in component_schema.get("required", [])
    assert _schema_allows_null(error_code)
    assert _extract_enum_values(openapi_spec, error_code) == {
        code.value for code in FLOW_RUN_TERMINAL_ERROR_CODES
    }
    assert description_fragment in error_code.get("description", "")


def test_openapi_flow_run_step_diagnostics_are_typed(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    step_result = schemas.get("FlowRunStepPublic", {})
    diagnostics_schema = schemas.get("FlowStepDiagnosticPublic", {})
    diagnostics_property = step_result.get("properties", {}).get("diagnostics", {})
    diagnostics_items = _resolve_component_ref(
        openapi_spec, diagnostics_property.get("items", {})
    )

    assert diagnostics_schema.get("additionalProperties") is False
    assert diagnostics_items.get("title") == "FlowStepDiagnosticPublic"
    assert set(diagnostics_items.get("required", [])) == {"code", "message"}
    assert diagnostics_items.get("additionalProperties") is False

    properties = diagnostics_items.get("properties", {})
    assert _extract_enum_values(openapi_spec, properties.get("severity", {})) == {
        "info",
        "warning",
        "error",
    }
    assert properties.get("severity", {}).get("default") == "warning"


def test_openapi_non_result_step_identity_exceptions_stay_nullable(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})

    for component_name in ("FlowRunError", "FlowRunDebugStep"):
        component = schemas.get(component_name, {})
        step_id_property = component.get("properties", {}).get("step_id", {})
        assert "step_id" not in component.get("required", [])
        assert _schema_allows_null(step_id_property)


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/api/v1/flows/{id}/runs/", "post"),
        ("/api/v1/flows/{id}/run-contract/", "get"),
        ("/api/v1/flows/{id}/run-contract/check-json/", "post"),
        ("/api/v1/flows/{id}/steps/{step_id}/runtime-files/", "post"),
        ("/api/v1/flows/{id}/graph/", "get"),
    ],
)
def test_openapi_functional_definition_reads_document_checksum_mismatch(
    openapi_spec: dict,
    path: str,
    method: str,
) -> None:
    operation = _get_operation(openapi_spec, path, method)
    bad_request = operation.get("responses", {}).get("400", {})

    assert "flow_definition_checksum_mismatch" in bad_request.get("description", "")


def test_openapi_flow_graph_distinguishes_current_and_run_pinned_visibility(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/graph/", "get")
    not_found_description = str(
        operation.get("responses", {}).get("404", {}).get("description", "")
    )

    assert "Without `run_id`, an unpublished Flow is hidden" in not_found_description
    assert "A version-pinned run graph remains readable" in not_found_description


def test_openapi_flow_evidence_exposes_definition_integrity(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec.get("components", {}).get("schemas", {})
    evidence = schemas.get("FlowRunEvidenceResponse", {})
    integrity_property = evidence.get("properties", {}).get("definition_integrity", {})
    integrity = _resolve_component_ref(openapi_spec, integrity_property)

    assert "definition_integrity" in evidence.get("required", [])
    assert integrity.get("additionalProperties") is False
    assert set(integrity.get("required", [])) == {
        "status",
        "expected_checksum",
        "current_checksum",
    }
    assert _extract_enum_values(
        openapi_spec,
        integrity.get("properties", {}).get("status", {}),
    ) == {"verified", "invalid"}
    assert "canonical published-definition parsing" in (
        integrity.get("properties", {}).get("status", {}).get("description", "")
    )

    evidence_example = evidence.get("example", {})
    example_integrity = evidence_example["definition_integrity"]
    assert example_integrity["status"] == "verified"
    assert (
        example_integrity["current_checksum"] == example_integrity["expected_checksum"]
    )
    parse_verified_published_definition(
        evidence_example["definition_snapshot"],
        expected_flow_id=UUID(evidence_example["run"]["flow_id"]),
        expected_checksum=example_integrity["expected_checksum"],
        flow_version=evidence_example["run"]["flow_version"],
    )

    export_example = schemas.get("FlowRunEvidenceExportResponse", {}).get("example", {})
    assert (
        export_example["bundle"]["definition_snapshot"]
        == evidence_example["definition_snapshot"]
    )
    assert export_example["bundle"]["definition_integrity"] == example_integrity


def test_openapi_flow_evidence_export_documents_json_attachment(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
        "get",
    )
    response = operation.get("responses", {}).get("200", {})
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    resolved = _resolve_component_ref(openapi_spec, schema)
    headers = response.get("headers", {})

    assert resolved.get("title") == "FlowRunEvidenceExportResponse"
    example = resolved.get("example", {})
    serialized_bundle = json.dumps(
        example["bundle"],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    example_content_hash = hashlib.sha256(serialized_bundle).hexdigest()
    assert example["content_hash"] == example_content_hash
    assert example["manifest"]["content_hash"] == example_content_hash
    manifest_schema = resolved.get("properties", {}).get("manifest", {})
    manifest = _resolve_component_ref(openapi_spec, manifest_schema)
    assert manifest.get("title") == "EvidenceExportManifest"
    manifest_properties = manifest.get("properties", {})
    assert manifest.get("additionalProperties") is False
    assert set(manifest_properties) >= {
        "schema_version",
        "app_version",
        "content_hash",
        "content_hash_input",
        "exported_at",
        "tenant_id",
        "run_id",
        "trace_id",
        "flow_id",
        "actor",
        "export_reason",
        "detail_mode",
        "retention_state_summary",
        "artifact_availability_summary",
        "review_checkpoint_summary",
    }
    assert _extract_enum_values(
        openapi_spec, manifest_properties["schema_version"]
    ) == {"flow-evidence-export.v18"}
    assert "actor" in manifest.get("required", [])
    assert "exported_by_user_id" not in manifest_properties
    actor_schema = cast(dict[str, Any], manifest_properties["actor"])
    assert actor_schema.get("discriminator", {}).get("propertyName") == "type"
    actor_variants = cast(list[dict[str, Any]], actor_schema.get("oneOf", []))
    assert len(actor_variants) == 2
    resolved_actor_variants: list[dict[str, Any]] = [
        _resolve_component_ref(openapi_spec, variant) for variant in actor_variants
    ]
    actor_variant_by_type: dict[str, dict[str, Any]] = {}
    for variant in resolved_actor_variants:
        type_values = _extract_enum_values(
            openapi_spec,
            variant.get("properties", {}).get("type", {}),
        )
        assert len(type_values) == 1
        actor_variant_by_type[next(iter(type_values))] = variant
    assert set(actor_variant_by_type) == {"user", "service_key"}
    user_actor = actor_variant_by_type["user"]
    service_key_actor = actor_variant_by_type["service_key"]
    assert user_actor.get("additionalProperties") is False
    assert set(user_actor.get("required", [])) == {"type", "user_id"}
    _assert_required_uuid_property(user_actor, "user_id")
    assert "key_id" not in user_actor.get("properties", {})
    assert service_key_actor.get("additionalProperties") is False
    assert set(service_key_actor.get("required", [])) == {"type", "key_id"}
    _assert_required_uuid_property(service_key_actor, "key_id")
    assert "user_id" not in service_key_actor.get("properties", {})
    assert _extract_enum_values(
        openapi_spec, manifest_properties["content_hash_input"]
    ) == {
        "raw",
        "redacted",
    }
    assert _extract_enum_values(
        openapi_spec, manifest_properties["provenance_persisted_version_status"]
    ) == {
        "not_tracked",
        "tracked",
        "corrupt",
    }
    retention_summary = _resolve_component_ref(
        openapi_spec, manifest_properties["retention_state_summary"]
    )
    assert retention_summary.get("required") == ["tracking_state", "note"]
    assert set(retention_summary.get("properties", {})) == {"tracking_state", "note"}
    artifact_summary = _resolve_component_ref(
        openapi_spec, manifest_properties["artifact_availability_summary"]
    )
    artifact_summary_properties = artifact_summary.get("properties", {})
    assert artifact_summary.get("additionalProperties") is False
    assert set(artifact_summary_properties) >= {
        "tracking_state",
        "artifact_count",
        "available_count",
        "content_purged_count",
        "total_size_bytes",
        "artifacts",
        "note",
    }
    assert _extract_enum_values(
        openapi_spec, artifact_summary_properties["tracking_state"]
    ) == {"tracked"}
    assert manifest_properties["flow_version"].get("type") == "integer"
    assert "anyOf" not in manifest_properties["flow_version"]
    assert not manifest_properties["flow_version"].get("nullable", False)
    bundle_schema = resolved.get("properties", {}).get("bundle", {})
    assert bundle_schema.get("type") == "object"
    assert bundle_schema.get("additionalProperties") is True
    assert "Content-Disposition" in headers
    assert "attachment" in str(headers["Content-Disposition"]).lower()
    bad_request_example = (
        operation.get("responses", {})
        .get("400", {})
        .get("content", {})
        .get("application/json", {})
        .get("example", {})
    )
    assert bad_request_example.get("code") == "flow_evidence_export_reason_required"


def test_openapi_flow_evidence_export_documents_single_typed_summary(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
        "get",
    )
    response = operation.get("responses", {}).get("200", {})
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    export_response = _resolve_component_ref(openapi_spec, schema)
    export_properties = export_response.get("properties", {})
    assert "summary_typed" not in export_properties
    summary_schema = export_properties.get("summary", {})
    summary = _resolve_component_ref(openapi_spec, summary_schema)

    assert summary.get("title") == "EvidenceExportSummary"
    assert summary.get("additionalProperties") is False
    assert set(summary.get("properties", {})) == {
        "status",
        "trace_id",
        "steps_count",
        "completed_steps",
        "failed_steps",
        "not_run_steps",
        "attempts_count",
        "artifacts_count",
        "artifact_names",
        "artifact_details",
        "duration_ms",
        "models_used",
        "rag_sources_count",
        "rag_source_names",
        "rag_source_display_names",
        "rag_sources",
        "rag_usage_tracking",
        "citations",
        "review_checkpoints",
        "final_output",
        "deliverables",
        "step_overview",
    }

    step_overview_items = (
        summary.get("properties", {}).get("step_overview", {}).get("items", {})
    )
    step_overview = _resolve_component_ref(openapi_spec, step_overview_items)
    assert step_overview.get("title") == "EvidenceStepOverview"
    assert step_overview.get("additionalProperties") is False
    step_overview_properties = step_overview.get("properties", {})
    assert set(step_overview_properties) == {
        "step_order",
        "step_id",
        "user_description",
        "status",
        "attempts_count",
        "retries",
        "duration_ms",
        "models_used",
        "knowledge_sources_count",
        "knowledge_usage_state",
        "knowledge_retrieval",
        "citations",
        "artifact_names",
        "artifact_details",
        "result_output_kind",
        "output_summary",
        "input_lineage",
        "configured_input_type",
        "configured_output_type",
        "review_impact",
    }

    review_impact = _resolve_component_ref(
        openapi_spec, step_overview_properties["review_impact"]
    )
    assert review_impact.get("title") == "EvidenceStepReviewImpact"
    assert review_impact.get("additionalProperties") is False
    review_impact_properties = review_impact.get("properties", {})
    assert set(review_impact_properties) == {
        "checkpoint_count",
        "any_edited",
        "any_corrections_edited",
        "any_resumed",
        "any_output_changed",
        "last_event",
        "events",
    }

    review_event_items = review_impact_properties["events"].get("items", {})
    review_event = _resolve_component_ref(openapi_spec, review_event_items)
    assert review_event.get("title") == "EvidenceStepReviewEvent"
    assert review_event.get("additionalProperties") is False
    review_event_properties = review_event.get("properties", {})
    assert set(review_event_properties) == {
        "checkpoint_id",
        "state",
        "decision",
        "edited",
        "corrections_edited",
        "resumed",
        "attempt_no",
        "revision",
        "output_changed",
    }
    assert _extract_enum_values(openapi_spec, review_event_properties["state"]) == {
        "awaiting_review",
        "edited",
        "approved",
        "rejected",
        "resumed",
        "cancelled",
        "expired",
    }
    assert _extract_enum_values(openapi_spec, review_event_properties["decision"]) == {
        "approved",
        "rejected",
        "cancelled",
    }


def test_openapi_flow_error_responses_include_general_error_examples(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    for (path, method), status_codes in REQUIRED_TYPED_ERROR_CODES.items():
        responses = paths[path][method].get("responses", {})
        for status_code in status_codes:
            response = responses.get(status_code, {})
            app_json = response.get("content", {}).get("application/json", {})
            examples: list[object] = []
            if "example" in app_json:
                examples.append(app_json["example"])
            for example_object in app_json.get("examples", {}).values():
                if isinstance(example_object, dict) and "value" in example_object:
                    examples.append(example_object["value"])

            assert examples, (
                f"{method.upper()} {path} {status_code} must include JSON example"
            )
            for example in examples:
                assert isinstance(example, dict), (
                    f"{method.upper()} {path} {status_code} example must be an object"
                )
                assert (
                    isinstance(example.get("message"), str)
                    and example["message"].strip()
                )
                assert "eneo_error_code" in example
                expected_numeric_code = {
                    "404": int(ErrorCodes.NOT_FOUND),
                    "409": int(ErrorCodes.CONFLICT),
                }.get(status_code)
                if expected_numeric_code is not None:
                    assert example["eneo_error_code"] == expected_numeric_code, (
                        f"{method.upper()} {path} {status_code} example must use "
                        f"eneo_error_code {expected_numeric_code}"
                    )
                assert isinstance(example.get("code"), str) and example["code"].strip()


def test_openapi_general_error_schema_guides_client_control_flow(
    openapi_spec: dict,
) -> None:
    schema = (
        openapi_spec.get("components", {}).get("schemas", {}).get("GeneralError", {})
    )
    properties = schema.get("properties", {})

    assert "code" in schema.get("required", [])
    assert properties["code"].get("type") == "string"
    assert not _schema_allows_null(properties["code"])
    assert "branch on `code`" in properties["message"]["description"]
    assert "LLM tool control flow" in properties["code"]["description"]
    assert "Correlation id" in properties["request_id"]["description"]
    assert "machine-readable data" in properties["details"]["description"]


def test_openapi_runtime_file_upload_error_codes_are_machine_readable(
    openapi_spec: dict,
) -> None:
    responses = (
        openapi_spec.get("paths", {})
        .get("/api/v1/flows/{id}/steps/{step_id}/runtime-files/", {})
        .get("post", {})
        .get("responses", {})
    )
    upload_400_examples = (
        responses.get("400", {})
        .get("content", {})
        .get("application/json", {})
        .get("examples", {})
    )
    upload_400_codes = {
        example.get("value", {}).get("code")
        for example in upload_400_examples.values()
        if isinstance(example, dict)
    }
    assert upload_400_codes == {
        "flow_definition_checksum_mismatch",
        "flow_not_published",
        "flow_run_unknown_step_input",
        "flow_run_runtime_input_disabled",
        "flow_runtime_file_empty",
        "flow_run_audio_unreadable",
        "flow_run_audio_exceeds_limit",
        "flow_run_upload_pdf_exceeds_limit",
    }
    for code in ("flow_run_audio_exceeds_limit", "flow_run_upload_pdf_exceeds_limit"):
        context = upload_400_examples[code]["value"]["context"]
        assert context["limit"] in {"duration_seconds", "pages"}
        assert context["measured"] > context["ceiling"]
    assert "extraction_capacity" in responses["400"]["description"]
    busy = responses["503"]
    assert "retry" in busy["description"]
    assert busy["content"]["application/json"]["example"]["eneo_error_code"] == int(
        ErrorCodes.RESOURCE_NOT_READY
    )

    expected_single_examples = {
        "413": "file_too_large",
        "415": "unsupported_media_type",
        "503": "flow_run_audio_measurement_busy",
    }
    for status_code, error_code in expected_single_examples.items():
        example = (
            responses.get(status_code, {})
            .get("content", {})
            .get("application/json", {})
            .get("example", {})
        )
        assert example.get("code") == error_code, (
            "/flows/{id}/steps/{step_id}/runtime-files/ "
            f"{status_code} should expose code '{error_code}'"
        )


def test_openapi_runtime_file_delete_contract_is_machine_readable(
    openapi_spec: dict,
) -> None:
    operation = (
        openapi_spec.get("paths", {})
        .get("/api/v1/flows/{id}/runtime-files/{file_id}/", {})
        .get("delete", {})
    )
    responses = operation.get("responses", {})
    success = responses.get("204", {})
    assert "content" not in success
    assert operation.get("operationId") == "delete_flow_runtime_file"

    conflict_example = (
        responses.get("409", {})
        .get("content", {})
        .get("application/json", {})
        .get("example", {})
    )
    assert conflict_example.get("eneo_error_code") == int(ErrorCodes.CONFLICT)
    assert conflict_example.get("code") == "flow_runtime_file_attached"


def test_openapi_template_file_delete_contract_is_machine_readable(
    openapi_spec: dict,
) -> None:
    operation = (
        openapi_spec.get("paths", {})
        .get("/api/v1/flows/{id}/template-files/{file_id}/", {})
        .get("delete", {})
    )
    responses = operation.get("responses", {})
    success = responses.get("204", {})
    assert "content" not in success
    assert operation.get("operationId") == "delete_flow_template_file"

    conflict_example = (
        responses.get("409", {})
        .get("content", {})
        .get("application/json", {})
        .get("example", {})
    )
    assert conflict_example.get("eneo_error_code") == int(ErrorCodes.CONFLICT)
    assert conflict_example.get("code") == FlowApiErrorCode.TEMPLATE_IN_USE.value

    parameters = operation.get("parameters", [])
    names = {param.get("name") for param in parameters if isinstance(param, dict)}
    assert {"id", "file_id"} <= names


def test_openapi_flow_run_operation_error_responses_use_general_error_model(
    openapi_spec: dict,
) -> None:
    paths = openapi_spec.get("paths", {})
    run_operation_codes: dict[tuple[str, str], tuple[str, ...]] = {
        ("/api/v1/flows/{id}/runs/{run_id}/cancel/", "post"): ("403", "404"),
        ("/api/v1/flows/{id}/runs/{run_id}/redispatch/", "post"): ("403", "404"),
        ("/api/v1/flows/{id}/runs/{run_id}/evidence/", "get"): ("403", "404"),
    }
    for (path, method), status_codes in run_operation_codes.items():
        responses = paths[path][method].get("responses", {})
        for status_code in status_codes:
            response = responses.get(status_code, {})
            schema = (
                response.get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            resolved = _resolve_component_ref(openapi_spec, schema)
            assert resolved.get("title") == "GeneralError", (
                f"{method.upper()} {path} {status_code} must return GeneralError model"
            )


def test_openapi_create_flow_run_documents_idempotency_contract(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")
    header = _find_parameter(
        operation,
        name="Idempotency-Key",
        location="header",
    )

    description = str(header.get("description", ""))
    assert "same key" in description.lower()
    assert "existing run" in description.lower()
    assert "flow_run_idempotency_conflict" in description
    assert "retained" in description.lower()

    operation_description = str(operation.get("description", ""))
    assert (
        "Service-key principals may create published-flow runs in v1"
        in operation_description
    )
    assert "service-owned `sk_` key" in operation_description
    assert "steps_requiring_review" in operation_description
    assert "resource_permissions.flows = write" in operation_description
    assert "rather than auto-approve" in operation_description
    assert "same key" in operation_description
    assert "matching run row is retained" in operation_description.lower()
    assert "flow_run_stale_version" in operation_description
    assert "expected_flow_version" in description
    assert (
        "committed before this endpoint returns `201 Created`" in operation_description
    )
    assert "immediately poll" in operation_description

    conflict_response = operation.get("responses", {}).get("400", {})
    assert "flow_run_idempotency_conflict" in str(
        conflict_response.get("description", "")
    )
    assert "flow_run_required_step_input_missing" in str(
        conflict_response.get("description", "")
    )
    assert "context.step_ids" in str(conflict_response.get("description", ""))
    examples = conflict_response["content"]["application/json"]["examples"]
    stale = examples["flow_run_stale_version"]["value"]
    assert stale["code"] == "flow_run_stale_version"
    assert (
        stale["context"]["expected_flow_version"]
        != stale["context"]["published_flow_version"]
    )


def test_openapi_flow_run_forbidden_docs_list_current_codes(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/", "post")
    forbidden_description = str(
        operation.get("responses", {}).get("403", {}).get("description", "")
    )

    assert "insufficient_scope" in forbidden_description
    assert "flow_run_access_denied" in forbidden_description
    assert "flow_service_key_principal_not_supported" in forbidden_description


def test_openapi_flows_tag_guides_api_key_human_review(openapi_spec: dict) -> None:
    tags = {tag.get("name"): tag for tag in openapi_spec.get("tags", [])}
    description = str(tags["flows"].get("description", ""))

    assert "human-review checkpoints" in description
    assert "service-owned API-key integrations" in description
    assert "GET /flows/{id}/published/" in description
    assert "GET /flows/{id}/run-contract/" in description
    assert "steps_requiring_review" in description


def test_openapi_flow_list_discovers_flows_without_naming_a_space(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/", "get")
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
    assert parameters["space_id"].get("required", False) is False
    assert parameters["published_only"]["schema"]["default"] is False
    refusal = operation["responses"]["400"]["content"]["application/json"]["example"]
    assert refusal["code"] == FlowApiErrorCode.SERVICE_KEY_SPACE_ID_REQUIRED.value
    for schema_name in ("FlowSparsePublic", "FlowPublic"):
        schema = openapi_spec["components"]["schemas"][schema_name]
        assert schema["properties"]["space_name"]["type"] == "string"
        assert "space_name" in schema["required"]
        delivery = schema["properties"]["delivery"]
        assert _non_null_schema(delivery) == {
            "$ref": "#/components/schemas/FlowOutputDelivery"
        }
        assert "FlowFinalOutputContractPublic.delivery" in delivery["description"]


def test_openapi_flow_authoring_docs_separate_draft_and_service_key_runtime(
    openapi_spec: dict,
) -> None:
    list_description = str(
        _get_operation(openapi_spec, "/api/v1/flows/", "get").get("description", "")
    )
    draft_description = str(
        _get_operation(openapi_spec, "/api/v1/flows/{id}/", "get").get(
            "description", ""
        )
    )
    published_description = str(
        _get_operation(openapi_spec, "/api/v1/flows/{id}/published/", "get").get(
            "description", ""
        )
    )

    assert "published-flow discovery" in list_description
    assert "/published/" in list_description
    assert "runtime paths" in list_description
    assert "Admin service-key principals" in draft_description
    assert "current draft definition" in draft_description
    assert "Read and write service-key clients" in draft_description
    assert "/published/" in draft_description
    assert "external webapps" in published_description
    assert "review checkpoints" in published_description
    assert "artifact/evidence retrieval" in published_description


def test_openapi_get_flow_service_key_admin_required_points_to_published_runtime(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/", "get")
    response = operation.get("responses", {}).get("403", {})
    examples = (
        response.get("content", {}).get("application/json", {}).get("examples", {})
    )
    assert "flow_service_key_principal_not_supported" not in examples
    service_key_example = examples[FlowApiErrorCode.SERVICE_KEY_ADMIN_REQUIRED.value][
        "value"
    ]
    context = service_key_example["context"]
    hint = context["runtime_endpoint_hint"]

    assert service_key_example["eneo_error_code"] == 9001
    assert (
        service_key_example["code"] == FlowApiErrorCode.SERVICE_KEY_ADMIN_REQUIRED.value
    )
    assert context["auth_layer"] == "service_key_principal"
    assert context["capability"] == "view_current_definition"
    assert context["required_role"] == "admin"
    assert hint == {
        "key": "published_flow_runtime",
        "description": "Use the published runtime projection for service-key Flow clients.",
        "endpoint_template": _path_for_operation_id(
            openapi_spec,
            "get_published_flow_runtime",
        ),
    }


def test_openapi_flow_runtime_visibility_docs_are_explicit(openapi_spec: dict) -> None:
    get_run_description = str(
        _get_operation(openapi_spec, "/api/v1/flows/{id}/runs/{run_id}/", "get").get(
            "description", ""
        )
    )
    steps_description = str(
        _get_operation(
            openapi_spec, "/api/v1/flows/{id}/runs/{run_id}/steps/", "get"
        ).get("description", "")
    )
    artifact_description = str(
        _get_operation(
            openapi_spec,
            "/api/v1/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/",
            "post",
        ).get("description", "")
    )
    evidence_description = str(
        _get_operation(
            openapi_spec, "/api/v1/flows/{id}/runs/{run_id}/evidence/", "get"
        ).get("description", "")
    )
    export_description = str(
        _get_operation(
            openapi_spec,
            "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
            "get",
        ).get("description", "")
    )

    assert (
        "service-key principals can inspect only their own runs" in get_run_description
    )
    assert (
        "same-space admins and owners can inspect run metadata" in get_run_description
    )
    assert "space owner and space admin" in steps_description.lower()
    assert "inspect content for runs in their space" in steps_description.lower()
    artifact_description_lower = artifact_description.lower()
    assert (
        "service-key principals are supported for their own runtime artifacts"
        in artifact_description_lower
    )
    assert "trusted in-space operators" in artifact_description_lower
    assert "space admin" in evidence_description.lower()
    assert (
        "service keys may inspect only their own-run evidence"
        in evidence_description.lower()
    )
    assert "redacted/default export" in export_description.lower()


def test_openapi_evidence_export_query_params_are_documented(
    openapi_spec: dict,
) -> None:
    operation = _get_operation(
        openapi_spec,
        "/api/v1/flows/{id}/runs/{run_id}/evidence/export",
        "get",
    )
    params = {
        param.get("name"): param
        for param in operation.get("parameters", [])
        if isinstance(param, dict)
    }
    format_schema = params["format"].get("schema", {})
    assert "detail" in params
    assert "format" in params
    assert "reason" in params
    assert _extract_enum_values(openapi_spec, format_schema) == {"json"}
    assert format_schema.get("default") == "json"
    assert "redacted" in str(params["detail"].get("description", "")).lower()
    reason_description = str(params["reason"].get("description", "")).lower()
    assert "raw exports require" in reason_description
    assert "explicit non-default reason" in reason_description


def test_openapi_knowledge_evidence_view_requires_truncation_semantics(
    openapi_spec: dict,
) -> None:
    schema = openapi_spec["components"]["schemas"]["FlowRunDebugKnowledgeEvidenceView"]
    properties = schema["properties"]

    assert "count_truncated" in schema["required"]
    assert properties["count_truncated"]["type"] == "boolean"
    assert "default" not in properties["count_truncated"]
    description = properties["count_truncated"]["description"].lower()
    assert "lower bound" in description
    assert "known subset" in description


def test_openapi_flow_authoring_docs_explain_owner_override_semantics(
    openapi_spec: dict,
) -> None:
    update_operation = _get_operation(openapi_spec, "/api/v1/flows/{id}/", "patch")
    update_description = str(update_operation.get("description", ""))
    forbidden_description = str(
        update_operation.get("responses", {}).get("403", {}).get("description", "")
    )

    assert "draft owner" in update_description.lower()
    assert "space owner" in update_description.lower()
    assert "tenant admin" in update_description.lower()
    assert "flow_owner_required" in forbidden_description


def test_openapi_admin_history_purge_defaults_to_preview_and_is_bounded(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec["components"]["schemas"]
    request = schemas["FlowRunHistoryPurgeRequest"]
    assert request["additionalProperties"] is False
    assert request["properties"]["dry_run"]["default"] is True
    assert request["properties"]["limit"]["default"] == 100
    assert request["properties"]["limit"]["minimum"] == 1
    assert request["properties"]["limit"]["maximum"] == 500
    assert set(schemas["FlowRunHistoryPurgePublic"]["properties"]) == {
        "dry_run",
        "scope",
        "candidate_count",
        "purged_count",
        "purged_run_ids",
        "transcript_candidate_count",
        "transcript_purged_count",
        "blocked",
    }
    assert set(schemas["FlowRunHistoryPurgeBlockedPublic"]["properties"]) == {
        "undelivered_audit",
        "unresolved_webhook",
        "legal_hold",
        "counted_runs",
        "complete",
    }
    root = "/api/v1/settings/flow-run-retention-policy"
    for suffix in ("", "/spaces/{space_id}", "/flows/{flow_id}"):
        operation = _get_operation(openapi_spec, f"{root}{suffix}/purge", "post")
        assert {"200", "403", "422"} <= set(operation["responses"])
        if suffix:
            assert "404" in operation["responses"]
        assert operation["responses"]["200"]["content"]["application/json"][
            "schema"
        ] == {"$ref": "#/components/schemas/FlowRunHistoryPurgePublic"}
        assert operation["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/FlowRunHistoryPurgeRequest"
        }


def test_openapi_last_check_says_why_it_failed_and_whether_words_are_timed(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec["components"]["schemas"]
    last_check = schemas["TranscriptionServiceLastCheckPublic"]
    properties = last_check["properties"]

    assert set(properties) == {
        "outcome",
        "identifies_speakers",
        "times_words",
        "service_version",
        "reason",
        "status_code",
        "checked_at",
    }
    assert set(schemas["TranscriptionServiceCheckPublic"]["properties"]) == {
        *properties,
        "detail",
    }
    [reason, absent] = properties["reason"]["anyOf"]
    assert absent == {"type": "null"}
    assert _resolve_component_ref(openapi_spec, reason)["enum"] == [
        "unreachable",
        "timeout",
        "http_status",
        "malformed",
        "credentials",
    ]
    assert {"type": "integer"} in properties["status_code"]["anyOf"]
    assert {"type": "boolean"} in properties["times_words"]["anyOf"]


def test_openapi_default_speaker_service_is_marked_by_update_and_shown_on_links(
    openapi_spec: dict,
) -> None:
    schemas = openapi_spec["components"]["schemas"]
    service = schemas["TranscriptionServicePublic"]
    link = schemas["SpaceTranscriptionServiceLink"]
    summary = schemas["TranscriptionServiceSummary"]
    update = schemas["TranscriptionServiceUpdate"]

    assert set(service["properties"]) == {
        "id",
        "name",
        "endpoint_url",
        "is_enabled",
        "is_default",
        "security_classification",
        "space_count",
        "last_check",
        "created_at",
        "updated_at",
    }
    assert set(link["properties"]) == {
        "id",
        "name",
        "meets_security_classification",
        "available",
        "is_default",
    }
    assert set(summary["properties"]) == {
        "id",
        "name",
        "is_enabled",
        "is_default",
        "security_classification",
    }
    for schema in (service, link, summary):
        assert schema["properties"]["is_default"]["type"] == "boolean"
        assert "is_default" in schema["required"]
    # An update changes the mark only when it sends it, and never to null.
    assert update["properties"]["is_default"]["type"] == "boolean"
    assert "is_default" not in update.get("required", [])


def test_openapi_transcript_source_payloads_are_typed(openapi_spec: dict) -> None:
    schemas = openapi_spec["components"]["schemas"]

    segment = schemas["TranscriptSourceSegmentPublic"]
    assert set(segment["required"]) == {
        "segment_index",
        "file_index",
        "start",
        "end",
        "speaker",
        "text",
    }
    assert {"speaker_attribution", "overlap_ids"} <= set(segment["properties"])
    assert segment.get("additionalProperties") is True

    page = schemas["PresentTranscriptSourcePage"]
    speaker_review_refs = [
        option.get("$ref") for option in page["properties"]["speaker_review"]["anyOf"]
    ]
    assert "#/components/schemas/TranscriptSpeakerReviewPublic" in speaker_review_refs
    review_file = schemas["TranscriptSpeakerReviewFilePublic"]
    assert review_file["properties"]["overlaps"]["items"] == {
        "$ref": "#/components/schemas/TranscriptSpeakerOverlapPublic"
    }

    reason = schemas["TranscriptSourceOmissionReason"]
    assert reason["enum"] == [1, 2, 3]
    assert reason["x-enum-varnames"] == [
        "TOO_LARGE",
        "NO_SEGMENTS",
        "SEGMENTS_UNAVAILABLE",
    ]
    assert "TOO_LARGE" in reason["description"]
