import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.flows.application import flow_authoring_chat, flow_authoring_operations
from eneo.internal_mcp import flows
from eneo.internal_mcp.foundation import ToolContext
from eneo.main.exceptions import (
    BadRequestException,
    ConflictException,
    NotFoundException,
)
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession


def _compact_page(text: str):
    # The cap applies to the actual tool response, including any truncation note.
    assert len(text) <= flows.default_page_cap()
    page = json.loads(text)
    assert text == json.dumps(page, ensure_ascii=False, separators=(",", ":"))
    return page


@pytest.mark.parametrize("cap", [160, 161])
def test_read_refuses_a_page_too_small_to_advance(monkeypatch, cap):
    monkeypatch.setattr(flows, "default_page_cap", lambda: cap)

    with pytest.raises(BadRequestException, match="output limit"):
        flows.page_result(
            {"name": "A" * 200}, flow_id=uuid4(), revision=1, bind_pages=True
        )


def test_small_page_keeps_the_receipt_of_a_started_run(monkeypatch):
    monkeypatch.setattr(flows, "default_page_cap", lambda: 100)
    flow_id, run_id = uuid4(), str(uuid4())
    receipt = flows._runtime_result({"id": run_id}, flow_id=flow_id)
    assert receipt.structuredContent == {"flow_id": str(flow_id), "run_id": run_id}


def test_large_read_has_explicit_continuation_and_no_false_complete_claim(monkeypatch):
    monkeypatch.setattr(flows, "default_page_cap", lambda: 1600)
    value = {"prompt": "Översätt: " + '😀"\n' * 4000}
    serialized = json.dumps(
        value, ensure_ascii=False, default=str, separators=(",", ":")
    )
    collected = ""
    offset = 0
    while True:
        result = flows.page_result(value, flow_id=uuid4(), offset=offset, revision=3)
        page = _compact_page(result.content[0].text)
        assert page["offset"] == offset and page["total_chars"] == len(serialized)
        collected += page["content"]
        if page["next_offset"] is None:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    assert collected == serialized


@pytest.mark.parametrize(
    "changes,saved",
    [
        (
            {"input_config": {"url": "https://elsewhere.test"}},
            {"input_config": {"auth": {"mode": "bearer", "token": "[REDACTED]"}}},
        ),
        ({"output_config": {"auth": {"token": "secret"}}}, {}),
        ({"input_config": {"tool": {"arguments": {"password": "secret"}}}}, {}),
    ],
)
def test_model_cannot_introduce_credentials_or_retarget_a_saved_credential(
    changes, saved
):
    with pytest.raises(BadRequestException):
        flows.require_safe_model_configuration(changes, saved)


def test_model_can_change_an_uncredentialed_destination():
    flows.require_safe_model_configuration(
        {"input_config": {"url": "https://new.test"}}, {}
    )


@pytest.mark.parametrize(
    "auth",
    [
        {"mode": "api_key", "header_name": "X-API-Key"},
        {"mode": "api_key", "header_name": "X-API-Key", "key": ""},
        {"mode": "bearer_token"},
        {"mode": "basic_auth", "username": "service-user", "password": ""},
    ],
)
def test_model_declares_how_a_connection_signs_in_and_leaves_the_secret_empty(auth):
    # The step is built with the auth mode the service needs; the person
    # enters the key in the editor afterwards.
    flows.require_safe_model_configuration(
        {
            "input_config": {
                "url": "https://api.test/cases",
                "auth": auth,
                "custom_headers": [{"name": "X-Signature", "secret": True}],
            }
        },
        {},
    )


@pytest.mark.parametrize(
    "auth",
    [
        {"mode": "api_key", "header_name": "X-API-Key", "key": "sk-live"},
        {"mode": "bearer_token", "token": "abc"},
        {"mode": "basic_auth", "username": "svc", "password": "pw"},
    ],
)
def test_a_declared_mode_that_carries_its_secret_is_refused(auth):
    with pytest.raises(BadRequestException):
        flows.require_safe_model_configuration(
            {"input_config": {"url": "https://api.test/cases", "auth": auth}}, {}
        )


def test_a_declared_mode_without_its_credential_stays_editable_after_save():
    saved = {
        "url": "https://api.test/cases",
        "auth": {"mode": "api_key", "header_name": "X-Key", "key": ""},
    }
    flows.require_safe_model_configuration(
        {
            "input_config": {
                **saved,
                "auth": {**saved["auth"], "header_name": "Api-Key"},
            }
        },
        {"input_config": saved},
    )
    # Once the person has stored the key, the configuration is the editor's.
    stored = {**saved, "auth": {**saved["auth"], "key": {"$secret": "stored"}}}
    with pytest.raises(BadRequestException):
        flows.require_safe_model_configuration(
            {"input_config": {**saved, "url": "https://elsewhere.test"}},
            {"input_config": stored},
        )


def _transaction_container(order: list[str]) -> MagicMock:
    """A container whose session records how its transaction ends."""

    @asynccontextmanager
    async def begin():
        session = container.session.return_value
        session.in_transaction.return_value = True
        try:
            yield
        except Exception:
            order.append("rollback")
            raise
        else:
            order.append("commit")
        finally:
            session.in_transaction.return_value = False

    container = MagicMock()
    container.session.return_value.begin = begin
    container.audit_service.return_value.log_async = AsyncMock(
        side_effect=lambda **_: order.append("audit")
    )
    # The flow has no Word templates unless a test gives it some.
    container.flow_template_asset_service.return_value.list_assets = AsyncMock(
        return_value=[]
    )
    return container


def _flow_with_templates(*templates: tuple[str, str]) -> MagicMock:
    """A container whose flow has ``templates``, each an id and a file name."""
    container = _transaction_container([])
    container.flow_template_asset_service.return_value.list_assets.return_value = [
        SimpleNamespace(id=template_id, name=name) for template_id, name in templates
    ]
    return container


def _tool_context(container: MagicMock, session_id=None):
    @asynccontextmanager
    async def context(_ctx, **_):
        yield ToolContext(container, SimpleNamespace(), uuid4(), session_id or uuid4())

    return context


async def test_failed_mutation_rolls_back_before_its_error_is_converted(monkeypatch):
    order: list[str] = []
    container = _transaction_container(order)
    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=True)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    load = AsyncMock(return_value=chat)
    monkeypatch.setattr(flow_authoring_chat, "load_authoring_chat", load)
    monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())

    async def operation(*_):
        order.append("write")
        flow_authoring_operations._change_audit(container)[0].add(action="never")  # pyright: ignore[reportPrivateUsage]
        raise BadRequestException("still read", code="flow_form_field_still_read")

    result = await flows._call(MagicMock(), operation, editing=True)
    assert order == ["write", "rollback"]
    assert result.isError is True
    assert json.loads(result.content[0].text)["code"] == "flow_form_field_still_read"
    assert load.await_args.kwargs["lock"] is True


def _stale_chat(monkeypatch, order: list[str], current_revision):
    """A chat in edit mode whose change is refused because the draft moved
    on; ``current_revision`` is what the draft is at now, or an exception
    its read raises."""
    from eneo.flows.flow_api_error_code import FlowApiErrorCode
    from eneo.flows.flow_api_exceptions import FlowBadRequestException

    container = _transaction_container(order)
    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=True)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    load = AsyncMock(return_value=chat)
    monkeypatch.setattr(flow_authoring_chat, "load_authoring_chat", load)
    monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())
    read = AsyncMock(
        side_effect=current_revision
        if isinstance(current_revision, Exception)
        else lambda *_: SimpleNamespace(draft_revision=current_revision)
    )
    monkeypatch.setattr(flow_authoring_operations, "get_flow", read)

    async def operation(*_, **_kwargs):
        order.append("write")
        raise FlowBadRequestException(
            "Flödet har ändrats sedan det lästes in. Ladda om sidan.",
            code=FlowApiErrorCode.STALE_REVISION,
        )

    return operation, load, read, chat


async def test_stale_publication_stops_instead_of_reapplying_to_a_new_draft(
    monkeypatch,
):
    from eneo.flows.application import flow_authoring_operations

    order: list[str] = []
    operation, *_ = _stale_chat(monkeypatch, order, 9)
    monkeypatch.setattr(flow_authoring_operations, "publish_flow", operation)

    result = await flows.publish_flow(MagicMock(), expected_revision=8)

    assert result.isError is True
    refusal = json.loads(result.content[0].text)
    assert refusal["code"] == "stale_revision"
    assert refusal["current_revision"] == 9
    assert "reapply" not in refusal["message"]
    assert "new explicit request" in refusal["message"]
    assert order == ["write", "rollback", "commit"]


async def test_a_stale_change_tells_the_model_the_revision_to_read_again_at(
    monkeypatch,
):
    order: list[str] = []
    operation, load, read, chat = _stale_chat(monkeypatch, order, 9)

    result = await flows._call(MagicMock(), operation, editing=True)

    assert result.isError is True
    refusal = json.loads(result.content[0].text)
    assert refusal["code"] == "stale_revision"
    assert refusal["current_revision"] == 9
    assert "read_flow" in refusal["message"]
    assert "reapply only your own change" in refusal["message"]
    assert "Ladda om" not in refusal["message"]
    # The revision is read after the refused change rolled back, in a
    # transaction of its own, for the chat's own flow.
    assert order == ["write", "rollback", "commit"]
    assert load.await_args.kwargs.get("lock", False) is False
    assert read.await_args.args[0] == chat.flow_id


async def test_a_stale_change_whose_revision_cannot_be_read_is_still_reported(
    monkeypatch, caplog
):
    order: list[str] = []
    operation, *_ = _stale_chat(
        monkeypatch, order, NotFoundException("Flow not found.")
    )

    result = await flows._call(MagicMock(), operation, editing=True)

    refusal = json.loads(result.content[0].text)
    assert refusal["code"] == "stale_revision"
    assert refusal["current_revision"] is None
    (record,) = [r for r in caplog.records if "stale change" in r.getMessage()]
    assert record.error_type == "NotFoundException"


async def test_runtime_and_draft_tools_refuse_an_invalid_configuration_alike(
    monkeypatch,
):
    from eneo.flows.api.flow_models import FlowEditorUpdateRequest

    _runtime_chat(monkeypatch)

    async def operation(*_):
        FlowEditorUpdateRequest.model_validate(
            {
                "expected_revision": 1,
                "definition": {},
                "new_steps": [
                    {
                        "name": "Steg",
                        "configuration": {},
                        "assistant": {"instructions": "Sammanfatta."},
                    }
                ],
            }
        )
        raise AssertionError("the configuration is refused")

    result = await flows._call_runtime(MagicMock(), operation)

    assert result.isError is True
    refusal = json.loads(result.content[0].text)
    # The same refusal _call gives: the shape an assistant takes, and the
    # fields the core's model rejects.
    assert set(refusal) == {"message", "code", "errors"}
    assert '{"prompt": {"text": "..."}}' in refusal["message"]
    assert refusal["errors"]


@pytest.mark.parametrize("fits", [True, False])
async def test_a_saved_change_is_audited_only_after_its_commit(monkeypatch, fits):
    order: list[str] = []
    container = _transaction_container(order)
    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=True)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())

    async def operation(*_):
        order.append("write")
        flow_authoring_operations._change_audit(container)[0].add(action="saved")  # pyright: ignore[reportPrivateUsage]
        return flows._DraftReceipt(4, 5, {"saved": True})

    if not fits:
        # Enough for "saved", too little for the mandatory counters.
        monkeypatch.setattr(flows, "default_page_cap", lambda: 200)
    result = await flows._call(MagicMock(), operation, changes_draft=True)
    if not fits:
        assert result.isError and "rolled back" in result.content[0].text
        assert order == ["write", "rollback"]
        return
    assert result.isError is not True
    # The tenant's audit settings are read in a transaction of their own.
    assert order == ["write", "commit", "audit", "commit"]


async def test_unbound_token_cannot_read_or_write_any_flow(monkeypatch):
    @asynccontextmanager
    async def context(_ctx, **_):
        yield ToolContext(MagicMock(), SimpleNamespace(), uuid4(), None)

    monkeypatch.setattr(flows, "internal_tool_context", context)
    operation = AsyncMock()
    result = await flows._call(MagicMock(), operation)
    assert result.isError is True
    operation.assert_not_awaited()


async def test_view_mode_never_reaches_the_mutating_operation(monkeypatch):
    monkeypatch.setattr(
        flows, "internal_tool_context", _tool_context(_transaction_container([]))
    )
    monkeypatch.setattr(
        flow_authoring_chat,
        "load_authoring_chat",
        AsyncMock(return_value=SimpleNamespace(editing=False)),
    )
    operation = AsyncMock()
    result = await flows._call(MagicMock(), operation, editing=True)
    assert result.isError is True
    operation.assert_not_awaited()


def test_http_without_credentials_remains_configurable_after_save():
    flows.require_safe_model_configuration(
        {"input_config": {"url": "https://new.test", "auth": {"mode": "none"}}},
        {
            "input_config": {
                "url": "https://old.test",
                "auth": {"mode": "none"},
                "custom_headers": [],
            }
        },
    )


def test_a_malformed_http_config_without_credentials_is_left_to_the_core():
    # The shape a model guessed: no credentials, so the core's own validation
    # answers with the fields to fix instead of a credential refusal.
    flows.require_safe_model_configuration(
        {
            "input_config": {
                "request": {
                    "url": "https://httpbin.org/get?arende={{ flow_input.diarienummer }}",
                    "method": "GET",
                    "auth": {"type": "none"},
                    "headers": {},
                }
            }
        },
        {},
    )


@pytest.mark.parametrize(
    "auth",
    [{"type": "bearer", "token": "abc123"}, {"token": "abc123"}, "bearer"],
)
def test_a_malformed_http_config_with_credentials_is_still_refused(auth):
    with pytest.raises(BadRequestException):
        flows.require_safe_model_configuration(
            {"input_config": {"url": "https://new.test", "auth": auth}}, {}
        )


def test_custom_secret_headers_use_the_core_credential_policy():
    with pytest.raises(BadRequestException):
        flows.require_safe_model_configuration(
            {
                "output_config": {
                    "url": "https://new.test",
                    "auth": {"mode": "none"},
                    "custom_headers": [
                        {"name": "X-Custom", "value": "secret", "secret": True}
                    ],
                }
            },
            {},
        )


def _suggestions_chat(monkeypatch, *, may_trace: bool = False):
    """A view-mode chat whose user may or may not view flow traces, and the
    mocked answer of the suggestions read."""
    from eneo.flows.api import flow_suggestions_router
    from eneo.flows.api.flow_suggestions_models import (
        FLOW_SUGGESTIONS_EXAMPLE,
        FlowSuggestionsPublic,
    )
    from eneo.roles.permissions import Permission

    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=False)
    container = _transaction_container([])
    container.user.return_value = SimpleNamespace(
        permissions=[Permission.FLOWS_VIEW, Permission.FLOWS_MANAGE]
        + ([Permission.FLOWS_TRACE] if may_trace else [])
    )
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    edit = AsyncMock()
    monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", edit)
    example = {**FLOW_SUGGESTIONS_EXAMPLE, "flow_id": str(chat.flow_id)}
    if not may_trace:
        item = next(i for i in example["items"] if i["code"] == "duplicate_read")
        example["runs"] = None
        example["items"] = [
            {**item, "impact": {"basis": "definition", "level": "high"}}
        ]
    answer = FlowSuggestionsPublic.model_validate(example)
    read = AsyncMock(return_value=answer)
    monkeypatch.setattr(flow_suggestions_router, "read_flow_suggestions_answer", read)
    return chat, answer, read, edit


async def test_read_flow_suggestions_reports_the_drafts_suggestions_in_view_mode(
    monkeypatch,
):
    chat, answer, read, edit = _suggestions_chat(monkeypatch)

    result = await flows.read_flow_suggestions(MagicMock(), offset=0)

    assert result.isError is not True
    page = json.loads(result.content[0].text)
    assert page["flow_id"] == str(chat.flow_id)
    assert page["draft_revision"] == answer.draft_revision
    assert "continuation" not in page
    assert '"code":"duplicate_read"' in page["content"]
    data = json.loads(page["content"])
    assert data["runs"] is None
    assert "estimated_usage_tokens_per_run" not in page["content"]
    fix = next(
        item["fix"] for item in data["items"] if item["code"] == "duplicate_read"
    )
    assert fix["kind"] == "patch"
    assert fix["writes"][0]["fields"] == ["assistant.prompt"]
    assert "patch" not in fix
    assert "Sammanfatta." not in page["content"]
    assert any(item.fix.patch for item in answer.items)
    # Dismissed suggestions are left out, and the page says how many.
    assert '"dismissed_count":1' in page["content"]
    assert read.await_args.kwargs.get("include_dismissed", False) is False
    # A read: the tool asks for this chat's flow, judged from the definition
    # alone, and needs no edit mode.
    assert read.await_args.kwargs["id"] == chat.flow_id
    assert read.await_args.kwargs["runs"] == 0
    edit.assert_not_awaited()


@pytest.mark.parametrize("include_runs", [False, True])
async def test_suggestion_pages_keep_identity_outside_the_content(
    monkeypatch, include_runs
):
    chat, answer, _, _ = _suggestions_chat(monkeypatch, may_trace=include_runs)
    monkeypatch.setattr(flows, "_page_size", lambda: 200)
    identity = {"flow_id": str(chat.flow_id), "draft_revision": answer.draft_revision}
    parts = []
    offset = 0
    continuation = None
    while True:
        result = await flows.read_flow_suggestions(
            MagicMock(),
            include_runs=include_runs,
            offset=offset,
            continuation=continuation,
        )
        page = json.loads(result.content[0].text)
        assert result.structuredContent == identity
        assert {key: page[key] for key in identity} == identity
        assert page["offset"] == offset
        parts.append(page["content"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
        continuation = page["continuation"]

    assert len(parts) > 1
    data = json.loads("".join(parts))
    assert identity.keys().isdisjoint(data)
    assert data["dismissed_count"] == answer.dismissed_count
    if include_runs:
        assert data["runs"] == {"counted": 8, "left_out": 2, "savings": "unknown"}
    else:
        assert data["runs"] is None
    for source, item in zip(answer.items, data["items"], strict=True):
        assert "dismissed" not in item
        assert item["fingerprint"] == source.fingerprint
        impact = source.impact.model_dump(mode="json")
        if (usage := impact.pop("tokens_per_run")) is not None:
            impact["estimated_usage_tokens_per_run"] = usage
        assert item["impact"] == impact


@pytest.mark.parametrize("change", ["dismissal", "runs"])
async def test_suggestion_pages_refuse_changed_evidence_at_the_same_revision(
    monkeypatch, change
):
    _, answer, read, _ = _suggestions_chat(monkeypatch, may_trace=True)
    monkeypatch.setattr(flows, "_page_size", lambda: 200)
    result = await flows.read_flow_suggestions(MagicMock(), include_runs=True)
    first = json.loads(result.content[0].text)
    assert first["next_offset"] == 200

    changed = answer.model_copy(deep=True)
    if change == "dismissal":
        changed.items.pop(0)
        changed.dismissed_count += 1
    else:
        assert changed.runs is not None
        changed.runs.counted += 1
        changed.runs.left_out -= 1
    read.return_value = changed
    result = await flows.read_flow_suggestions(
        MagicMock(),
        include_runs=True,
        offset=first["next_offset"],
        continuation=first["continuation"],
    )

    assert result.isError is True
    assert "restart" in json.loads(result.content[0].text)["message"]


async def test_include_runs_measures_ten_runs_for_a_user_who_may_view_traces(
    monkeypatch,
):
    _chat, answer, read, _edit = _suggestions_chat(monkeypatch, may_trace=True)

    result = await flows.read_flow_suggestions(MagicMock(), include_runs=True, offset=0)

    assert result.isError is not True
    assert read.await_args.kwargs["runs"] == flows.MCP_MEASURED_RUNS == 10
    content = json.loads(json.loads(result.content[0].text)["content"])
    assert "note" not in content
    # The window is a cap. It cannot provide a denominator, even if the
    # number of runs counted plus those denied happens to equal the cap.
    assert content["runs"] == {"counted": 8, "left_out": 2, "savings": "unknown"}
    for source, item in zip(answer.items, content["items"], strict=True):
        impact = item["impact"]
        assert impact["estimated_usage_tokens_per_run"] == source.impact.tokens_per_run
        assert "tokens_per_run" not in impact


async def test_include_runs_without_trace_permission_is_static_with_a_note(
    monkeypatch,
):
    _chat, _answer, read, _edit = _suggestions_chat(monkeypatch, may_trace=False)

    result = await flows.read_flow_suggestions(MagicMock(), include_runs=True, offset=0)

    assert result.isError is not True
    assert read.await_args.kwargs["runs"] == 0
    content = json.loads(json.loads(result.content[0].text)["content"])
    assert "permission to view flow traces" in content["note"]
    assert content["runs"] is None


def _apply_chat(monkeypatch, *, editing: bool):
    from eneo.flows.application import flow_suggestion_apply

    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=editing)
    monkeypatch.setattr(
        flows, "internal_tool_context", _tool_context(_transaction_container([]))
    )
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    if editing:
        monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())
    apply = AsyncMock(
        return_value=flow_suggestion_apply.AppliedSuggestions(
            flow=SimpleNamespace(draft_revision=6, steps=[]),  # pyright: ignore[reportArgumentType]
            applied=("a",),
            skipped=("b",),
        )
    )
    monkeypatch.setattr(flow_suggestion_apply, "apply_flow_suggestions", apply)
    return chat, apply


