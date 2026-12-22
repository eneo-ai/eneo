from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import eneo.server.dependencies.lifespan as lifespan_module
from eneo.main.logging import OTELJSONFormatter
from eneo.object_content.content import ObjectContentConfigurationError
from eneo.object_content.object_store_connection import (
    ObjectStoreConnectionDatabaseUnavailable,
)
from tests.log_capture import SENTINEL, chained_error, emitted, logged_errors


@pytest.mark.asyncio
async def test_connection_table_outage_does_not_stop_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        openapi_only_mode=False,
        database_url="postgresql+asyncpg://unused",
        testing=True,
        encryption_key="unused",
    )
    monkeypatch.setattr(lifespan_module, "get_settings", lambda: settings)
    monkeypatch.setattr(lifespan_module.sessionmanager, "init", MagicMock())
    monkeypatch.setattr(lifespan_module.sessionmanager, "close", AsyncMock())
    monkeypatch.setattr(lifespan_module.object_content_runtime, "start", MagicMock())
    monkeypatch.setattr(
        lifespan_module.object_content_runtime,
        "validate_configuration",
        AsyncMock(
            side_effect=ObjectStoreConnectionDatabaseUnavailable(
                "test connection-table outage"
            )
        ),
    )
    monkeypatch.setattr(lifespan_module.object_content_runtime, "stop", AsyncMock())
    monkeypatch.setattr(lifespan_module.aiohttp_client, "start", MagicMock())
    monkeypatch.setattr(lifespan_module.aiohttp_client, "stop", AsyncMock())
    monkeypatch.setattr(lifespan_module.job_manager, "init", AsyncMock())
    monkeypatch.setattr(lifespan_module, "init_predefined_roles", AsyncMock())

    await lifespan_module.startup()

    lifespan_module.object_content_runtime.stop.assert_not_awaited()
    lifespan_module.sessionmanager.close.assert_not_awaited()
    lifespan_module.aiohttp_client.stop.assert_not_awaited()
    lifespan_module.job_manager.init.assert_awaited_once()


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (chained_error(), "RuntimeError <- ValueError"),
        (ObjectContentConfigurationError(SENTINEL), "ObjectContentConfigurationError"),
        (ConnectionRefusedError(SENTINEL), "ConnectionRefusedError"),
    ],
)
@pytest.mark.asyncio
async def test_failed_startup_logs_the_cause_without_quoting_it(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, reason: str
) -> None:
    monkeypatch.setattr(lifespan_module, "startup", AsyncMock(side_effect=failure))

    with (
        emitted(lifespan_module.logger) as records,
        pytest.raises(type(failure)) as caught,
    ):
        async with lifespan_module.lifespan(MagicMock()):
            pytest.fail("A failed startup must not serve requests")

    assert caught.value is failure
    [record] = logged_errors(records, reason)
    assert record.getMessage().startswith("Startup failed:")
    assert SENTINEL not in OTELJSONFormatter().format(record)
    if isinstance(failure, ObjectContentConfigurationError):
        assert "object storage" in record.getMessage()


@pytest.mark.asyncio
async def test_shutdown_drains_streamed_turns_before_closing_what_they_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The drains run while the loopback internal-MCP servers still answer,
    so a connection host attached to one can end gracefully, and before the
    database pool and HTTP clients close."""
    settings = SimpleNamespace(openapi_only_mode=False)
    monkeypatch.setattr(lifespan_module, "get_settings", lambda: settings)
    order: list[str] = []

    def step(name: str) -> AsyncMock:
        return AsyncMock(side_effect=lambda *a, **k: order.append(name))

    @asynccontextmanager
    async def internal_mcp() -> AsyncIterator[None]:
        order.append("internal-mcp up")
        yield
        order.append("internal-mcp down")

    monkeypatch.setattr(lifespan_module, "startup", step("startup"))
    monkeypatch.setattr(lifespan_module, "internal_mcp_lifespan", internal_mcp)
    monkeypatch.setattr(lifespan_module, "drain_background_saves", step("saves"))
    monkeypatch.setattr(lifespan_module, "drain_connection_hosts", step("mcp"))
    monkeypatch.setattr(lifespan_module.object_content_runtime, "stop", step("objects"))
    monkeypatch.setattr(lifespan_module.sessionmanager, "close", step("db"))
    monkeypatch.setattr(lifespan_module.aiohttp_client, "stop", step("http"))
    monkeypatch.setattr(lifespan_module.job_manager, "close", step("jobs"))
    monkeypatch.setattr(lifespan_module.websocket_manager, "shutdown", step("ws"))

    async with lifespan_module.lifespan(MagicMock()):
        order.append("serving")

    assert order[:3] == ["startup", "internal-mcp up", "serving"]
    assert order.index("saves") < order.index("internal-mcp down")
    assert order.index("mcp") < order.index("internal-mcp down")
    assert order.index("saves") < order.index("db")
    assert order.index("mcp") < order.index("db")
    assert order.index("mcp") < order.index("http")
