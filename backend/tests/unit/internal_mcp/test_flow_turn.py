"""A historical read may invalidate the targets of later draft edits."""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from eneo.flows.application.flow_authoring_chat import AuthoringChatBinding
from eneo.internal_mcp import flows
from eneo.internal_mcp.flows import EDIT_MODE_TOOLS, build_flows_mcp_server
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession


async def _proxy(monkeypatch, *, sketch=False, published_version=None):
    server = await build_flows_mcp_server(
        token="test",
        tenant_id=uuid4(),
        binding=AuthoringChatBinding(
            flow_id=uuid4(), editing=True, published_version=published_version
        ),
        sketch_enabled=sketch,
    )
    proxy = MCPProxySession([server])
    client = AsyncMock()
    monkeypatch.setattr(proxy, "_get_or_create_client", AsyncMock(return_value=client))
    return proxy, client.call_tool


def _result(
    run_id: str,
    *missing: str,
    revision: int = 5,
    offset: int = 0,
    next_offset: int | None = None,
):
    return {
        "content": [{"type": "text", "text": "first page"}],
        "structured_content": {
            "run_id": run_id,
            "missing_step_ids": list(missing),
            "offset": offset,
            "next_offset": next_offset,
            "draft_revision": revision,
        },
    }


async def test_missing_step_blocks_draft_tools_but_not_reviews_or_the_next_turn(
    monkeypatch,
):
    proxy, call = await _proxy(monkeypatch)
    run = str(uuid4())
    call.return_value = _result(run, str(uuid4()))
    await proxy.call_tool("flows__read_run", {"run_id": run})

    # Even a successful re-read cannot establish which replacement was meant.
    call.return_value = _result(run)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    call.reset_mock()
    for tool in EDIT_MODE_TOOLS:
        denied = await proxy.call_tool(f"flows__{tool}", {"expected_revision": 5})
        assert denied["is_error"]
    call.assert_not_awaited()

    await proxy.call_tool("flows__review_run", {"run_id": run})
    call.assert_awaited_once_with("review_run", {"run_id": run})
    fresh, next_call = await _proxy(monkeypatch)
    next_call.return_value = {"content": []}
    await fresh.call_tool("flows__update_step", {"expected_revision": 5})
    next_call.assert_awaited_once()


async def test_another_summary_cannot_identify_an_invalid_run(monkeypatch):
    proxy, call = await _proxy(monkeypatch)
    run = str(uuid4())
    call.return_value = {"content": []}
    await proxy.call_tool("flows__read_run", {"run_id": "invalid"})
    call.return_value = _result(run)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    result = await proxy.call_tool("flows__update_step", {"expected_revision": 5})
    assert result["is_error"]
    assert "could not be identified" in result["content"][0]["text"]


@pytest.mark.parametrize("section", ["summary", "all"])
async def test_only_a_summary_for_the_same_run_and_revision_allows_a_draft_edit(
    monkeypatch, section
):
    proxy, call = await _proxy(monkeypatch)
    run, other = str(uuid4()), str(uuid4())
    edit = "flows__update_step"
    call.return_value = {"content": []}
    await proxy.call_tool(
        "flows__read_run", {"run_id": run.upper(), "section": section}
    )
    call.return_value = _result(other)
    await proxy.call_tool("flows__read_run", {"run_id": other})
    assert (await proxy.call_tool(edit, {"expected_revision": 5}))["is_error"]

    call.return_value = _result(run)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    call.reset_mock()
    assert (await proxy.call_tool(edit, {"expected_revision": 6}))["is_error"]
    await proxy.call_tool(edit, {"expected_revision": 5})
    call.assert_awaited_once_with("update_step", {"expected_revision": 5})


@pytest.mark.parametrize("write_first", [False, True])
async def test_a_parallel_edit_cannot_race_a_run_read(monkeypatch, write_first):
    proxy, call = await _proxy(monkeypatch)
    run = str(uuid4())
    call.return_value = _result(run)
    read = ("flows__read_run", {"run_id": run})
    edit = ("flows__update_step", {"expected_revision": 5})
    results = await proxy.call_tools_parallel(
        [edit, read] if write_first else [read, edit]
    )
    assert results[0 if write_first else 1]["is_error"]
    call.assert_awaited_once_with("read_run", {"run_id": run})
    await proxy.call_tools_parallel([edit])
    call.assert_awaited_with("update_step", {"expected_revision": 5})