async def test_apply_flow_suggestions_is_refused_outside_edit_mode(monkeypatch):
    _, apply = _apply_chat(monkeypatch, editing=False)

    result = await flows.apply_flow_suggestions(
        MagicMock(), fingerprints=["a"], expected_revision=4
    )

    assert result.isError is True
    apply.assert_not_awaited()


async def test_apply_flow_suggestions_applies_the_batch_in_edit_mode(monkeypatch):
    chat, apply = _apply_chat(monkeypatch, editing=True)

    result = await flows.apply_flow_suggestions(
        MagicMock(), fingerprints=["a", "b"], expected_revision=4
    )

    assert result.isError is not True
    page = json.loads(result.content[0].text)
    assert page["draft_revision"] == 6
    assert json.loads(page["content"]) == {
        "saved": True,
        "applied": ["a"],
        "skipped": ["b"],
        "changes_complete": False,
    }
    assert apply.await_args.args[0] == chat.flow_id
    assert apply.await_args.kwargs["fingerprints"] == ["a", "b"]
    assert apply.await_args.kwargs["expected_revision"] == 4


async def test_apply_flow_suggestions_reports_a_stale_suggestion(monkeypatch):
    from eneo.main.exceptions import ConflictException

    _, apply = _apply_chat(monkeypatch, editing=True)
    apply.side_effect = ConflictException("gone", code="flow_suggestion_stale")

    result = await flows.apply_flow_suggestions(
        MagicMock(), fingerprints=["a"], expected_revision=4
    )

    assert result.isError is True
    assert json.loads(result.content[0].text)["code"] == "flow_suggestion_stale"


def _dismissing_chat(monkeypatch, *, editing: bool):
    from datetime import datetime, timezone

    from eneo.flows.application import flow_suggestion_dismissals
    from eneo.flows.domain.flow_suggestion_dismissal import FlowSuggestionDismissal

    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=editing)
    monkeypatch.setattr(
        flows, "internal_tool_context", _tool_context(_transaction_container([]))
    )
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    if editing:
        monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())
    dismiss = AsyncMock(
        return_value=FlowSuggestionDismissal(
            fingerprint=_FINGERPRINT,
            code="duplicate_read",
            dismissed_by=uuid4(),
            dismissed_at=datetime.now(timezone.utc),
        )
    )
    monkeypatch.setattr(flow_suggestion_dismissals, "dismiss_flow_suggestion", dismiss)
    return chat, dismiss


_FINGERPRINT = "9b2d3f1a" * 8


async def test_dismiss_flow_suggestion_is_refused_outside_edit_mode(monkeypatch):
    _, dismiss = _dismissing_chat(monkeypatch, editing=False)

    result = await flows.dismiss_flow_suggestion(
        MagicMock(), fingerprint=_FINGERPRINT, code="duplicate_read"
    )

    assert result.isError is True
    dismiss.assert_not_awaited()


async def test_dismiss_flow_suggestion_dismisses_in_edit_mode(monkeypatch):
    from eneo.flows.domain.flow_suggestions import FlowSuggestionCode

    chat, dismiss = _dismissing_chat(monkeypatch, editing=True)

    result = await flows.dismiss_flow_suggestion(
        MagicMock(), fingerprint=_FINGERPRINT, code="duplicate_read"
    )

    assert result.isError is not True
    assert json.loads(json.loads(result.content[0].text)["content"]) == {
        "dismissed": True,
        "fingerprint": _FINGERPRINT,
        "code": "duplicate_read",
    }
    assert dismiss.await_args.args[0] == chat.flow_id
    assert dismiss.await_args.kwargs["fingerprint"] == _FINGERPRINT
    assert dismiss.await_args.kwargs["code"] is FlowSuggestionCode.DUPLICATE_READ


async def test_dismiss_flow_suggestion_refuses_an_unknown_code_or_fingerprint(
    monkeypatch,
):
    _, dismiss = _dismissing_chat(monkeypatch, editing=True)

    for fingerprint, code in (
        (_FINGERPRINT, "no_such_code"),
        ("abc", "duplicate_read"),
    ):
        result = await flows.dismiss_flow_suggestion(
            MagicMock(), fingerprint=fingerprint, code=code
        )
        assert result.isError is True
    dismiss.assert_not_awaited()


# --- Suggestions a chat change introduces ------------------------------------


_DUPLICATE_PROMPT = "Sammanfatta.\n{{ step_1.output.text }}"


def _draft(prompt: str):
    """A two-step draft, its step 2 prompt as given, with fixed ids so the
    draft before and after a change are the same steps."""
    from eneo.flows.infrastructure.flow_repo import StoredAssistantPrompt
    from tests.unit.flows.application.test_flow_suggestion_service import (
        _flow,
        _step,
    )

    steps = [
        _step(1, id=_DRAFT_IDS[0], assistant_id=_DRAFT_IDS[2]),
        _step(2, id=_DRAFT_IDS[1], assistant_id=_DRAFT_IDS[3]),
    ]
    prompts = {
        _DRAFT_IDS[2]: StoredAssistantPrompt(text="Läs brevet.", description=None),
        _DRAFT_IDS[3]: StoredAssistantPrompt(text=prompt, description=None),
    }
    return _flow(steps), prompts


_DRAFT_IDS = [uuid4() for _ in range(4)]


def _changing_chat(
    monkeypatch,
    *,
    before: str,
    after: str,
    fail: bool = False,
    dismissed: dict | None = None,
    blockers: list[BadRequestException] | Exception | None = None,
    templates=(),
):
    """A chat in edit mode whose update_step saves the draft from ``before``
    to ``after`` (the step 2 prompt); ``fail`` breaks the analysis,
    ``dismissed`` are the flow's dismissals by fingerprint, and ``blockers``
    is what publish would refuse the saved draft for (an exception when that
    cannot be read). The flow has ``templates``."""
    container = _flow_with_templates(*templates)
    container.flow_suggestion_dismissal_repo.return_value.list_for_flow = AsyncMock(
        return_value=dismissed or {}
    )
    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=True)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())
    # Read before the change, after it, and once more for what blocks publish.
    drafts = [_draft(before), _draft(after), _draft(after)]
    for index, (draft, _) in enumerate(drafts):
        draft.draft_revision = 4 if index == 0 else 5
    service = container.flow_service.return_value
    service.get_flow = AsyncMock(side_effect=[flow for flow, _ in drafts])
    service.publish_blockers = (
        AsyncMock(side_effect=blockers)
        if isinstance(blockers, Exception)
        else AsyncMock(return_value=blockers or [])
    )
    service.get_flow_assistant_prompts = (
        AsyncMock(side_effect=RuntimeError("unreadable"))
        if fail
        else AsyncMock(side_effect=[prompts for _, prompts in drafts])
    )
    saved_step = MagicMock(
        id=_DRAFT_IDS[1],
        assistant_id=_DRAFT_IDS[3],
        step_order=2,
        user_description="Steg 2",
    )
    saved_step.model_dump.side_effect = lambda *, mode, include: (
        {"user_description": "Steg 2"} if "user_description" in include else {}
    )
    read = MagicMock(id=_DRAFT_IDS[1], assistant_id=_DRAFT_IDS[3], step_order=2)
    read.model_dump.return_value = {}
    monkeypatch.setattr(
        flow_authoring_operations,
        "get_flow",
        AsyncMock(return_value=SimpleNamespace(steps=[read])),
    )
    save = AsyncMock(return_value=SimpleNamespace(steps=[saved_step], draft_revision=5))
    monkeypatch.setattr(flow_authoring_operations, "apply_editor_update", save)
    # The step's assistant as saved, read when a change touches it.
    from eneo.flows.api import flow_assistant_router

    assistant = MagicMock()
    assistant.model_dump.return_value = {"prompt": {"text": before}}
    monkeypatch.setattr(
        flow_assistant_router, "get_flow_assistant", AsyncMock(return_value=assistant)
    )
    return save


async def _update_step():
    result = await flows.update_step(
        MagicMock(),
        expected_revision=4,
        step_id=_DRAFT_IDS[1],
        changes={"user_description": "Steg 2"},
    )
    assert result.isError is not True
    return _compact_page(result.content[0].text)


async def test_a_change_that_adds_a_duplicate_read_reports_it(monkeypatch):
    _changing_chat(monkeypatch, before="Sammanfatta.", after=_DUPLICATE_PROMPT)

    page = await _update_step()

    (introduced,) = page["introduced_suggestions"]
    assert introduced["code"] == "duplicate_read"
    assert introduced["fix_kind"] == "patch"
    assert introduced["steps"] == [
        {"step_order": 2, "name": "Steg 2"},
        {"step_order": 1, "name": "Steg 1"},
    ]
    assert "patch" not in introduced
    assert page["suggestion_count"] == 1
    assert json.loads(page["content"])["saved"] is True


async def test_receipt_uses_normalized_values_and_mentions_implicit_edits_without_values(
    monkeypatch,
):
    save = _changing_chat(monkeypatch, before="Read.", after="Read.")
    stored = save.return_value.steps[0]
    stored.model_dump.side_effect = lambda *, mode, include: {
        key: value
        for key, value in {
            "user_description": "Short",
            "output_config": {"url": "PRIVATE_VALUE"},
        }.items()
        if key in include
    }
    result = await flows.update_step(
        MagicMock(), 4, _DRAFT_IDS[1], changes={"user_description": " Short "}
    )
    assert not result.isError
    page = json.loads(json.loads(result.content[0].text)["content"])
    assert page["changes"] == [
        {"field": "user_description", "before": None, "after": "Short"}
    ]
    assert result.structuredContent["changes"][0]["fields"] == page["changes"]
    assert "PRIVATE_VALUE" not in result.model_dump_json()


async def test_a_change_that_adds_nothing_reports_an_empty_list(monkeypatch):
    _changing_chat(monkeypatch, before=_DUPLICATE_PROMPT, after=_DUPLICATE_PROMPT)

    page = await _update_step()

    assert page["introduced_suggestions"] == []
    assert page["suggestion_count"] == 1


async def test_a_change_that_fixes_a_suggestion_reports_none_and_fewer(monkeypatch):
    _changing_chat(monkeypatch, before=_DUPLICATE_PROMPT, after="Sammanfatta.")

    page = await _update_step()

    assert page["introduced_suggestions"] == []
    assert page["suggestion_count"] == 0


async def test_a_dismissed_suggestion_a_change_brings_back_is_not_reported(
    monkeypatch,
):
    from datetime import datetime, timezone

    from eneo.flows.application.flow_suggestion_service import flow_suggestions
    from eneo.flows.domain.flow_suggestion_dismissal import FlowSuggestionDismissal

    flow, prompts = _draft(_DUPLICATE_PROMPT)
    (duplicate,) = flow_suggestions(flow, prompts=prompts)
    _changing_chat(
        monkeypatch,
        before="Sammanfatta.",
        after=_DUPLICATE_PROMPT,
        dismissed={
            duplicate.fingerprint: FlowSuggestionDismissal(
                fingerprint=duplicate.fingerprint,
                code=duplicate.code.value,
                dismissed_by=None,
                dismissed_at=datetime.now(timezone.utc),
            )
        },
    )

    page = await _update_step()

    assert page["introduced_suggestions"] == []
    assert page["suggestion_count"] == 0


async def test_a_failed_analysis_still_saves_and_reports_nothing(monkeypatch, caplog):
    save = _changing_chat(
        monkeypatch, before="Sammanfatta.", after=_DUPLICATE_PROMPT, fail=True
    )

    page = await _update_step()

    save.assert_awaited_once()
    assert json.loads(page["content"])["saved"] is True
    assert json.loads(page["content"])["changes_complete"] is False
    assert "introduced_suggestions" not in page
    assert "suggestion_count" not in page
    # Logged by its kind, without the content it read.
    assert "could not be computed" in caplog.text
    assert "unreadable" not in caplog.text


async def test_an_unavailable_prompt_comparison_marks_the_card_incomplete(monkeypatch):
    save = _changing_chat(monkeypatch, before="Read.", after="Edited.", fail=True)
    result = await flows.update_step(
        MagicMock(), 4, _DRAFT_IDS[1], assistant_changes={"prompt": {"text": "Edited."}}
    )
    save.assert_awaited_once()
    assert result.structuredContent["changes_complete"] is False
    assert result.structuredContent["changes"][0]["fields"] == []


@pytest.mark.parametrize("reason", ["unreadable", "stale", "short"])
async def test_settings_save_marks_unavailable_or_oversized_comparison(
    monkeypatch, reason
):
    save = _changing_chat(
        monkeypatch, before="Original", after="Rewritten", fail=reason == "unreadable"
    )
    if reason == "stale":
        save.return_value.draft_revision = 6
    if reason == "short":
        monkeypatch.setattr(flows, "_page_size", lambda: 60)

    result = await flows.update_flow_settings(MagicMock(), 4, {"description": "Ny"})

    save.assert_awaited_once()
    assert not result.isError
    page = json.loads(result.content[0].text)
    assert json.loads(page["content"]) == {"saved": True, "changes_complete": False}
    if reason == "short":
        assert result.structuredContent["also_changed"] == [
            {"step_order": 2, "fields": ["assistant.prompt"]}
        ]
    else:
        assert result.structuredContent["changes_complete"] is False
        assert "also_changed" not in result.structuredContent


def test_compact_receipts_keep_identifiers_and_skipped_suggestions(monkeypatch):
    monkeypatch.setattr(flows, "_page_size", lambda: 200)
    page = {"saved": True, "also_changed": [{"fields": ["x" * 250]}]}
    fixes = {"applied": ["a" * 64], "skipped": ["b" * 64]}
    assert flows._fit_receipt({**page, **fixes}) == {
        "saved": True,
        "changes_complete": False,
        **fixes,
    }
    change = {"step_id": str(uuid4()), "assistant_id": str(uuid4())}
    assert flows._fit_receipt({**page, "steps": [change]})["steps"] == [change]
    steps = [dict(change, step_order=order) for order in (1, 2, 3)]
    assert flows._fit_receipt({**page, "steps": steps})["step_orders"] == [1, 2, 3]


def test_writable_assistant_fields_have_a_public_receipt_source():
    from eneo.assistants.api.assistant_models import AssistantPublic
    from eneo.flows.api.flow_models import FlowAssistantUpdateRequest

    assert (
        FlowAssistantUpdateRequest.model_fields.keys()
        <= AssistantPublic.model_fields.keys()
    )


async def test_a_write_never_needs_resending_to_read_the_rest_of_its_receipt(
    monkeypatch,
):
    monkeypatch.setattr(flows, "default_page_cap", lambda: 800)
    save = _changing_chat(monkeypatch, before="Read.", after="Read.")
    step = save.return_value.steps[0]
    step.model_dump.return_value = {"user_description": "x" * 400}
    step.model_dump.side_effect = None
    result = await flows.update_step(
        MagicMock(), 4, _DRAFT_IDS[1], changes={"user_description": "x" * 400}
    )
    save.assert_awaited_once()
    page = json.loads(result.content[0].text)
    assert page["next_offset"] is None
    assert page["draft_revision"] == 5
    content = json.loads(page["content"])
    assert content["saved"] is True
    assert content["changes_complete"] is False
    assert content["step_id"] == str(_DRAFT_IDS[1])
    assert "changes_complete" not in result.structuredContent
    assert result.structuredContent["changes"][0]["fields"][0]["after"] == "x" * 400


async def test_a_change_reports_what_stands_between_the_draft_and_publishing(
    monkeypatch,
):
    from eneo.flows.domain.flow_step_validation import FlowStepValidationError

    _changing_chat(
        monkeypatch,
        before="Sammanfatta.",
        after="Sammanfatta.",
        blockers=[
            FlowStepValidationError(
                "Step 2: the speaker step has no source of names.",
                step_order=2,
                context={"issue_code": "flow_step_invalid", "step_order": 2},
            ),
            BadRequestException(
                "Choose which speaker identification service the flow uses.",
                code="flow_speaker_service_not_chosen",
            ),
        ],
    )

    page = await _update_step()

    assert page["publish_blockers"] == [
        {
            "code": "flow_step_invalid",
            "message": "Step 2: the speaker step has no source of names.",
            "step": {"step_order": 2, "name": "Steg 2"},
        },
        {
            "code": "flow_speaker_service_not_chosen",
            "message": "Choose which speaker identification service the flow uses.",
        },
    ]
    assert page["publish_blocker_count"] == 2
    assert page["publish_blockers_complete"] is True
    assert "publish_blockers_note" not in page
    assert json.loads(page["content"])["saved"] is True


async def test_a_draft_with_nothing_in_the_way_reports_no_publish_blockers(
    monkeypatch,
):
    _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    page = await _update_step()

    assert page["publish_blockers"] == []
    assert page["publish_blocker_count"] == 0
    assert page["publish_blockers_complete"] is True


async def test_the_same_refusal_met_twice_is_one_blocker(monkeypatch):
    from eneo.flows.domain.flow_step_validation import FlowStepValidationError

    def refusal():
        return FlowStepValidationError(
            "Step 2: input_bindings.source_refs[0] has unsupported key 'step'.",
            step_order=2,
            code="flow_input_binding_unsupported_key",
        )

    _changing_chat(
        monkeypatch,
        before="Sammanfatta.",
        after="Sammanfatta.",
        blockers=[refusal(), refusal(), refusal()],
    )

    page = await _update_step()

    assert len(page["publish_blockers"]) == page["publish_blocker_count"] == 1


