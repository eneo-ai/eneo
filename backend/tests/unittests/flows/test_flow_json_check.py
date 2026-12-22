"""The run contract and JSON check use the same snapshot as run admission."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from eneo.flows.api.flow_upload_router import router
from eneo.roles.permissions import Permission
from eneo.server.exception_handlers import add_exception_handlers
from tests.unit.api_key_test_utils import flatten_routes
from tests.unittests.flows.test_flow_router import _enable_space_access, _user
from tests.unittests.flows.test_flow_run_contract_service import (
    _SPACE,
    _limits,
    _service,
)
from tests.unittests.flows.test_flow_run_service import (
    _flow,
    _flow_run_service,
    _input_publication,
)


def _client(question, *, input_version=2, can_run=True, source="form"):
    container = MagicMock()
    user = _user()
    container.user.return_value = user
    flow = _flow(
        user,
        metadata_json={
            "form_schema": {
                "fields": [{"name": "case_id", "type": "text", "required": True}]
            }
        }
        if source == "form"
        else None,
    )
    updated = {"input_bindings": {"question": question}}
    if source == "upload":
        updated["input_config"] = {
            "runtime_input": {
                "enabled": True,
                "required": True,
                "input_format": "document",
            }
        }
    flow.steps[0] = flow.steps[0].model_copy(update=updated)
    version = _input_publication(user, flow, input_version)
    # A subsequent draft edit must have no effect on either endpoint.
    flow.steps[0] = flow.steps[0].model_copy(update={"input_bindings": None})
    versions = AsyncMock()
    versions.get.return_value = version
    settings = AsyncMock()
    settings.get_flow_input_limits_resolved.return_value = _limits()
    container.flow_service.return_value.get_flow = AsyncMock(return_value=flow)
    container.flow_repo.return_value.get = AsyncMock(return_value=flow)
    _enable_space_access(
        container,
        can_edit=False,
        user_permissions=[Permission.FLOWS_VIEW, Permission.FLOWS_RUN]
        if can_run
        else [Permission.FLOWS_VIEW],
    )
    container.space_service.return_value.get_space.return_value = _SPACE
    container.flow_run_contract_service.return_value = _service(
        flow_service=container.flow_service(),
        settings_service=settings,
        flow_version_repo=versions,
    )
    container.flow_run_service.return_value = _flow_run_service(
        user=user,
        flow_repo=container.flow_repo(),
        flow_run_repo=AsyncMock(),
        flow_version_repo=versions,
        runtime_upload_repo=AsyncMock(),
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/flows")
    add_exception_handlers(app)
    for route in flatten_routes(list(app.routes)):
        if isinstance(route.route, APIRoute):
            for dependency in route.dependant.dependencies:
                app.dependency_overrides[dependency.call] = lambda: container
    return TestClient(app), f"/api/v1/flows/{flow.id}/run-contract/", container


def _body(payload, *, version=1):
    return {"expected_flow_version": version, "input_payload_json": payload}


@pytest.mark.parametrize(
    ("question", "input_version", "source"),
    [
        (
            "{{ indata_json }} {{ flow_input.json }} {{ flow.input.structured }}",
            2,
            "form",
        ),
        ("{{ indata_json }}", 2, None),
        ("{{ indata_json.private }}", None, "form"),
        ("{{ indata_json.private }}", None, None),
        ("{{ indata_json.private }}", 1, None),
    ],
)
def test_no_check_for_root_reads_or_legacy_publications(
    question, input_version, source
):
    client, path, _ = _client(question, input_version=input_version, source=source)
    assert client.get(path).json()["json_input"]["check_references"] is False
    result = client.post(
        path + "check-json/", json=_body({"json": {}, "structured": []})
    )
    assert result.status_code == 400
    assert result.json()["code"] == "typed_io_validation_failed"


@pytest.mark.parametrize(
    ("source", "input_version", "text"),
    [(None, 2, ""), (None, 2, "{{ indata_text }}"), ("form", 1, "")],
)
def test_check_json_resolves_published_paths_without_other_fields(
    source, input_version, text, caplog
):
    client, path, _ = _client(
        text + "{{ indata_json.private.0 }}", source=source, input_version=input_version
    )
    contract = client.get(path)
    assert contract.json()["json_input"]["check_references"] is True
    assert "private" not in contract.text
    endpoint = path + "check-json/"
    for payload in (
        {},
        {"json": {}},
        {"json": {"private": []}},
        {"json": {"private": "SENTINEL"}},
        {"json": ["SENTINEL"]},
    ):
        result = client.post(endpoint, json=_body(payload))
        assert result.status_code == 400
        assert result.json()["code"] == "flow_input_required_field_missing"
        assert result.json()["context"] == {"field_name": "json"}
        assert "private" not in result.text + caplog.text
        assert "SENTINEL" not in result.text + caplog.text
    for value in (0, False, None, "", [], {}):
        result = client.post(endpoint, json=_body({"structured": {"private": [value]}}))
        assert result.status_code == 204


def test_check_resolves_each_path_once_after_choosing_the_alias(monkeypatch):
    from eneo.flows.variable_resolver import FlowVariableResolver

    client, path, _ = _client(
        "{{ indata_json . rows . 0 }} {{ flow_input.json.rows.0 }} "
        "{{ flow . input . json . rows . 0 }} {{ flow_input.structured.rows.0 }}",
        source=None,
    )
    paths = []
    resolve = FlowVariableResolver.resolve_path

    def track(self, context, path, **kwargs):
        paths.append(path)
        return resolve(self, context, path, **kwargs)

    monkeypatch.setattr(FlowVariableResolver, "resolve_path", track)
    result = client.post(
        path + "check-json/",
        json=_body({"json": {"rows": [0]}, "structured": {"rows": [False]}}),
    )
    assert result.status_code == 204
    assert len(paths) == 2


def test_json_can_be_checked_before_a_required_upload():
    client, path, container = _client("{{ flow.input.json.rows.0 }}", source="upload")
    contract = client.get(path).json()
    assert contract["json_input"]["check_references"] is True
    assert contract["steps_requiring_input"][0]["required"] is True
    endpoint = path + "check-json/"
    missing = client.post(endpoint, json=_body({}))
    assert missing.json()["code"] == "flow_input_required_field_missing"
    assert missing.json()["context"] == {"field_name": "json"}
    assert client.post(endpoint, json=_body({"json": {"rows": [1]}})).status_code == 204
    assert not container.flow_run_service().runtime_upload_repo.mock_calls


@pytest.mark.parametrize(
    ("expression", "key", "good", "bad"),
    [
        ("indata_json.private.0", "json", {"private": [0]}, {"private": []}),
        ("indata_json.private.0", "structured", {"private": [False]}, {"private": 2}),
        ("flow_input.json.0.private", "json", [{"private": None}], [{}]),
        ("flow . input . structured . private", "structured", {"private": []}, []),
    ],
)
def test_check_json_needs_no_form_text_or_run(expression, key, good, bad, caplog):
    client, path, container = _client("{{ flow_input.text }} {{ " + expression + " }}")
    contract = client.get(path)
    assert contract.json()["json_input"]["check_references"] is True
    assert "private" not in contract.text
    result = client.post(path + "check-json/", json=_body({key: good}))
    assert result.status_code == 204
    assert result.content == b""
    assert result.headers["cache-control"] == "private, no-store"
    result = client.post(path + "check-json/", json=_body({key: bad}))
    assert result.status_code == 400
    assert result.json()["code"] == "flow_input_required_field_missing"
    assert result.json()["context"] == {"field_name": key}
    assert "private" not in result.text + caplog.text
    assert not container.flow_run_service().flow_run_repo.mock_calls
    assert not container.flow_run_service().runtime_upload_repo.mock_calls
    container.audit_service.assert_not_called()


@pytest.mark.parametrize("source", ["form", None])
def test_check_json_keeps_explicit_keys_distinct_and_uses_first_alias_source(
    caplog, source
):
    client, path, _ = _client(
        "{{ flow_input.structured.0 }} {{ indata_json.0.secret }}", source=source
    )
    result = client.post(
        path + "check-json/",
        json=_body(
            {
                "json": [{"secrets": "sensitive"}],
                "structured": [{"secret": 1}],
            }
        ),
    )
    assert result.status_code == 400
    assert result.json()["context"] == {"field_name": "json"}
    assert "secret" not in result.text + caplog.text
    assert "sensitive" not in result.text + caplog.text


def test_check_json_needs_both_fields_when_steps_read_both_explicitly():
    client, path, _ = _client(
        "{{ flow_input.json.count }} {{ flow_input.structured.unit }}"
    )
    assert client.get(path).json()["json_input"]["keys"] == ["json", "structured"]
    values = {"json": {"count": 0}, "structured": {"unit": "cm"}}
    endpoint = path + "check-json/"
    for key in values:
        missing = client.post(endpoint, json=_body({key: values[key]}))
        assert missing.status_code == 400
        assert missing.json()["code"] == "flow_input_required_field_missing"
    assert client.post(endpoint, json=_body(values)).status_code == 204


def test_check_json_requires_run_access_and_matching_version():
    body = _body({"json": {}}, version=2)
    client, path, container = _client("{{ indata_json.0 }}", can_run=False)
    assert client.post(path + "check-json/", json=body).status_code == 403
    container.flow_run_service().flow_version_repo.get.assert_not_awaited()
    client, path, container = _client("{{ indata_json.0 }}")
    stale = client.post(path + "check-json/", json=body)
    assert stale.status_code == 400
    assert stale.json()["code"] == "flow_run_stale_version"
    container.flow_run_service().flow_version_repo.get.assert_not_awaited()


def test_check_json_refuses_invalid_or_unrelated_input(caplog):
    client, path, container = _client("{{ indata_json.0 }}")
    for body in [
        _body({"json": []}, version=True),
        {"input_payload_json": {"json": []}},
        _body({"json": "sensitive"}),
        _body({"json": None}),
        _body({"text": "sensitive"}),
        _body({"sensitive": []}),
        _body({"case_id": "sensitive"}),
        _body({"json": []}) | {"step_inputs": {}},
    ]:
        result = client.post(path + "check-json/", json=body)
        assert result.status_code == 422
        assert "sensitive" not in result.text + caplog.text
    container.flow_run_service().flow_version_repo.get.assert_not_awaited()


def test_check_json_refuses_nul_in_keys_and_values_but_allows_literal_escapes(caplog):
    client, path, _ = _client("{{ indata_json.rows.0 }}")
    endpoint = path + "check-json/"
    for row in ["sensitive\x00value", {"sensitive\x00key": 1}, "\\\x00"]:
        response = client.post(endpoint, json=_body({"json": {"rows": [row]}}))
        assert response.status_code == 400
        assert response.json()["code"] == "typed_io_validation_failed"
        assert "sensitive" not in response.text + caplog.text

    literal = {r"\u0000": r"example\u0000"}
    response = client.post(endpoint, json=_body({"json": {"rows": [literal]}}))
    assert response.status_code == 204


def test_check_json_bounds_inline_payload_before_resolving_paths(monkeypatch):
    from eneo.flows import flow_run_payload_validation as validation

    client, path, _ = _client("{{ indata_json.0 }}")
    endpoint = path + "check-json/"
    # A browser cannot send Infinity but a JSON number may overflow to it.
    invalid = client.post(
        endpoint,
        content='{"expected_flow_version":1,"input_payload_json":{"json":[1e999]}}',
        headers={"content-type": "application/json"},
    )
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "typed_io_validation_failed"

    limit = len(b'{"expected_flow_version":1,"json":[0]}')
    settings = validation.get_settings().model_copy(
        update={"flow_max_inline_text_bytes": limit}
    )
    monkeypatch.setattr(validation, "get_settings", lambda: settings)
    assert client.post(endpoint, json=_body({"json": [0]})).status_code == 204
    too_large = client.post(endpoint, json=_body({"json": ["å"]}))
    assert too_large.status_code == 400
    assert too_large.json()["code"] == "flow_run_input_payload_too_large"
