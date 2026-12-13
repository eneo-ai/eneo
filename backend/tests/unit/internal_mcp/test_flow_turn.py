"""A historical read may invalidate the targets of later draft edits."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from eneo.internal_mcp.flows import EDIT_MODE_TOOLS, build_flows_mcp_server
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession


async def _proxy(monkeypatch):
    server = await build_flows_mcp_server(token="test", tenant_id=uuid4())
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


@pytest.mark.parametrize("section", ["summary", "all"])
async def test_only_a_summary_for_the_same_run_and_revision_allows_a_draft_edit(
    monkeypatch, section
):
    proxy, call = await _proxy(monkeypatch)
    run, other = str(uuid4()), str(uuid4())
    edit = "flows__update_step"
    call.return_value = {"content": []}
    await proxy.call_tool("flows__read_run", {"run_id": "invalid"})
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


@pytest.mark.parametrize("second_page", [4000, 8000])
async def test_a_paged_summary_must_be_read_without_gaps(monkeypatch, second_page):
    proxy, call = await _proxy(monkeypatch)
    run = str(uuid4())
    call.return_value = _result(run, next_offset=4000)
    await proxy.call_tool("flows__read_run", {"run_id": run})
    edit = "flows__update_step", {"expected_revision": 5}
    assert (await proxy.call_tool(*edit))["is_error"]
    call.return_value = _result(run, offset=second_page)
    await proxy.call_tool("flows__read_run", {"run_id": run, "offset": second_page})
    call.reset_mock()
    updated = await proxy.call_tool(*edit)
    if second_page == 4000:
        call.assert_awaited_once()
    else:
        call.assert_not_awaited()
        assert updated["is_error"]