async def test_a_change_lists_the_first_publish_blockers_and_counts_them_all(
    monkeypatch,
):
    _changing_chat(
        monkeypatch,
        before="Sammanfatta.",
        after="Sammanfatta.",
        blockers=[BadRequestException(f"Refusal {number}.") for number in range(12)],
    )

    page = await _update_step()

    assert [blocker["message"] for blocker in page["publish_blockers"]] == [
        f"Refusal {number}." for number in range(flows.MAX_REPORTED_PUBLISH_BLOCKERS)
    ]
    assert page["publish_blocker_count"] == 12
    # The rest is not silently dropped: the page says where all of them are.
    assert page["publish_blockers_complete"] is False
    assert 'read_flow section "blockers"' in page["publish_blockers_note"]


@pytest.mark.parametrize("cap", range(1000, 1400, 9))
async def test_a_full_page_says_its_publish_blockers_are_cut(monkeypatch, cap):
    monkeypatch.setattr(flows, "default_page_cap", lambda: cap)
    _changing_chat(
        monkeypatch,
        before="Sammanfatta.",
        after="Sammanfatta.",
        blockers=[BadRequestException(f"Refusal {n}. " + "x" * 400) for n in range(3)],
    )

    page = await _update_step()

    assert len(page["publish_blockers"]) < page["publish_blocker_count"] == 3
    assert page["publish_blockers_complete"] is False
    assert 'read_flow section "blockers"' in page["publish_blockers_note"]


@pytest.mark.parametrize(
    "blockers",
    [
        [BadRequestException(f"Refusal {n}. " + "x" * 200) for n in range(3)],
        [],
        RuntimeError("unreadable"),
    ],
    ids=["computed", "empty", "unreadable"],
)
@pytest.mark.parametrize("cap", [800, 900, 1000])
async def test_a_crowded_change_result_stays_within_its_page(
    monkeypatch, blockers, cap
):
    monkeypatch.setattr(flows, "default_page_cap", lambda: cap)
    _changing_chat(
        monkeypatch, before="Sammanfatta.", after=_DUPLICATE_PROMPT, blockers=blockers
    )

    page = await _update_step()

    # The optional lists and the note give way; the counters and the flag stay.
    assert page["suggestion_count"] >= 1
    if isinstance(blockers, Exception):
        assert page["publish_blockers"] is page["publish_blocker_count"] is None
        assert page["publish_blockers_complete"] is False
    else:
        assert page["publish_blocker_count"] == len(blockers)
        assert page["publish_blockers_complete"] is (
            len(page["publish_blockers"]) == len(blockers)
        )


async def test_unreadable_publish_blockers_still_save_and_say_so(monkeypatch, caplog):
    save = _changing_chat(
        monkeypatch,
        before="Sammanfatta.",
        after="Sammanfatta.",
        blockers=RuntimeError("unreadable"),
    )

    page = await _update_step()

    save.assert_awaited_once()
    assert json.loads(page["content"])["saved"] is True
    # Never silence: the page says the blockers could not be read now.
    assert page["publish_blockers"] is None
    assert page["publish_blocker_count"] is None
    assert page["publish_blockers_complete"] is False
    assert "could not be read" in page["publish_blockers_note"]
    # The suggestions are reported all the same.
    assert page["introduced_suggestions"] == []
    # Logged by its kind, without the content it read.
    assert "Publish blockers could not be computed" in caplog.text
    assert "unreadable" not in caplog.text


_PARTICIPANTS_FORM = {
    "fields": [{"name": "deltagare", "type": "list", "label": "Deltagare"}]
}


def _adding_chat(monkeypatch, steps, *, metadata_json=None, templates=()):
    """A chat in edit mode on a draft of ``steps`` whose save is recorded;
    the saved draft has the steps in the order the update gives them. The
    flow has ``templates`` (each an id and a file name)."""
    from eneo.flows.api import flow_definition_access
    from tests.unit.flows.application.test_flow_step_kinds import _flow

    save = _changing_chat(
        monkeypatch, before="Sammanfatta.", after="Sammanfatta.", templates=templates
    )
    flow = _flow(steps, metadata_json=metadata_json)
    monkeypatch.setattr(
        flow_definition_access,
        "require_flow_current_definition_access",
        AsyncMock(return_value=SimpleNamespace(flow=flow)),
    )

    def saved(_id, _request, update, _container, **_):
        from eneo.flows.domain.flow import FlowStep

        by_id = {str(step.id): step for step in steps}
        added = FlowStep.model_validate(
            {
                **update.new_steps[0].configuration.model_dump(exclude_unset=True),
                "id": _ADDED_ID,
                "assistant_id": uuid4(),
                "step_order": 1,
                "user_description": update.new_steps[0].name,
            }
        )
        order = [
            by_id[str(slot.step_id)] if slot.step_id is not None else added
            for slot in update.step_order
        ]
        return SimpleNamespace(
            steps=[
                step.model_copy(update={"step_order": number})
                for number, step in enumerate(order, start=1)
            ],
            draft_revision=update.expected_revision + 1,
        )

    save.side_effect = saved
    return save


_ADDED_ID = uuid4()


async def _add(**arguments):
    result = await flows.add_step(MagicMock(), expected_revision=4, **arguments)
    return result, json.loads(result.content[0].text)


_COMPOSE_QUESTION = (
    "Tillsyn\n{{ step_1.output.text }}\nAnteckningar\n{{ step_2.output.text }}"
)
_COMPOSE_SOURCES = [
    {"step_ref": "step_1", "output": "text"},
    {"step_ref": "step_2", "output": "text"},
]


@pytest.mark.parametrize(
    ("question", "sources", "reason"),
    [
        (
            "Tillsyn\n{Plats och antal avvikelser}\nAnteckningar\n{Anteckningar}",
            [
                {**_COMPOSE_SOURCES[0], "label": "Plats och antal avvikelser"},
                {**_COMPOSE_SOURCES[1], "label": "Anteckningar"},
            ],
            "stays literal",
        ),
        (
            "Tillsyn: {Plats och antal avvikelser}",
            [{**_COMPOSE_SOURCES[0], "label": "Plats och antal avvikelser"}],
            "stays literal",
        ),
        (_COMPOSE_QUESTION, _COMPOSE_SOURCES, "appear twice"),
        ("{{ föregående_steg }}", _COMPOSE_SOURCES[1:], "appear twice"),
        (
            _COMPOSE_QUESTION,
            [{**_COMPOSE_SOURCES[0], "label": "Bilaga"}],
            "appear twice",
        ),
    ],
)
async def test_compose_explains_how_to_fix_the_layout_before_saving(
    monkeypatch, question, sources, reason
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1), _step(2)])
    result, refusal = await _add(
        name="Rapport",
        kind="compose",
        values={"input_bindings": {"question": question, "source_refs": sources}},
    )
    assert result.isError
    assert "Step 3" in refusal["message"] and reason in refusal["message"]
    assert "{{ step_N.output.text }}" in refusal["message"]
    assert "Omit the corresponding source_refs" in refusal["message"]
    assert "repeating it there only if requested" in refusal["message"]
    assert "Tillsyn" not in str(refusal) and "Plats" not in str(refusal)
    save.assert_not_awaited()


@pytest.mark.parametrize(
    "bindings",
    [
        {"question": _COMPOSE_QUESTION},
        {"question": _COMPOSE_QUESTION + "\nBilaga: {{ step_1.output.text }}"},
        {"source_refs": _COMPOSE_SOURCES},
        {"question": "{{ step_1.output.text }}", "source_refs": _COMPOSE_SOURCES[1:]},
        {"question": "{{ föregående_steg }}", "source_refs": _COMPOSE_SOURCES[:1]},
        {
            "question": '{"example":"{Plats}"}\nBehåll {Plats}\n{Annat}\n{{step_2.output.text}}',
            "source_refs": [{**_COMPOSE_SOURCES[0], "label": "Plats"}],
        },
        {
            "question": "{{ step_1.output.structured.items }}",
            "source_refs": [
                {
                    "step_ref": "step_1",
                    "output": "structured",
                    "field_path": "items",
                    "item_template": "{name}",
                }
            ],
        },
    ],
)
async def test_compose_preserves_distinct_sections_and_literal_text(
    monkeypatch, bindings
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1), _step(2)])
    result, page = await _add(
        name="Rapport", kind="compose", values={"input_bindings": bindings}
    )
    assert result.isError is not True, page
    assert save.await_args.args[2].new_steps[0].configuration.input_bindings == bindings


@pytest.mark.parametrize("tool", ["update_step", "update_steps"])
async def test_compose_checks_new_reads_in_a_saved_step_before_any_write(
    monkeypatch, tool
):
    save = _changing_chat(monkeypatch, before="", after="")
    step = flow_authoring_operations.get_flow.return_value.steps[0]
    step.model_dump.return_value = {"output_mode": "compose_text"}
    edit = {
        "step_id": str(step.id),
        "changes": {
            "input_bindings": {
                "question": "{{step_1.output.text}}",
                "source_refs": [{"step_ref": "step_01", "output": "text"}],
            }
        },
    }
    arguments = (
        edit
        if tool == "update_step"
        else {"edits": [edit], "settings": {"name": "New"}}
    )
    refused, text = await _through_the_server(tool, expected_revision=4, **arguments)
    assert refused and "Step 2" in text and "appear twice" in text
    save.assert_not_awaited()


async def test_existing_compose_reads_survive_inspection_and_a_rename(monkeypatch):
    from eneo.flows.enums import FlowOutputMode

    bindings = {
        "question": "{{ step_1.output.text }}",
        "source_refs": _COMPOSE_SOURCES[:1],
    }
    public = _reading_chat(monkeypatch)
    public.steps[1].output_mode = FlowOutputMode.COMPOSE_TEXT
    public.steps[1].input_bindings = bindings
    _, content = await _read(section="steps", steps=[2])
    assert content["steps"][0]["input_bindings"] == bindings

    save = _changing_chat(monkeypatch, before="", after="")
    step = flow_authoring_operations.get_flow.return_value.steps[0]
    saved = {"output_mode": "compose_text", "input_bindings": bindings}
    step.model_dump.return_value = saved
    result = await flows.update_step(
        MagicMock(),
        expected_revision=4,
        step_id=step.id,
        changes={**saved, "user_description": "Rapport"},
    )
    assert not result.isError, result.content[0].text
    save.assert_awaited_once()


async def test_add_step_preserves_a_nullable_list_and_upload_limit_together(
    monkeypatch,
):
    save = _adding_chat(monkeypatch, [])
    schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"owner": {"type": ["string", "null"]}},
            "required": ["owner"],
            "additionalProperties": False,
        },
    }
    result, page = await _add(
        name="Beslut",
        kind="structured",
        values={
            "instruction": "Läs besluten.",
            "output_contract": schema,
            "upload": {"input_format": "document", "max_files": 2},
            "review": {"mode": "edit"},
        },
    )
    assert result.isError is not True, page
    save.assert_awaited_once()
    (step,) = save.await_args.args[2].new_steps
    assert step.configuration.output_contract == schema
    assert step.configuration.input_config["runtime_input"]["max_files"] == 2
    receipt = json.loads(page["content"])["step"]
    assert receipt["output_contract"] == schema
    assert receipt["configured_max_files"] == 2
    assert receipt["review"] is True


async def test_add_step_saves_a_later_compose_step_with_its_document_upload(
    monkeypatch,
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])
    upload = {
        "enabled": True,
        "required": True,
        "input_format": "document",
        "max_files": 2,
    }
    bindings = {"question": "{{ step_input.document_text }}"}
    result, page = await _add(
        name="Läs bilagorna",
        kind="compose",
        values={"upload": upload, "input_bindings": bindings},
    )

    assert result.isError is not True, page
    save.assert_awaited_once()
    (added,) = save.await_args.args[2].new_steps
    assert added.configuration.input_type == "text"
    assert added.configuration.input_config == {"runtime_input": upload}
    assert added.configuration.input_bindings == bindings
    receipt = json.loads(page["content"])["step"]
    assert receipt["step_order"] == 2
    assert receipt["configured_max_files"] == 2


async def test_a_step_is_added_by_its_kind_in_one_revision_at_its_place(monkeypatch):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    first = _step(1)
    save = _adding_chat(monkeypatch, [first, _step(2)])

    result, page = await _add(
        name="Fakta",
        kind="structured",
        position=1,
        values={
            "instruction": "Ta fram beslutet.",
            "example": '{"beslut": "Bifall"}',
        },
    )

    assert result.isError is not True, page
    save.assert_awaited_once()
    update = save.await_args.args[2]
    # Saved against the revision the chat read.
    assert update.expected_revision == 4
    assert update.assistants == []
    (new_step,) = update.new_steps
    assert new_step.assistant.prompt.text == "Ta fram beslutet."
    content = json.loads(page["content"])
    assert content["saved"] is True
    assert content["step_id"] == str(_ADDED_ID)
    assert content["step"]["step_order"] == 1
    assert content["step"]["input_source"] == "flow_input"
    assert content["step"]["output_type"] == "json"
    assert content["step"]["output_fields"] == ["beslut"]
    assert content["step"]["review"] is False
    # The old first step now reads the new one; the answer says so.
    assert content["hand_over"] == [
        {
            "step_id": str(first.id),
            "step_order": 2,
            "name": "Step 1",
            "changes": {"input_source": "previous_step"},
        }
    ]
    assert page["draft_revision"] == 5
    assert "publish_blockers" in page


@pytest.mark.parametrize(
    ("kind", "values", "prompt"),
    [
        ("ai", {"instruction": "Sammanfatta."}, "Sammanfatta."),
        (
            "send_http",
            {"url": "https://example.org/hook", "instruction": "Lämna det vidare."},
            "Lämna det vidare.",
        ),
        ("compose", {"input_bindings": {"question": "{{ step_1.output.text }}"}}, None),
    ],
)
async def test_an_added_step_gets_the_instruction_as_its_prompt(
    monkeypatch, kind, values, prompt
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])

    result, page = await _add(name="Nytt", kind=kind, values=values)

    assert result.isError is not True, page
    (new_step,) = save.await_args.args[2].new_steps
    assistant = new_step.assistant
    given = assistant.prompt if assistant is not None else None
    assert (given.text if given is not None else None) == prompt


@pytest.mark.parametrize("limit", [None, 4096], ids=["default limit", "small limit"])
@pytest.mark.parametrize(
    ("fields", "described"),
    [(400, "Step 1"), (1, "Brev " * 1000), (400, '"' * 5000)],
    ids=["many fields", "a long name before it", "both"],
)
async def test_an_addition_answers_whole_in_one_page(
    monkeypatch, fields, described, limit
):
    from eneo.internal_mcp import foundation
    from tests.unit.flows.application.test_flow_step_kinds import _step

    if limit is not None:
        settings = foundation.get_settings().model_copy(
            update={"mcp_tool_output_max_chars": limit}
        )
        monkeypatch.setattr(foundation, "get_settings", lambda: settings)
        assert flows._page_size() == 512
    first = _step(1, user_description=described)
    save = _adding_chat(monkeypatch, [first])
    example = {f"falt_med_ett_langt_namn_{number:03}": "x" for number in range(fields)}

    result, page = await _add(
        name="Fakta",
        kind="structured",
        position=1,
        values={"instruction": "Ta fram fälten.", "example": example},
    )

    assert result.isError is not True, page
    save.assert_awaited_once()
    # A change cannot be read on from an offset: its answer is one whole page.
    assert len(result.content[0].text) <= flows.default_page_cap()
    assert page["next_offset"] is None
    assert page["draft_revision"] == 5
    content = json.loads(page["content"])
    assert content["saved"] is True
    assert content["step_id"] == str(_ADDED_ID)
    assert result.structuredContent["order_change"] == {"before": None, "after": 1}
    assert "order_change" not in content
    # What was handed over is whole; only the name shown with it is cut.
    (handed,) = content["hand_over"]
    assert (handed["step_id"], handed["step_order"]) == (str(first.id), 2)
    assert handed["changes"] == {"input_source": "previous_step"}
    if limit is not None:
        # What is only shown gives way to a small page; read_flow has it.
        assert page["total_chars"] <= 512
        assert 'read_flow section="steps" steps=[1]' in content["in_full"]
        if '"' in described:
            # Neither the name, too long once escaped, nor the step in short.
            assert "name" not in handed and "step" not in content
        else:
            assert described.startswith(handed["name"].removesuffix("…"))
            assert content["step"]["step_order"] == 1
        return
    assert len(handed["name"]) <= 81
    assert described.startswith(handed["name"].removesuffix("…"))
    step = content["step"]
    assert (step["step_order"], step["output_type"]) == (1, "json")
    if fields == 1:
        assert step["output_fields"] == list(example)
        assert "in_full" not in content
    else:
        # The step in short; read_flow gives its details.
        assert "output_fields" not in step
        assert 'read_flow section="steps" steps=[1]' in content["in_full"]


async def test_an_addition_is_saved_only_when_its_answer_fits_the_output_limit(
    monkeypatch,
):
    from eneo.internal_mcp import foundation
    from tests.unit.flows.application.test_flow_step_kinds import _step

    async def add_under(limit):
        settings = foundation.get_settings().model_copy(
            update={"mcp_tool_output_max_chars": limit}
        )
        monkeypatch.setattr(foundation, "get_settings", lambda: settings)
        # A Word step before a first step that reads JSON and whose name is
        # all quotes: the hand-over changes what that step reads and as what.
        first = _step(1, input_type="json", user_description='"' * 200)
        save = _adding_chat(monkeypatch, [first])
        result, page = await _add(name="Beslut", kind="template", position=1)
        return save, result, page

    save, result, page = await add_under(2048)

    # Refused before anything is saved, naming the setting and what it needs.
    assert result.isError is True, page
    save.assert_not_awaited()
    assert "MCP_TOOL_OUTPUT_MAX_CHARS must be at least" in page["message"]
    (least,) = map(int, re.findall(r"at least (\d+)", page["message"]))
    for limit in (1, 255, least - 1):
        save, result, page = await add_under(limit)
        assert result.isError is True, limit
        save.assert_not_awaited()
    # From the limit it names, the answer is whole: a change is not read on.
    for limit in (least, least + 1, 4096):
        save, result, page = await add_under(limit)
        assert result.isError is not True, (limit, page)
        save.assert_awaited_once()
        assert page["next_offset"] is None, limit
        content = json.loads(page["content"])
        assert content["saved"] is True
        assert content["step_id"] == str(_ADDED_ID)
        (handed,) = content["hand_over"]
        assert handed["step_order"] == 2
        assert handed["changes"] == {
            "input_source": "previous_step",
            "input_type": "text",
        }


