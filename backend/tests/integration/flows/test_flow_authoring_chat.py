"""Adopted REST and loopback authoring share transactions and revision fences."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModelResponse,
)
from eneo.assistants.assistant import Assistant
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.flow_authoring_chats_table import FlowAuthoringChats
from eneo.database.tables.flow_tables import Flows, FlowSteps
from eneo.database.tables.prompts_table import Prompts, PromptsAssistants
from eneo.database.tables.questions_table import Questions
from eneo.database.tables.security_classifications_table import (
    SecurityClassification as SecurityClassifications,
)
from eneo.database.tables.tenant_table import Tenants
from eneo.flows.application.flow_authoring_chat import (
    AUTHORING_INSTRUCTIONS,
    authoring_chat_binding,
    load_authoring_chat,
)
from eneo.flows.domain.step_kinds import FlowStepKind, StepKindValues
from eneo.internal_mcp import flows
from eneo.main.exceptions import NotFoundException
from eneo.main.models import ModelId
from eneo.roles.permissions import Permission
from eneo.roles.role import RoleCreate
from eneo.services.service import DatastoreResult
from eneo.spaces.api.space_models import SpaceRoleValue
from eneo.users.user import UserAdd, UserState
from tests.integration.flows.test_flow_live_transcription_session import (
    UNREACHABLE_ENDPOINT,
    _create_transcription_model,
)


@pytest.fixture
async def enabled_flow(db_container, admin_user, client, flow_process_auth_headers):
    async with db_container() as container:
        flag = await container.feature_flag_repo().one(name="flows_core")
        await container.feature_flag_service().enable_tenant(
            flag.feature_id, admin_user.tenant_id
        )
        await container.session().execute(
            sa.update(CompletionModels)
            .where(CompletionModels.tenant_id == admin_user.tenant_id)
            # The chat's instructions alone exceed the seeded models' 8000
            # input tokens; a model that builds flows has a larger window.
            .values(supports_tool_calling=True, max_input_tokens=128_000)
        )
    headers = dict(flow_process_auth_headers)
    space_response = await client.post(
        "/api/v1/spaces/", headers=headers, json={"name": "Flow authoring adoption"}
    )
    assert space_response.status_code == 201, space_response.text
    flow_response = await client.post(
        "/api/v1/flows/",
        headers=headers,
        json={
            "space_id": space_response.json()["id"],
            "name": "Adopted flow",
        },
    )
    assert flow_response.status_code == 201, flow_response.text
    return flow_response.json(), headers


async def test_chat_bootstrap_is_idempotent_scoped_and_builds_an_empty_draft(
    client, enabled_flow, db_container
):
    flow, headers = enabled_flow
    url = f"/api/v1/flows/{flow['id']}/authoring-chat/"
    first = await client.post(url, headers=headers)
    assert first.status_code == 200, first.text
    second = await client.post(url, headers=headers)
    assert second.status_code == 200, second.text
    assert first.json() == second.json()
    chat = first.json()
    # An empty draft is there to be built: its new chat starts in Redigera.
    assert chat["editing"] is True
    async with db_container() as container:
        loaded = await load_authoring_chat(
            container,
            session_id=UUID(chat["session_id"]),
            assistant_id=UUID(chat["assistant_id"]),
            flow_id=UUID(flow["id"]),
        )
        assert str(loaded.flow_id) == flow["id"]
        with pytest.raises(NotFoundException):
            await load_authoring_chat(
                container, session_id=UUID(chat["session_id"]), assistant_id=uuid4()
            )
        with pytest.raises(NotFoundException):
            await load_authoring_chat(
                container, session_id=UUID(chat["session_id"]), flow_id=uuid4()
            )
    mode = await client.patch(
        url + chat["session_id"] + "/",
        headers=headers,
        json={"expected_revision": flow["draft_revision"], "editing": True},
    )
    assert mode.status_code == 200, mode.text
    assert mode.json()["editing"] is True
    # Files uploaded in the chat are looked up where the model needs them,
    # and the chat has the tool runtime's functions its space offers.
    assistant = await client.get(
        f"/api/v1/assistants/{chat['assistant_id']}/", headers=headers
    )
    assert assistant.status_code == 200, assistant.text
    assert assistant.json()["inline_file_text"] is False
    assert set(assistant.json()["enabled_capabilities"]) <= {
        "file_analysis",
        "file_creation",
        "charts",
        "compute",
    }


async def test_reopening_a_chat_gives_it_the_current_instructions_once(
    client, enabled_flow, db_container
):
    flow, headers = enabled_flow
    url = f"/api/v1/flows/{flow['id']}/authoring-chat/"
    chat = (await client.post(url, headers=headers)).json()
    assistant_id = UUID(chat["assistant_id"])

    async def prompts() -> tuple[str, int]:
        async with db_container() as container:
            rows = (
                await container.session().execute(
                    sa.select(Prompts.text, PromptsAssistants.is_selected)
                    .join(PromptsAssistants, PromptsAssistants.prompt_id == Prompts.id)
                    .where(PromptsAssistants.assistant_id == assistant_id)
                )
            ).all()
        return next(text for text, selected in rows if selected), len(rows)

    selected, _ = await prompts()
    async with db_container() as container:
        # A chat created before the instructions last changed.
        await container.session().execute(
            sa.update(Prompts).where(Prompts.text == selected).values(text="Old.")
        )
    _, before = await prompts()

    assert (await client.post(url, headers=headers)).status_code == 200
    selected, refreshed = await prompts()
    assert selected == AUTHORING_INSTRUCTIONS
    assert refreshed == before + 1

    assert (await client.post(url, headers=headers)).status_code == 200
    assert await prompts() == (AUTHORING_INSTRUCTIONS, refreshed)


async def test_failed_joint_edit_rolls_back_assistant_and_revision(
    client, enabled_flow
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    assistant = await client.post(
        base + "/assistants/", headers=headers, json={"name": "Original assistant"}
    )
    assert assistant.status_code == 201, assistant.text
    assistant_id = assistant.json()["id"]
    before = await client.get(base + "/", headers=headers)
    revision = before.json()["draft_revision"]
    response = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": revision,
            "definition": {
                "steps": [
                    {
                        "assistant_id": str(uuid4()),
                        "step_order": 1,
                        "input_source": "flow_input",
                        "input_type": "text",
                        "output_mode": "compose_text",
                        "output_type": "text",
                    }
                ]
            },
            "assistants": [
                {"assistant_id": assistant_id, "changes": {"name": "Must roll back"}}
            ],
        },
    )
    assert response.status_code in {400, 404}, response.text
    after = await client.get(base + "/", headers=headers)
    assert after.json()["draft_revision"] == revision
    current_assistant = await client.get(
        base + f"/assistants/{assistant_id}/", headers=headers
    )
    assert current_assistant.json()["name"] == "Original assistant"
    success = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": revision,
            "definition": {"description": "Saved once"},
            "assistants": [
                {"assistant_id": assistant_id, "changes": {"name": "Saved assistant"}}
            ],
        },
    )
    assert success.status_code == 200, success.text
    assert success.json()["draft_revision"] == revision + 1
    stale = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": revision,
            "definition": {"description": "Must not overwrite"},
        },
    )
    assert stale.status_code == 400, stale.text
    assert stale.json()["code"] == "stale_revision"


@pytest.mark.parametrize("input_format", ["document", "audio", "file"])
async def test_manual_upload_settings_survive_editor_save_and_publication(
    client, enabled_flow, input_format
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    runtime_input = {
        "enabled": True,
        "required": True,
        "max_files": 3,
        "input_format": input_format,
        "accepted_mimetypes_override": ["application/x-eneo-custom"],
        "label": "My source",
    }
    definition = {}
    if input_format == "audio":
        model = await _create_transcription_model(
            client, headers, endpoint=UNREACHABLE_ENDPOINT, supports_realtime=False
        )
        granted = await client.patch(
            f"/api/v1/spaces/{flow['space_id']}/",
            headers=headers,
            json={"transcription_models": [{"id": model["id"]}]},
        )
        assert granted.status_code == 200, granted.text
        definition = {
            "metadata_json": {
                "wizard": {
                    "transcription_enabled": True,
                    "transcription_model": {"id": model["id"]},
                }
            }
        }
    saved = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": definition,
            "new_steps": [
                {
                    "name": "Read the source",
                    "configuration": {
                        "input_source": "flow_input",
                        "input_type": "text",
                        "output_mode": "pass_through",
                        "output_type": "text",
                        "input_config": {"runtime_input": runtime_input},
                    },
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    reopened = await client.get(base + "/", headers=headers)
    assert reopened.status_code == 200, reopened.text
    step = reopened.json()["steps"][0]
    assert step["input_config"]["runtime_input"] == runtime_input
    published = await client.post(base + "/publish/", headers=headers)
    assert published.status_code == 200, published.text
    response = await client.get(base + "/run-contract/", headers=headers)
    assert response.status_code == 200, response.text
    contract = response.json()["steps_requiring_input"][0]
    assert contract["step_id"] == step["id"]
    assert contract["input_format"] == input_format
    assert contract["accepted_mimetypes"] == ["application/x-eneo-custom"]
    assert contract["required"] is True
    assert contract["max_files"] == 3
    assert contract["label"] == "My source"


async def test_new_step_and_its_prompt_are_saved_in_one_revision(client, enabled_flow):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    response = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                {
                    "name": "A new step",
                    "configuration": {
                        "input_source": "flow_input",
                        "input_type": "text",
                        "output_mode": "compose_text",
                        "output_type": "text",
                    },
                    "assistant": {"prompt": {"text": "Saved atomically"}},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["draft_revision"] == flow["draft_revision"] + 1
    assert len(saved["steps"]) == 1
    step = saved["steps"][0]
    assistant = await client.get(
        base + f"/assistants/{step['assistant_id']}/", headers=headers
    )
    assert assistant.status_code == 200, assistant.text
    assert assistant.json()["prompt"]["text"] == "Saved atomically"


def _loopback_ctx(token: str) -> SimpleNamespace:
    """The slice of a FastMCP ``Context`` the loopback foundation reads."""
    request = SimpleNamespace(headers={"authorization": f"Bearer {token}"})
    return SimpleNamespace(request_context=SimpleNamespace(request=request))


def _page(result) -> dict:
    return json.loads(result.content[0].text)


async def _chat_token(db_container, admin_user, chat: dict, *, session_id=None) -> str:
    async with db_container() as container:
        user = await container.user_repo().get_user_by_email(admin_user.email)
        return container.auth_service().create_scoped_mcp_token(
            user,
            assistant_id=UUID(chat["assistant_id"]),
            session_id=session_id or UUID(chat["session_id"]),
        )


async def test_flow_tools_act_on_the_chats_flow_only_in_edit_mode(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    url = f"/api/v1/flows/{flow['id']}/authoring-chat/"
    chat = (await client.post(url, headers=headers)).json()
    ask = await client.patch(
        url + chat["session_id"] + "/",
        headers=headers,
        json={"expected_revision": flow["draft_revision"], "editing": False},
    )
    assert ask.status_code == 200, ask.text
    ctx = _loopback_ctx(await _chat_token(db_container, admin_user, chat))

    read = await flows.read_flow(ctx)
    assert not read.isError
    assert read.structuredContent == {
        "flow_id": flow["id"],
        "draft_revision": flow["draft_revision"],
    }
    assert flow["name"] in _page(read)["content"]

    refused = await flows.update_flow_settings(
        ctx, flow["draft_revision"], {"description": "Via chat"}
    )
    assert refused.isError
    assert "edit mode" in _page(refused)["message"]

    mode = await client.patch(
        url + chat["session_id"] + "/",
        headers=headers,
        json={"expected_revision": flow["draft_revision"], "editing": True},
    )
    assert mode.status_code == 200, mode.text

    saved = await flows.update_flow_settings(
        ctx, flow["draft_revision"], {"description": "Via chat"}
    )
    assert not saved.isError, saved.content[0].text
    current = (await client.get(f"/api/v1/flows/{flow['id']}/", headers=headers)).json()
    assert current["description"] == "Via chat"
    assert current["draft_revision"] == flow["draft_revision"] + 1

    stale = await flows.update_flow_settings(
        ctx, flow["draft_revision"], {"description": "Overwrite"}
    )
    assert stale.isError
    assert _page(stale)["code"] == "stale_revision"


async def test_run_tools_reach_the_chats_flow(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    chat = (
        await client.post(
            f"/api/v1/flows/{flow['id']}/authoring-chat/", headers=headers
        )
    ).json()
    ctx = _loopback_ctx(await _chat_token(db_container, admin_user, chat))

    result = await flows.read_run(ctx, uuid4())

    assert result.isError
    page = json.loads(result.content[0].text)
    assert page["errors"] is None, page
    assert "not found" in page["message"].lower()


async def test_a_token_for_another_chat_reaches_no_flow(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    chat = (
        await client.post(
            f"/api/v1/flows/{flow['id']}/authoring-chat/", headers=headers
        )
    ).json()
    ctx = _loopback_ctx(
        await _chat_token(db_container, admin_user, chat, session_id=uuid4())
    )

    result = await flows.read_flow(ctx)

    assert result.isError
    assert flow["name"] not in result.content[0].text


def _new_step(name: str, prompt: str, *, input_source: str) -> dict:
    return {
        "name": name,
        "configuration": {
            "input_source": input_source,
            "input_type": "text",
            "output_mode": "compose_text",
            "output_type": "text",
        },
        "assistant": {"prompt": {"text": prompt}},
    }


async def _prompt(client, base: str, headers, step: dict) -> str:
    response = await client.get(
        base + f"/assistants/{step['assistant_id']}/", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()["prompt"]["text"]


async def test_reordered_steps_keep_reading_the_steps_they_read(client, enabled_flow):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                _new_step("Collect", "Collect the facts.", input_source="flow_input"),
                _new_step(
                    "Write",
                    "Write from {{step_1.output}}.",
                    input_source="previous_step",
                ),
            ],
        },
    )
    assert created.status_code == 200, created.text
    collect, write = created.json()["steps"]

    inserted = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": created.json()["draft_revision"],
            "definition": {},
            "new_steps": [
                _new_step("Greet", "Greet the reader.", input_source="flow_input")
            ],
            "step_edits": [
                {
                    "step_id": collect["id"],
                    "changes": {"input_source": "previous_step"},
                }
            ],
            "step_order": [
                {"new_step": 0},
                {"step_id": collect["id"]},
                {"step_id": write["id"]},
            ],
        },
    )

    assert inserted.status_code == 200, inserted.text
    saved = inserted.json()
    assert saved["draft_revision"] == created.json()["draft_revision"] + 1
    assert [step["user_description"] for step in saved["steps"]] == [
        "Greet",
        "Collect",
        "Write",
    ]
    assert await _prompt(client, base, headers, saved["steps"][2]) == (
        "Write from {{step_2.output}}."
    )

    refused = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": saved["draft_revision"],
            "definition": {},
            "step_order": [
                {"step_id": saved["steps"][0]["id"]},
                {"step_id": write["id"]},
            ],
        },
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "flow_step_read_lost_producer"
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == saved["draft_revision"]
    assert len(current["steps"]) == 3


def _assert_reader_changes(result, *expected):
    receipt = json.loads(_page(result)["content"])
    assert receipt["saved"] and receipt.get("changes_complete", True)
    assert receipt["also_changed"] == result.structuredContent["also_changed"]
    assert [item for item in receipt["also_changed"] if "settings" not in item] == [
        {"step_order": order, "fields": [field]} for order, field in expected
    ]


async def test_chat_moves_and_removes_steps_through_the_same_rules(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                _new_step("Collect", "Collect the facts.", input_source="flow_input"),
                _new_step("Check", "Check the facts.", input_source="previous_step"),
                _new_step("Draft", "Draft a text.", input_source="previous_step"),
                _new_step(
                    "Write",
                    "Write from {{step_2.output}}.",
                    input_source="previous_step",
                ),
            ],
        },
    )
    assert created.status_code == 200, created.text
    collect, check, draft, write = created.json()["steps"]
    revision = created.json()["draft_revision"]
    url = base + "/authoring-chat/"
    chat = (await client.post(url, headers=headers)).json()
    mode = await client.patch(
        url + chat["session_id"] + "/",
        headers=headers,
        json={"expected_revision": revision, "editing": True},
    )
    assert mode.status_code == 200, mode.text
    ctx = _loopback_ctx(await _chat_token(db_container, admin_user, chat))

    refused = await flows.remove_step(ctx, revision, UUID(check["id"]))
    assert refused.isError
    assert _page(refused)["code"] == "flow_step_read_lost_producer"

    moved = await flows.move_step(ctx, revision, UUID(draft["id"]), 2)
    assert not moved.isError, moved.content[0].text
    assert moved.structuredContent["order_change"] == {"before": 3, "after": 2}
    revision += 1
    order = json.loads(_page(moved)["content"])["steps"]
    assert [item["step_id"] for item in order] == [
        collect["id"],
        draft["id"],
        check["id"],
        write["id"],
    ]
    assert await _prompt(client, base, headers, write) == (
        "Write from {{step_3.output}}."
    )
    _assert_reader_changes(moved, (4, "assistant.prompt"))
    assert "Write from" not in moved.content[0].text

    removed = await flows.remove_step(ctx, revision, UUID(draft["id"]))
    assert not removed.isError, removed.content[0].text
    assert removed.structuredContent["order_change"] == {"before": 2, "after": None}
    revision += 1
    current = (await client.get(base + "/", headers=headers)).json()
    assert [step["id"] for step in current["steps"]] == [
        collect["id"],
        check["id"],
        write["id"],
    ]
    assert await _prompt(client, base, headers, write) == (
        "Write from {{step_2.output}}."
    )
    _assert_reader_changes(removed, (3, "assistant.prompt"))

    ahead = await flows.move_step(ctx, revision, UUID(write["id"]), 2)
    assert ahead.isError
    assert _page(ahead)["code"] == "flow_step_read_lost_producer"


async def _editing_chat(client, db_container, admin_user, base, headers, revision):
    url = base + "/authoring-chat/"
    chat = (await client.post(url, headers=headers)).json()
    mode = await client.patch(
        url + chat["session_id"] + "/",
        headers=headers,
        json={"expected_revision": revision, "editing": True},
    )
    assert mode.status_code == 200, mode.text
    return _loopback_ctx(await _chat_token(db_container, admin_user, chat))


def _record_audit(monkeypatch: pytest.MonkeyPatch) -> list[ActionType]:
    actions: list[ActionType] = []
    log_async = AuditService.log_async

    async def record(self: AuditService, **kwargs):
        actions.append(kwargs["action"])
        return await log_async(self, **kwargs)

    monkeypatch.setattr(AuditService, "log_async", record)
    return actions


async def test_chat_renames_carry_reads_and_a_refused_edit_audits_nothing(
    client, enabled_flow, db_container, admin_user, monkeypatch: pytest.MonkeyPatch
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {
                "metadata_json": {
                    "form_schema": {"fields": [{"name": "kommun", "type": "text"}]}
                }
            },
            "new_steps": [
                _new_step("Collect", "Collect the facts.", input_source="flow_input"),
                _new_step(
                    "Write",
                    "Write from {{ Collect }} for {{ flow_input.kommun }}.",
                    input_source="previous_step",
                ),
            ],
        },
    )
    assert created.status_code == 200, created.text
    collect, write = created.json()["steps"]
    revision = created.json()["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    audited = _record_audit(monkeypatch)

    # Write reads Collect by its name, which this edit takes away.
    refused = await flows.update_step(
        ctx,
        revision,
        UUID(collect["id"]),
        {"user_description": None},
        {"prompt": {"text": "Never saved."}},
    )
    assert refused.isError
    assert _page(refused)["code"] == "flow_step_read_lost_producer"
    assert audited == []
    assert await _prompt(client, base, headers, collect) == "Collect the facts."

    renamed = await flows.update_step(
        ctx, revision, UUID(collect["id"]), {"user_description": "Facts"}
    )
    assert not renamed.isError, renamed.content[0].text
    # The change is judged against the suggestions: a rename introduces none.
    assert _page(renamed)["introduced_suggestions"] == []
    receipt = json.loads(_page(renamed)["content"])
    assert receipt["also_changed"] == [
        {"step_order": 2, "fields": ["assistant.prompt"]}
    ]
    assert "Write from" not in renamed.content[0].text
    assert isinstance(_page(renamed)["suggestion_count"], int)
    revision += 1
    assert await _prompt(client, base, headers, write) == (
        "Write from {{ Facts }} for {{ flow_input.kommun }}."
    )

    field_renamed = await flows.update_flow_settings(
        ctx,
        revision,
        {
            "metadata_json": {
                "form_schema": {"fields": [{"name": "ort", "type": "text"}]}
            },
            "form_field_renames": {"kommun": "ort"},
        },
    )
    assert not field_renamed.isError, field_renamed.content[0].text
    revision += 1
    assert await _prompt(client, base, headers, write) == (
        "Write from {{ Facts }} for {{ flow_input.ort }}."
    )
    _assert_reader_changes(field_renamed, (2, "assistant.prompt"))

    removed = await flows.update_flow_settings(
        ctx, revision, {"metadata_json": {"form_schema": {"fields": []}}}
    )
    assert removed.isError
    assert _page(removed)["code"] == "flow_form_field_still_read"


async def _two_steps_sharing_an_assistant(client, flow, headers, base):
    """Collect and Check, with Check on Collect's assistant; the draft
    revision after the change."""
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                _new_step("Collect", "Shared prompt.", input_source="flow_input"),
                _new_step("Check", "Own prompt.", input_source="previous_step"),
            ],
        },
    )
    assert created.status_code == 200, created.text
    collect, check = created.json()["steps"]
    step_keys = {
        "id",
        "assistant_id",
        "step_order",
        "user_description",
        "input_source",
        "input_type",
        "output_mode",
        "output_type",
    }
    sharing = await client.patch(
        base + "/",
        headers=headers,
        json={
            "expected_revision": created.json()["draft_revision"],
            "steps": [
                {key: collect[key] for key in step_keys},
                {
                    **{key: check[key] for key in step_keys},
                    "assistant_id": collect["assistant_id"],
                },
            ],
        },
    )
    assert sharing.status_code == 200, sharing.text
    return collect, check, sharing.json()["draft_revision"]


async def test_chat_edit_of_a_shared_assistant_gives_the_step_its_own_copy(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    collect, check, revision = await _two_steps_sharing_an_assistant(
        client, flow, headers, base
    )
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)

    # Only the instruction changes: the call names no step fields.
    result = await flows.update_step(
        ctx,
        revision,
        UUID(check["id"]),
        assistant_changes={"prompt": {"text": "Only for Check."}},
    )

    assert not result.isError, result.content[0].text
    receipt = json.loads(_page(result)["content"])
    copy_id = receipt["assistant_id"]
    assert receipt["changes"] == [{"field": "assistant.prompt"}]
    assert receipt["also_changed"] == [{"step_order": 2, "fields": ["assistant_id"]}]
    assert "Shared prompt." not in result.content[0].text
    assert result.structuredContent["changes"][0]["fields"] == [
        {
            "field": "assistant.prompt",
            "before": "Shared prompt.",
            "after": "Only for Check.",
        }
    ]
    assert copy_id != collect["assistant_id"]
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision + 1
    assert [step["assistant_id"] for step in current["steps"]] == [
        collect["assistant_id"],
        copy_id,
    ]
    assert await _prompt(client, base, headers, collect) == "Shared prompt."
    assert await _prompt(client, base, headers, current["steps"][1]) == (
        "Only for Check."
    )


async def test_chat_receipt_reflects_public_assistant_values_on_the_new_copy(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    collect, check, revision = await _two_steps_sharing_an_assistant(
        client, flow, headers, base
    )
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    result = await flows.update_step(
        ctx,
        revision,
        UUID(check["id"]),
        assistant_changes={"description": "Second step only"},
    )
    assert not result.isError, result.content[0].text
    saved = (await client.get(base + "/", headers=headers)).json()
    assert saved["steps"][0]["assistant_id"] == collect["assistant_id"]
    copied = saved["steps"][1]["assistant_id"]
    assert copied != collect["assistant_id"]
    read = await client.get(base + f"/assistants/{copied}/", headers=headers)
    (field,) = result.structuredContent["changes"][0]["fields"]
    assert field["field"] == "assistant.description"
    assert field["after"] == read.json()["description"] == "Second step only"
    assert "Second step only" not in result.content[0].text


async def test_missing_room_for_a_receipt_rolls_back_the_revision_and_copy(
    client, enabled_flow, db_container, admin_user, monkeypatch
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    _, check, revision = await _two_steps_sharing_an_assistant(
        client, flow, headers, base
    )
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    original = (await client.get(base + "/", headers=headers)).json()
    monkeypatch.setattr(flows, "default_page_cap", lambda: 120)
    result = await flows.update_step(
        ctx,
        revision,
        UUID(check["id"]),
        assistant_changes={"description": "Never persisted"},
    )
    assert result.isError is True
    assert "rolled back" in result.content[0].text
    saved = (await client.get(base + "/", headers=headers)).json()
    assert saved["draft_revision"] == revision
    assert saved["steps"] == original["steps"]


async def test_a_suggestion_previews_targets_and_names_the_saved_effects(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    steps = [
        _new_step("Read", "First task.", input_source="flow_input"),
        _new_step(
            "Check",
            "Check independently.\n{{ step_1.output.text }}",
            input_source="previous_step",
        ),
    ]
    for step in steps:
        step["configuration"]["output_mode"] = "pass_through"
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": steps,
        },
    )
    assert created.status_code == 200, created.text
    first, second = created.json()["steps"]
    revision = created.json()["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    read = await flows.read_flow_suggestions(ctx)
    assert not read.isError
    data = json.loads(_page(read)["content"])
    assert data["runs"] is None
    item = next(item for item in data["items"] if item["code"] == "duplicate_read")
    assert item["fix"] == {
        "kind": "patch",
        "writes": [{"step_id": second["id"], "fields": ["assistant.prompt"]}],
    }
    assert "Check independently." not in read.content[0].text
    assert "step_1.output.text" in await _prompt(client, base, headers, second)
    changed = await flows.apply_flow_suggestions(ctx, [item["fingerprint"]], revision)
    assert not changed.isError, changed.content[0].text
    receipt = json.loads(_page(changed)["content"])
    assert receipt["also_changed"] == [
        {"step_order": 2, "fields": ["assistant.prompt"]}
    ]
    assert changed.structuredContent["also_changed"] == receipt["also_changed"]
    assert await _prompt(client, base, headers, first) == "First task."
    assert (
        await _prompt(client, base, headers, second)
    ).strip() == "Check independently."
    stale = await flows.apply_flow_suggestions(ctx, [item["fingerprint"]], revision)
    assert stale.isError
    assert (await client.get(base + "/", headers=headers)).json()[
        "draft_revision"
    ] == revision + 1


async def test_applying_only_the_second_suggestion_keeps_the_first_available(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    first_prompt = "Check dates.\n{{ step_1.output.text }}"
    second_prompt = "Check names.\n{{ step_2.output.text }}"
    steps = [
        _new_step("Read", "Read the notes.", input_source="flow_input"),
        _new_step("Dates", first_prompt, input_source="previous_step"),
        _new_step("Names", second_prompt, input_source="previous_step"),
    ]
    for step in steps:
        step["configuration"]["output_mode"] = "pass_through"
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": steps,
        },
    )
    assert created.status_code == 200, created.text
    _, dates, names = created.json()["steps"]
    revision = created.json()["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)

    async def duplicate_reads():
        read = await flows.read_flow_suggestions(ctx)
        assert not read.isError, read.content[0].text
        data = json.loads(_page(read)["content"])
        return [item for item in data["items"] if item["code"] == "duplicate_read"]

    first, second = await duplicate_reads()
    for item, step in [(first, dates), (second, names)]:
        assert item["fix"]["writes"] == [
            {"step_id": step["id"], "fields": ["assistant.prompt"]}
        ]

    chosen = second["fingerprint"]
    changed = await flows.apply_flow_suggestions(ctx, [chosen], revision)
    assert not changed.isError, changed.content[0].text
    receipt = json.loads(_page(changed)["content"])
    assert receipt["applied"] == [chosen]
    assert receipt["skipped"] == []
    assert receipt["also_changed"] == [
        {"step_order": 3, "fields": ["assistant.prompt"]}
    ]

    saved = (await client.get(base + "/", headers=headers)).json()
    assert saved["draft_revision"] == revision + 1
    _, saved_dates, saved_names = saved["steps"]
    assert await _prompt(client, base, headers, saved_dates) == first_prompt
    assert (await _prompt(client, base, headers, saved_names)).strip() == "Check names."
    (remaining,) = await duplicate_reads()
    assert remaining["fingerprint"] == first["fingerprint"]


async def test_an_empty_assistant_change_leaves_a_shared_assistant_shared(
    client, enabled_flow, db_container, admin_user, monkeypatch: pytest.MonkeyPatch
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    collect, check, revision = await _two_steps_sharing_an_assistant(
        client, flow, headers, base
    )
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    assistants = await _flow_assistant_count(db_container, flow["id"])
    audited = _record_audit(monkeypatch)

    # An empty assistant change is no change: refused, with nothing saved.
    nothing = await flows.update_step(
        ctx, revision, UUID(check["id"]), assistant_changes={}
    )
    assert nothing.isError
    assert "changes nothing" in nothing.content[0].text
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision
    assert current["steps"][1]["assistant_id"] == collect["assistant_id"]
    assert await _flow_assistant_count(db_container, flow["id"]) == assistants
    assert audited == []

    # Beside a step change it gives the step no copy of the assistant.
    renamed = await flows.update_step(
        ctx,
        revision,
        UUID(check["id"]),
        {"user_description": "Verify"},
        assistant_changes={},
    )

    assert not renamed.isError, renamed.content[0].text
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision + 1
    assert current["steps"][1]["user_description"] == "Verify"
    assert [step["assistant_id"] for step in current["steps"]] == [
        collect["assistant_id"],
        collect["assistant_id"],
    ]
    assert await _flow_assistant_count(db_container, flow["id"]) == assistants


async def test_an_instruction_changed_alone_is_one_revision_and_a_refusal_leaves_no_trace(
    client, enabled_flow, db_container, admin_user, monkeypatch: pytest.MonkeyPatch
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                _new_step("Collect", "Collect the facts.", input_source="flow_input")
            ],
        },
    )
    assert created.status_code == 200, created.text
    (collect,) = created.json()["steps"]
    revision = created.json()["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    assistants = await _flow_assistant_count(db_container, flow["id"])
    audited = _record_audit(monkeypatch)

    # Neither part is given: refused as update_steps refuses such an edit.
    nothing = await flows.update_step(ctx, revision, UUID(collect["id"]))
    assert nothing.isError
    assert "changes nothing" in nothing.content[0].text
    # The draft was read before another change: refused, with nothing saved.
    stale = await flows.update_step(
        ctx,
        revision - 1,
        UUID(collect["id"]),
        assistant_changes={"prompt": {"text": "Never saved."}},
    )
    assert stale.isError
    assert _page(stale)["code"] == "stale_revision"
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision
    assert await _prompt(client, base, headers, collect) == "Collect the facts."
    assert await _flow_assistant_count(db_container, flow["id"]) == assistants
    assert audited == []

    saved = await flows.update_step(
        ctx,
        revision,
        UUID(collect["id"]),
        assistant_changes={"prompt": {"text": "Collect the dates."}},
    )

    assert not saved.isError, saved.content[0].text
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision + 1
    # The step's own assistant is changed where it is: no copy is made.
    assert current["steps"][0]["assistant_id"] == collect["assistant_id"]
    assert await _flow_assistant_count(db_container, flow["id"]) == assistants
    assert await _prompt(client, base, headers, collect) == "Collect the dates."
    assert audited != []


# --- The chat's model -------------------------------------------------------


_REASONING_LEVELS: dict[str, object] = {
    "temperature": {"supported": False},
    "top_p": {"supported": False},
    "reasoning_effort": {
        "supported": True,
        "control": "select",
        "options": ["low", "medium", "high"],
    },
    "verbosity": {"supported": False},
    "presence_penalty": {"supported": False},
    "frequency_penalty": {"supported": False},
    "top_k": {"supported": False},
}


@dataclass(frozen=True)
class ModelChoices:
    flow: dict
    headers: dict[str, str]
    chat: dict
    url: str
    space_default_id: str
    strong_id: str
    without_tools_id: str
    outside_id: str


async def _space_model_ids(client, headers, space_id: str) -> list[str]:
    space = await client.get(f"/api/v1/spaces/{space_id}/", headers=headers)
    assert space.status_code == 200, space.text
    return [model["id"] for model in space.json()["completion_models"]]


async def _assistant_model(db_container, assistant_id: str) -> tuple[UUID, dict]:
    async with db_container() as container:
        row = (
            await container.session().execute(
                sa.select(
                    Assistants.completion_model_id,
                    Assistants.completion_model_kwargs,
                ).where(Assistants.id == UUID(assistant_id))
            )
        ).one()
    return row.completion_model_id, dict(row.completion_model_kwargs or {})


@pytest.fixture
async def model_choices(
    client, enabled_flow, db_container, completion_model_factory
) -> ModelChoices:
    flow, headers = enabled_flow
    space_id = flow["space_id"]
    before = await _space_model_ids(client, headers, space_id)
    async with db_container() as container:
        session = container.session()
        strong = await completion_model_factory(
            session, f"strong-{uuid4().hex[:6]}", reasoning=True
        )
        without_tools = await completion_model_factory(
            session, f"plain-{uuid4().hex[:6]}"
        )
        outside = await completion_model_factory(session, f"outside-{uuid4().hex[:6]}")
        await session.execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id.in_([strong.id, outside.id]))
            .values(supports_tool_calling=True, max_input_tokens=128_000)
        )
        await session.execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id == strong.id)
            .values(model_kwargs_capabilities=_REASONING_LEVELS)
        )
        ids = (str(strong.id), str(without_tools.id), str(outside.id))
    linked = await client.patch(
        f"/api/v1/spaces/{space_id}/",
        headers=headers,
        json={
            "completion_models": [
                {"id": model_id} for model_id in [*before, ids[0], ids[1]]
            ]
        },
    )
    assert linked.status_code == 200, linked.text
    url = f"/api/v1/flows/{flow['id']}/authoring-chat/"
    opened = await client.post(url, headers=headers)
    assert opened.status_code == 200, opened.text
    # The mode tests start in Fråga; the empty draft's chat starts in Redigera.
    asking = await client.patch(
        url + opened.json()["session_id"] + "/",
        headers=headers,
        json={"expected_revision": flow["draft_revision"], "editing": False},
    )
    assert asking.status_code == 200, asking.text
    chat = asking.json()
    assert chat["completion_model_id"] is None
    assert chat["default_completion_model_id"] in before
    return ModelChoices(
        flow=flow,
        headers=headers,
        chat=chat,
        url=url,
        space_default_id=chat["default_completion_model_id"],
        strong_id=ids[0],
        without_tools_id=ids[1],
        outside_id=ids[2],
    )


async def test_step_assistant_cannot_pair_a_cached_model_with_a_new_revision(
    client, model_choices: ModelChoices, db_container, admin_user, monkeypatch
):
    from eneo.flows.infrastructure.flow_repo import FlowRepository

    m = model_choices
    base = f"/api/v1/flows/{m.flow['id']}"
    response = await client.patch(
        base + "/editor/",
        headers=m.headers,
        json={
            "expected_revision": m.flow["draft_revision"],
            "definition": {},
            "new_steps": [_new_step("Check", "Check.", input_source="flow_input")],
        },
    )
    assert response.status_code == 200, response.text
    revision = response.json()["draft_revision"]
    step = response.json()["steps"][0]
    ctx = await _editing_chat(
        client, db_container, admin_user, base, m.headers, revision
    )
    step_id = UUID(step["id"])
    version = FlowRepository.definition_version
    held = []

    async def commit_after_settings(repo, **kwargs):
        if not held:
            # Keep the first reader's ORM value alive while a separate
            # authoring transaction changes both the model and its settings.
            held.append(await repo.session.get(Assistants, UUID(step["assistant_id"])))
            assert held[0].completion_model_id != UUID(m.strong_id)
            changed = await flows.update_step(
                ctx,
                revision,
                step_id,
                assistant_changes={
                    "completion_model": {"id": m.strong_id},
                    "completion_model_kwargs": {"reasoning_effort": "low"},
                },
            )
            assert not changed.isError, changed.content[0].text
        return await version(repo, **kwargs)

    monkeypatch.setattr(FlowRepository, "definition_version", commit_after_settings)
    result = await flows.read_step_assistant(ctx, step_id, section="models")
    assert not result.isError, result.content[0].text
    page = _page(result)
    assert page["draft_revision"] == revision + 1
    value = json.loads(page["content"])
    assert value["completion_model"]["id"] == m.strong_id
    assert value["completion_model_kwargs"]["reasoning_effort"] == "low"


async def test_step_model_choices_and_settings_follow_the_saved_step_only(
    client, model_choices: ModelChoices, db_container, admin_user
):
    m = model_choices
    base = f"/api/v1/flows/{m.flow['id']}"
    collect, check, revision = await _two_steps_sharing_an_assistant(
        client, m.flow, m.headers, base
    )
    ctx = await _editing_chat(
        client, db_container, admin_user, base, m.headers, revision
    )
    step_id = UUID(check["id"])

    async def read(section="settings"):
        result = await flows.read_step_assistant(ctx, step_id, section=section)
        assert not result.isError, result.content[0].text
        page = _page(result)
        assert page["next_offset"] is None
        return page["draft_revision"], json.loads(page["content"])

    chosen = await flows.update_step(
        ctx,
        revision,
        step_id,
        assistant_changes={
            "completion_model": {"id": m.strong_id},
            "completion_model_kwargs": {"reasoning_effort": "low"},
        },
    )
    assert not chosen.isError, chosen.content[0].text
    saved_revision, settings = await read()
    assert saved_revision == revision + 1
    assert settings["step_id"] == str(step_id)
    assert settings["id"] != collect["assistant_id"]
    assert settings["completion_model"]["id"] == m.strong_id
    assert settings["completion_model_kwargs"]["reasoning_effort"] == "low"
    assert settings["prompt"] == {"text": "Shared prompt.", "description": None}
    assert (
        not {"user", "allowed_attachments", "mcp_servers", "qualifying_models"}
        & settings.keys()
    )
    assert set(settings["completion_model"]) <= {"id", "name", "nickname"}
    before = await _assistant_model(db_container, settings["id"])

    edited = await flows.update_step(
        ctx,
        saved_revision,
        step_id,
        assistant_changes={"prompt": {"text": "Check again."}},
    )
    assert not edited.isError, edited.content[0].text
    assert await _assistant_model(db_container, settings["id"]) == before

    revision, options = await read("models")
    assert revision == saved_revision + 1
    assert "prompt" not in options
    models = {item["id"]: item for item in options["qualifying_models"]}
    assert m.outside_id not in models
    assert models[m.strong_id]["settings"]["reasoning_effort"]["options"] == [
        "low",
        "medium",
        "high",
    ]
    # A step model need not be able to call the chat's tools.
    assert models[m.without_tools_id]["omitted_saved_settings"] == ["reasoning_effort"]
    switched = await flows.update_step(
        ctx,
        revision,
        step_id,
        assistant_changes={"completion_model": {"id": m.without_tools_id}},
    )
    assert not switched.isError, switched.content[0].text
    revision, actual = await read()
    assert revision == saved_revision + 2
    assert actual["completion_model"]["id"] == m.without_tools_id
    assert actual["completion_model_kwargs"] == settings["completion_model_kwargs"]
    assert actual["prompt"]["text"] == "Check again."

    # A legacy model may have lost a limit. Its classification and the
    # draft revision are unchanged, but the model can no longer run.
    assert "cannot_run_without" not in models[m.without_tools_id]
    async with db_container() as container:
        await container.session().execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id == UUID(m.without_tools_id))
            .values(max_output_tokens=None)
        )
    same_revision, options = await read("models")
    assert same_revision == revision
    updated = {item["id"]: item for item in options["qualifying_models"]}
    assert updated.keys() == models.keys()
    assert updated[m.without_tools_id]["cannot_run_without"] == ["max_output_tokens"]


async def test_a_chosen_model_reaches_the_chats_assistant_and_null_returns_to_the_default(
    client, model_choices: ModelChoices, db_container, monkeypatch: pytest.MonkeyPatch
):
    setup = model_choices
    url = setup.url + setup.chat["session_id"] + "/"
    audited = _record_audit(monkeypatch)

    chosen = await client.patch(
        url, headers=setup.headers, json={"completion_model_id": setup.strong_id}
    )

    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["completion_model_id"] == setup.strong_id
    assert chosen.json()["session_id"] == setup.chat["session_id"]
    model_id, _ = await _assistant_model(db_container, setup.chat["assistant_id"])
    assert str(model_id) == setup.strong_id
    assert audited == [ActionType.FLOW_AUTHORING_CHAT_MODEL_CHANGED]

    reopened = await client.post(setup.url, headers=setup.headers)
    assert reopened.json()["completion_model_id"] == setup.strong_id

    returned = await client.patch(
        url, headers=setup.headers, json={"completion_model_id": None}
    )

    assert returned.status_code == 200, returned.text
    assert returned.json()["completion_model_id"] is None
    model_id, _ = await _assistant_model(db_container, setup.chat["assistant_id"])
    assert str(model_id) == setup.space_default_id


async def test_a_reasoning_effort_the_model_offers_reaches_the_assistant(
    client, model_choices: ModelChoices, db_container
):
    setup = model_choices
    url = setup.url + setup.chat["session_id"] + "/"
    model = await client.get(
        f"/api/v1/spaces/{setup.flow['space_id']}/", headers=setup.headers
    )
    strong = next(
        item
        for item in model.json()["completion_models"]
        if item["id"] == setup.strong_id
    )
    offered = strong["supported_model_kwargs"]["reasoning_effort"]["options"]
    assert offered, strong["supported_model_kwargs"]

    chosen = await client.patch(
        url,
        headers=setup.headers,
        json={"completion_model_id": setup.strong_id, "reasoning_effort": offered[0]},
    )

    assert chosen.status_code == 200, chosen.text
    _, kwargs = await _assistant_model(db_container, setup.chat["assistant_id"])
    assert kwargs.get("reasoning_effort") == offered[0]

    refused = await client.patch(
        url, headers=setup.headers, json={"reasoning_effort": "not-a-level"}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "flow_authoring_reasoning_effort_unsupported"


@pytest.mark.parametrize(
    ("model", "code"),
    [
        ("outside_id", "flow_authoring_model_not_in_space"),
        ("without_tools_id", "flow_authoring_model_without_tools"),
    ],
)
async def test_a_model_the_chat_cannot_use_is_refused_and_changes_nothing(
    client,
    model_choices: ModelChoices,
    db_container,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    code: str,
):
    setup = model_choices
    audited = _record_audit(monkeypatch)

    refused = await client.patch(
        setup.url + setup.chat["session_id"] + "/",
        headers=setup.headers,
        json={"completion_model_id": getattr(setup, model)},
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == code
    assert audited == []
    model_id, _ = await _assistant_model(db_container, setup.chat["assistant_id"])
    assert str(model_id) == setup.space_default_id


async def _member_headers(db_container, admin_user, space_id: str) -> dict[str, str]:
    """A second person who may edit the flow's space, with their own token."""
    async with db_container() as container:
        role = await container.role_repo().create_role(
            RoleCreate(
                name=f"flow-chat-member-{uuid4().hex[:8]}",
                permissions=[
                    Permission.FLOWS_MANAGE,
                    Permission.FLOWS_RUN,
                    Permission.ASSISTANTS,
                ],
                tenant_id=admin_user.tenant_id,
            )
        )
        user = await container.user_repo().add(
            UserAdd(
                email=f"flow-chat-member-{uuid4().hex[:8]}@example.com",
                username=f"flow_chat_member_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=admin_user.tenant_id,
                roles=[ModelId(id=role.id)],
            )
        )
        await container.session().execute(
            sa.text(
                "INSERT INTO spaces_users (space_id, user_id, role) "
                "VALUES (:space_id, :user_id, :role)"
            ),
            {
                "space_id": space_id,
                "user_id": str(user.id),
                "role": SpaceRoleValue.ADMIN.value,
            },
        )
        token = container.auth_service().create_access_token_for_user(user)
    return {"Authorization": f"Bearer {token}"}