async def test_json_check_can_accompany_a_sketch_in_either_order(monkeypatch):
    proxy, call = await _proxy(monkeypatch, sketch=True, published_version=3)
    call.return_value = {"content": [{"type": "text", "text": "shown"}]}
    check = {"expected_flow_version": 3, "json_input": []}
    await proxy.call_tool("flows__check_run_json", check)
    await proxy.call_tool("flows__sketch_flow", {"steps": []})
    await proxy.call_tool("flows__check_run_json", check)
    assert [args.args[0] for args in call.await_args_list] == [
        "check_run_json",
        "sketch_flow",
        "check_run_json",
    ]


@pytest.mark.parametrize("action", ["add_step", "run_flow"])
@pytest.mark.parametrize("action_first", [False, True])
async def test_proposing_a_sketch_excludes_actions_in_this_and_later_rounds(
    monkeypatch, action, action_first
):
    proxy, call = await _proxy(monkeypatch, sketch=True)
    call.return_value = {"content": [{"type": "text", "text": "shown"}]}
    proposal = ("flows__sketch_flow", {"steps": []})
    other = (f"flows__{action}", {})
    results = await proxy.call_tools_parallel(
        [other, proposal] if action_first else [proposal, other]
    )
    assert results[0 if action_first else 1]["is_error"]
    call.assert_awaited_once_with("sketch_flow", {"steps": []})
    for tool in (
        *EDIT_MODE_TOOLS,
        "run_flow",
        "cancel_run",
        "review_run",
        "retry_run",
        "sketch_flow",
    ):
        assert (await proxy.call_tool(f"flows__{tool}", {}))["is_error"]
    await proxy.call_tool("flows__read_flow", {})
    assert call.await_count == 2


async def test_a_rejected_read_still_requires_the_run_before_editing(monkeypatch):
    proxy, call = await _proxy(monkeypatch)
    invalid = {"run_id": str(uuid4()), "section": "summary\x00"}
    assert (await proxy.call_tool("flows__read_run", invalid))["is_error"]
    assert (await proxy.call_tool("flows__update_steps", {"expected_revision": 5}))[
        "is_error"
    ]
    call.assert_not_awaited()


async def test_rejected_arguments_do_not_consume_the_sketch(monkeypatch):
    proxy, call = await _proxy(monkeypatch, sketch=True)
    call.return_value = {"content": []}
    invalid = {"steps": [{"name": "Läs\x00filen"}]}
    assert (await proxy.call_tool("flows__sketch_flow", invalid))["is_error"]
    await proxy.call_tool("flows__sketch_flow", {"steps": []})
    call.assert_awaited_once_with("sketch_flow", {"steps": []})


async def test_correcting_an_invalid_sketch_does_not_unlock_edits(monkeypatch):
    proxy, call = await _proxy(monkeypatch, sketch=True)
    call.side_effect = [{"is_error": True, "content": []}, {"content": []}]
    assert (await proxy.call_tool("flows__sketch_flow", {}))["is_error"]
    assert (await proxy.call_tool("flows__add_step", {}))["is_error"]
    await proxy.call_tool("flows__sketch_flow", {"steps": []})
    call.assert_awaited_with("sketch_flow", {"steps": []})
    assert call.await_count == 2


async def test_a_write_cannot_be_followed_by_an_unsaved_proposal(monkeypatch):
    proxy, call = await _proxy(monkeypatch, sketch=True)
    call.return_value = {"content": []}
    await proxy.call_tool("flows__update_steps", {})
    assert (await proxy.call_tool("flows__sketch_flow", {}))["is_error"]
    await proxy.call_tool("flows__add_step", {})
    call.assert_awaited_with("add_step", {})
    assert call.await_count == 2


@pytest.mark.parametrize("removed", ["requested", "refused", "other"])
async def test_only_a_confirmed_removal_in_this_turn_explains_a_missing_step(
    monkeypatch, removed
):
    proxy, call = await _proxy(monkeypatch)
    run, step = str(uuid4()), str(uuid4())
    call.return_value = _result(run)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    call.return_value = {
        "is_error": removed == "refused",
        "structured_content": {"draft_revision": 6},
    }
    await proxy.call_tool(
        "flows__remove_step", {"expected_revision": 5, "step_id": step}
    )
    missing = [step, str(uuid4())] if removed == "other" else [step]
    call.return_value = _result(run, *missing, revision=6)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    call.reset_mock()
    updated = await proxy.call_tool("flows__update_step", {"expected_revision": 6})
    if removed == "requested":
        call.assert_awaited_once()
    else:
        assert updated["is_error"]
        call.assert_not_awaited()