async def test_a_step_is_added_together_with_the_run_form_field_it_reads(
    monkeypatch,
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    kept = {"transcription_enabled": True, "transcription_language": "sv"}
    transcribing = _step(
        1,
        input_type="audio",
        output_mode="transcribe_only",
        input_config={
            "runtime_input": {
                "enabled": True,
                "required": True,
                "input_format": "audio",
            }
        },
    )
    save = _adding_chat(monkeypatch, [transcribing], metadata_json={"wizard": kept})

    result, page = await _add(
        name="Granska transkript",
        kind="speakers",
        values={"participants_field": "deltagare"},
        settings={"metadata_json": {"form_schema": _PARTICIPANTS_FORM}},
    )

    assert result.isError is not True, page
    # One revision holds the step and the field; the saved settings are kept.
    save.assert_awaited_once()
    update = save.await_args.args[2]
    assert update.definition.metadata_json == {
        "wizard": kept,
        "form_schema": _PARTICIPANTS_FORM,
    }
    (step,) = update.new_steps
    assert step.name == "Granska transkript"
    assert step.configuration.output_config == {
        "speaker_mapping": {
            "participants_field": "deltagare",
            "speaker_count_field": None,
            "infer_names": False,
        }
    }
    assert json.loads(page["content"])["step"]["review"] is True


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"settings": {"steps": []}, "values": {"instruction": "Läs."}},
            "can be changed in settings",
        ),
        ({"values": {"url": "https://example.org/"}}, "It does not use url"),
        ({"values": {}}, "It needs instruction"),
        (
            {
                "kind": "structured",
                "values": {"instruction": "Ta fram.", "example": "inte json"},
            },
            "The example is not valid JSON.",
        ),
        (
            {
                "kind": "structured",
                "values": {"instruction": "Ta fram.", "example": "[1, 2]"},
            },
            "The example must be a JSON object",
        ),
    ],
)
async def test_a_step_that_cannot_be_added_as_asked_is_refused_unsaved(
    monkeypatch, arguments, message
):
    save = _adding_chat(monkeypatch, [])

    result, page = await _add(**{"name": "Sammanfatta", "kind": "ai", **arguments})

    assert result.isError is True
    assert message in page["message"]
    save.assert_not_awaited()


async def test_a_credential_sent_with_a_new_step_is_refused_unsaved(monkeypatch):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])

    result, page = await _add(
        name="Skicka",
        kind="send_http",
        values={
            "url": "https://example.org/hook",
            "http": {"auth": {"mode": "bearer_token", "token": "hemligt"}},
        },
    )

    assert result.isError is True
    assert "A credential never passes the chat" in page["message"]
    assert "hemligt" not in result.content[0].text
    save.assert_not_awaited()


async def test_add_step_offers_kinds_and_closed_values_in_its_schema():
    from eneo.flows.domain.step_kinds import STEP_KIND_DESCRIPTIONS, FlowStepKind

    (tool,) = [tool for tool in await flows.mcp.list_tools() if tool.name == "add_step"]
    schema = tool.inputSchema
    kinds = schema["properties"]["kind"]["enum"]
    # The step that sends the run's result is the editor's, not the chat's.
    assert "send_run_result" not in kinds
    assert kinds == [
        kind.value for kind in FlowStepKind if kind is not FlowStepKind.SEND_RUN_RESULT
    ]
    (values, _null) = schema["properties"]["values"]["anyOf"]
    assert values["additionalProperties"] is False
    assert "instruction" in values["properties"]
    assert "exactly one of example, output_contract" in (tool.description or "")
    contract = values["properties"]["output_contract"]["description"]
    assert "root type as object or array, never null" in contract
    assert "each nullable field, even a required field" in contract
    # Its parts are inline, so the shape reads without references.
    upload = values["properties"]["upload"]["anyOf"][0]
    # An upload is given in the words its saved configuration has.
    assert set(upload["properties"]) == {
        "input_format",
        "required",
        "enabled",
        "max_files",
    }
    assert upload["properties"]["input_format"]["enum"] == ["document", "file"]
    assert upload["properties"]["enabled"]["const"] is True
    assert upload["required"] == ["input_format"]
    # Long material is given as it is saved.
    long_material = values["properties"]["long_material"]["anyOf"][0]
    assert long_material["properties"]["mode"]["enum"] == ["digest"]
    assert "$ref" not in json.dumps(values)
    assert "runtime_input" not in (tool.description or "")
    assert "configuration" not in schema["properties"]
    assert "assistant_changes" not in schema["properties"]
    assert schema["additionalProperties"] is False
    description = " ".join((tool.description or "").split())
    for kind, text in STEP_KIND_DESCRIPTIONS.items():
        if kind is FlowStepKind.SEND_RUN_RESULT:
            assert "send_run_result" not in description
            assert text not in description
        else:
            assert f"{kind.value} ({text})" in description


async def test_the_chat_cannot_add_a_run_result_sender(monkeypatch):
    save = _adding_chat(monkeypatch, [])

    refused, text = await _through_the_server(
        "add_step",
        expected_revision=4,
        name="Skicka",
        kind="send_run_result",
        values={"url": "https://example.org/"},
    )

    assert refused, text
    assert "kind" in text
    save.assert_not_awaited()


async def test_a_value_no_kind_has_is_refused_without_its_value(monkeypatch):
    save = _adding_chat(monkeypatch, [])

    result, page = await _add(
        name="Sammanfatta",
        kind="ai",
        values={"instruction": "Läs.", "api_token": "hemligt"},
    )

    assert result.isError is True
    assert "It names api_token, which is not a field here" in page["message"]
    assert (
        "A ai step takes instruction, input_bindings, review, upload"
        in (page["message"])
    )
    assert "hemligt" not in result.content[0].text
    save.assert_not_awaited()


async def test_a_value_of_the_wrong_type_is_refused_with_its_field_and_what_it_takes(
    monkeypatch,
):
    save = _adding_chat(monkeypatch, [])

    result, page = await _add(
        name="Läs bilaga",
        kind="ai",
        values={"instruction": "Läs.", "upload": {"input_format": "MARKOR-5"}},
    )

    assert result.isError is True
    assert page["code"] == "flow_step_kind_values_invalid"
    assert (
        "A ai step takes instruction, input_bindings, review, upload"
        in (page["message"])
    )
    # Where it was wrong and what that value takes, never what was sent.
    (error,) = page["errors"]
    assert error["loc"] == ["upload", "input_format"]
    assert error["type"] == "literal_error"
    assert "'document' or 'file'" in error["msg"]
    assert "MARKOR-5" not in result.content[0].text
    save.assert_not_awaited()


async def test_the_upload_a_saved_step_shows_is_the_upload_a_new_step_takes(
    monkeypatch,
):
    save = _adding_chat(monkeypatch, [])

    # The words of input_config.runtime_input, as the model reads them.
    result, page = await _add(
        name="Läs bilaga",
        kind="ai",
        values={
            "instruction": "Läs.",
            "upload": {"enabled": True, "required": True, "input_format": "document"},
        },
    )

    assert result.isError is not True, page
    (new_step,) = save.await_args.args[2].new_steps
    assert new_step.configuration.input_type == "document"
    assert new_step.configuration.input_config == {
        "runtime_input": {
            "enabled": True,
            "required": True,
            "input_format": "document",
        }
    }


@pytest.mark.parametrize(
    ("upload", "told"),
    [
        (
            {"input_format": "document", "enabled": False},
            {
                "loc": ["upload", "enabled"],
                "msg": "leave upload out for a step without an upload",
            },
        ),
        # The format has one name: the one the saved configuration has.
        (
            {"format": "document"},
            {"loc": ["upload", "input_format"], "msg": "Field required"},
        ),
    ],
    ids=["turned off", "another name"],
)
async def test_an_upload_of_another_shape_is_refused_unsaved_with_what_it_takes(
    monkeypatch, upload, told
):
    save = _adding_chat(monkeypatch, [])

    result, page = await _add(
        name="Läs bilaga", kind="ai", values={"instruction": "Läs.", "upload": upload}
    )

    assert result.isError is True
    assert page["code"] == "flow_step_kind_values_invalid"
    assert [
        error
        for error in page["errors"]
        if error["loc"] == told["loc"] and told["msg"] in error["msg"]
    ], page["errors"]
    save.assert_not_awaited()


@pytest.mark.parametrize(
    "review", [{}, True, {"enabled": True}], ids=["empty", "true", "enabled"]
)
async def test_a_step_added_with_a_review_without_a_mode_gets_the_default_review(
    monkeypatch, review
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])

    result, page = await _add(
        name="Sammanfatta",
        kind="ai",
        values={"instruction": "Sammanfatta.", "review": review},
    )

    assert result.isError is not True, page
    (new_step,) = save.await_args.args[2].new_steps
    assert new_step.configuration.review_policy.mode == "edit"
    assert json.loads(page["content"])["step"]["review"] is True


async def test_a_review_given_as_text_is_refused_unsaved_with_the_shape_it_takes(
    monkeypatch,
):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])

    result, page = await _add(
        name="Sammanfatta",
        kind="ai",
        values={"instruction": "Sammanfatta.", "review": "MARKOR-7"},
    )

    assert result.isError is True
    assert page["code"] == "flow_step_kind_values_invalid"
    # Where it was wrong and the shape it takes, never what was sent.
    (error,) = page["errors"]
    assert error["loc"] == ["review"]
    assert '{"mode": "edit"}' in error["msg"]
    assert "MARKOR-7" not in result.content[0].text
    save.assert_not_awaited()


async def _through_the_server(tool_name, /, **arguments):
    """The text a tool call answers with when the tool server takes it: the
    server checks the arguments before the tool runs."""
    from mcp.server.fastmcp.exceptions import ToolError

    tool = flows.mcp._tool_manager.get_tool(tool_name)
    try:
        result = await tool.run(arguments, context=MagicMock())
    except ToolError as error:
        return True, str(error)
    return bool(result.isError), result.content[0].text


@pytest.mark.parametrize(
    "argument",
    ["review", "upload", "configuration", "assistant_changes"],
)
async def test_an_argument_add_step_does_not_have_is_refused_unsaved(
    monkeypatch, argument
):
    save = _adding_chat(monkeypatch, [])

    refused, text = await _through_the_server(
        "add_step",
        expected_revision=4,
        name="Sammanfatta",
        kind="ai",
        values={"instruction": "Läs."},
        **{argument: {"mode": "MARKOR-1"}},
    )

    assert refused, text
    assert argument in text
    assert "MARKOR-1" not in text
    save.assert_not_awaited()


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        (
            "add_step",
            {"name": "Sammanfatta", "kind": "ai", "values": ["MARKOR-2"]},
        ),
        ("add_step", {"name": "Sammanfatta", "kind": "MARKOR-2"}),
        ("update_steps", {"edits": ["MARKOR-2"]}),
        ("update_steps", {"edits": [{"step_id": "MARKOR-2"}]}),
    ],
)
async def test_a_wrongly_shaped_argument_is_refused_without_its_value(
    monkeypatch, name, arguments
):
    save = _adding_chat(monkeypatch, [])

    refused, text = await _through_the_server(name, expected_revision=4, **arguments)

    assert refused, text
    assert "MARKOR-2" not in text
    save.assert_not_awaited()


async def test_a_well_formed_call_goes_through_the_servers_check(monkeypatch):
    save = _adding_chat(monkeypatch, [])

    refused, text = await _through_the_server(
        "add_step",
        expected_revision=4,
        name="Sammanfatta",
        kind="ai",
        values={"instruction": "Läs."},
    )

    assert not refused, text
    assert json.loads(json.loads(text)["content"])["saved"] is True
    save.assert_awaited_once()


async def test_a_tool_that_is_not_closed_still_runs_through_the_servers_check(
    monkeypatch,
):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    refused, text = await _through_the_server(
        "update_steps",
        expected_revision=4,
        edits=[
            {"step_id": str(_DRAFT_IDS[1]), "changes": {"user_description": "Steg 2"}}
        ],
    )

    assert not refused, text
    save.assert_awaited_once()


async def test_update_step_changes_the_assistant_alone(monkeypatch):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta kort.")

    # The server checks the arguments before the tool runs: a call that only
    # gives the step a new instruction names no step fields.
    refused, text = await _through_the_server(
        "update_step",
        expected_revision=4,
        step_id=str(_DRAFT_IDS[1]),
        assistant_changes={"prompt": {"text": "Sammanfatta kort."}},
    )

    assert not refused, text
    save.assert_awaited_once()
    request = save.await_args.args[2]
    assert request.expected_revision == 4
    assert request.step_edits == []
    assert [(a.assistant_id, a.step_id) for a in request.assistants] == [
        (_DRAFT_IDS[3], _DRAFT_IDS[1])
    ]
    assert json.loads(json.loads(text)["content"])["changes"] == [
        {"field": "assistant.prompt"}
    ]
    assert "Sammanfatta kort." not in text


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"changes": {}},
        {"changes": None},
        {"assistant_changes": {}},
        {"changes": {}, "assistant_changes": {}},
    ],
    ids=str,
)
async def test_update_step_refuses_a_call_that_changes_nothing(monkeypatch, arguments):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    refused, text = await _through_the_server(
        "update_step", expected_revision=4, step_id=str(_DRAFT_IDS[1]), **arguments
    )

    # As an edit of update_steps that names neither part.
    assert refused, text
    assert f"The edit of step {_DRAFT_IDS[1]} changes nothing." in text
    save.assert_not_awaited()


@pytest.mark.parametrize("tool", ["update_step", "update_steps"])
async def test_an_empty_assistant_change_beside_a_step_change_leaves_the_assistant(
    monkeypatch, tool
):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")
    edit = {"changes": {"user_description": "Steg 2"}, "assistant_changes": {}}
    arguments = (
        {"step_id": str(_DRAFT_IDS[1]), **edit}
        if tool == "update_step"
        else {"edits": [{"step_id": str(_DRAFT_IDS[1]), **edit}]}
    )

    refused, text = await _through_the_server(tool, expected_revision=4, **arguments)

    # A shared assistant would otherwise get the step its own copy.
    assert not refused, text
    save.assert_awaited_once()
    request = save.await_args.args[2]
    assert [step_edit.step_id for step_edit in request.step_edits] == [_DRAFT_IDS[1]]
    assert request.assistants == []


@pytest.mark.parametrize("tool", ["update_step", "update_steps"])
async def test_a_misplaced_assistant_change_explains_how_to_retry_the_whole_edit(
    monkeypatch, tool
):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")
    edit = {
        "step_id": str(_DRAFT_IDS[1]),
        "changes": {
            "input_bindings": flows.INPUT_BINDINGS_EXAMPLES["text"],
            "assistant_changes": {"prompt": {"text": "MARKOR-X"}},
        },
    }
    arguments = edit if tool == "update_step" else {"edits": [edit]}

    refused, text = await _through_the_server(tool, expected_revision=4, **arguments)

    assert refused, text
    assert "assistant_changes" in text and "beside changes" in text
    assert "MARKOR-X" not in text
    save.assert_not_awaited()


@pytest.mark.parametrize("tool", ["update_step", "update_steps"])
async def test_review_on_a_saved_step_points_to_the_policy_without_saving(
    monkeypatch, tool
):
    save = _changing_chat(monkeypatch, before="Läs.", after="Läs.")
    edit = {
        "step_id": str(_DRAFT_IDS[1]),
        "changes": {"review": {"mode": "private-value"}},
    }
    arguments = edit if tool == "update_step" else {"edits": [edit]}

    refused, text = await _through_the_server(tool, expected_revision=4, **arguments)

    assert refused, text
    assert "Step 2" in text and "changes.review_policy" in text
    assert "private-value" not in text
    save.assert_not_awaited()


async def test_update_step_refuses_an_argument_it_does_not_have_unsaved(monkeypatch):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    refused, text = await _through_the_server(
        "update_step",
        expected_revision=4,
        step_id=str(_DRAFT_IDS[1]),
        step_changes={"review_policy": {"mode": "MARKOR-4"}},
        assistant_changes={"prompt": {"text": "Sammanfatta kort."}},
    )

    # Saving the assistant part alone would drop the step part unseen.
    assert refused, text
    assert "step_changes" in text
    assert "MARKOR-4" not in text
    save.assert_not_awaited()
    (tool,) = [t for t in await flows.mcp.list_tools() if t.name == "update_step"]
    assert tool.inputSchema["additionalProperties"] is False


async def test_an_unknown_key_in_http_is_refused_without_its_value(monkeypatch):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])

    refused, text = await _through_the_server(
        "add_step",
        expected_revision=4,
        name="Skicka",
        kind="send_http",
        values={"url": "https://example.org/hook", "http": {"losenord": "MARKOR-3"}},
    )

    assert refused, text
    assert "losenord" in text
    assert "MARKOR-3" not in text
    save.assert_not_awaited()


async def test_a_url_inside_http_is_refused_unsaved(monkeypatch):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)])

    result, page = await _add(
        name="Hämta",
        kind="fetch_http",
        values={
            "url": "https://example.org/a",
            "http": {"url": "https://example.org/MARKOR-4"},
        },
    )

    assert result.isError is True
    assert "url" in page["message"]
    assert "MARKOR-4" not in result.content[0].text
    save.assert_not_awaited()


def test_every_draft_changing_tool_reports_introduced_suggestions():
    import inspect

    changing = {
        name
        for name, tool in vars(flows).items()
        if inspect.iscoroutinefunction(tool)
        and "changes_draft=True" in inspect.getsource(tool)
    }

    assert changing == {
        "update_flow_settings",
        "update_step",
        "update_steps",
        "contract_from_example",
        "add_step",
        "move_step",
        "remove_step",
        "apply_flow_suggestions",
    }


async def test_a_large_contract_reports_its_limits_without_another_save(monkeypatch):
    save = _changing_chat(monkeypatch, before="Read.", after="Read.")
    example = {f'Fält "{n}"': "Private example" for n in range(497)}
    example.update({"a.b": [], "tom": None, "blandad": [1, "två"]})
    result = await flows.contract_from_example(
        MagicMock(), 4, _DRAFT_IDS[1], json.dumps(example, ensure_ascii=False)
    )
    save.assert_awaited_once()
    assert not result.isError
    page = _compact_page(result.content[0].text)
    assert page["next_offset"] is None
    assert page["draft_revision"] == 5
    receipt = json.loads(page["content"])
    assert receipt["saved"] and receipt["step_id"] == str(_DRAFT_IDS[1])
    assert receipt["notes"] == ["empty_list", "mixed_list", "null_value"]
    assert receipt["field_count"] == 500
    assert receipt["not_variable_count"] == 1
    assert receipt["not_word_count"] == 3
    assert receipt["not_variable"] == ["a.b"]
    assert receipt["not_word"] == ["a.b", "tom", "blandad"]
    assert receipt["changes_complete"] is False
    assert 'read_flow section="steps" steps=[2]' in receipt["in_full"]
    assert "Private example" not in page["content"]


async def test_long_unusable_names_cannot_crowd_out_the_contract_notes(monkeypatch):
    save = _changing_chat(monkeypatch, before="Read.", after="Read.")
    result = await flows.contract_from_example(
        MagicMock(), 4, _DRAFT_IDS[1], json.dumps({"a.b": 1, "x" * 5000: None})
    )
    save.assert_awaited_once()
    assert not result.isError
    page = _compact_page(result.content[0].text)
    assert page["next_offset"] is None
    receipt = json.loads(page["content"])
    assert receipt["changes_complete"] is False
    assert receipt["notes"] == ["null_value"]
    assert receipt["not_variable_count"] == 1 and receipt["not_word_count"] == 2
    assert receipt["not_variable"] == ["a.b"]
    assert "not_word" not in receipt


