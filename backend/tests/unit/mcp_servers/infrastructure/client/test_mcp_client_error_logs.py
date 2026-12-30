"""An MCP server's error can quote what a tool was sent, such as a document
being exported, so the log names the error's kinds and code, never its text.
The same goes for its address, which can hold a password or a key."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from aiohttp import web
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


def _client(address: str = "http://documents.example/mcp") -> MCPClient:
    return MCPClient(
        MCPServer(id=uuid4(), tenant_id=uuid4(), name="Documents", http_url=address),
        None,
    )


@pytest.fixture
async def answering() -> AsyncIterator[Callable[[web.Response], Awaitable[str]]]:
    """A server that gives every request one answer; its address holds a secret."""
    runners: list[web.AppRunner] = []

    async def start(answer: web.Response) -> str:
        async def handle(request: web.Request) -> web.Response:
            return web.Response(
                status=answer.status,
                text=answer.text,
                content_type=answer.content_type,
            )

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handle)
        runners.append(web.AppRunner(app, access_log=None))
        await runners[-1].setup()
        site = web.TCPSite(runners[-1], "127.0.0.1", 0)
        await site.start()
        port = runners[-1].addresses[0][1]
        return f"http://eneo:{SENTINEL}@127.0.0.1:{port}/mcp?key={SENTINEL}"

    yield start
    for runner in runners:
        await runner.cleanup()


def _failures(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    """What Eneo logged about a failure. Other packages' own lines are turned off
    when Eneo runs, but not by `emitted`."""
    return [
        record
        for record in records
        if record.name.startswith("eneo.") and record.levelno >= logging.WARNING
    ]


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


async def test_a_resource_that_cannot_be_read_is_logged_without_the_address():
    client = _client()
    lost = httpx.HTTPStatusError(
        f"Server error '502' for url 'https://eneo:{SENTINEL}@documents.example/mcp'",
        request=httpx.Request("POST", "https://documents.example/mcp"),
        response=httpx.Response(502),
    )
    client.session = SimpleNamespace(read_resource=AsyncMock(side_effect=lost))

    with emitted(mcp_client.logger) as records:
        with pytest.raises(MCPClientError) as caught:
            await client.read_resource("ui://documents/preview")

    (record,) = logged_errors(records, "HTTPStatusError")
    assert record.error_status == 502
    # Logged as well, by whoever asked for the resource.
    assert str(caught.value) == "Resource ui://documents/preview could not be read"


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


@pytest.mark.parametrize("status", [401, 403, 429, 503])
async def test_a_refused_connection_is_logged_without_the_address(
    answering: Callable[[web.Response], Awaitable[str]], status: int
):
    client = _client(await answering(web.Response(status=status, text="no")))

    with emitted(mcp_client.logger, mcp_proxy_session.logger) as records:
        with pytest.raises(MCPClientError):
            await client.connect()
        proxy = MCPProxySession([client.mcp_server])
        assert await proxy._discover_identity_scoped_tools(client.mcp_server) == []

    refused = logged_errors(_failures(records), "")
    assert [record.name for record in refused] == [
        mcp_client.logger.name,
        mcp_client.logger.name,
        mcp_proxy_session.logger.name,
    ]
    assert {record.error_status for record in refused} == {status}


async def test_a_failure_without_a_reason_is_logged_without_the_address(
    answering: Callable[[web.Response], Awaitable[str]],
):
    """The probe that finds out why the SDK gave no reason, too."""
    answer = web.Response(text="<html></html>", content_type="text/html")
    address = await answering(answer)
    client = _client(address)
    client._connect_internal = AsyncMock(
        side_effect=RuntimeError("Attempted to exit cancel scope")
    )

    with emitted(mcp_client.logger) as records:
        with pytest.raises(MCPClientError) as caught:
            await client.connect()

    (record,) = _failures(records)
    assert record.getMessage() == (
        "Failed to connect to MCP server Documents: The server at 127.0.0.1 is "
        "reachable (HTTP 200) but the MCP handshake failed."
    )
    assert SENTINEL not in repr(record.__dict__) + str(caught.value)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (
            httpx.ConnectError("refused"),
            "Could not connect to documents.example. "
            "Verify the URL and that the server is running.",
        ),
        (
            httpx.ReadTimeout("slow"),
            "The connection to documents.example timed out.",
        ),
    ],
)
async def test_a_probe_that_fails_names_the_server_without_its_address(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, reason: str
):
    def stream(*args: object, **kwargs: object):
        raise failure

    monkeypatch.setattr(httpx.AsyncClient, "stream", stream)

    assert (
        await mcp_client._diagnose_http(
            f"https://eneo:{SENTINEL}@documents.example/mcp?key={SENTINEL}", {}
        )
        == reason
    )


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (web.Response(text=SENTINEL, content_type="text/html"), "ValueError"),
        (
            web.Response(text=SENTINEL, content_type="application/json"),
            "ValidationError",
        ),
    ],
    ids=["a web page", "not a message"],
)
async def test_an_answer_that_cannot_be_read_leaves_a_line(
    answering: Callable[[web.Response], Awaitable[str]], answer: web.Response, kind: str
):
    """The SDK quotes it in a line of its own, which is turned off, and goes on
    waiting for the answer. Without this line a wrong address leaves no trace."""
    client = _client(await answering(answer))

    with emitted(mcp_client.logger) as records:
        connecting = asyncio.create_task(client.connect())
        async with asyncio.timeout(20):
            while not _failures(records) and not connecting.done():
                await asyncio.sleep(0.01)
        connecting.cancel()
        await asyncio.wait([connecting])

    (record,) = logged_errors(_failures(records), kind)
    assert record.levelno == logging.WARNING
    assert record.getMessage().startswith(
        f"MCP server Documents sent an answer that cannot be read: {kind} at "
    )
