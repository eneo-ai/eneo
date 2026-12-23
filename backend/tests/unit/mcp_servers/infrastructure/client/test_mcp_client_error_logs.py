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
from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
from eneo.mcp_servers.infrastructure.client import mcp_client
from eneo.mcp_servers.infrastructure.client.mcp_client import MCPClient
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
    ],
    ids=["the connection failed", "a regression of our own"],
)
def test_a_failed_teardown_is_logged_by_what_kind_it_was(
    error: Exception, level: int, line: str
):
    with emitted(mcp_client.logger) as records:
        _client().log_teardown_error(error)

    (record,) = logged_errors(records, "")
    assert record.levelno == level
    assert record.getMessage().startswith(line)