@pytest.mark.parametrize("position", [1, 2, None], ids=["move", "no-op", "remove"])
async def test_order_preview_keeps_only_saved_positions_in_history(
    monkeypatch, position
):
    from eneo.questions.question import ToolCallInfo

    save = _changing_chat(monkeypatch, before="Read.", after="Read.")
    first, target = _draft("Read.")[0].steps
    flow_authoring_operations.get_flow.return_value.steps = [first, target]
    steps = [first]
    if position is not None:
        steps.insert(position - 1, target)
    save.return_value.steps = [
        step.model_copy(update={"step_order": n}) for n, step in enumerate(steps, 1)
    ]
    if position is None:
        result = await flows.remove_step(MagicMock(), 4, target.id)
    else:
        result = await flows.move_step(MagicMock(), 4, target.id, position)

    assert not result.isError
    page = _compact_page(result.content[0].text)
    assert "order_change" not in json.loads(page["content"])
    call = ToolCallInfo(
        server_name="flows",
        tool_name="remove_step" if position is None else "move_step",
        is_internal=True,
        structured_content=result.structuredContent,
    )
    restored = ToolCallInfo.model_validate(call.storage_record())
    expected = {"flow_id": page["flow_id"], "draft_revision": 5}
    if position != 2:
        expected["order_change"] = {"before": 2, "after": position}
    assert restored.structured_content == expected


@pytest.mark.parametrize("remove", [False, True])
async def test_a_long_order_confirms_the_target_without_another_save(
    monkeypatch, remove
):
    save = _changing_chat(monkeypatch, before="Read.", after="Read.")
    ids = [uuid4() for _ in range(256)]
    target = ids.pop()
    flow_authoring_operations.get_flow.return_value.steps = [
        SimpleNamespace(id=key, step_order=n) for n, key in enumerate([*ids, target], 1)
    ]
    if not remove:
        ids.insert(1, target)
    save.return_value.steps = [
        SimpleNamespace(id=key, step_order=n) for n, key in enumerate(ids, 1)
    ]
    result = (
        await flows.remove_step(MagicMock(), 4, target)
        if remove
        else await flows.move_step(MagicMock(), 4, target, 2)
    )
    save.assert_awaited_once()
    assert [item.step_id for item in save.await_args.args[2].step_order] == ids
    assert not result.isError
    page = _compact_page(result.content[0].text)
    assert page["next_offset"] is None
    assert page["draft_revision"] == 5
    receipt = json.loads(page["content"])
    assert receipt["saved"] and receipt["step_id"] == str(target)
    assert result.structuredContent["order_change"] == {
        "before": 256,
        "after": None if remove else 2,
    }
    assert "changes_complete" not in result.structuredContent
    assert receipt["step_count"] == len(ids)
    assert receipt["changes_complete"] is False
    if remove:
        assert receipt["removed"] is True
    else:
        assert receipt["step_order"] == 2


async def test_an_example_gives_the_step_its_contract_and_is_not_kept(monkeypatch):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    result = await flows.contract_from_example(
        MagicMock(),
        expected_revision=4,
        step_id=_DRAFT_IDS[1],
        example=(
            '{"beslut": "Bifall", "belopp": 4500, "a.b": [], "n": null,'
            ' "sak": {"nr": "1"}, "c.d": "x"}'
        ),
    )

    assert result.isError is not True
    page = json.loads(result.content[0].text)
    body = json.loads(page["content"])
    assert body["saved"] is True
    # word: whether a Word field may read the field (publish's rule): a list,
    # an object and a field that may be null cannot be.
    assert body["fields"] == [
        {"name": "beslut", "type": "string", "variable": True, "word": True},
        {"name": "belopp", "type": "number", "variable": True, "word": True},
        {"name": "a.b", "type": "array", "variable": False, "word": False},
        {"name": "n", "type": ["string", "null"], "variable": True, "word": False},
        {"name": "sak", "type": "object", "variable": True, "word": False},
        {"name": "c.d", "type": "string", "variable": False, "word": False},
    ]
    assert body["notes"] == ["empty_list", "null_value"]
    request = save.await_args.args[2]
    (edit,) = request.step_edits
    assert edit.changes.output_type == "json"
    assert edit.changes.output_contract["required"] == [
        "beslut",
        "belopp",
        "a.b",
        "n",
        "sak",
        "c.d",
    ]
    # The contract carries the fields' types, never the example's values.
    assert "Bifall" not in json.dumps(request.model_dump(mode="json"))
    # word says what publish accepts as a Word field's read of the field.
    for field in body["fields"]:
        assert (
            _word_field_publishes(edit.changes.output_contract, field["name"])
            is field["word"]
        ), field


def _word_field_publishes(contract, name):
    from eneo.flows.flow_validators import publish_step_refusals
    from tests.unit.flows.application.test_flow_suggestion_service import _step

    steps = [
        _step(1, output_type="json", output_contract=contract),
        _step(
            2,
            output_mode="template_fill",
            output_type="docx",
            output_config={
                "template_asset_id": str(uuid4()),
                "placeholders": ["falt"],
                "bindings": {"falt": "{{ step_1.output.structured." + name + " }}"},
            },
        ),
    ]
    return not publish_step_refusals(
        steps, metadata_json=None, prompt_templates={1: "Ta fram fakta.", 2: ""}
    )


async def test_an_example_that_gives_no_contract_is_refused_without_saving(monkeypatch):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    result = await flows.contract_from_example(
        MagicMock(), expected_revision=4, step_id=_DRAFT_IDS[1], example="[1]"
    )

    assert result.isError is True
    assert "JSON object" in result.content[0].text
    save.assert_not_awaited()


async def test_read_run_summarises_a_run_from_its_audited_reads(monkeypatch):
    from eneo.flows.api import flow_run_lifecycle_router, flow_run_steps_router

    container, flow = _runtime_chat(monkeypatch)
    version = AsyncMock(side_effect=lambda **_: (flow.draft_revision, None))
    container.flow_repo.return_value.definition_version = version
    current = SimpleNamespace(id=uuid4(), step_order=1, user_description="Sammanfatta")
    flow.steps = [current]
    run_id = uuid4()
    detail = SimpleNamespace(
        id=run_id,
        status="completed",
        flow_version=2,
        purpose="production",
        started_at=None,
        finished_at=None,
        token_usage=None,
        error=None,
        result=None,
    )
    step = SimpleNamespace(
        step_id=uuid4(),
        step_order=1,
        status="completed",
        current_attempt_no=1,
        started_at=None,
        finished_at=None,
        num_tokens_input=5,
        num_tokens_output=7,
        effective_prompt_truncated=False,
        long_material=None,
        diagnostics=[],
        error_code=None,
        error_message=None,
    )
    get_run = AsyncMock(return_value=detail)
    list_steps = AsyncMock(return_value=[step])
    graph = AsyncMock(
        return_value=SimpleNamespace(
            nodes=[
                SimpleNamespace(step_order=None, label="Start"),
                SimpleNamespace(step_order=1, label="Sammanfatta"),
            ]
        )
    )
    monkeypatch.setattr(flow_run_lifecycle_router, "get_flow_run", get_run)
    monkeypatch.setattr(flow_run_steps_router, "list_flow_run_steps", list_steps)
    monkeypatch.setattr(flow_run_steps_router, "get_flow_graph", graph)
    repo = container.flow_run_review_checkpoint_repo.return_value
    repo.list_review_checkpoints_for_run = AsyncMock(
        return_value=[
            SimpleNamespace(
                id=uuid4(),
                step_order=1,
                attempt_no=1,
                state="approved",
                review_mode="view",
            )
        ]
    )
    container.user.return_value = SimpleNamespace(tenant_id=uuid4())

    result = await flows.read_run(MagicMock(), run_id=run_id)

    assert result.isError is not True
    page = json.loads(result.content[0].text)
    summary = json.loads(page["content"])
    assert page["draft_revision"] == flow.draft_revision
    assert summary["run_id"] == str(run_id)
    assert summary["steps"] == [
        {
            "step_order": 1,
            "name": "Sammanfatta",
            "draft_step_order": None,
            "status": "completed",
            "attempts": 1,
            "duration_seconds": None,
            "tokens": {"input": 5, "output": 7},
            "prompt_truncated": False,
            "coverage": None,
            "diagnostics": [],
            "error": None,
            "review": {
                "state": "approved",
                "attempt": 1,
                "mode": "view",
                "open": False,
            },
        }
    ]
    assert summary["open_review"] is None
    assert result.structuredContent == {
        "flow_id": str(flow.id),
        "run_id": str(run_id),
        "draft_revision": flow.draft_revision,
        "missing_step_ids": [str(step.step_id)],
        "offset": 0,
        "next_offset": None,
    }
    # Every read goes through the audited router reads for this flow's run.
    for read in (get_run, list_steps, graph):
        assert read.await_args.kwargs["id"] == flow.id
        assert read.await_args.kwargs["run_id"] == run_id

    # The same name and position above could not identify the original step.
    # Moving and renaming it must preserve the link, even across pages.
    current.id = step.step_id
    current.step_order = 3
    current.user_description = "Ny rubrik"
    flow.draft_revision += 1
    moved = await flows.read_run(MagicMock(), run_id=run_id)
    assert moved.structuredContent["missing_step_ids"] == []
    row = json.loads(_compact_page(moved.content[0].text)["content"])["steps"][0]
    assert (row["name"], row["step_order"], row["draft_step_order"]) == (
        "Sammanfatta",
        1,
        3,
    )

    monkeypatch.setattr(flows, "_page_size", lambda: 200)
    start = await flows.read_run(MagicMock(), run_id)
    first = json.loads(start.content[0].text)
    assert first["next_offset"] is not None
    assert start.structuredContent["next_offset"] == first["next_offset"]
    flow.draft_revision += 1
    stale = await flows.read_run(
        MagicMock(),
        run_id,
        offset=first["next_offset"],
        continuation=first["continuation"],
    )
    assert stale.isError
    assert "stale continuation" in stale.content[0].text

    version.side_effect = None
    version.return_value = (flow.draft_revision + 1, None)
    inconsistent = await flows.read_run(MagicMock(), run_id)
    assert inconsistent.isError
    assert json.loads(inconsistent.content[0].text)["code"] == "stale_revision"


def _runtime_chat(monkeypatch):
    """A chat whose runtime tools reach the flow's run endpoints."""
    container = _transaction_container([])
    flow = SimpleNamespace(
        id=uuid4(), draft_revision=5, published_version=None, steps=[]
    )
    chat = SimpleNamespace(flow_id=flow.id, space_id=uuid4(), editing=False)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat,
        "load_authoring_chat_with_access",
        AsyncMock(return_value=(chat, SimpleNamespace(flow=flow))),
    )
    return container, flow


async def test_json_check_is_bound_to_the_chat_and_returns_only_its_scope(monkeypatch):
    from eneo.flows.api import flow_access_context
    from eneo.flows.flow_access_policy import FlowApiAction
    from eneo.flows.flow_api_error_code import FlowApiErrorCode
    from eneo.flows.flow_api_exceptions import FlowBadRequestException

    container, flow = _runtime_chat(monkeypatch)
    flow.published_version = 3
    enforce = AsyncMock()
    monkeypatch.setattr(flow_access_context, "enforce_flow_scope", enforce)
    service = container.flow_run_service()

    # The scoped read needs a transaction throughout, including after chat lookup.
    async def check_in_transaction(**kwargs):
        assert container.session().in_transaction() is True

    service.check_json = AsyncMock(side_effect=check_in_transaction)
    example = [{"private": False}]
    result = await flows.check_run_json(MagicMock(), 2, structured_input=example)
    assert not result.isError and result.structuredContent is None
    assert "Published version 2" in result.content[0].text
    assert "nested JSON references resolved. No run started." in result.content[0].text
    assert "private" not in result.content[0].text
    access = enforce.await_args
    assert access is not None
    assert access.kwargs["required_access"] == FlowApiAction.RUN
    assert access.kwargs["flow_id"] == flow.id
    service.check_json.assert_awaited_once_with(
        flow_id=flow.id,
        expected_flow_version=2,
        input_payload_json={"structured": example},
        for_run_form=True,
    )
    service.create_run.assert_not_called()

    service.check_json.side_effect = FlowBadRequestException(
        "Missing value.",
        code=FlowApiErrorCode.INPUT_REQUIRED_FIELD_MISSING,
        context={"field_name": "structured", "private": "secret"},
    )
    missing = await flows.check_run_json(MagicMock(), 3, structured_input=example)
    assert not missing.isError and "private" not in missing.content[0].text
    assert "Missing required value in structured" in missing.content[0].text
    assert 'section="published_json"' in missing.content[0].text


@pytest.mark.parametrize("with_form", [True, False])
async def test_chat_corrects_against_published_paths_in_the_run_forms_single_field(
    monkeypatch,
    with_form,
):
    from eneo.flows.api import flow_access_context
    from tests.unittests.flows.test_flow_router import _user
    from tests.unittests.flows.test_flow_run_service import (
        _flow,
        _flow_run_service,
        _input_publication,
    )

    container, chat_flow = _runtime_chat(monkeypatch)
    user = _user()
    draft = _flow(
        user,
        metadata_json={
            "form_schema": {
                "fields": [{"name": "site", "type": "text", "required": True}]
            }
        }
        if with_form
        else None,
    ).model_copy(update={"id": chat_flow.id})
    step = draft.steps[0]
    draft.steps[0] = step.model_copy(
        update={
            "input_bindings": {
                "question": "{{ indata_json.rows.0.count }} {{ flow_input.structured.unit }}"
            }
        }
    )
    versions = AsyncMock()
    versions.get.return_value = _input_publication(user, draft)
    draft.steps[0] = step.model_copy(
        update={"input_bindings": {"question": "{{ flow_input.json.items.0.count }}"}}
    )
    container.user.return_value = user
    container.flow_version_repo.return_value = versions
    repo = container.flow_repo()
    repo.get = AsyncMock(return_value=draft)
    repo.definition_version = AsyncMock(return_value=(draft.draft_revision, 1))
    container.flow_run_service.return_value = _flow_run_service(
        user=user,
        flow_repo=repo,
        flow_version_repo=versions,
        flow_run_repo=AsyncMock(),
        runtime_upload_repo=AsyncMock(),
    )
    monkeypatch.setattr(flow_access_context, "enforce_flow_scope", AsyncMock())
    monkeypatch.setattr(
        flow_authoring_operations,
        "get_flow_definition",
        AsyncMock(return_value=(draft, draft)),
    )

    _, published = await _read(section="published_json")
    assert published == {
        "published_version": 1,
        "check_references": True,
        "check_keys": ["structured"],
        "steps": [
            {
                "step_order": 1,
                "json_reads": [
                    "indata_json.rows.0.count",
                    "flow_input.structured.unit",
                ],
            }
        ],
    }

    async def check(value, extra=None):
        answer = await flows.check_run_json(
            MagicMock(),
            published["published_version"],
            json_input=extra,
            structured_input=value,
        )
        return answer.content[0].text

    rows = [{"count": 0}]
    assert "Missing required" in await check({"items": rows, "unit": "m"})
    for extra in ({"rows": rows}, {"items": rows}):
        assert "only the structured field" in await check(
            {"unit": "m", "rows": rows}, extra
        )
    assert "references resolved" in await check({"rows": rows, "unit": "m"})
    repo.get.return_value = draft.model_copy(update={"published_version": 2})
    assert "flow_run_stale_version" in await check({"rows": rows, "unit": "m"})


async def test_json_check_refuses_other_inputs_and_respects_run_access(monkeypatch):
    from eneo.flows.api import flow_access_context
    from eneo.main.exceptions import UnauthorizedException

    container, _ = _runtime_chat(monkeypatch)
    enforce = AsyncMock(side_effect=UnauthorizedException("Cannot run."))
    monkeypatch.setattr(flow_access_context, "enforce_flow_scope", enforce)
    invalid = await flows.check_run_json(MagicMock(), 3, {"private": object()})
    assert invalid.isError and "private" not in invalid.content[0].text
    enforce.assert_not_awaited()
    denied = await flows.check_run_json(MagicMock(), 3, json_input=[])
    assert denied.isError and "Cannot run." in denied.content[0].text
    container.flow_run_service.assert_not_called()


async def test_run_preserves_the_confirmed_version_if_publication_changes(monkeypatch):
    from eneo.flows.api import flow_run_lifecycle_router

    _, flow = _runtime_chat(monkeypatch)
    flow.published_version = 2
    create = AsyncMock(side_effect=BadRequestException("The publication changed."))
    monkeypatch.setattr(flow_run_lifecycle_router, "create_flow_run", create)

    result = await flows.run_flow(
        MagicMock(), expected_flow_version=1, idempotency_key="k-1", inputs={}
    )

    assert result.isError
    create.assert_awaited_once()
    assert create.await_args.kwargs["run_in"].expected_flow_version == 1


async def test_retry_run_starts_the_failed_run_again_and_names_the_new_run(monkeypatch):
    from eneo.flows.api import flow_run_retry_router

    _, flow = _runtime_chat(monkeypatch)
    source_id, new_id = uuid4(), uuid4()
    public = MagicMock()
    public.run = SimpleNamespace(id=new_id)
    public.source_run_id = source_id
    public.created = True
    public.model_dump.return_value = {
        "run": {"id": str(new_id), "status": "queued"},
        "created": True,
        "source_run_id": str(source_id),
        "first_executed_step_order": 2,
        "reused_step_orders": [1],
    }
    retry = AsyncMock(return_value=public)
    monkeypatch.setattr(flow_run_retry_router, "retry_flow_run_from_failed_step", retry)

    result = await flows.retry_run(MagicMock(), run_id=source_id, idempotency_key="k-1")

    assert result.isError is not True
    kwargs = retry.await_args.kwargs
    assert kwargs["id"] == flow.id
    assert kwargs["run_id"] == source_id
    assert kwargs["idempotency_key"] == "k-1"
    page = json.loads(result.content[0].text)
    assert json.loads(page["content"])["reused_step_orders"] == [1]
    assert result.structuredContent == {
        "flow_id": str(flow.id),
        "run_id": str(new_id),
        "source_run_id": str(source_id),
        "created": True,
    }


async def test_a_refused_retry_is_an_error_the_model_can_read(monkeypatch):
    from eneo.flows.api import flow_run_retry_router

    _runtime_chat(monkeypatch)
    monkeypatch.setattr(
        flow_run_retry_router,
        "retry_flow_run_from_failed_step",
        AsyncMock(
            side_effect=ConflictException(
                "The source run's flow version is no longer published."
            )
        ),
    )

    result = await flows.retry_run(MagicMock(), run_id=uuid4(), idempotency_key="k-2")

    assert result.isError is True
    assert "no longer published" in result.content[0].text


def test_every_tool_that_needs_edit_mode_is_withheld_while_the_chat_asks():
    import inspect

    needs_edit = {
        name
        for name, tool in vars(flows).items()
        if inspect.iscoroutinefunction(tool)
        and (
            "changes_draft=True" in inspect.getsource(tool)
            or "editing=True" in inspect.getsource(tool)
        )
    }

    assert needs_edit == flows.EDIT_MODE_TOOLS


async def _flow_server(*, editing: bool, published_version: int | None):
    return await flows.build_flows_mcp_server(
        token="t",
        tenant_id=uuid4(),
        binding=flow_authoring_chat.AuthoringChatBinding(
            flow_id=uuid4(), editing=editing, published_version=published_version
        ),
    )


@pytest.mark.parametrize(
    "purpose",
    [
        "Läs bilagor (PDF) och PDF:en.",
        "Gör ett kort internt protokollsutkast på svenska av inklistrade mötesanteckningar; "
        "lämna resultatet som text i Eneo.",
        "Granska bilagorna – t.ex. förslaget ”Fritid” och PDF:en.",
    ],
)
async def test_sketch_is_an_opt_in_read_with_a_compact_receipt(monkeypatch, purpose):
    _reading_chat(monkeypatch)
    steps = [
        {
            "name": "Läs ansökan",
            "sources": [0],
            "purpose": purpose,
        },
        {
            "name": "Föreslå svar",
            "sources": [1],
            "purpose": "Skriv svar.",
            "review": True,
        },
    ]
    result = await flows.sketch_flow(None, steps)
    assert not result.isError
    assert result.structuredContent == {"steps": steps}
    assert "ansökan" not in result.content[0].text
    off = await _flow_server(editing=True, published_version=None)
    assert "sketch_flow" not in {tool.name for tool in off.tools}