async def test_another_persons_chat_cannot_be_changed(
    client, model_choices: ModelChoices, db_container, admin_user
):
    setup = model_choices
    other = await _member_headers(db_container, admin_user, setup.flow["space_id"])
    url = setup.url + setup.chat["session_id"] + "/"

    changed = await client.patch(
        url, headers=other, json={"completion_model_id": setup.strong_id}
    )
    restarted = await client.post(url + "conversations/", headers=other)

    assert changed.status_code == 404, changed.text
    assert restarted.status_code == 404, restarted.text
    mine = (await client.post(setup.url, headers=setup.headers)).json()
    assert mine["session_id"] == setup.chat["session_id"]
    assert mine["completion_model_id"] is None


async def test_a_model_below_the_spaces_classification_is_refused(
    client, enabled_flow, db_container, admin_user, completion_model_factory
):
    _, headers = enabled_flow
    tenant_id = admin_user.tenant_id
    async with db_container() as container:
        session = container.session()
        high = SecurityClassifications(
            tenant_id=tenant_id, name=f"high-{uuid4().hex[:6]}", security_level=20
        )
        session.add(high)
        await session.flush()
        lowered = await completion_model_factory(session, f"lowered-{uuid4().hex[:6]}")
        kept = await completion_model_factory(session, f"kept-{uuid4().hex[:6]}")
        await session.execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id.in_([lowered.id, kept.id]))
            .values(
                security_classification_id=high.id,
                supports_tool_calling=True,
                max_input_tokens=128_000,
            )
        )
        await session.execute(
            sa.update(Tenants)
            .where(Tenants.id == tenant_id)
            .values(security_enabled=True)
        )
        high_id, lowered_id, kept_id = high.id, lowered.id, kept.id
    space = await client.post(
        "/api/v1/spaces/", headers=headers, json={"name": f"classified-{uuid4().hex}"}
    )
    assert space.status_code == 201, space.text
    space_id = space.json()["id"]
    classified = await client.patch(
        f"/api/v1/spaces/{space_id}/",
        headers=headers,
        json={
            "completion_models": [{"id": str(lowered_id)}, {"id": str(kept_id)}],
            "security_classification": {"id": str(high_id)},
        },
    )
    assert classified.status_code == 200, classified.text
    async with db_container() as container:
        session = container.session()
        low = SecurityClassifications(
            tenant_id=tenant_id, name=f"low-{uuid4().hex[:6]}", security_level=1
        )
        session.add(low)
        await session.flush()
        await session.execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id == lowered_id)
            .values(security_classification_id=low.id)
        )
    flow = await client.post(
        "/api/v1/flows/",
        headers=headers,
        json={"space_id": space_id, "name": "Classified flow"},
    )
    assert flow.status_code == 201, flow.text
    url = f"/api/v1/flows/{flow.json()['id']}/authoring-chat/"
    chat = (await client.post(url, headers=headers)).json()
    assert chat["default_completion_model_id"] == str(kept_id)

    refused = await client.patch(
        url + chat["session_id"] + "/",
        headers=headers,
        json={"completion_model_id": str(lowered_id)},
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "flow_authoring_model_below_classification"


# --- The organisation's default ---------------------------------------------

_POLICY_URL = "/api/v1/settings/flow-authoring-chat-policy"


async def test_the_organisation_default_is_the_chats_model_until_the_person_chooses(
    client, model_choices: ModelChoices, db_container, monkeypatch: pytest.MonkeyPatch
):
    setup = model_choices
    audited = _record_audit(monkeypatch)

    saved = await client.patch(
        _POLICY_URL,
        headers=setup.headers,
        json={"completion_model_id": setup.strong_id},
    )

    assert saved.status_code == 200, saved.text
    assert saved.json() == {"completion_model_id": setup.strong_id}
    assert audited == [ActionType.TENANT_SETTINGS_UPDATED]
    read = await client.get(_POLICY_URL, headers=setup.headers)
    assert read.json() == {"completion_model_id": setup.strong_id}

    reopened = (await client.post(setup.url, headers=setup.headers)).json()
    assert reopened["default_completion_model_id"] == setup.strong_id
    model_id, _ = await _assistant_model(db_container, setup.chat["assistant_id"])
    assert str(model_id) == setup.strong_id

    # A default the space does not allow leaves the chat on the space's own.
    outside = await client.patch(
        _POLICY_URL,
        headers=setup.headers,
        json={"completion_model_id": setup.outside_id},
    )
    assert outside.status_code == 200, outside.text
    reopened = (await client.post(setup.url, headers=setup.headers)).json()
    assert reopened["default_completion_model_id"] == setup.space_default_id
    model_id, _ = await _assistant_model(db_container, setup.chat["assistant_id"])
    assert str(model_id) == setup.space_default_id

    cleared = await client.patch(
        _POLICY_URL, headers=setup.headers, json={"completion_model_id": None}
    )
    assert cleared.json() == {"completion_model_id": None}


async def test_a_new_chat_starts_on_the_organisation_default(
    client, model_choices: ModelChoices, db_container
):
    setup = model_choices
    saved = await client.patch(
        _POLICY_URL,
        headers=setup.headers,
        json={"completion_model_id": setup.strong_id},
    )
    assert saved.status_code == 200, saved.text
    flow = await client.post(
        "/api/v1/flows/",
        headers=setup.headers,
        json={"space_id": setup.flow["space_id"], "name": "Second flow"},
    )
    assert flow.status_code == 201, flow.text

    chat = (
        await client.post(
            f"/api/v1/flows/{flow.json()['id']}/authoring-chat/",
            headers=setup.headers,
        )
    ).json()

    assert chat["default_completion_model_id"] == setup.strong_id
    model_id, _ = await _assistant_model(db_container, chat["assistant_id"])
    assert str(model_id) == setup.strong_id


async def test_a_default_without_tools_is_refused(client, model_choices: ModelChoices):
    setup = model_choices

    refused = await client.patch(
        _POLICY_URL,
        headers=setup.headers,
        json={"completion_model_id": setup.without_tools_id},
    )
    unknown = await client.patch(
        _POLICY_URL, headers=setup.headers, json={"completion_model_id": str(uuid4())}
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "flow_authoring_model_without_tools"
    assert unknown.status_code == 400, unknown.text
    assert unknown.json()["code"] == "flow_authoring_model_unavailable"
    read = await client.get(_POLICY_URL, headers=setup.headers)
    assert read.json() == {"completion_model_id": None}


# --- Conversations ----------------------------------------------------------


async def _add_question(
    db_container, chat: dict, tenant_id: UUID, *, age: timedelta
) -> None:
    """A question in the chat's current conversation, asked ``age`` ago."""
    model_id, _ = await _assistant_model(db_container, chat["assistant_id"])
    async with db_container() as container:
        await container.session().execute(
            sa.insert(Questions).values(
                question="Lägg till ett steg.",
                answer="Klart.",
                num_tokens_question=4,
                num_tokens_answer=1,
                session_id=UUID(chat["session_id"]),
                tenant_id=tenant_id,
                assistant_id=UUID(chat["assistant_id"]),
                completion_model_id=model_id,
                created_at=datetime.now(timezone.utc) - age,
            )
        )


async def _set_mode_changed(db_container, chat: dict, *, age: timedelta) -> None:
    async with db_container() as container:
        await container.session().execute(
            sa.update(FlowAuthoringChats)
            .where(FlowAuthoringChats.session_id == UUID(chat["session_id"]))
            .values(mode_changed_at=datetime.now(timezone.utc) - age)
        )


async def _set_editing(client, setup: ModelChoices, chat: dict, editing: bool) -> dict:
    current = await client.get(
        f"/api/v1/flows/{setup.flow['id']}/", headers=setup.headers
    )
    response = await client.patch(
        setup.url + chat["session_id"] + "/",
        headers=setup.headers,
        json={
            "expected_revision": current.json()["draft_revision"],
            "editing": editing,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _capture_model_history(
    monkeypatch: pytest.MonkeyPatch, *, offered_tools: list[set[str]] | None = None
) -> list[list[str]]:
    """Answer every turn without a provider; record the history it was given."""
    histories: list[list[str]] = []

    async def ask(self, question, completion_service, references_service, **kwargs):
        session = kwargs.get("session")
        histories.append(
            [item.question for item in (session.questions if session else [])]
        )
        if offered_tools is not None:
            offered_tools.append(
                {
                    tool.name
                    for server in kwargs["internal_mcp_servers"]
                    for tool in server.tools
                }
            )
        model = kwargs.get("completion_model_override") or self.completion_model
        return (
            CompletionModelResponse(
                completion=Completion(text="Svar."), model=model, total_token_count=1
            ),
            DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[]),
        )

    monkeypatch.setattr(Assistant, "ask", ask)
    return histories


async def test_a_flow_message_can_only_narrow_the_saved_mode(
    client, model_choices: ModelChoices, monkeypatch: pytest.MonkeyPatch
):
    setup = model_choices
    offered: list[set[str]] = []
    _capture_model_history(monkeypatch, offered_tools=offered)

    async def send(**options):
        response = await client.post(
            "/api/v1/conversations/?version=3",
            headers=setup.headers,
            json={
                "session_id": setup.chat["session_id"],
                "question": "Beskriv stegen.",
                **options,
            },
        )
        assert response.status_code == 200, response.text
        tools = offered[-1]
        assert "read_flow" in tools
        # This flow is a draft. Only an editing turn can publish and then run.
        assert ("run_flow" in tools) == ("publish_flow" in tools)
        return tools & flows.EDIT_MODE_TOOLS

    # A second tab enables editing before the first tab's Ask reaches us.
    editing = await _set_editing(client, setup, setup.chat, True)
    assert editing["session_id"] == setup.chat["session_id"]
    assert not await send(flow_draft_editing_allowed=False)
    # This did not change the saved mode, including for older clients.
    assert await send() == flows.EDIT_MODE_TOOLS
    assert await send(flow_draft_editing_allowed=True) == flows.EDIT_MODE_TOOLS
    await _set_editing(client, setup, editing, False)
    assert not await send(flow_draft_editing_allowed=True)


@pytest.mark.parametrize("editing", [False, True])
async def test_flow_sketch_is_opt_in_per_message_and_preserves_editing_tools(
    client, model_choices: ModelChoices, monkeypatch: pytest.MonkeyPatch, editing: bool
):
    setup = model_choices
    chat = setup.chat
    if editing:
        chat = await _set_editing(client, setup, chat, True)
    offered: list[set[str]] = []
    _capture_model_history(monkeypatch, offered_tools=offered)

    for options in ({"flow_sketch_enabled": True}, {}, {"flow_sketch_enabled": False}):
        response = await client.post(
            "/api/v1/conversations/?version=3",
            headers=setup.headers,
            json={
                "session_id": chat["session_id"],
                "question": "Beskriv stegen.",
                **options,
            },
        )
        assert response.status_code == 200, response.text

    enabled, omitted, disabled = offered
    assert "sketch_flow" not in omitted
    assert enabled == omitted | {"sketch_flow"}
    assert disabled == omitted
    expected_edits = flows.EDIT_MODE_TOOLS if editing else set()
    assert enabled & flows.EDIT_MODE_TOOLS == expected_edits


async def test_edit_mode_after_a_pause_starts_a_new_conversation_the_model_sees_alone(
    client,
    model_choices: ModelChoices,
    db_container,
    admin_user,
    monkeypatch: pytest.MonkeyPatch,
):
    setup = model_choices
    chat = setup.chat
    await _add_question(
        db_container, chat, admin_user.tenant_id, age=timedelta(hours=2)
    )
    await _set_mode_changed(db_container, chat, age=timedelta(hours=2))
    audited = _record_audit(monkeypatch)

    editing = await _set_editing(client, setup, chat, True)

    assert editing["editing"] is True
    assert editing["session_id"] != chat["session_id"]
    assert audited == [
        ActionType.FLOW_AUTHORING_CONVERSATION_STARTED,
        ActionType.FLOW_AUTHORING_MODE_CHANGED,
    ]
    histories = _capture_model_history(monkeypatch)
    asked = await client.post(
        f"/api/v1/assistants/{chat['assistant_id']}/sessions/{editing['session_id']}/",
        headers=setup.headers,
        json={"question": "Vad gör flödet?", "stream": False},
    )
    assert asked.status_code == 200, asked.text
    assert histories == [[]]
    old = await client.post(
        f"/api/v1/assistants/{chat['assistant_id']}/sessions/{chat['session_id']}/",
        headers=setup.headers,
        json={"question": "Fortsätt.", "stream": False},
    )
    assert old.status_code == 404, old.text
    assert len(histories) == 1
    async with db_container() as container:
        kept = await container.session().scalar(
            sa.select(sa.func.count())
            .select_from(Questions)
            .where(Questions.session_id == UUID(chat["session_id"]))
        )
    assert kept == 1


async def test_edit_mode_within_the_pause_keeps_the_conversation(
    client, model_choices: ModelChoices, db_container, admin_user
):
    setup = model_choices
    chat = setup.chat
    await _add_question(
        db_container, chat, admin_user.tenant_id, age=timedelta(minutes=5)
    )

    on = await _set_editing(client, setup, chat, True)
    off = await _set_editing(client, setup, on, False)
    again = await _set_editing(client, setup, off, True)

    assert on["session_id"] == off["session_id"] == again["session_id"]
    assert again["session_id"] == chat["session_id"]


async def test_an_empty_conversation_is_kept_however_long_the_pause(
    client, model_choices: ModelChoices, db_container
):
    setup = model_choices
    chat = setup.chat
    await _set_mode_changed(db_container, chat, age=timedelta(days=2))

    editing = await _set_editing(client, setup, chat, True)

    assert editing["session_id"] == chat["session_id"]


async def _left_in_edit_mode(client, setup: ModelChoices, db_container, tenant_id):
    """The chat in edit mode, its last question and mode change long past."""
    editing = await _set_editing(client, setup, setup.chat, True)
    await _add_question(db_container, editing, tenant_id, age=timedelta(hours=2))
    await _set_mode_changed(db_container, editing, age=timedelta(hours=2))
    return editing


async def test_a_chat_left_in_edit_mode_opens_in_view_mode_after_a_pause(
    client,
    model_choices: ModelChoices,
    db_container,
    admin_user,
    monkeypatch: pytest.MonkeyPatch,
):
    setup = model_choices
    editing = await _left_in_edit_mode(
        client, setup, db_container, admin_user.tenant_id
    )
    audited = _record_audit(monkeypatch)

    opened = await client.post(setup.url, headers=setup.headers)

    assert opened.status_code == 200, opened.text
    assert opened.json()["editing"] is False
    assert opened.json()["session_id"] == editing["session_id"]
    assert audited.count(ActionType.FLOW_AUTHORING_MODE_CHANGED) == 1
    # The pause still counts: turning edit mode on starts a new conversation.
    again = await _set_editing(client, setup, opened.json(), True)
    assert again["editing"] is True
    assert again["session_id"] != editing["session_id"]


async def test_a_turn_after_a_pause_on_a_tab_left_open_is_in_view_mode(
    client,
    model_choices: ModelChoices,
    db_container,
    admin_user,
    monkeypatch: pytest.MonkeyPatch,
):
    setup = model_choices
    editing = await _left_in_edit_mode(
        client, setup, db_container, admin_user.tenant_id
    )
    _capture_model_history(monkeypatch)
    audited = _record_audit(monkeypatch)

    asked = await client.post(
        f"/api/v1/assistants/{editing['assistant_id']}/sessions/"
        f"{editing['session_id']}/",
        headers=setup.headers,
        json={"question": "Lägg till ett steg.", "stream": False},
    )

    assert asked.status_code == 200, asked.text
    assert audited.count(ActionType.FLOW_AUTHORING_MODE_CHANGED) == 1
    async with db_container() as container:
        mode = await container.session().scalar(
            sa.select(FlowAuthoringChats.editing).where(
                FlowAuthoringChats.session_id == UUID(editing["session_id"])
            )
        )
    assert mode is False


async def test_a_new_conversation_on_request_leaves_other_peoples_chats_alone(
    client,
    model_choices: ModelChoices,
    db_container,
    admin_user,
    monkeypatch: pytest.MonkeyPatch,
):
    setup = model_choices
    other = await _member_headers(db_container, admin_user, setup.flow["space_id"])
    their_flow = await client.post(
        "/api/v1/flows/",
        headers=other,
        json={"space_id": setup.flow["space_id"], "name": "Their flow"},
    )
    assert their_flow.status_code == 201, their_flow.text
    their_url = f"/api/v1/flows/{their_flow.json()['id']}/authoring-chat/"
    theirs = await client.post(their_url, headers=other)
    assert theirs.status_code == 200, theirs.text
    audited = _record_audit(monkeypatch)

    started = await client.post(
        setup.url + setup.chat["session_id"] + "/conversations/", headers=setup.headers
    )

    assert started.status_code == 200, started.text
    new = started.json()
    assert new["session_id"] != setup.chat["session_id"]
    assert new["assistant_id"] == setup.chat["assistant_id"]
    assert audited == [ActionType.FLOW_AUTHORING_CONVERSATION_STARTED]
    reopened = (await client.post(setup.url, headers=setup.headers)).json()
    assert reopened["session_id"] == new["session_id"]
    still_theirs = (await client.post(their_url, headers=other)).json()
    assert still_theirs["session_id"] == theirs.json()["session_id"]
    with pytest.raises(NotFoundException):
        async with db_container() as container:
            await load_authoring_chat(
                container, session_id=UUID(setup.chat["session_id"])
            )


def _not_found(response) -> tuple[int, dict]:
    """The status and body, without the request's own id."""
    body = response.json() if response.content else {}
    body.pop("request_id", None)
    return response.status_code, body


async def test_the_assistant_endpoints_reach_a_chats_assistant_for_its_persons_read_only(
    client, enabled_flow, db_container, admin_user
):
    """The chat's own person reads its assistant, as the chat panel does.
    Otherwise the assistant endpoints answer as for an assistant that does not
    exist: nobody changes, moves, publishes or deletes it there, and another
    person of the space does not learn that it exists."""
    flow, headers = enabled_flow
    url = f"/api/v1/flows/{flow['id']}/authoring-chat/"
    opened = await client.post(url, headers=headers)
    assert opened.status_code == 200, opened.text
    chat = opened.json()
    other = await _member_headers(db_container, admin_user, flow["space_id"])
    base = f"/api/v1/assistants/{chat['assistant_id']}/"
    server = f"mcp-servers/{uuid4()}/"
    unknown = await client.get(f"/api/v1/assistants/{uuid4()}/", headers=other)
    assert unknown.status_code == 404, unknown.text

    read = await client.get(base, headers=headers)
    assert read.status_code == 200, read.text
    outcomes = {}
    for path in ["", "prompts/", "mcp-servers/", "widget-status/"]:
        theirs = await client.get(base + path, headers=other)
        outcomes[("other", f"GET {path}")] = _not_found(theirs)
    for who, person in [("other", other), ("own", headers)]:
        for call, response in [
            ("update", client.post(base, headers=person, json={"name": "Ändrad"})),
            (
                "transfer",
                client.post(
                    base + "transfer/",
                    headers=person,
                    json={"target_space_id": flow["space_id"]},
                ),
            ),
            (
                "publish",
                client.post(
                    base + "publish/", headers=person, params={"published": True}
                ),
            ),
            ("add server", client.post(base + server, headers=person)),
            ("remove server", client.delete(base + server, headers=person)),
            ("delete", client.delete(base, headers=person)),
        ]:
            outcomes[(who, call)] = _not_found(await response)

    assert {key: status for key, (status, _) in outcomes.items()} == dict.fromkeys(
        outcomes, 404
    )
    assert outcomes == dict.fromkeys(outcomes, _not_found(unknown))

    reopened = await client.post(url, headers=headers)
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["assistant_id"] == chat["assistant_id"]
    assert reopened.json()["session_id"] == chat["session_id"]
    async with db_container() as container:
        name, published = (
            await container.session().execute(
                sa.select(Assistants.name, Assistants.published).where(
                    Assistants.id == UUID(chat["assistant_id"])
                )
            )
        ).one()
    assert (name, published) == (flow["name"], False)


async def test_a_flow_deleted_while_its_chat_waits_for_the_flow_gets_no_chat(
    client, enabled_flow, db_container, monkeypatch: pytest.MonkeyPatch
):
    """The access check passed before the delete committed; the flow lock that
    follows sees the flow deleted and refuses, so no chat is made for it."""
    flow, headers = enabled_flow
    from eneo.flows.application import flow_authoring_chat

    passed_before_the_delete = flow_authoring_chat.require_flow_edit_access

    async def checked_then_deleted(request, container, *, flow_id):
        access = await passed_before_the_delete(request, container, flow_id=flow_id)
        await container.session().execute(
            sa.update(Flows)
            .where(Flows.id == flow_id)
            .values(deleted_at=datetime.now(timezone.utc))
        )
        return access

    monkeypatch.setattr(
        flow_authoring_chat, "require_flow_edit_access", checked_then_deleted
    )

    refused = await client.post(
        f"/api/v1/flows/{flow['id']}/authoring-chat/", headers=headers
    )

    assert refused.status_code == 404, refused.text
    async with db_container() as container:
        chats = await container.session().scalar(
            sa.select(sa.func.count())
            .select_from(FlowAuthoringChats)
            .where(FlowAuthoringChats.flow_id == UUID(flow["id"]))
        )
    assert chats == 0


# --- What a step reads, through the chat's tools -------------------------------


_FACTS_CONTRACT = {
    "type": "object",
    "properties": {"beslut": {"type": "string"}, "datum": {"type": "string"}},
    "required": ["beslut", "datum"],
}


async def test_a_read_the_step_rules_refuse_comes_back_with_their_shape(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    facts = _new_step("Fakta", "Ta fram fakta.", input_source="flow_input")
    facts["configuration"].update(
        output_mode="pass_through",
        output_type="json",
        output_contract=_FACTS_CONTRACT,
    )
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                facts,
                _new_step("Brev", "Skriv brevet.", input_source="previous_step"),
            ],
        },
    )
    assert created.status_code == 200, created.text
    _facts, letter = created.json()["steps"]
    revision = created.json()["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)

    refused = await flows.update_step(
        ctx,
        revision,
        UUID(letter["id"]),
        {"input_bindings": {"source_refs": [{"step": "step_1", "output": "text"}]}},
    )

    assert refused.isError
    page = _page(refused)
    assert page["code"] == "flow_input_binding_unsupported_key"
    assert "has unsupported key 'step'" in page["message"]
    assert "step_ref" in page["message"] and "update_step" in page["message"]

    saved = await flows.update_step(
        ctx,
        revision,
        UUID(letter["id"]),
        {"input_bindings": flows.INPUT_BINDINGS_EXAMPLES["fields"]},
    )
    assert not saved.isError, saved.content[0].text


# --- A Word step through the chat's tools --------------------------------------


async def _upload_template(client, base, headers, name: str, field: str) -> str:
    """The id of a Word template with one field, uploaded to the flow."""
    from tests.integration.flows.test_flow_template_attachment_persistence import (
        DOCX_MIME,
        _template_bytes,
    )

    upload = await client.post(
        base + "/template-files/",
        files={"upload_file": (name, _template_bytes(field), DOCX_MIME)},
        headers=headers,
    )
    assert upload.status_code == 201, upload.text
    return upload.json()["id"]


async def _word_flow(client, enabled_flow, db_container, admin_user):
    """A flow whose step 2 fills an uploaded template, mall.docx, with one
    field, case_id, that nothing reads yet; the chat's context in edit mode."""
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    template_id = await _upload_template(client, base, headers, "mall.docx", "case_id")
    word = _new_step("Beslut", "", input_source="previous_step")
    word["configuration"].update(
        output_mode="template_fill",
        output_type="docx",
        output_config={"template_asset_id": template_id, "bindings": {}},
    )
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [
                _new_step("Fakta", "Ta fram fakta.", input_source="flow_input"),
                word,
            ],
        },
    )
    assert created.status_code == 200, created.text
    revision = created.json()["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    return base, headers, ctx, created.json()["steps"][1], revision


async def test_a_word_steps_fields_are_read_and_its_template_kept(
    client, enabled_flow, db_container, admin_user
):
    base, headers, ctx, word, revision = await _word_flow(
        client, enabled_flow, db_container, admin_user
    )
    saved_config = word["output_config"]
    template_id = saved_config["template_asset_id"]
    template = {"id": template_id, "name": "mall.docx"}

    async def saved_word_config():
        steps = (await client.get(base + "/", headers=headers)).json()["steps"]
        return steps[1]["output_config"]

    overview = json.loads(_page(await flows.read_flow(ctx))["content"])
    step = overview["steps"][1]
    assert step["word_fields"] == {"fields": [{"name": "case_id", "reads": None}]}
    # The template is named beside its fields and among the flow's templates.
    assert step["word_template"] == template
    assert overview["word_templates"] == [template]
    # The unbound field blocks publishing, named with its step.
    listed = json.loads(
        _page(await flows.read_flow(ctx, section="blockers"))["content"]
    )
    unbound = [b for b in listed["publish_blockers"] if b["code"] == "template_unbound"]
    assert [(b["step"]["step_order"], "case_id" in b["message"]) for b in unbound] == [
        (2, True)
    ]

    # Only the bindings: the template the person uploaded stays, with its
    # fields, and the bindings are the new ones.
    bound = await flows.update_step(
        ctx,
        revision,
        UUID(word["id"]),
        {"output_config": {"bindings": {"case_id": "{{ step_1.output.text }}"}}},
    )
    assert not bound.isError, bound.content[0].text
    assert "template_unbound" not in {
        b["code"] for b in _page(bound)["publish_blockers"]
    }
    after = await saved_word_config()
    assert after["template_asset_id"] == template_id
    assert after["placeholders"] == saved_config["placeholders"]
    assert after["bindings"] == {"case_id": "{{ step_1.output.text }}"}
    overview = json.loads(_page(await flows.read_flow(ctx, steps=[2]))["content"])
    assert overview["steps"][0]["word_template"] == template
    assert overview["steps"][0]["word_fields"] == {
        "fields": [{"name": "case_id", "reads": "{{ step_1.output.text }}"}]
    }
    revision = _page(bound)["draft_revision"]

    # A change of several steps keeps it the same way, and an empty id inside
    # the object names no template: it is not a removal.
    emptied = await flows.update_steps(
        ctx,
        revision,
        [
            {
                "step_id": word["id"],
                "changes": {
                    "output_config": {
                        "template_asset_id": None,
                        "bindings": {"case_id": ""},
                    }
                },
            }
        ],
    )
    assert not emptied.isError, emptied.content[0].text
    after = await saved_word_config()
    assert after["template_asset_id"] == template_id
    assert after["placeholders"] == saved_config["placeholders"]
    assert after["bindings"] == {"case_id": ""}
    revision = _page(emptied)["draft_revision"]

    # A template the flow does not have is refused, with those it has.
    refused = await flows.update_step(
        ctx,
        revision,
        UUID(word["id"]),
        {"output_config": {"template_asset_id": str(uuid4()), "bindings": {}}},
    )
    assert refused.isError
    assert _page(refused)["code"] == "flow_template_not_accessible"
    assert _page(refused)["templates"] == [template]
    assert await saved_word_config() == after

    # Another template of the flow replaces the step's.
    other_id = await _upload_template(client, base, headers, "avslag.docx", "skal")
    replaced = await flows.update_step(
        ctx,
        revision,
        UUID(word["id"]),
        {"output_config": {"template_asset_id": other_id, "bindings": {}}},
    )
    assert not replaced.isError, replaced.content[0].text
    after = await saved_word_config()
    assert after["template_asset_id"] == other_id
    assert after["placeholders"] == ["skal"]
    revision = _page(replaced)["draft_revision"]

    # null removes the template on purpose.
    detached = await flows.update_step(
        ctx, revision, UUID(word["id"]), {"output_config": None}
    )
    assert not detached.isError, detached.content[0].text
    assert not (await saved_word_config() or {}).get("template_asset_id")


async def test_a_word_step_turned_into_another_kind_leaves_its_template(
    client, enabled_flow, db_container, admin_user
):
    base, headers, ctx, word, revision = await _word_flow(
        client, enabled_flow, db_container, admin_user
    )

    changed = await flows.update_step(
        ctx,
        revision,
        UUID(word["id"]),
        {"output_mode": "pass_through", "output_type": "text", "output_config": {}},
    )

    assert not changed.isError, changed.content[0].text
    after = (await client.get(base + "/", headers=headers)).json()["steps"][1]
    assert after["output_mode"] == "pass_through"


async def _flow_assistant_count(db_container, flow_id: str) -> int:
    async with db_container() as container:
        return await container.session().scalar(
            sa.select(sa.func.count())
            .select_from(Assistants)
            .where(Assistants.managing_flow_id == UUID(flow_id))
        )


async def test_a_recording_put_first_takes_the_run_input_over_in_one_revision(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    form = {
        "fields": [
            {"name": "arende", "type": "text", "label": "Ärende", "role": "run_label"}
        ]
    }
    summarise = {
        "name": "Sammanfatta",
        "configuration": {
            "input_source": "flow_input",
            "input_type": "text",
            "output_mode": "pass_through",
            "output_type": "text",
            "review_policy": {"mode": "view"},
        },
        "assistant": {"prompt": {"text": "Sammanfatta {{ flow_input.arende }}."}},
    }
    deliver = {
        "name": "Leverera",
        "configuration": {
            "input_source": "previous_step",
            "input_type": "text",
            "output_mode": "compose_text",
            "output_type": "text",
            "input_bindings": {"question": "Sammanfattning: {{ step_1.output.text }}"},
        },
        "assistant": {},
    }
    created = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {"metadata_json": {"form_schema": form}},
            "new_steps": [summarise, deliver],
        },
    )
    assert created.status_code == 200, created.text
    revision = created.json()["draft_revision"]
    first, last = created.json()["steps"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    kinds = json.loads(_page(await flows.read_step_kinds(ctx, position=1))["content"])
    (offered,) = [item for item in kinds["kinds"] if item["kind"] == "transcribe"]
    assert offered["allowed"] is True

    added = await flows.add_step(
        ctx, revision, "Transkribera", FlowStepKind.TRANSCRIBE, position=1
    )

    assert not added.isError, added.content[0].text
    page = _page(added)
    assert page["draft_revision"] == revision + 1
    content = json.loads(page["content"])
    assert content["hand_over"] == [
        {
            "step_id": first["id"],
            "step_order": 2,
            "name": "Sammanfatta",
            "changes": {"input_source": "previous_step"},
        }
    ]
    # The read said beforehand what the addition would hand over.
    assert offered["hand_over"] == [
        {key: item[key] for key in ("step_order", "changes")}
        for item in content["hand_over"]
    ]
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision + 1
    steps = current["steps"]
    assert [step["user_description"] for step in steps] == [
        "Transkribera",
        "Sammanfatta",
        "Leverera",
    ]
    assert (steps[0]["input_source"], steps[0]["output_mode"]) == (
        "flow_input",
        "transcribe_only",
    )
    # The step that was first keeps its instruction, form reads and review,
    # and now reads the transcript.
    assert steps[1]["input_source"] == "previous_step"
    assert steps[1]["review_policy"]["mode"] == "view"
    assert await _prompt(client, base, headers, steps[1]) == (
        "Sammanfatta {{ flow_input.arende }}."
    )
    # The delivery still reads the summary, now step 2.
    assert steps[2]["id"] == last["id"]
    assert steps[2]["input_bindings"] == {
        "question": "Sammanfattning: {{ step_2.output.text }}"
    }
    _assert_reader_changes(added, (2, "input_source"), (3, "input_bindings"))
    metadata = current["metadata_json"]
    assert metadata["form_schema"]["fields"][0]["role"] == "run_label"
    assert metadata["wizard"]["transcription_enabled"] is True


async def test_a_step_added_on_a_revision_read_before_a_change_leaves_no_trace(
    client, enabled_flow, db_container, admin_user, monkeypatch: pytest.MonkeyPatch
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    ctx = await _editing_chat(
        client, db_container, admin_user, base, headers, flow["draft_revision"]
    )
    read = _page(await flows.read_flow(ctx))["draft_revision"]
    changed = await client.patch(
        base + "/editor/",
        headers=headers,
        json={"expected_revision": read, "definition": {"description": "Ny"}},
    )
    assert changed.status_code == 200, changed.text
    before = (await client.get(base + "/", headers=headers)).json()
    assistants = await _flow_assistant_count(db_container, flow["id"])
    audited = _record_audit(monkeypatch)

    stale = await flows.add_step(
        ctx,
        read,
        "Sammanfatta",
        FlowStepKind.AI,
        values=StepKindValues(instruction="Sammanfatta."),
        settings={
            "metadata_json": {
                "form_schema": {"fields": [{"name": "arende", "type": "text"}]}
            }
        },
    )

    assert stale.isError
    assert _page(stale)["code"] == "stale_revision"
    after = (await client.get(base + "/", headers=headers)).json()
    assert after["draft_revision"] == before["draft_revision"]
    assert after["steps"] == []
    assert after["metadata_json"] == before["metadata_json"]
    assert await _flow_assistant_count(db_container, flow["id"]) == assistants
    assert audited == []


async def test_a_flow_is_built_by_kinds_with_the_values_each_takes(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    builds = [
        (
            "Fakta",
            FlowStepKind.STRUCTURED,
            {
                "instruction": "Ta fram beslutet och datumet.",
                "example": '{"beslut": "Bifall", "datum": "2026-11-11"}',
                # The words a saved step's runtime_input has.
                "upload": {
                    "enabled": True,
                    "required": True,
                    "input_format": "document",
                },
            },
        ),
        (
            "Text",
            FlowStepKind.COMPOSE,
            {
                "input_bindings": {
                    "question": "Beslut {{ step_1.output.structured.beslut }}"
                }
            },
        ),
        ("Beslut", FlowStepKind.TEMPLATE, {}),
    ]
    for name, kind, values in builds:
        added = await flows.add_step(
            ctx, revision, name, kind, values=StepKindValues.model_validate(values)
        )
        assert not added.isError, added.content[0].text
        revision += 1
    page = _page(added)
    # A Word step in a flow without templates is saved and waits for one:
    # publish names that step's missing template.
    (waiting,) = [
        blocker
        for blocker in page["publish_blockers"]
        if blocker.get("step", {}).get("step_order") == 3
    ]
    assert waiting["code"] == "flow_step_invalid"
    assert "output_config.template_asset_id" in waiting["message"]
    assert json.loads(page["content"])["step"]["word_template"] is None

    steps = (await client.get(base + "/", headers=headers)).json()["steps"]
    facts, text, word = steps
    assert facts["output_contract"]["required"] == ["beslut", "datum"]
    assert facts["input_type"] == "document"
    assert facts["input_config"]["runtime_input"] == {
        "enabled": True,
        "required": True,
        "input_format": "document",
    }
    assert await _prompt(client, base, headers, facts) == (
        "Ta fram beslutet och datumet."
    )
    assert text["output_mode"] == "compose_text"
    assert text["input_bindings"]["question"] == (
        "Beslut {{ step_1.output.structured.beslut }}"
    )
    assert (word["output_mode"], word["output_type"]) == ("template_fill", "docx")


async def test_editor_publication_masks_edit_tools_and_refuses_pending_actions(
    client, enabled_flow, db_container, admin_user, monkeypatch
):
    from eneo.flows.api import (
        flow_run_lifecycle_router,
        flow_run_retry_router,
        flow_run_review_router,
    )

    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    chat = (await client.post(base + "/authoring-chat/", headers=headers)).json()
    ctx = _loopback_ctx(await _chat_token(db_container, admin_user, chat))

    async def binding():
        async with db_container() as container:
            bound = await authoring_chat_binding(
                container,
                session_id=UUID(chat["session_id"]),
                assistant_id=UUID(chat["assistant_id"]),
            )
            assert str(bound.flow_id) == flow["id"]
            return bound.editing, bound.published_version

    saved = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [_new_step("Write", "Write.", input_source="flow_input")],
        },
    )
    assert saved.status_code == 200, saved.text
    revision = saved.json()["draft_revision"]
    assert await binding() == (True, None)

    published = await client.post(base + "/publish/", headers=headers)
    assert published.status_code == 200, published.text
    assert await binding() == (False, 1)
    assert not (await flows.read_flow(ctx)).isError

    # Approved runtime actions still get as far as their own permission
    # checks. Stop at the route so no job is dispatched.
    async def reached_runtime(*, id, **kwargs):
        assert id == UUID(flow["id"])
        raise NotFoundException("Reached runtime.")

    monkeypatch.setattr(flow_run_lifecycle_router, "create_flow_run", reached_runtime)
    monkeypatch.setattr(flow_run_lifecycle_router, "cancel_flow_run", reached_runtime)
    monkeypatch.setattr(
        flow_run_retry_router, "retry_flow_run_from_failed_step", reached_runtime
    )
    monkeypatch.setattr(
        flow_run_review_router, "approve_flow_run_review_checkpoint", reached_runtime
    )
    for action in (
        await flows.run_flow(ctx, 1, "new", {}),
        await flows.retry_run(ctx, uuid4(), "retry"),
        await flows.cancel_run(ctx, uuid4()),
        await flows.review_run(ctx, uuid4(), uuid4(), 1, "approve"),
    ):
        assert action.isError and _page(action)["message"] == "Reached runtime."

    # The earlier turn could still have these calls waiting for approval.
    for action in (
        await flows.publish_flow(ctx, revision),
        await flows.dismiss_flow_suggestion(ctx, "pending", "unused_step"),
    ):
        assert action.isError and _page(action)["code"] == "flow_published"

    unpublished = await client.post(base + "/unpublish/", headers=headers)
    assert unpublished.status_code == 200, unpublished.text
    assert await binding() == (True, None)


@pytest.mark.parametrize("changes", [1, 2])
async def test_read_flow_never_mixes_revisions_when_the_editor_saves_between_queries(
    client, enabled_flow, db_container, admin_user, monkeypatch, changes
):
    from eneo.flows.application import flow_authoring_operations as operations
    from eneo.flows.infrastructure.flow_repo import FlowRepository

    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    read = operations.get_flow_definition
    get_steps = FlowRepository._get_flow_steps
    committed = 0
    reader = None

    async def commit_before_steps(repo, **kwargs):
        nonlocal committed
        # The editor also reads the steps, in its own transaction.
        if repo.session is reader and committed < changes:
            committed += 1
            response = await client.patch(
                base + "/editor/",
                headers=headers,
                json={
                    "expected_revision": revision + committed - 1,
                    "definition": {"name": f"Changed in editor {committed}"},
                    "new_steps": []
                    if committed > 1
                    else [_new_step("Added", "Edited", input_source="flow_input")],
                },
            )
            assert response.status_code == 200, response.text
        return await get_steps(repo, **kwargs)

    async def interleaved(flow_id, request, container):
        nonlocal reader
        reader = container.session()
        # Only the definition read, after the chat binding check.
        with monkeypatch.context() as patch:
            patch.setattr(FlowRepository, "_get_flow_steps", commit_before_steps)
            return await read(flow_id, request, container)

    monkeypatch.setattr(operations, "get_flow_definition", interleaved)
    result = await flows.read_flow(ctx, section="steps")

    assert committed == changes
    page = _page(result)
    if changes == 2:
        assert result.isError and page["code"] == "stale_revision"
        assert page["current_revision"] == revision + 2
        assert "content" not in page
        return
    assert not result.isError, result.content[0].text
    assert page["draft_revision"] == revision + 1
    content = json.loads(page["content"])
    assert content["name"] == "Changed in editor 1"
    assert [step["prompt"] for step in content["steps"]] == ["Edited"]


async def test_read_flow_cannot_pair_a_cached_step_with_a_new_prompt(
    client, enabled_flow, db_container, admin_user, monkeypatch
):
    from eneo.flows.infrastructure.flow_repo import FlowRepository

    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    saved = await client.patch(
        base + "/editor/",
        headers=headers,
        json={
            "expected_revision": flow["draft_revision"],
            "definition": {},
            "new_steps": [_new_step("Before", "Old prompt", input_source="flow_input")],
        },
    )
    assert saved.status_code == 200, saved.text
    revision = saved.json()["draft_revision"]
    step_id = UUID(saved.json()["steps"][0]["id"])
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    version = FlowRepository.definition_version
    held = []

    async def commit_after_prompts(repo, **kwargs):
        # Keep the old entities alive in the reader's identity map through
        # the retry. The writer changes both the step and its selected prompt.
        if not held:
            held.append(await repo.session.get(FlowSteps, step_id))
            held.append(await repo.session.get(Flows, UUID(flow["id"])))
            assert held[0].user_description == "Before"
            changed = await flows.update_step(
                ctx,
                revision,
                step_id,
                changes={"user_description": "After"},
                assistant_changes={"prompt": {"text": "New prompt"}},
            )
            assert not changed.isError, changed.content[0].text
        return await version(repo, **kwargs)

    monkeypatch.setattr(FlowRepository, "definition_version", commit_after_prompts)
    result = await flows.read_flow(ctx, section="steps")
    assert not result.isError, result.content[0].text
    assert _page(result)["draft_revision"] == revision + 1
    (step,) = json.loads(_page(result)["content"])["steps"]
    assert (step["user_description"], step["prompt"]) == ("After", "New prompt")


@pytest.mark.parametrize("invalid", [{}, {"type": "string"}, {"type": "unknown"}])
async def test_chat_refuses_unusable_structured_roots_without_saving(
    client, enabled_flow, db_container, admin_user, invalid
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    refused = await flows.add_step(
        ctx,
        revision,
        "Invalid",
        FlowStepKind.STRUCTURED,
        values={"instruction": "Return decisions.", "output_contract": invalid},
    )
    assert refused.isError
    unchanged = (await client.get(base + "/", headers=headers)).json()
    assert unchanged["draft_revision"] == revision and not unchanged["steps"]


async def test_large_example_saves_once_and_the_last_field_can_be_checked(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    added = await flows.add_step(
        ctx,
        revision,
        "Extract",
        FlowStepKind.AI,
        values={"instruction": "Extract fields."},
    )
    assert not added.isError, added.content[0].text
    step_id = UUID(json.loads(_page(added)["content"])["step_id"])
    example = {f"field{n}": n for n in range(499)}
    example["last.field"] = 500
    result = await flows.contract_from_example(
        ctx, revision + 1, step_id, json.dumps(example)
    )
    assert not result.isError, result.content[0].text
    page = _page(result)
    assert page["next_offset"] is None
    receipt = json.loads(page["content"])
    assert receipt["saved"] and receipt["not_variable"] == ["last.field"]
    assert receipt["not_word"] == ["last.field"]
    saved = (await client.get(base + "/", headers=headers)).json()
    assert saved["draft_revision"] == page["draft_revision"] == revision + 2
    assert set(saved["steps"][0]["output_contract"]["properties"]) == set(example)


async def test_chat_saves_an_exact_array_contract_and_upload_limit_together(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    contract = {
        "type": "array",
        "items": {
            "type": "object",
            "required": ["decision", "owner"],
            "properties": {
                "decision": {"type": "string"},
                "owner": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
    }
    values = {
        "instruction": "One record per decision. Preserve missing owners as null.",
        "upload": {"input_format": "document", "max_files": 2},
        "output_contract": contract,
    }
    added = await flows.add_step(
        ctx, revision, "Decisions", FlowStepKind.STRUCTURED, values=values
    )

    assert not added.isError, added.content[0].text
    page = _page(added)
    assert page["draft_revision"] == revision + 1
    receipt = json.loads(page["content"])["step"]
    (step,) = (await client.get(base + "/", headers=headers)).json()["steps"]
    assert receipt["output_contract"] == step["output_contract"] == contract
    assert (
        receipt["configured_max_files"]
        == step["input_config"]["runtime_input"]["max_files"]
        == 2
    )
    overview = json.loads(_page(await flows.read_flow(ctx))["content"])
    assert overview["steps"][0]["configured_max_files"] == 2
    assert overview["steps"][0]["upload_required"] is True


async def test_a_step_added_with_an_upload_and_long_material_is_saved_with_both(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)

    added = await flows.add_step(
        ctx,
        revision,
        "Sammanfatta",
        FlowStepKind.AI,
        values={
            "instruction": "Sammanfatta underlaget.",
            "upload": {"input_format": "document"},
            "long_material": {"mode": "digest"},
        },
    )

    assert not added.isError, added.content[0].text
    (step,) = (await client.get(base + "/", headers=headers)).json()["steps"]
    assert step["input_type"] == "document"
    # The upload and the long material stand in one input_config.
    assert step["input_config"] == {
        "runtime_input": {
            "enabled": True,
            "required": True,
            "input_format": "document",
        },
        "long_material": {"mode": "digest"},
    }


async def test_a_speaker_step_is_added_with_the_run_form_field_it_reads(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    transcribed = await flows.add_step(
        ctx, revision, "Transkribera", FlowStepKind.TRANSCRIBE
    )
    assert not transcribed.isError, transcribed.content[0].text
    revision += 1
    form = {"fields": [{"name": "deltagare", "type": "list", "label": "Deltagare"}]}

    added = await flows.add_step(
        ctx,
        revision,
        "Granska transkript",
        FlowStepKind.SPEAKERS,
        values={"participants_field": "deltagare"},
        settings={"metadata_json": {"form_schema": form}},
    )

    assert not added.isError, added.content[0].text
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision + 1
    speakers = current["steps"][1]
    assert speakers["output_mode"] == "speaker_mapping"
    assert speakers["review_policy"]["mode"] == "edit"
    assert speakers["output_config"]["speaker_mapping"]["participants_field"] == (
        "deltagare"
    )
    assert current["metadata_json"]["form_schema"]["fields"][0]["name"] == ("deltagare")
    # The transcription turned on by the first step survives the new form.
    assert current["metadata_json"]["wizard"]["transcription_enabled"] is True


async def test_a_word_step_is_added_with_a_template_the_flow_has(
    client, enabled_flow, db_container, admin_user
):
    base, headers, ctx, word, revision = await _word_flow(
        client, enabled_flow, db_container, admin_user
    )
    template_id = word["output_config"]["template_asset_id"]

    added = await flows.add_step(
        ctx,
        revision,
        "Beslut igen",
        FlowStepKind.TEMPLATE,
        values={
            "template_asset_id": template_id,
            "bindings": {"case_id": "{{ step_1.output.text }}"},
        },
    )

    assert not added.isError, added.content[0].text
    page = _page(added)
    assert not [
        blocker
        for blocker in page["publish_blockers"]
        if blocker.get("step", {}).get("step_order") == 3
    ]
    steps = (await client.get(base + "/", headers=headers)).json()["steps"]
    new = steps[2]
    assert new["output_mode"] == "template_fill"
    assert new["output_config"]["template_asset_id"] == template_id
    assert new["output_config"]["placeholders"] == ["case_id"]
    assert new["output_config"]["bindings"] == {"case_id": "{{ step_1.output.text }}"}


async def test_a_word_step_added_without_a_template_takes_the_flows_only_one(
    client, enabled_flow, db_container, admin_user
):
    base, headers, ctx, word, revision = await _word_flow(
        client, enabled_flow, db_container, admin_user
    )
    template_id = word["output_config"]["template_asset_id"]

    added = await flows.add_step(
        ctx,
        revision,
        "Beslut igen",
        FlowStepKind.TEMPLATE,
        values={"bindings": {"case_id": "{{ step_1.output.text }}"}},
    )

    assert not added.isError, added.content[0].text
    # The answer says which template the step got, with its fields.
    step = json.loads(_page(added)["content"])["step"]
    assert step["word_template"] == {"id": template_id, "name": "mall.docx"}
    assert step["word_fields"] == {
        "fields": [{"name": "case_id", "reads": "{{ step_1.output.text }}"}]
    }
    steps = (await client.get(base + "/", headers=headers)).json()["steps"]
    assert steps[2]["output_config"]["template_asset_id"] == template_id
    assert steps[2]["output_config"]["placeholders"] == ["case_id"]
    revision = _page(added)["draft_revision"]

    # With a second template the flow has several: the step must say which.
    other_id = await _upload_template(client, base, headers, "avslag.docx", "skal")
    refused = await flows.add_step(ctx, revision, "Avslag", FlowStepKind.TEMPLATE)

    assert refused.isError
    page = _page(refused)
    assert page["code"] == "flow_step_kind_values_invalid"
    assert {item["id"]: item["name"] for item in page["templates"]} == {
        template_id: "mall.docx",
        other_id: "avslag.docx",
    }
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision
    assert len(current["steps"]) == 3


async def test_a_step_added_before_a_step_with_a_long_name_answers_whole(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    first = await flows.add_step(
        ctx, revision, "Sammanfatta", FlowStepKind.AI, values={"instruction": "Läs."}
    )
    assert not first.isError, first.content[0].text
    step_id = json.loads(_page(first)["content"])["step_id"]
    long_name = "Sammanfatta mötet " * 300
    renamed = await flows.update_step(
        ctx, revision + 1, UUID(step_id), {"user_description": long_name}
    )
    assert not renamed.isError, renamed.content[0].text

    added = await flows.add_step(
        ctx,
        revision + 2,
        "Läs underlaget",
        FlowStepKind.AI,
        values={"instruction": "Läs underlaget."},
        position=1,
    )

    assert not added.isError, added.content[0].text
    page = _page(added)
    # One whole page: a change cannot be read on from an offset.
    assert page["next_offset"] is None
    assert page["draft_revision"] == revision + 3
    content = json.loads(page["content"])
    assert content["saved"] is True
    (handed,) = content["hand_over"]
    assert (handed["step_id"], handed["step_order"]) == (step_id, 2)
    assert handed["changes"]["input_source"] == "previous_step"
    assert len(handed["name"]) <= 81
    assert long_name.startswith(handed["name"].removesuffix("…"))


def _overview_step(page: dict, order: int) -> dict:
    steps = json.loads(page["content"])["steps"]
    return next(step for step in steps if step["step_order"] == order)


async def test_an_added_step_answers_with_what_it_reads_as_the_overview_does(
    client, enabled_flow, db_container, admin_user
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    form = {"fields": [{"name": "kommun", "type": "text", "label": "Kommun"}]}
    for name, settings in (
        ("Fakta", {"metadata_json": {"form_schema": form}}),
        ("Sammanfatta", None),
    ):
        added = await flows.add_step(
            ctx,
            revision,
            name,
            FlowStepKind.AI,
            values={"instruction": f"{name}."},
            settings=settings,
        )
        assert not added.isError, added.content[0].text
        revision += 1

    added = await flows.add_step(
        ctx,
        revision,
        "Svar",
        FlowStepKind.AI,
        values={
            "instruction": "Svara för {{ flow_input.kommun }}.",
            "input_bindings": {"question": "{{ step_1.output.text }}"},
        },
    )

    assert not added.isError, added.content[0].text
    step = json.loads(_page(added)["content"])["step"]
    overview = _overview_step(_page(await flows.read_flow(ctx)), 3)
    # It reads step 1, not the step before it, and the run form field.
    assert [read["step_order"] for read in step["reads"]] == [1]
    assert [read["field"] for read in step["form_fields"]] == ["kommun"]
    for key in ("reads", "readers", "form_fields", "connections"):
        assert step[key] == overview[key], key


async def test_an_added_word_step_answers_with_what_its_fields_read(
    client, enabled_flow, db_container, admin_user
):
    base, headers, ctx, word, revision = await _word_flow(
        client, enabled_flow, db_container, admin_user
    )

    added = await flows.add_step(
        ctx,
        revision,
        "Beslut igen",
        FlowStepKind.TEMPLATE,
        values={
            "template_asset_id": word["output_config"]["template_asset_id"],
            "bindings": {"case_id": "{{ step_1.output.text }}"},
        },
    )

    assert not added.isError, added.content[0].text
    step = json.loads(_page(added)["content"])["step"]
    assert step["word_fields"] == {
        "fields": [{"name": "case_id", "reads": "{{ step_1.output.text }}"}]
    }
    overview = _overview_step(_page(await flows.read_flow(ctx)), 3)
    assert step["word_fields"] == overview["word_fields"]
    assert step["reads"] == overview["reads"]


async def test_a_step_the_save_refuses_after_its_assistant_is_made_leaves_none(
    client, enabled_flow, db_container, admin_user, monkeypatch
):
    flow, headers = enabled_flow
    base = f"/api/v1/flows/{flow['id']}"
    revision = flow["draft_revision"]
    ctx = await _editing_chat(client, db_container, admin_user, base, headers, revision)
    first = await flows.add_step(
        ctx, revision, "Sammanfatta", FlowStepKind.AI, values={"instruction": "Läs."}
    )
    assert not first.isError, first.content[0].text
    revision += 1
    assistants = await _flow_assistant_count(db_container, flow["id"])
    from eneo.flows.application.flow_service import FlowService

    made: list[UUID] = []
    create = FlowService.create_flow_assistant

    async def recorded(self, *args, **kwargs):
        result = await create(self, *args, **kwargs)
        made.append(result[0].id)
        return result

    monkeypatch.setattr(FlowService, "create_flow_assistant", recorded)

    # The values pass their own check; the save makes the new step's assistant
    # and then refuses an upload on step 2.
    refused = await flows.add_step(
        ctx,
        revision,
        "Läs bilaga",
        FlowStepKind.AI,
        values={"instruction": "Läs.", "upload": {"input_format": "document"}},
    )

    assert refused.isError, refused.content[0].text
    assert "only supported with input_source 'flow_input'" in (refused.content[0].text)
    current = (await client.get(base + "/", headers=headers)).json()
    assert current["draft_revision"] == revision
    assert [step["user_description"] for step in current["steps"]] == ["Sammanfatta"]
    # The assistant was made before the refusal, and is gone with it.
    assert len(made) == 1
    assert await _flow_assistant_count(db_container, flow["id"]) == assistants
