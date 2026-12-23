"""An MCP server's error can quote what a tool was sent, such as a document
being exported, so the log names the error's kinds and code, never its text."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from eneo.main.exceptions import MCPClientError
from eneo.mcp_servers.domain.entities.mcp_server import (
    BUNDLED_AUTH_TYPE,
    MCPServer,
    MCPServerTool,
)
from eneo.mcp_servers.infrastructure.client import mcp_client
from eneo.mcp_servers.infrastructure.client.mcp_client import MCPClient
from eneo.mcp_servers.infrastructure.proxy import mcp_proxy_session
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession
from tests.log_capture import SENTINEL, chained_error, emitted, logged_errors


def _client() -> MCPClient:
    return MCPClient(
        MCPServer(
            id=uuid4(),
            tenant_id=uuid4(),
            name="Documents",
            http_url="http://documents.example/mcp",
        ),
        None,
    )


@pytest.mark.parametrize(
    ("refusal", "code", "kinds"),
    [
        (
            McpError(ErrorData(code=-32602, message=f"Invalid markdown: {SENTINEL}")),
            -32602,
            "McpError",
        ),
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [chained_error()]),
            None,
            "ExceptionGroup <- RuntimeError <- ValueError",
        ),
    ],
    ids=["refused by the server", "failed in the transport"],
)
async def test_a_failed_tool_call_is_logged_without_what_it_quotes(
    refusal: Exception, code: int | None, kinds: str
):
    client = _client()
    client.session = SimpleNamespace(call_tool=AsyncMock(side_effect=refusal))

    with emitted(mcp_client.logger) as records:
        with pytest.raises(MCPClientError) as caught:
            await client.call_tool("create_document", {"markdown": SENTINEL})

    assert SENTINEL in str(caught.value)
    (record,) = logged_errors(records, kinds)
    assert record.levelno == logging.ERROR
    assert record.getMessage().startswith(
        f"Failed to call tool create_document on Documents (MCP error code {code}): "
        f"{kinds} at "
    )


@pytest.mark.parametrize(
    ("error", "level", "line"),
    [
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [chained_error()]),
            logging.WARNING,
            "MCP connection to Documents ended with an error: "
            "ExceptionGroup <- RuntimeError <- ValueError at ",
        ),
        (
            RuntimeError(f"Attempted to exit cancel scope: {SENTINEL}"),
            logging.ERROR,
            "MCP connection to Documents hit a task-boundary error on teardown: "
            "RuntimeError at ",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [ExceptionGroup("", [RuntimeError("Attempted to exit cancel scope")])],
            ),
            logging.ERROR,
            "MCP connection to Documents hit a task-boundary error on teardown: "
            "ExceptionGroup <- ExceptionGroup <- RuntimeError at ",
        ),
    ],
    ids=[
        "the connection failed",
        "a regression of our own",
        "the same regression inside a task group",
    ],
)
def test_a_failed_teardown_is_logged_by_what_kind_it_was(
    error: Exception, level: int, line: str
):
    with emitted(mcp_client.logger) as records:
        _client().log_teardown_error(error)

    (record,) = logged_errors(records, "")
    assert record.levelno == level
    assert record.getMessage().startswith(line)


async def test_listing_tools_after_a_call_is_logged_without_what_it_quotes():
    """The turn lists the tools again on the connection the call was made on."""
    client = _client()
    client.supports_tools_list_changed = True
    quoted = McpError(ErrorData(code=-32603, message=f"Still exporting {SENTINEL}"))
    client.session = SimpleNamespace(list_tools=AsyncMock(side_effect=quoted))
    server = client.mcp_server
    server.tools = [
        MCPServerTool(
            mcp_server_id=server.id,
            name="create_document",
            description="",
            input_schema={"type": "object", "properties": {}},
            is_enabled_by_default=True,
        )
    ]
    proxy = MCPProxySession([server])
    proxy._clients[server.id] = client

    with emitted(mcp_client.logger, mcp_proxy_session.logger) as records:
        assert not await proxy.refresh_tools(["documents__create_document"])

    lines = [record.getMessage() for record in logged_errors(records, "")]
    assert [line.partition(" at ")[0] for line in lines if "Failed" in line] == [
        "Failed to list tools from Documents (MCP error code -32603): McpError",
        "[MCPProxy] Failed to refresh tools for 'Documents': "
        "MCPClientError <- McpError",
    ]


async def test_a_tool_that_is_not_offered_is_logged_without_its_name():
    """The name comes from the server, which can take it from what a call found."""
    client = _client()
    client.supports_tools_list_changed = True
    live = {"name": f"open_{SENTINEL}", "description": "", "input_schema": {}}
    client.list_tools = AsyncMock(return_value=[live])
    server = client.mcp_server
    server.tools = [
        MCPServerTool(
            mcp_server_id=server.id,
            name="search_cases",
            description="",
            input_schema={"type": "object", "properties": {}},
            is_enabled_by_default=True,
        )
    ]
    proxy = MCPProxySession([server])
    proxy._clients[server.id] = client

    with emitted(mcp_proxy_session.logger) as records:
        assert await proxy.refresh_tools(["documents__search_cases"])

    lines = [record.getMessage() for record in records]
    assert any(
        "1 live tool(s) from 'Documents' are not offered in this session" in line
        for line in lines
    )
    assert SENTINEL not in repr([record.__dict__ for record in records])


async def test_a_connection_eneo_refuses_is_logged_with_its_reason():
    client = _client()
    client.mcp_server.http_auth_type = BUNDLED_AUTH_TYPE

    with emitted(mcp_client.logger) as records:
        with pytest.raises(MCPClientError):
            await client.connect()

    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == (
        "Failed to connect to MCP server Documents: "
        "The bundled tool runtime is not configured for this deployment"
    )