async def test_sketch_trims_spaces_before_returning_labels(monkeypatch):
    _reading_chat(monkeypatch)
    step = {"name": " Läs  ", "sources": [0], "purpose": " Läs dokumentet. "}
    result = await flows.sketch_flow(None, [step])
    assert result.structuredContent == {
        "steps": [{"name": "Läs", "sources": [0], "purpose": "Läs dokumentet."}]
    }


@pytest.mark.parametrize(
    "name",
    ["Step-by-step check", "Model-based test", "Flow-based test", "Tool-assisted edit"],
)
async def test_sketch_keeps_hyphenated_names_and_purposes(monkeypatch, name):
    _reading_chat(monkeypatch)
    steps = [{"name": name, "sources": [0], "purpose": f"Perform a {name.lower()}."}]
    result = await flows.sketch_flow(None, steps)
    assert not result.isError
    assert result.structuredContent == {"steps": steps}


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Läs"},
        {"name": " Läs "},
        {"name": "  "},
        {"purpose": "  "},
        {"sources": [2]},
        {"sources": [-1]},
        {"sources": [1, 1]},
        {"sources": [True]},
        {"sources": []},
        {"endpoint": "private-value"},
        {"purpose": "X" * 121},
        {"name": "https://private-value"},
        {"name": "Check Step-2a"},
        {"name": "Check flow-12"},
        {"name": "Check assistant-private"},
        {"name": "Check step_2"},
        {"purpose": "Check tool-v2."},
        {"purpose": "Check model-v1-preview."},
        {"purpose": "Check step_2."},
        {"purpose": "Check 12345678-9abc-4def-8123-456789abcdef."},
        {"purpose": "Check 123456789abc4def8123456789abcdef."},
        {"name": "Läs s12"},
        {"name": "Lä\u034fs"},
        {"purpose": "Läs https://private-value"},
        {"purpose": "Läs\u034f nu."},
        {"purpose": "Läs **underlaget**."},
        {"purpose": "Läs s12."},
        {"review": "yes"},
    ],
)
async def test_invalid_sketch_is_refused_without_echoing_arguments(monkeypatch, change):
    _reading_chat(monkeypatch)
    result = await flows.sketch_flow(
        None,
        [
            {"name": "Läs", "sources": [0], "purpose": "Underlag."},
            {"name": "Granska", "sources": [1], "purpose": "private-value", **change},
        ],
    )
    assert result.isError
    assert "private-value" not in result.content[0].text
    assert not result.structuredContent


async def test_long_sketch_labels_report_each_position_and_limit_without_values(
    monkeypatch,
):
    _reading_chat(monkeypatch)

    refused, text = await _through_the_server(
        "sketch_flow",
        steps=[
            {"name": "Å" * 65, "sources": [0], "purpose": "Läs mejlet."},
            {"name": "Granska", "sources": [1], "purpose": "Ö" * 121},
        ],
    )

    assert refused, text
    message = json.loads(text)["message"]
    assert "Step 1, name" in message and "64" in message
    assert "Step 2, purpose" in message and "120" in message
    assert "Å" not in message and "Ö" not in message


async def test_long_label_does_not_hide_other_sketch_errors(monkeypatch):
    _reading_chat(monkeypatch)
    refused, text = await _through_the_server(
        "sketch_flow",
        steps=[{"name": "Läs", "sources": "private-value", "purpose": "Ö" * 121}],
    )

    assert refused, text
    message = json.loads(text)["message"]
    assert "Step 1, purpose" in message and "sources (integer list)" in message
    assert "private-value" not in text


async def test_a_turn_in_ask_mode_gets_no_tool_that_changes_the_flow():
    asking = await _flow_server(editing=False, published_version=2)
    editing = await _flow_server(editing=True, published_version=None)
    offered = {tool.name for tool in asking.tools}
    assert offered.isdisjoint(flows.EDIT_MODE_TOOLS)
    assert {"read_flow", "read_flow_suggestions"} <= offered
    assert {"run_flow", "retry_run", "cancel_run", "review_run"} <= offered
    assert {tool.name for tool in editing.tools} - offered == flows.EDIT_MODE_TOOLS


async def test_run_version_in_the_model_offer_is_local_to_the_bound_turn():
    first = await _flow_server(editing=False, published_version=1)
    second = await _flow_server(editing=False, published_version=2)
    draft = await _flow_server(editing=True, published_version=None)
    asking = await _flow_server(editing=False, published_version=None)

    def descriptions(server):
        return {
            tool["function"]["name"]: tool["function"]["description"]
            for tool in MCPProxySession([server]).get_tools_for_llm()
        }

    for version, server in ((1, first), (2, second)):
        check = descriptions(server)["flows__check_run_json"]
        assert f"expected_flow_version={version}" in check
        assert 'section="published_json"' in check and "check_references=true" in check
        assert not MCPProxySession([server]).requires_confirmation(
            "flows__check_run_json"
        )
        run = descriptions(server)["flows__run_flow"]
        assert re.findall(r"expected_flow_version=(\d+)", run) == [str(version)]
        assert "Ignore versions from earlier messages or runs" in run
        assert MCPProxySession([server]).requires_confirmation("flows__run_flow")

    assert "flows__check_run_json" not in descriptions(draft)
    run = descriptions(draft)["flows__run_flow"]
    assert "expected_flow_version=" not in run
    assert "separate round after publish_flow succeeds this turn" in run
    assert "published_version" in run
    assert "flows__run_flow" not in descriptions(asking)
    assert {tool.name for tool in asking.tools} == {
        tool.name for tool in second.tools
    } - {"run_flow", "check_run_json"}


@pytest.mark.parametrize("editing", [True, False])
async def test_flow_tools_never_advertise_temporary_file_references(editing):
    from eneo.files.model_file_references import FILE_HANDLE_INSTRUCTION

    server = await _flow_server(editing=editing, published_version=None)
    proxy = MCPProxySession([server])
    offers = proxy.get_tools_for_llm()
    assert len(offers) == len(server.tools) > 0
    assert FILE_HANDLE_INSTRUCTION not in json.dumps(offers)
    schemas = {tool.name: tool.input_schema for tool in server.tools}
    for offer in offers:
        function = offer["function"]
        assert (
            function["parameters"] == schemas[function["name"].removeprefix("flows__")]
        )


async def test_the_chat_has_no_tool_to_unpublish_a_flow():
    """Taking a published flow out of service is the person's action in the
    editor; the chat can only say so and wait."""
    editing = await _flow_server(editing=True, published_version=None)
    assert "unpublish_flow" not in {tool.name for tool in editing.tools}
    assert "publish_flow" in {tool.name for tool in editing.tools}


# --- Reading the flow by section ---------------------------------------------


_STEP_2_PROMPT = "Sammanfatta {{ step_1.output.text }}."


def _reading_chat(
    monkeypatch, blockers=(), *, templates=(), editing=False, versions=None
):
    """A view-mode chat over the example flow: step 2 reads step 1 as its
    input and again in its prompt; publish would refuse it for
    ``blockers``. The flow has ``templates`` (each an id and a file name),
    and ``editing`` puts the chat in edit mode."""
    from eneo.flows.api.flow_models import FLOW_PUBLIC_EXAMPLE, FlowPublic
    from eneo.flows.infrastructure.flow_repo import StoredAssistantPrompt
    from tests.unit.flows.application.test_flow_suggestion_service import (
        _flow,
        _step,
    )

    public = FlowPublic.model_validate(FLOW_PUBLIC_EXAMPLE)
    saved = _flow(
        [
            _step(
                step.step_order,
                id=step.id,
                assistant_id=step.assistant_id,
                user_description=step.user_description,
                input_source=step.input_source.value,
                input_type=step.input_type.value,
                output_mode=step.output_mode.value,
                output_type=step.output_type.value,
            )
            for step in public.steps
        ]
    )
    prompts = {
        public.steps[1].assistant_id: StoredAssistantPrompt(
            text=_STEP_2_PROMPT, description=None
        )
    }
    container = _flow_with_templates(*templates)
    chat = SimpleNamespace(flow_id=public.id, space_id=uuid4(), editing=editing)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    public.published_version = None
    public.permissions.can_edit = True
    container.flow_repo.return_value.definition_version = AsyncMock(
        side_effect=versions
        or (lambda **_: (public.draft_revision, public.published_version))
    )
    service = container.flow_service.return_value
    service.get_flow = AsyncMock(return_value=saved)
    service.get_flow_assistant_prompts = AsyncMock(return_value=prompts)
    service.publish_blockers = (
        AsyncMock(side_effect=blockers)
        if isinstance(blockers, Exception)
        else AsyncMock(return_value=list(blockers))
    )
    monkeypatch.setattr(
        flow_authoring_operations,
        "get_flow_definition",
        AsyncMock(return_value=(public, saved)),
    )
    return public


async def _read(**kwargs):
    result = await flows.read_flow(MagicMock(), **kwargs)
    assert result.isError is not True, result.content[0].text
    page = json.loads(result.content[0].text)
    assert page["next_offset"] is None
    return page, json.loads(page["content"])


async def _read_multiple_pages(monkeypatch, **kwargs):
    text = ""
    continuation = None
    with monkeypatch.context() as small_pages:
        small_pages.setattr(flows, "default_page_cap", lambda: 2000)
        while True:
            result = await flows.read_flow(
                MagicMock(), offset=len(text), continuation=continuation, **kwargs
            )
            assert not result.isError, result.content[0].text
            page = _compact_page(result.content[0].text)
            assert page["offset"] == len(text)
            assert page["content"]
            text += page["content"]
            if page["next_offset"] is None:
                assert page["offset"] > 0
                assert len(text) == page["total_chars"]
                return json.loads(text)
            assert page["next_offset"] == len(text)
            continuation = page["continuation"]


async def test_step_assistant_projection_is_bounded_and_pages_cannot_mix(monkeypatch):
    from pydantic import BaseModel

    from eneo.ai_models.completion_models.completion_model import ModelKwargs
    from eneo.flows.api import flow_assistant_router

    public = _reading_chat(monkeypatch)
    step = public.steps[0]

    class Settings(BaseModel):
        id: str
        name: str = "Example"
        completion_model_kwargs: ModelKwargs
        completion_model: dict[str, str] | None = None
        prompt: dict[str, str]
        user: str = "private owner"
        mcp_servers: list[str] = ["private server"]
        allowed_attachments: str = "private policy" * 1000
        attachments: list[dict[str, str]] = [{"id": "1", "text": "private file"}]

    saved = Settings(
        id=str(step.assistant_id),
        completion_model_kwargs=ModelKwargs(temperature=0),
        prompt={"text": "Instruction", "user": "private author"},
        completion_model={
            "id": "2",
            "name": "Model",
            "deployment_name": "private route",
        },
    )
    get_assistant = AsyncMock(return_value=saved)
    monkeypatch.setattr(flow_assistant_router, "get_flow_assistant", get_assistant)
    page = json.loads(
        (await flows.read_step_assistant(MagicMock(), step.id)).content[0].text
    )
    assert page["next_offset"] is None and "private" not in page["content"]
    value = json.loads(page["content"])
    assert value["completion_model_kwargs"]["temperature"] == 0
    assert value["completion_model_kwargs"]["reasoning_effort"] is None
    assert value["attachments"] == [{"id": "1"}]
    assert get_assistant.await_args.kwargs["assistant_id"] == step.assistant_id

    monkeypatch.setattr(flows, "_page_size", lambda: 100)
    first = json.loads(
        (await flows.read_step_assistant(MagicMock(), step.id)).content[0].text
    )
    saved.prompt["text"] = "Updated"
    stale = await flows.read_step_assistant(
        MagicMock(),
        step.id,
        offset=first["next_offset"],
        continuation=first["continuation"],
    )
    assert stale.isError and "restart" in json.loads(stale.content[0].text)["message"]


async def test_read_retries_once_when_a_writer_commits_between_header_and_steps(
    monkeypatch,
):
    public = _reading_chat(monkeypatch, versions=[(7, None), (7, None)])
    read = flow_authoring_operations.get_flow_definition
    _, saved = read.return_value
    read.side_effect = [
        (public.model_copy(update={"draft_revision": 6, "name": "mixed"}), saved),
        (public.model_copy(update={"draft_revision": 7, "name": "consistent"}), saved),
    ]

    page, content = await _read()

    assert read.await_count == 2
    assert (page["draft_revision"], content["name"]) == (7, "consistent")
    assert "continuation" not in page


async def test_read_never_returns_a_mixed_value_under_continued_writes(monkeypatch):
    public = _reading_chat(monkeypatch, versions=[(7, None), (8, None)])
    public.draft_revision = 6

    result = await flows.read_flow(MagicMock(), section="steps")

    assert result.isError is True
    refusal = json.loads(result.content[0].text)
    assert refusal["current_revision"] == 8
    assert "content" not in refusal
    assert flow_authoring_operations.get_flow_definition.await_count == 2


@pytest.mark.parametrize("change", ["missing", "value", "revision"])
async def test_continuation_cannot_join_different_versions_or_values(
    monkeypatch, change
):
    public = _reading_chat(monkeypatch)
    monkeypatch.setattr(flows, "_page_size", lambda: 100)
    first = json.loads((await flows.read_flow(MagicMock())).content[0].text)
    assert first["next_offset"] == 100
    if change == "value":
        public.name = "Changed"
    if change == "revision":
        public.draft_revision += 1

    result = await flows.read_flow(
        MagicMock(),
        offset=100,
        continuation=None if change == "missing" else first["continuation"],
    )

    assert result.isError is True
    assert "restart" in json.loads(result.content[0].text)["message"]


async def test_published_flow_hides_templates_even_with_a_saved_edit_preference(
    monkeypatch,
):
    public = _reading_chat(monkeypatch, templates=_many_templates(1), editing=True)
    public.published_version = 1

    _, content = await _read()

    assert "word_templates" not in content


async def test_overview_retains_legacy_uploads_and_is_readable_for_invalid_ones(
    monkeypatch,
):
    draft = _reading_chat(monkeypatch)
    step = draft.steps[0]
    step.input_config = {"runtime_input": True}
    _, overview = await _read()
    first = overview["steps"][0]
    assert first["upload_required"] is False
    assert first["configured_max_files"] is None

    step.input_config = {"runtime_input": {"enabled": True, "max_files": -1}}
    _, overview = await _read()
    first = overview["steps"][0]
    assert first["upload_unreadable"]
    assert "configured_max_files" not in first


async def test_the_overview_reports_when_a_per_source_upload_is_required(monkeypatch):
    from eneo.flows.enums import FlowInputType

    draft = _reading_chat(monkeypatch)
    step = draft.steps[0]
    step.input_type = FlowInputType.DOCUMENT
    step.input_config = {
        "runtime_input": {
            "enabled": True,
            "execution_mode": "per_source",
            "max_files": 2,
            "required": False,
        }
    }
    _, overview = await _read()
    assert overview["steps"][0]["upload_required"] is True
    assert step.input_config["runtime_input"]["required"] is False
    step.input_config["runtime_input"]["max_files"] = -1
    _, overview = await _read()
    assert overview["steps"][0]["upload_unreadable"] is True


async def test_the_overview_lists_every_step_with_its_reads_and_readers(monkeypatch):
    public = _reading_chat(monkeypatch)

    page, content = await _read()

    assert page["draft_revision"] == public.draft_revision
    assert content["name"] == public.name
    assert "run_form_fields" in content
    first, second = content["steps"]
    assert first["step_order"] == 1 and first["id"] == str(public.steps[0].id)
    assert first["output_fields"] is None and first["review"] is False
    # Short: no prompt and no configuration columns in the overview.
    assert "prompt" not in second and "input_config" not in second
    assert [(read["step_order"], read["value"]) for read in second["reads"]] == [
        (1, "{{step_1.output.text}}"),
        (1, "{{step_1.output.text}}"),
    ]
    assert second["reads"][1]["where"] == "in its prompt ({{ step_1.output.text }})"
    assert [reader["step_order"] for reader in first["readers"]] == [2, 2]
    assert first["readers"][0]["name"] == public.steps[1].user_description
    assert second["readers"] == []
    # Every step says what services it talks to, here none.
    assert first["connections"] == [] and second["connections"] == []


async def test_the_steps_section_gives_the_chosen_steps_in_full_with_prompts(
    monkeypatch,
):
    public = _reading_chat(monkeypatch)

    _page, content = await _read(section="steps", steps=[2])

    (step,) = content["steps"]
    assert step["id"] == str(public.steps[1].id)
    assert step["prompt"] == _STEP_2_PROMPT
    assert "input_bindings" in step and "output_config" in step
    assert len(step["reads"]) == 2


async def test_the_blockers_section_lists_every_publish_blocker(monkeypatch):
    _reading_chat(
        monkeypatch,
        blockers=[BadRequestException(f"Refusal {n}.") for n in range(12)],
    )

    _page, content = await _read(section="blockers")

    assert [blocker["message"] for blocker in content["publish_blockers"]] == [
        f"Refusal {n}." for n in range(12)
    ]
    assert content["publish_blocker_count"] == 12


async def test_blockers_that_cannot_be_read_are_refused_and_say_so(monkeypatch):
    _reading_chat(monkeypatch, blockers=RuntimeError("unreadable"))

    result = await flows.read_flow(MagicMock(), section="blockers")

    assert result.isError is True
    assert "could not be read" in json.loads(result.content[0].text)["message"]


async def test_more_blockers_than_a_page_holds_are_read_in_full_page_by_page(
    monkeypatch,
):
    messages = [f"Refusal {n}. " + "x" * 200 for n in range(40)]
    _reading_chat(monkeypatch, blockers=[BadRequestException(m) for m in messages])

    content = await _read_multiple_pages(monkeypatch, section="blockers")

    assert [blocker["message"] for blocker in content["publish_blockers"]] == messages
    assert content["publish_blocker_count"] == 40


async def test_a_step_number_the_flow_lacks_is_refused(monkeypatch):
    _reading_chat(monkeypatch)

    result = await flows.read_flow(MagicMock(), steps=[2, 7])

    assert result.isError is True
    assert "No step 7" in json.loads(result.content[0].text)["message"]


async def test_the_settings_section_leaves_the_steps_out(monkeypatch):
    public = _reading_chat(monkeypatch)

    _page, content = await _read(section="settings")

    assert "steps" not in content
    assert content["permissions"] == public.permissions.model_dump(mode="json")
    assert content["draft_revision"] == public.draft_revision


_OFFER = {
    "transcription_models": [{"name": "Filer", "streams_live": False, "default": True}],
    "speaker_services": [],
}


@pytest.mark.parametrize("section", ["overview", "settings"])
async def test_a_read_says_what_the_space_offers_for_transcription(
    monkeypatch, section
):
    _reading_chat(monkeypatch)
    monkeypatch.setattr(flows, "_transcription_offer", AsyncMock(return_value=_OFFER))

    _page, content = await _read(section=section)

    assert content["transcription_offer"] == _OFFER