async def test_an_inaccessible_run_needs_a_new_target_before_editing(monkeypatch):
    proxy, call = await _proxy(monkeypatch)
    call.return_value = {"is_error": True}
    await proxy.call_tool("flows__read_run", {"run_id": str(uuid4())})
    call.reset_mock()
    refused = await proxy.call_tool("flows__update_step", {"expected_revision": 5})
    call.assert_not_awaited()
    assert refused["is_error"]
    assert "current step" in refused["content"][0]["text"]


@pytest.mark.parametrize(
    ("offsets", "final_revision", "allowed"),
    [
        ((0, 4000), 5, True),
        ((0, 8000), 5, False),
        ((0, 4000, 4000, 8000), 5, True),
        ((0, 4000, 4000, 8000), 6, False),
    ],
)
async def test_a_paged_summary_must_be_read_without_gaps(
    monkeypatch, offsets, final_revision, allowed
):
    proxy, call = await _proxy(monkeypatch)
    run = str(uuid4())
    edit = "flows__update_step", {"expected_revision": final_revision}
    for offset in offsets[:-1]:
        call.return_value = _result(run, offset=offset, next_offset=offset + 4000)
        await proxy.call_tool("flows__read_run", {"run_id": run, "offset": offset})
        assert (await proxy.call_tool(*edit))["is_error"]

    call.return_value = _result(run, offset=offsets[-1], revision=final_revision)
    await proxy.call_tool("flows__read_run", {"run_id": run, "offset": offsets[-1]})
    call.reset_mock()
    updated = await proxy.call_tool(*edit)
    if allowed:
        call.assert_awaited_once_with(
            "update_step", {"expected_revision": final_revision}
        )
    else:
        call.assert_not_awaited()
        assert updated["is_error"]


@pytest.mark.parametrize("restart", [False, True])
async def test_replaying_the_last_two_pages_only_reverifies_a_completed_summary(
    monkeypatch, restart
):
    proxy, call = await _proxy(monkeypatch)
    flow, run = uuid4(), str(uuid4())
    monkeypatch.setattr(flows, "_page_size", lambda: 100)

    async def read(previous=None):
        paging = {}
        if previous:
            paging = {
                "offset": previous["next_offset"],
                "continuation": previous["continuation"],
            }
        page = flows.page_result(
            {"summary": "x" * 250},
            flow_id=flow,
            revision=5,
            bind_pages=True,
            page_metadata={"run_id": run, "missing_step_ids": []},
            **paging,
        )
        call.return_value = {
            "content": [{"type": "text", "text": page.content[0].text}],
            "structured_content": page.structuredContent,
        }
        result = await proxy.call_tool("flows__read_run", {"run_id": run, **paging})
        return json.loads(result["content"][0]["text"])

    first = await read()
    middle = await read(first)
    assert (await read(middle))["next_offset"] is None

    # Restarting at zero requires the middle page again, even with the same token.
    await read(None if restart else first)
    edit = "flows__update_step", {"expected_revision": 5}
    assert (await proxy.call_tool(*edit))["is_error"]
    await read(middle)
    call.reset_mock()
    result = await proxy.call_tool(*edit)
    if restart:
        assert result["is_error"]
        call.assert_not_awaited()
    else:
        call.assert_awaited_once_with("update_step", edit[1])


@pytest.mark.parametrize(
    ("offset", "continuation", "revision", "error", "allowed"),
    [
        (4000, "token", 5, False, True),
        (8000, "token", 5, False, False),
        (4000, "other", 5, False, False),
        (4000, "token", 6, False, False),
        (4000, "token", 5, True, False),
    ],
)
async def test_only_a_successful_repeat_of_the_final_page_reverifies_the_run(
    monkeypatch, offset, continuation, revision, error, allowed
):
    proxy, call = await _proxy(monkeypatch)
    run = str(uuid4())
    call.return_value = _result(run, next_offset=4000)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    call.return_value = _result(run, offset=4000)
    await proxy.call_tool(
        "flows__read_run", {"run_id": run, "offset": 4000, "continuation": "token"}
    )

    call.return_value = {
        **_result(run, offset=offset, revision=revision),
        "is_error": error,
    }
    await proxy.call_tool(
        "flows__read_run",
        {"run_id": run, "offset": offset, "continuation": continuation},
    )
    call.reset_mock()
    edit = {"expected_revision": revision}
    updated = await proxy.call_tool("flows__update_step", edit)
    if allowed:
        call.assert_awaited_once_with("update_step", edit)
    else:
        call.assert_not_awaited()
        assert updated["is_error"]
