"""Published mixed input flows, through the public start route and runtime."""

from uuid import UUID, uuid4

import pytest

from eneo.database.tables.mcp_server_table import SpacesMCPServers
from eneo.files.transcriber import TranscribedAudio
from eneo.flows import published_definition
from eneo.flows.application import flow_service
from eneo.flows.runtime.service_transcription import RegistryFlowTranscriber
from tests.integration.flows.test_flow_delete_fencing import _wav
from tests.integration.flows.test_flow_live_transcription_session import (
    UNREACHABLE_ENDPOINT,
    _add_to_space,
    _create_transcription_model,
)
from tests.integration.flows.test_flow_run_transcription_options import (
    _contract,
    _stored_inputs,
    dispatched,  # noqa: F401
)
from tests.integration.flows.test_flow_tool_step_retry import (
    _execute,
    tool_calls,  # noqa: F401
)
from tests.integration.flows.test_flow_tool_step_sessions import tool_flow  # noqa: F401
from tests.integration.flows.test_flow_transcription_choice import (
    headers as admin_headers,  # noqa: F401
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


CASE_FORM = {
    "fields": [
        {
            "name": "case_id",
            "label": "Referensnummer",
            "type": "text",
            "required": True,
        }
    ]
}


async def _publish_and_upload(
    client, headers, flow_id, assistant_id, metadata, steps, uploads
):
    path = f"/api/v1/flows/{flow_id}"
    update = await client.patch(
        f"{path}/",
        headers=headers,
        json={
            "name": "Blandade underlag",
            "metadata_json": metadata,
            "steps": [
                {
                    "assistant_id": str(assistant_id),
                    "step_order": order,
                    "user_description": f"Steg {order}",
                    "input_source": "flow_input" if order == 1 else "previous_step",
                    "input_type": "text",
                    "output_mode": "compose_text",
                    "output_type": "text",
                    **step,
                }
                for order, step in enumerate(steps, 1)
            ],
        },
    )
    assert update.status_code == 200, update.text
    ids = [step["id"] for step in update.json()["steps"]]
    published = await client.post(f"{path}/publish/", headers=headers)
    assert published.status_code == 200, published.text
    contract = await _contract(client, headers, flow_id)
    assert contract["json_input"]["keys"] == ["json"]
    assert [step["step_id"] for step in contract["steps_requiring_input"]] == [
        ids[index] for index in uploads
    ]
    files = {}
    for index, documents in uploads.items():
        step_id = ids[index]
        file_ids = []
        for upload in documents:
            response = await client.post(
                f"{path}/steps/{step_id}/runtime-files/",
                headers=headers,
                files={"upload_file": upload},
            )
            assert response.status_code == 201, response.text
            file_ids.append(response.json()["id"])
        files[step_id] = {"file_ids": file_ids}

    return ids, published.json()["published_version"], files, contract


@pytest.mark.parametrize("sources", ["form", "document", "audio", "all"])
async def test_mixed_run_inputs(
    client,
    db_container,
    admin_user,
    tool_flow,  # noqa: F811
    admin_headers,  # noqa: F811
    flow_process_auth_headers,
    tool_calls,  # noqa: F811
    dispatched,  # noqa: F811
    monkeypatch,
    sources,
):
    headers = dict(flow_process_auth_headers)
    flow_id = str(tool_flow.flow_id)
    path = f"/api/v1/flows/{flow_id}"
    tool_calls.fail_step_two = False
    metadata = {}
    payload = {"json": [0, 3]}
    question = "{{ indata_json }}"
    if sources in ("form", "all"):
        metadata["form_schema"] = CASE_FORM
        payload["case_id"] = "D-42"
        question = "{{ flow_input.case_id }} " + question

    steps = []
    uploads = {}
    transcribed = []

    async def transcribe(self, *args, file_id, **kwargs):
        transcribed.append(str(file_id))
        return TranscribedAudio(text="Ljudanteckning", duration_seconds=1)

    if sources in ("audio", "all"):
        model = await _create_transcription_model(
            client,
            admin_headers,
            endpoint=UNREACHABLE_ENDPOINT,
            supports_realtime=False,
        )
        await _add_to_space(db_container, str(tool_flow.space_id), model["id"])
        metadata["wizard"] = {
            "transcription_enabled": True,
            "transcription_model": {"id": model["id"]},
            "transcription_language": "sv",
        }
        monkeypatch.setattr(RegistryFlowTranscriber, "transcribe", transcribe)
        question += (
            " {{ transkribering }}"
            if sources == "audio"
            else " {{ flow_input.transkribering }}"
        )
        # Only the first step can use flow_input, which audio requires.
        uploads[0] = [("note.wav", _wav(), "audio/wav")]
        steps.append(
            {
                "input_type": "audio",
                "output_mode": "transcribe_only",
                "input_config": {
                    "runtime_input": {
                        "enabled": True,
                        "required": True,
                        "input_format": "audio",
                    }
                },
            },
        )
    json_step = len(steps)
    steps.append({"input_bindings": {"question": question}})
    if sources in ("document", "all"):
        uploads[len(steps)] = [
            ("b.txt", b"Bravo", "text/plain"),
            ("a.txt", b"Alfa", "text/plain"),
        ]
        steps.append(
            {
                "input_bindings": {"question": "{{ step_input.text }}"},
                "input_config": {
                    "runtime_input": {
                        "enabled": True,
                        "required": True,
                        "input_format": "document",
                        "max_files": 2,
                    }
                },
            }
        )
    if sources == "all":
        async with db_container() as container:
            container.session().add(
                SpacesMCPServers(
                    space_id=tool_flow.space_id, mcp_server_id=tool_flow.server_id
                )
            )
        steps.append(
            {
                "input_source": "tool",
                "input_config": {
                    "tool": {
                        **tool_flow.tool_config,
                        "arguments": {"case_id": "{{ flow_input.case_id }}"},
                    }
                },
            }
        )
        steps.append(
            {"input_source": "all_previous_steps", "review_policy": {"mode": "edit"}}
        )

    ids, version, files, contract = await _publish_and_upload(
        client, headers, flow_id, tool_flow.assistant_id, metadata, steps, uploads
    )
    assert contract["json_input_steps"] == [
        {"step_id": ids[json_step], "step_order": json_step + 1, "in_request": False}
    ]
    if sources == "all":
        field = contract["form_fields"][0]
        assert field["used_by_steps"] == [2, 4]
        assert field["request_steps"] == [4]
    body = {
        "expected_flow_version": version,
        "input_payload_json": payload,
        "step_inputs": files,
    }

    async def start(**changes):
        return await client.post(
            f"{path}/runs/",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={**body, **changes},
        )

    missing = await start(
        input_payload_json={k: v for k, v in payload.items() if k != "json"}
    )
    assert missing.status_code == 400, missing.text
    assert missing.json()["code"] == "flow_input_required_field_missing"
    if sources == "all":
        omitted = await start(step_inputs={ids[2]: files[ids[2]]})
        assert omitted.json()["code"] == "flow_run_required_step_input_missing"
        swapped = await start(
            step_inputs={ids[0]: files[ids[2]], ids[2]: files[ids[0]]}
        )
        assert swapped.status_code == 400, swapped.text
    assert not dispatched
    assert await _stored_inputs(db_container, flow_id) == {}

    created = await start()
    assert created.status_code == 201, created.text
    run_id = UUID(created.json()["id"])
    assert dispatched == [run_id]
    async with db_container() as container:
        run = await container.flow_run_repo().get(
            run_id=run_id, tenant_id=admin_user.tenant_id
        )
    result = await _execute(run, admin_user)
    response = await client.get(f"{path}/runs/{run_id}/steps/", headers=headers)
    assert response.status_code == 200, response.text
    assert result["status"] == (
        "awaiting_review" if sources == "all" else "completed"
    ), response.json()
    outputs = [step["output_payload_json"]["text"] for step in response.json()]
    expected = "D-42 0, 3" if "case_id" in payload else "0, 3"
    if sources in ("audio", "all"):
        expected += " Ljudanteckning"
    assert outputs[json_step] == expected
    if sources in ("document", "all"):
        assert (
            outputs[json_step + 1]
            == "[SOURCE 1]\nfile_name: b.txt\n\nBravo\n\n[SOURCE 2]\nfile_name: a.txt\n\nAlfa"
        )
    if sources in ("audio", "all"):
        assert transcribed == files[ids[0]]["file_ids"]
        assert outputs[0] == "Ljudanteckning"
    assert tool_calls.arguments == ([{"case_id": "D-42"}] if sources == "all" else [])


@pytest.mark.parametrize("legacy", [True, False])
async def test_publication_pins_mixed_input_validation(
    client,
    flow_process_auth_headers,
    create_published_compose_text_flow,
    dispatched,  # noqa: F811
    monkeypatch,
    legacy,
):
    if legacy:
        # Reproduce the old writer before the snapshot is checksummed.
        build = flow_service.build_published_definition_json

        def legacy_definition(**kwargs):
            definition = build(**kwargs)
            definition.pop("mixed_input_version", None)
            return definition

        monkeypatch.setattr(
            flow_service, "build_published_definition_json", legacy_definition
        )

    headers = dict(flow_process_auth_headers)
    flow = await create_published_compose_text_flow(
        client,
        headers,
        metadata_json={"form_schema": CASE_FORM},
        question="{{ flow_input.case_id }} {{ flow_input.json }}",
    )
    response = await client.post(
        f"/api/v1/flows/{flow.flow_id}/runs/",
        headers=headers,
        json={
            "expected_flow_version": flow.published_version,
            "input_payload_json": {"case_id": "D-42", "json": 7},
        },
    )
    if legacy:
        assert response.status_code == 201, response.text
    else:
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "flow_input_type_mismatch"


async def _execute_and_read(client, db_container, admin_user, headers, start, run_id):
    async with db_container() as container:
        run = await container.flow_run_repo().get(
            run_id=run_id, tenant_id=admin_user.tenant_id
        )
    await _execute(run, admin_user)
    result = await client.get(f"{start}{run_id}/", headers=headers)
    assert result.status_code == 200, result.text
    return result.json()["result"]


async def test_api_can_send_a_scalar_for_a_whole_json_read(
    client,
    db_container,
    admin_user,
    flow_process_auth_headers,
    create_published_compose_text_flow,
    dispatched,  # noqa: F811
):
    headers = dict(flow_process_auth_headers)
    flow = await create_published_compose_text_flow(
        client, headers, question="{{ flow_input.json }}"
    )
    contract = await _contract(client, headers, flow.flow_id)
    assert contract["json_input"]["keys"] == ["json"]
    assert contract["json_input"]["check_references"] is False
    start = f"/api/v1/flows/{flow.flow_id}/runs/"
    created = await client.post(
        start,
        headers=headers,
        json={
            "expected_flow_version": flow.published_version,
            "input_payload_json": {"json": 7},
        },
    )
    assert created.status_code == 201, created.text
    run_id = UUID(created.json()["id"])
    assert dispatched == [run_id]
    result = await _execute_and_read(
        client, db_container, admin_user, headers, start, run_id
    )
    assert result == {"kind": "inline_text", "text": "7"}


@pytest.mark.parametrize("version", [1, 2])
async def test_json_without_form_uses_the_published_admission_version(
    version,
    monkeypatch,
    client,
    db_container,
    admin_user,
    flow_process_auth_headers,
    create_published_compose_text_flow,
    dispatched,  # noqa: F811
):
    headers = dict(flow_process_auth_headers)
    with monkeypatch.context() as writer:
        if version == 2:
            writer.setattr(published_definition, "MIXED_INPUT_VERSION", 2)
        flow = await create_published_compose_text_flow(
            client, headers, question="{{ indata_json.rows.0.count }}"
        )
    # Admission must follow the saved version even after a writer rollback.
    contract = await _contract(client, headers, flow.flow_id)
    assert contract["json_input"]["check_references"] is (version == 2)
    path = f"/api/v1/flows/{flow.flow_id}"
    check = f"{path}/run-contract/check-json/"
    start = f"{path}/runs/"
    body = {
        "expected_flow_version": flow.published_version,
        "input_payload_json": {"json": {"rows": []}},
    }
    if version == 1:
        response = await client.post(check, headers=headers, json=body)
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "typed_io_validation_failed"
        assert not dispatched
        created = await client.post(start, headers=headers, json=body)
        assert created.status_code == 201, created.text
        assert dispatched == [UUID(created.json()["id"])]
        return
    for endpoint in (check, start):
        response = await client.post(endpoint, headers=headers, json=body)
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "flow_input_required_field_missing"
        assert response.json()["context"] == {"field_name": "json"}
    assert not dispatched
    assert await _stored_inputs(db_container, flow.flow_id) == {}

    body["input_payload_json"] = {"json": {"rows": [{"count": 0}]}}
    assert (await client.post(check, headers=headers, json=body)).status_code == 204
    created = await client.post(start, headers=headers, json=body)
    assert created.status_code == 201, created.text
    run_id = UUID(created.json()["id"])
    assert dispatched == [run_id]
    result = await _execute_and_read(
        client, db_container, admin_user, headers, start, run_id
    )
    assert result == {"kind": "inline_text", "text": "0"}


async def test_mixed_run_enqueues_once_and_preserves_distinct_keys(
    client,
    db_container,
    admin_user,
    flow_process_auth_headers,
    create_published_compose_text_flow,
    flow_broker_worker_seam,
):
    headers = dict(flow_process_auth_headers)
    flow = await create_published_compose_text_flow(
        client,
        headers,
        metadata_json={"form_schema": CASE_FORM},
        question=(
            "{{ flow_input.case_id }} {{ flow_input.text }} "
            "{{ flow_input.json.0 }} {{ flow_input.structured.0 }} {{ indata_json.0 }}"
        ),
    )
    contract = await _contract(client, headers, flow.flow_id)
    assert contract["json_input"]["keys"] == ["json", "structured"]
    assert contract["json_input"]["requires_text"] is True

    body = {
        "expected_flow_version": flow.published_version,
        "input_payload_json": {
            "case_id": "D-42",
            "text": "Mätning",
            "json": [0],
            "structured": [7],
        },
    }
    path = f"/api/v1/flows/{flow.flow_id}/runs/"
    headers["Idempotency-Key"] = str(uuid4())
    created = await client.post(path, headers=headers, json=body)
    assert created.status_code == 201, created.text
    repeated = await client.post(path, headers=headers, json=body)
    assert repeated.json()["id"] == created.json()["id"]
    # Check that Redis received one delivery, then run the worker function
    # in this process after inspecting the committed input.
    await flow_broker_worker_seam.discard_single_queued_delivery()
    run_id = UUID(created.json()["id"])
    async with db_container() as container:
        run = await container.flow_run_repo().get(
            run_id=run_id, tenant_id=admin_user.tenant_id
        )
    for key, value in body["input_payload_json"].items():
        assert run.input_payload_json[key] == value
    await _execute(run, admin_user)
    result = await client.get(f"{path}{run_id}/", headers=flow_process_auth_headers)
    assert result.status_code == 200, result.text
    completed = result.json()
    assert completed["status"] == "completed", completed
    assert completed["result"] == {"kind": "inline_text", "text": "D-42 Mätning 0 7 0"}
    assert completed["dispatch_attempt_count"] == 1