async def test_a_space_that_cannot_be_read_leaves_the_offer_out_of_the_read(caplog):
    container = _transaction_container([])
    container.space_service.return_value.get_space = AsyncMock(
        side_effect=RuntimeError("unreadable")
    )

    assert await flows._transcription_offer(container, uuid4()) is None
    # Logged by its kind, without the content it read.
    assert "transcription offer could not be read" in caplog.text
    assert "unreadable" not in caplog.text


async def test_the_all_section_is_the_whole_definition(monkeypatch):
    public = _reading_chat(monkeypatch)

    _page, content = await _read(section="all")

    assert content == public.model_dump(mode="json")


# --- Several steps in one change -----------------------------------------------


async def test_update_steps_saves_every_edit_and_the_settings_in_one_revision(
    monkeypatch,
):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after=_DUPLICATE_PROMPT)

    result = await flows.update_steps(
        MagicMock(),
        expected_revision=4,
        edits=[
            {
                "step_id": str(_DRAFT_IDS[1]),
                "changes": {"user_description": "Steg 2"},
                "assistant_changes": {"prompt": {"text": _DUPLICATE_PROMPT}},
            }
        ],
        settings={"description": "Ny beskrivning"},
    )

    assert result.isError is not True, result.content[0].text
    save.assert_awaited_once()
    request = save.await_args.args[2]
    assert request.expected_revision == 4
    assert [edit.step_id for edit in request.step_edits] == [_DRAFT_IDS[1]]
    assert request.step_edits[0].changes.user_description == "Steg 2"
    assert [(a.assistant_id, a.step_id) for a in request.assistants] == [
        (_DRAFT_IDS[3], _DRAFT_IDS[1])
    ]
    assert request.definition.description == "Ny beskrivning"
    page = json.loads(result.content[0].text)
    assert page["draft_revision"] == 5
    changes = [
        {"field": "user_description", "before": None, "after": "Steg 2"},
        {
            "field": "assistant.prompt",
            "before": "Sammanfatta.",
            "after": _DUPLICATE_PROMPT,
        },
    ]
    assert json.loads(page["content"]) == {
        "saved": True,
        "steps": [
            {
                "step_id": str(_DRAFT_IDS[1]),
                "step_order": 2,
                "name": "Steg 2",
                "assistant_id": str(_DRAFT_IDS[3]),
                "changes": [changes[0], {"field": "assistant.prompt"}],
            }
        ],
    }
    # The affected steps, with each field before and after, travel with the
    # call for the chat's change card.
    assert result.structuredContent == {
        "flow_id": page["flow_id"],
        "draft_revision": 5,
        "changes": [
            {
                "step_id": str(_DRAFT_IDS[1]),
                "step_order": 2,
                "name": "Steg 2",
                "fields": changes,
            }
        ],
    }
    # A batch reports what it introduced like any other change.
    assert [item["code"] for item in page["introduced_suggestions"]] == [
        "duplicate_read"
    ]


@pytest.mark.parametrize(
    "edits,settings",
    [
        ([], None),
        ([{"step_id": str(_DRAFT_IDS[1])}], None),
        (
            [
                {"step_id": str(_DRAFT_IDS[1]), "changes": {"user_description": "a"}},
                {"step_id": str(_DRAFT_IDS[1]), "changes": {"user_description": "b"}},
            ],
            None,
        ),
        ([{"step_id": str(_DRAFT_IDS[1]), "edits": {}}], None),
        ([{"step_id": str(uuid4()), "changes": {"user_description": "a"}}], None),
        ([{"step_id": str(_DRAFT_IDS[1]), "changes": {"step_order": 1}}], None),
        (
            [
                {
                    "step_id": str(_DRAFT_IDS[1]),
                    "changes": {"output_config": {"auth": {"token": "secret"}}},
                }
            ],
            None,
        ),
        ([], {"published_version": 2}),
    ],
)
async def test_update_steps_refuses_a_bad_batch_without_saving(
    monkeypatch, edits, settings
):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    result = await flows.update_steps(
        MagicMock(), expected_revision=4, edits=edits, settings=settings
    )

    assert result.isError is True
    save.assert_not_awaited()


@pytest.mark.parametrize(
    "edit", [{}, {"changes": {}}, {"assistant_changes": {}}], ids=str
)
async def test_an_edit_that_changes_nothing_refuses_the_whole_call(monkeypatch, edit):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    refused, text = await _through_the_server(
        "update_steps",
        expected_revision=4,
        edits=[{"step_id": str(_DRAFT_IDS[1]), **edit}],
        settings={"description": "Ny beskrivning"},
    )

    # Everything is saved or nothing: the settings change is not saved either.
    assert refused, text
    assert f"The edit of step {_DRAFT_IDS[1]} changes nothing." in text
    save.assert_not_awaited()


async def test_update_steps_states_the_shape_of_an_edit_in_its_schema():
    (tool,) = [t for t in await flows.mcp.list_tools() if t.name == "update_steps"]
    edit = tool.inputSchema["properties"]["edits"]["items"]

    assert set(edit["properties"]) == {"step_id", "changes", "assistant_changes"}
    assert edit["required"] == ["step_id"]
    assert edit["additionalProperties"] is False


async def test_an_edit_of_another_shape_is_refused_without_its_value(monkeypatch):
    save = _changing_chat(monkeypatch, before="Sammanfatta.", after="Sammanfatta.")

    result = await flows.update_steps(
        MagicMock(),
        expected_revision=4,
        edits=[{"step_id": str(_DRAFT_IDS[1]), "token": "hemligt"}],
    )

    assert result.isError is True
    assert "An edit has step_id, changes and assistant_changes only" in (
        result.content[0].text
    )
    assert "hemligt" not in result.content[0].text
    save.assert_not_awaited()


def test_an_assistant_given_a_field_it_lacks_is_told_its_shape():
    from pydantic import ValidationError

    from eneo.flows.api.flow_models import FlowEditorUpdateRequest

    with pytest.raises(ValidationError) as refused:
        FlowEditorUpdateRequest.model_validate(
            {
                "expected_revision": 1,
                "definition": {},
                "new_steps": [
                    {
                        "name": "Sammanfatta",
                        "configuration": {},
                        "assistant": {"instructions": "Sammanfatta brevet."},
                    }
                ],
            }
        )
    errors = refused.value.errors(include_input=False, include_context=False)

    assert '{"prompt": {"text": "..."}}' in flows.invalid_message(errors)
    # Any other invalid configuration keeps the plain refusal.
    assert flows.invalid_message([]) == "The submitted configuration is invalid."
    # The tool that takes an assistant says its shape up front.
    assert '{"prompt": {"text": ' in (flows.update_step.__doc__ or "")


@pytest.mark.parametrize(
    "update",
    [
        {
            "new_steps": [
                {
                    "name": "Transkribera",
                    "configuration": {
                        "kind": "transcribe_only",
                        "output_mode": "transcribe_only",
                    },
                }
            ]
        },
        {"step_edits": [{"step_id": str(uuid4()), "changes": {"kind": "ai"}}]},
    ],
    ids=["a new step", "a saved step"],
)
def test_a_step_given_a_field_it_lacks_is_told_which_and_what_a_step_takes(update):
    from pydantic import ValidationError

    from eneo.flows.api.flow_models import FlowEditorUpdateRequest

    with pytest.raises(ValidationError) as refused:
        FlowEditorUpdateRequest.model_validate(
            {"expected_revision": 1, "definition": {}, **update}
        )
    errors = refused.value.errors(include_input=False, include_context=False)

    message = flows.invalid_message(errors)

    assert "It names kind, which is not a field here" in message
    assert "leave it out and make the call again" in message
    assert "A step is described by these fields and no other: " in message
    for field in ("input_source", "input_type", "output_mode", "output_type"):
        assert field in message
    # The core gives a step its identity and place; they are not offered.
    assert "assistant_id" not in message
    assert "step_order" not in message
    # Nothing is said of an assistant that was not part of the mistake.
    assert "An assistant takes" not in message


def test_a_step_is_added_by_its_kind_and_changed_by_its_fields():
    assert "with its kind" not in (flows.read_flow.__doc__ or "")
    assert "A saved step is changed with update_step, never by a kind" in " ".join(
        (flows.add_step.__doc__ or "").split()
    )


# --- A Word step keeps its template ------------------------------------------


_WORD_STEP = {
    "output_mode": "template_fill",
    "output_config": {
        "template_asset_id": "7b0e2f0a-8d4c-4c3e-9f51-2b6a1f0c9d11",
        "template_name": "Beslut.docx",
        "placeholders": ["namn"],
        "bindings": {},
    },
}


_TEMPLATE_ID = _WORD_STEP["output_config"]["template_asset_id"]


_OTHER_TEMPLATE_ID = "0f7c1d2e-3b4a-4c5d-8e6f-7a8b9c0d1e2f"


@pytest.mark.parametrize(
    "output_config",
    [
        {"bindings": {"namn": "{{ flow_input.namn }}"}},
        # An empty id inside the object names no template; only null removes.
        {"template_asset_id": None, "bindings": {}},
        {"template_asset_id": " ", "bindings": {}},
    ],
)
async def test_an_object_that_names_no_template_keeps_the_word_steps_template(
    output_config,
):
    container = _flow_with_templates()

    changes = await flows.with_word_template(
        container, uuid4(), {"output_config": output_config}, _WORD_STEP
    )

    assert changes == {
        "output_config": {**output_config, "template_asset_id": _TEMPLATE_ID}
    }
    # The step's own template needs no look at the flow's.
    container.flow_template_asset_service.return_value.list_assets.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {
            "output_config": {
                "template_asset_id": _TEMPLATE_ID,
                "bindings": {"namn": ""},
            }
        },
        # Another template the flow has replaces the step's.
        {"output_config": {"template_asset_id": _OTHER_TEMPLATE_ID, "bindings": {}}},
        # null removes the template on purpose.
        {"output_config": None},
        # A step that stops filling a template takes its template with it.
        {"output_mode": "pass_through", "output_config": {}},
        {"user_description": "Beslut"},
    ],
)
async def test_a_change_that_names_its_template_or_removes_it_is_saved_as_sent(
    changes,
):
    container = _flow_with_templates((_OTHER_TEMPLATE_ID, "Avslag.docx"))

    assert (
        await flows.with_word_template(container, uuid4(), changes, _WORD_STEP)
        == changes
    )


async def test_a_template_the_flow_does_not_have_is_refused_with_those_it_has():
    container = _flow_with_templates((_TEMPLATE_ID, "Beslut.docx"))
    sent = {"template_asset_id": "MARKOR-6", "bindings": {}}

    with pytest.raises(BadRequestException) as refused:
        await flows.with_word_template(
            container, uuid4(), {"output_config": sent}, _WORD_STEP
        )

    result = flows._error_result(refused.value)
    refusal = json.loads(result.content[0].text)
    assert refusal["code"] == "flow_template_not_accessible"
    assert refusal["templates"] == [{"id": _TEMPLATE_ID, "name": "Beslut.docx"}]
    # It says how to keep the step's template, and never what was sent.
    assert "leave template_asset_id out" in refusal["message"]
    assert "MARKOR-6" not in result.content[0].text


async def test_a_word_step_without_a_template_takes_the_change_as_sent():
    waiting = {"output_mode": "template_fill", "output_config": {"bindings": {}}}
    changes = {"output_config": {"bindings": {"namn": "{{ flow_input.namn }}"}}}

    assert (
        await flows.with_word_template(
            _flow_with_templates(), uuid4(), changes, waiting
        )
        == changes
    )


# --- A Word step's template in the overview and in an addition ---------------


def _many_templates(count: int) -> list[tuple[str, str]]:
    return [(str(uuid4()), f"Mall {number} " + "x" * 300) for number in range(count)]


async def test_an_editor_reads_every_template_and_adds_a_step_with_the_last(
    monkeypatch,
):
    # Eleven templates no step uses, alike in their first hundred characters.
    templates = [
        (str(uuid4()), "Beslut om bygglov " * 6 + f"{number}.docx")
        for number in range(11)
    ]
    _reading_chat(monkeypatch, templates=templates, editing=True)

    content = await _read_multiple_pages(monkeypatch)

    # Each by its id and whole file name, the last changed first.
    listed = content["word_templates"]
    assert [(template["id"], template["name"]) for template in listed] == templates
    eleventh = listed[10]

    save, result, page = await _add_word_step(
        monkeypatch, templates, template_asset_id=eleventh["id"]
    )

    assert result.isError is not True, page
    (step,) = save.await_args.args[2].new_steps
    assert step.configuration.output_config["template_asset_id"] == templates[10][0]
    # The answer to the addition names the template, its file name cut short.
    answered = json.loads(page["content"])["step"]["word_template"]
    assert answered["id"] == eleventh["id"] and len(answered["name"]) == 81


async def test_the_overview_of_a_flow_without_templates_does_not_mention_them(
    monkeypatch,
):
    _reading_chat(monkeypatch, editing=True)

    _page, content = await _read()

    assert "word_templates" not in content
    assert "word_template_count" not in content


def _fills_a_template(public, template_id: str) -> None:
    """Makes the example flow's second step a Word step that fills the template."""
    from eneo.flows.enums import FlowOutputMode

    public.steps[1] = public.steps[1].model_copy(
        update={
            "output_mode": FlowOutputMode.TEMPLATE_FILL,
            "output_config": {"template_asset_id": template_id, "bindings": {}},
        }
    )


async def test_a_chat_that_only_reads_is_not_shown_the_flows_templates(monkeypatch):
    # The editor lists a flow's templates for those who may edit it.
    templates = _many_templates(11)
    public = _reading_chat(monkeypatch, templates=templates)
    _fills_a_template(public, templates[0][0])

    page, content = await _read()

    # Neither the list nor a file name, the step's own template included.
    assert "word_templates" not in content
    assert content["steps"][1]["word_template"] == {
        "id": templates[0][0],
        "name": None,
    }
    assert "Mall " not in page["content"]


async def test_a_chat_left_in_edit_mode_without_edit_access_still_reads(monkeypatch):
    templates = _many_templates(11)
    public = _reading_chat(monkeypatch, templates=templates, editing=True)
    _fills_a_template(public, templates[0][0])
    public.permissions.can_edit = False

    page, content = await _read()

    # The overview is read as before, without the flow's templates or a
    # file name.
    assert len(content["steps"]) == 2
    assert "word_templates" not in content
    assert content["steps"][1]["word_template"]["name"] is None
    assert "Mall " not in page["content"]


async def _add_word_step(monkeypatch, templates, **values):
    from tests.unit.flows.application.test_flow_step_kinds import _step

    save = _adding_chat(monkeypatch, [_step(1)], templates=templates)
    result, page = await _add(name="Beslut", kind="template", values=values)
    return save, result, page


async def test_a_new_word_step_takes_the_flows_only_template(monkeypatch):
    save, result, page = await _add_word_step(
        monkeypatch,
        [(_TEMPLATE_ID, "Beslut.docx")],
        bindings={"namn": "{{ step_1.output.text }}"},
    )

    assert result.isError is not True, page
    (step,) = save.await_args.args[2].new_steps
    assert step.configuration.output_config == {
        "template_asset_id": _TEMPLATE_ID,
        "bindings": {"namn": "{{ step_1.output.text }}"},
    }
    # The answer says which template the step got.
    assert json.loads(page["content"])["step"]["word_template"] == {
        "id": _TEMPLATE_ID,
        "name": "Beslut.docx",
    }


async def test_a_new_word_step_in_a_flow_with_several_templates_must_say_which(
    monkeypatch,
):
    templates = _many_templates(12)

    save, result, page = await _add_word_step(monkeypatch, templates)

    assert result.isError is True
    assert page["code"] == "flow_step_kind_values_invalid"
    assert "template_asset_id" in page["message"] and "12" in page["message"]
    # Each by id and file name, the first ten, the names cut short.
    assert [template["id"] for template in page["templates"]] == [
        template_id for template_id, _name in templates[:10]
    ]
    assert all(len(template["name"]) <= 81 for template in page["templates"])
    save.assert_not_awaited()


async def test_a_new_word_step_in_a_flow_without_templates_waits_for_one(monkeypatch):
    save, result, page = await _add_word_step(monkeypatch, [])

    assert result.isError is not True, page
    (step,) = save.await_args.args[2].new_steps
    # An object, so what blocks publishing is the missing template itself.
    assert step.configuration.output_config == {"bindings": {}}
    assert json.loads(page["content"])["step"]["word_template"] is None


async def test_a_large_word_addition_still_says_which_template_it_got(monkeypatch):
    bindings = {
        f"falt_{number:03}": "{{ step_1.output.text }}" for number in range(400)
    }

    save, result, page = await _add_word_step(
        monkeypatch, [(_TEMPLATE_ID, "Beslut.docx")], bindings=bindings
    )

    assert result.isError is not True, page
    save.assert_awaited_once()
    # The step in short, in one whole page, with its template.
    assert page["next_offset"] is None
    content = json.loads(page["content"])
    assert 'read_flow section="steps" steps=[2]' in content["in_full"]
    assert content["step"]["word_template"] == {
        "id": _TEMPLATE_ID,
        "name": "Beslut.docx",
    }
    assert "word_fields" not in content["step"]


async def test_a_new_word_step_keeps_the_template_it_names(monkeypatch):
    save, result, page = await _add_word_step(
        monkeypatch, _many_templates(3), template_asset_id=_TEMPLATE_ID
    )

    assert result.isError is not True, page
    (step,) = save.await_args.args[2].new_steps
    assert step.configuration.output_config == {
        "template_asset_id": _TEMPLATE_ID,
        "bindings": {},
    }


async def test_the_tools_say_that_a_word_step_keeps_its_template():
    descriptions = await _descriptions()

    assert (
        "a Word step keeps its template when output_config leaves "
        "template_asset_id out: only output_config null removes it"
    ) in descriptions["update_step"]
    assert "word_template: its id, null while" in descriptions["read_flow"]
    assert "word_templates: id and file name" in descriptions["read_flow"]
    (add,) = [tool for tool in await flows.mcp.list_tools() if tool.name == "add_step"]
    (values, _null) = add.inputSchema["properties"]["values"]["anyOf"]
    assert (
        "the flow's only template is used"
        in (values["properties"]["template_asset_id"]["description"])
    )


# --- What a step reads ---------------------------------------------------------


async def _descriptions() -> dict[str, str]:
    return {
        tool.name: " ".join((tool.description or "").split())
        for tool in await flows.mcp.list_tools()
    }


async def test_suggestion_tool_distinguishes_run_samples_from_estimated_usage():
    description = (await _descriptions())["read_flow_suggestions"]
    assert "run_count can span versions" in description
    assert "highest version included" in description
    assert (
        "estimated_usage_tokens_per_run can cover fewer runs than run_count"
        in description
    )
    assert "Never add overlapping estimates" in description


async def test_a_step_that_mostly_copies_its_input_is_worth_trying_without_a_model():
    description = (await _descriptions())["read_flow_suggestions"]

    # What the check measured, not a verdict that the step only copies.
    assert "only copies its inputs" not in description
    assert "most of the step's output was its input copied" in description
    assert (
        "a step without a model is worth trying when the step's own part is not "
        "needed" in description
    )


async def test_update_step_states_the_shape_of_what_a_step_reads():
    from eneo.flows.input_binding_contract_rules import (
        SOURCE_REF_KEYS,
        SUPPORTED_INPUT_BINDING_KEYS,
    )

    descriptions = await _descriptions()
    shape = descriptions["update_step"]

    # Every key the step rules accept is named where the chat reads it.
    for key in SUPPORTED_INPUT_BINDING_KEYS | SOURCE_REF_KEYS:
        assert key in shape, key
    assert "input_contract" in shape
    assert "source_refs, reads appended after question" in shape
    assert "For exact layout, use question alone" in shape
    for example in [*flows.INPUT_BINDINGS_EXAMPLES.values(), flows.JSON_READ_EXAMPLE]:
        assert json.dumps(example, ensure_ascii=False) in shape
    # What a json step's projection excludes, and when no contract is sent.
    assert "no question and no item_template" in shape
    assert "With other input_bindings send no input_contract" in shape
    assert "a json step without input_bindings may keep its own" in shape
    assert "otherwise send no input_contract" not in shape
    # Both configs are replaced whole.
    assert "input_config and output_config are each replaced whole" in shape
    # The other tools that take a step's fields point to it, without a copy.
    for name in ("add_step", "update_steps"):
        assert "update_step" in descriptions[name]
        assert '"source_refs"' not in descriptions[name]


@pytest.mark.parametrize("name", ["fields", "text", "json"])
def test_each_read_update_step_shows_is_saved_and_published(name):
    from eneo.flows.flow_validators import publish_step_refusals, validate_steps
    from eneo.flows.input_binding_contract_rules import (
        derive_structured_projection_contract,
    )
    from tests.unit.flows.application.test_flow_suggestion_service import _step

    facts = {
        "type": "object",
        "properties": {
            "beslut": {"type": "string"},
            "datum": {"type": "string"},
            "deltagare": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["beslut", "datum", "deltagare"],
    }
    reader = (
        flows.JSON_READ_EXAMPLE
        if name == "json"
        else {"input_bindings": flows.INPUT_BINDINGS_EXAMPLES[name]}
    )
    steps = [
        _step(1, output_type="json", output_contract=facts),
        _step(2, **reader),
    ]
    prompts = {1: "Ta fram fakta ur protokollet.", 2: "Skriv ett beslutsbrev."}
    if name == "json":
        # The contract shown is the one the step rules derive.
        assert reader["input_contract"] == derive_structured_projection_contract(
            input_bindings=reader["input_bindings"],
            source_contracts_by_step_ref={"step_1": facts},
        )

    validate_steps(steps, metadata_json=None, prompt_templates=prompts)
    assert (
        publish_step_refusals(steps, metadata_json=None, prompt_templates=prompts) == []
    )


# --- The examples the chat reads -------------------------------------------------

# The assistant's own fields as add_step and update_step show them.
_ASSISTANT_EXAMPLES = [{"prompt": {"text": "Sammanfatta brevet."}}]
# Shapes of a tool's arguments that hold no configuration, by why.
_ARGUMENT_SHAPES = {
    '{"old name": "new name"}': "form_field_renames maps the form's own names",
    '{"step_id": ..., "changes": {...}': "update_steps' call shape",
}


async def test_every_example_the_chat_reads_is_one_the_rules_are_held_to():
    from eneo.flows.api.flow_models import FlowAssistantUpdateRequest

    texts = [
        flow_authoring_chat.AUTHORING_INSTRUCTIONS,
        *(await _descriptions()).values(),
    ]
    validated = [
        *flow_authoring_chat.CONFIGURATION_EXAMPLES.values(),
        *flows.INPUT_BINDINGS_EXAMPLES.values(),
        flows.JSON_READ_EXAMPLE,
        *_ASSISTANT_EXAMPLES,
    ]
    for example in _ASSISTANT_EXAMPLES:
        FlowAssistantUpdateRequest.model_validate(example)

    decoder = json.JSONDecoder()
    found = []
    for text in texts:
        flat = " ".join(text.split())
        end = 0
        for opener in re.finditer(r'[{\[]\s*"', flat):
            if opener.start() < end:
                continue  # inside the example just read
            if any(
                flat.startswith(shape, opener.start()) for shape in _ARGUMENT_SHAPES
            ):
                end = opener.end()
                continue
            try:
                value, length = decoder.raw_decode(flat, opener.start())
            except json.JSONDecodeError:
                pytest.fail(
                    f"Not an example the code can read: {flat[opener.start() :][:80]}"
                )
            end = length
            found.append(value)
            assert value in validated, value
            # A placeholder is a value the rules accept and a model can save.
            assert '"..."' not in json.dumps(value), value
    # Every example kept as data is one the chat reads.
    for example in validated:
        assert example in found, example


def _configured_flows(examples):
    """Flows that put each configuration example where its rules run."""
    from tests.unit.flows.application.test_flow_suggestion_service import _step

    form = {
        "fields": [
            examples["form_field"],
            {"name": "datum", "type": "date", "label": "Datum", "required": True},
            {"name": "arende", "type": "text", "label": "Ärende", "required": True},
        ]
    }
    upload = [
        _step(
            1,
            input_type="document",
            review_policy=examples["editable_review"],
            input_config={
                "runtime_input": examples["runtime_input"],
                "long_material": examples["long_material"],
            },
        ),
        _step(
            2,
            output_mode="template_fill",
            output_type="docx",
            output_config={
                "template_asset_id": str(uuid4()),
                "placeholders": ["datum"],
                "bindings": examples["word_bindings"],
            },
        ),
    ]
    request = examples["http_request"]
    deliveries = [
        [
            _step(1, input_source="http_get", input_type="json", input_config=request),
            _step(2, review_policy=examples["approval_review"]),
            _step(
                3,
                output_mode="http_post",
                output_config={
                    **request,
                    "auth": examples[auth],
                    "body": examples[body],
                    "custom_headers": [examples["secret_header"]],
                },
            ),
        ]
        for auth in ("auth_none", "auth_bearer_token", "auth_api_key", "auth_basic")
        for body in ("body_auto", "body_template", "body_none")
    ]
    return [
        (upload, {"form_schema": form}),
        *((steps, {"form_schema": form}) for steps in deliveries),
    ]


def _refusals(steps, metadata):
    """What a draft save and a publish refuse ``steps`` for, by the step rules
    and the run form's."""
    from eneo.flows.flow_validators import draft_step_refusals, publish_step_refusals
    from eneo.flows.flow_validators_form import validate_form_schema

    validate_form_schema(metadata)
    prompts = {
        step.step_order: (
            "Sammanfatta underlaget."
            if step.output_mode in ("pass_through", "http_post")
            else ""
        )
        for step in steps
    }
    return (
        draft_step_refusals(steps, metadata_json=metadata),
        publish_step_refusals(steps, metadata_json=metadata, prompt_templates=prompts),
    )


class _Placed(dict):
    """The examples, recording which ones a flow places."""

    def __init__(self, examples):
        super().__init__(examples)
        self.placed = set()

    def __getitem__(self, name):
        self.placed.add(name)
        return super().__getitem__(name)


def test_each_configuration_example_is_saved_and_published():
    examples = _Placed(flow_authoring_chat.CONFIGURATION_EXAMPLES)
    configured = _configured_flows(examples)
    # Every example is placed where its rules run.
    assert examples.placed == set(flow_authoring_chat.CONFIGURATION_EXAMPLES)
    for steps, metadata in configured:
        draft, publish = _refusals(steps, metadata)

        assert draft == []
        # A declared auth mode waits only for the credential the person enters.
        assert all("HTTP_MISSING_AUTH" in str(refusal) for refusal in publish), publish


@pytest.mark.parametrize("review", ["editable_review", "approval_review"])
def test_an_example_shown_as_a_value_of_add_step_is_a_value_it_takes(review):
    from eneo.flows.domain.step_kinds import (
        FlowStepKind,
        StepKindValues,
        check_step_kind_values,
    )

    examples = flow_authoring_chat.CONFIGURATION_EXAMPLES

    values = StepKindValues.model_validate(
        {
            "instruction": "Läs.",
            "upload": examples["runtime_input"],
            "review": examples[review],
            "long_material": examples["long_material"],
        }
    )

    check_step_kind_values(FlowStepKind.AI, values)


@pytest.mark.parametrize(
    ("name", "broken"),
    [
        ("runtime_input", {"enabled": True, "input_format": "pdf"}),
        ("long_material", {"mode": "summary"}),
        ("word_bindings", {"datum": "{{ flow_input.datum }} och mer"}),
        ("http_request", {"url": "...", "auth": {"mode": "none"}}),
        ("form_field", {"name": "deltagare", "type": "lista", "label": "Deltagare"}),
    ],
)
def test_an_example_the_rules_refuse_fails_the_check(name, broken):
    from pydantic import ValidationError

    examples = {**flow_authoring_chat.CONFIGURATION_EXAMPLES, name: broken}

    def refused(steps, metadata):
        try:
            draft, publish = _refusals(steps, metadata)
        except (BadRequestException, ValidationError):
            return True
        return bool(draft) or any(
            "HTTP_MISSING_AUTH" not in str(refusal) for refusal in publish
        )

    try:
        configured = _configured_flows(examples)
    except ValidationError:
        return  # the step model refuses it
    assert any(refused(*flow) for flow in configured)


def test_a_refused_read_names_the_shape_the_step_rules_take():
    from eneo.flows.domain.flow_step_validation import FlowStepValidationError
    from eneo.flows.input_binding_contract_rules import (
        FLOW_INPUT_BINDING_UNSUPPORTED_KEY,
        SOURCE_REF_KEYS,
    )

    result = flows._error_result(
        FlowStepValidationError(
            "Step 2: input_bindings.source_refs[0] has unsupported key 'step'.",
            step_order=2,
            code=FLOW_INPUT_BINDING_UNSUPPORTED_KEY,
        )
    )

    refusal = json.loads(result.content[0].text)
    assert refusal["code"] == FLOW_INPUT_BINDING_UNSUPPORTED_KEY
    assert refusal["message"].startswith("Step 2: input_bindings.source_refs[0]")
    for key in SOURCE_REF_KEYS:
        assert key in refusal["message"], key
    assert "update_step" in refusal["message"]


def test_a_refusal_that_names_no_unsupported_key_gets_no_shape_hint():
    from eneo.flows.domain.flow_step_validation import FlowStepValidationError
    from eneo.flows.input_binding_contract_rules import (
        FLOW_INPUT_BINDING_UNSUPPORTED_KEY,
    )

    message = (
        "Step 2: Input binding path 'step_1.output.structured.x' requires the "
        "referenced step to declare output_contract."
    )
    result = flows._error_result(
        FlowStepValidationError(
            message, step_order=2, code=FLOW_INPUT_BINDING_UNSUPPORTED_KEY
        )
    )

    assert json.loads(result.content[0].text)["message"] == message


# --- What each tool declares ---------------------------------------------------


_ACTING_TOOLS = {"run_flow", "retry_run", "cancel_run", "review_run", "publish_flow"}
_READING_TOOLS = {
    "check_run_json",
    "sketch_flow",
    "read_flow",
    "read_step_assistant",
    "read_step_kinds",
    "read_tool_options",
    "read_flow_suggestions",
    "read_run",
    "read_review",
}


async def test_the_tools_that_act_beyond_the_draft_declare_destructive_hint():
    """The chat asks the person before each call of a tool that declares
    destructiveHint; every tool states both hints so the protocol's
    defaults never decide."""
    tools = {tool.name: tool.annotations for tool in await flows.mcp.list_tools()}

    assert all(annotations is not None for annotations in tools.values())
    acting = {name for name, hints in tools.items() if hints.destructiveHint is True}
    reading = {name for name, hints in tools.items() if hints.readOnlyHint is True}
    assert acting == _ACTING_TOOLS
    assert reading == _READING_TOOLS
    for name in set(tools) - _ACTING_TOOLS - _READING_TOOLS:
        assert (tools[name].readOnlyHint, tools[name].destructiveHint) == (
            False,
            False,
        ), name
    assert flows.EDIT_MODE_TOOLS <= set(tools) - _READING_TOOLS


async def test_the_model_reads_each_tool_description_without_the_codes_indentation():
    # The descriptions reach the model in every round; indentation is only
    # the source's layout.
    for tool in await flows.mcp.list_tools():
        description = tool.description or ""
        assert description.strip(), tool.name
        assert "\n " not in description, tool.name


# --- Settings keep what the change leaves out ---------------------------------


_SAVED_METADATA = {
    "form_schema": {"fields": [{"name": "kommun", "type": "text"}]},
    "wizard": {"transcription_enabled": True},
    "evidence_export": {"enabled": True},
}


def _settings_chat(monkeypatch):
    """A chat in edit mode over a flow saved with ``_SAVED_METADATA``."""
    container = _transaction_container([])
    chat = SimpleNamespace(flow_id=uuid4(), space_id=uuid4(), editing=True)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    monkeypatch.setattr(flow_authoring_chat, "require_authoring_edit", AsyncMock())
    monkeypatch.setattr(
        flow_authoring_operations,
        "get_flow",
        AsyncMock(
            return_value=SimpleNamespace(steps=[], metadata_json=_SAVED_METADATA)
        ),
    )
    save = AsyncMock(return_value=SimpleNamespace(steps=[], draft_revision=5))
    monkeypatch.setattr(flow_authoring_operations, "apply_editor_update", save)
    return save


async def test_update_flow_settings_merges_metadata_over_the_saved_one(monkeypatch):
    save = _settings_chat(monkeypatch)
    form = {"fields": [{"name": "ort", "type": "text"}]}

    result = await flows.update_flow_settings(
        MagicMock(),
        expected_revision=4,
        changes={
            "metadata_json": {"form_schema": form, "evidence_export": None},
            "form_field_renames": {"kommun": "ort"},
        },
    )

    assert result.isError is not True, result.content[0].text
    definition = save.await_args.args[2].definition
    # The key sent replaces its saved value, the one sent as null is
    # removed, and the one left out is kept.
    assert definition.metadata_json == {
        "form_schema": form,
        "wizard": {"transcription_enabled": True},
    }
    assert definition.form_field_renames == {"kommun": "ort"}
    assert save.await_args.kwargs["audit_context"] == {"origin": "authoring_chat"}


async def test_update_flow_settings_without_metadata_leaves_it_unsent(monkeypatch):
    save = _settings_chat(monkeypatch)

    await flows.update_flow_settings(
        MagicMock(), expected_revision=4, changes={"description": "Ny"}
    )

    definition = save.await_args.args[2].definition
    assert "metadata_json" not in definition.model_fields_set
    assert definition.description == "Ny"


async def test_update_steps_merges_its_settings_metadata_the_same_way(monkeypatch):
    save = _settings_chat(monkeypatch)

    result = await flows.update_steps(
        MagicMock(),
        expected_revision=4,
        edits=[],
        settings={"metadata_json": {"wizard": {"transcription_enabled": False}}},
    )

    assert result.isError is not True, result.content[0].text
    assert save.await_args.args[2].definition.metadata_json == {
        **_SAVED_METADATA,
        "wizard": {"transcription_enabled": False},
    }
    assert save.await_args.kwargs["audit_context"] == {"origin": "authoring_chat"}


# --- Which kinds may stand at a place -----------------------------------------


def _kinds_chat(monkeypatch, flow):
    from eneo.flows.api import flow_definition_access

    container = _transaction_container([])
    container.flow_service.return_value.get_flow_assistant_prompts = AsyncMock(
        return_value={}
    )
    chat = SimpleNamespace(flow_id=flow.id, space_id=uuid4(), editing=False)
    monkeypatch.setattr(flows, "internal_tool_context", _tool_context(container))
    monkeypatch.setattr(
        flow_authoring_chat, "load_authoring_chat", AsyncMock(return_value=chat)
    )
    monkeypatch.setattr(
        flow_definition_access,
        "require_flow_current_definition_access",
        AsyncMock(return_value=SimpleNamespace(flow=flow)),
    )


async def test_read_step_kinds_says_which_kinds_may_stand_first_and_why_not(
    monkeypatch,
):
    from tests.unit.flows.application.test_flow_step_kinds import _flow, _step

    flow = _flow([_step(1), _step(2)])
    _kinds_chat(monkeypatch, flow)

    result = await flows.read_step_kinds(MagicMock(), position=1)

    assert result.isError is not True, result.content[0].text
    page = json.loads(result.content[0].text)
    assert page["next_offset"] is None
    assert page["draft_revision"] == flow.draft_revision
    answer = json.loads(page["content"])
    assert answer["position"] == 1
    kinds = {item["kind"]: item for item in answer["kinds"]}
    assert "send_run_result" not in kinds
    assert list(kinds) == [
        kind.value
        for kind in flows.FlowStepKind
        if kind is not flows.FlowStepKind.SEND_RUN_RESULT
    ]
    transcribe = kinds["transcribe"]
    assert transcribe["allowed"] is True
    assert transcribe["gives"] == "text"
    assert "review" not in transcribe
    assert transcribe["hand_over"] == [
        {"step_order": 2, "changes": {"input_source": "previous_step"}}
    ]
    review = kinds["review"]
    assert review["allowed"] is False
    assert review["refusals"][0]["code"] == "typed_io_invalid_input_source_position"
    assert review["review"] is True
    assert kinds["structured"]["needs"] == ["instruction"]
    assert kinds["structured"]["exactly_one_of"] == ["example", "output_contract"]
    assert "example" not in kinds["structured"]["may_take"]
    assert "exactly_one_of" not in kinds["ai"]
    assert "upload" in kinds["structured"]["may_take"]
    # Long material is a value of the kinds whose model reads the input.
    assert [
        kind
        for kind, item in kinds.items()
        if "long_material" in item.get("may_take", ())
    ] == ["ai", "structured"]
    # Allowed here is not saved: the space's checks come with the save.
    assert "checked when the step is saved" in answer["note"]


async def test_read_step_kinds_reads_after_the_last_step_by_default(monkeypatch):
    from tests.unit.flows.application.test_flow_step_kinds import _flow, _step

    _kinds_chat(monkeypatch, _flow([_step(1)]))

    result = await flows.read_step_kinds(MagicMock())

    answer = json.loads(json.loads(result.content[0].text)["content"])
    assert answer["position"] == 2
    kinds = {item["kind"]: item for item in answer["kinds"]}
    assert kinds["compose"]["may_take"] == ["input_bindings", "upload"]
    assert kinds["send_http"]["allowed"] is True
    assert kinds["transcribe"]["allowed"] is False


async def test_read_step_kinds_refuses_a_place_the_flow_lacks(monkeypatch):
    from tests.unit.flows.application.test_flow_step_kinds import _flow, _step

    _kinds_chat(monkeypatch, _flow([_step(1)]))

    result = await flows.read_step_kinds(MagicMock(), position=3)

    assert result.isError is True
    assert "position must be between 1 and 2" in result.content[0].text


@pytest.mark.parametrize("draft", ["already broken", "published"])
async def test_a_long_step_kinds_answer_is_read_page_by_page(monkeypatch, draft):
    from tests.unit.flows.application.test_flow_step_kinds import DRAFTS

    flow, _ = DRAFTS[draft]()
    _kinds_chat(monkeypatch, flow)
    monkeypatch.setattr(flows, "default_page_cap", lambda: 2000)

    content, offset = "", 0
    while offset is not None:
        result = await flows.read_step_kinds(MagicMock(), position=1, offset=offset)
        assert result.isError is not True, result.content[0].text
        page = json.loads(result.content[0].text)
        assert len(result.content[0].text) <= 2000
        content += page["content"]
        offset = page["next_offset"]

    kinds = json.loads(content)["kinds"]
    assert len(kinds) == len(flows.FlowStepKind) - 1
    assert "send_run_result" not in {item["kind"] for item in kinds}
    if draft == "published":
        assert not any(item["allowed"] for item in kinds)
