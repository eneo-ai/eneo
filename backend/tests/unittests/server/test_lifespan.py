import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import eneo.server.dependencies.lifespan as lifespan_module
from eneo.main.logging import OTELJSONFormatter
from eneo.object_content.content import ObjectContentConfigurationError
from eneo.object_content.object_store_connection import (
    ObjectStoreConnectionDatabaseUnavailable,
    ObjectStoreCredentialDataInvalid,
)
from eneo.object_content.runtime import ObjectContentRuntime
from eneo.worker.worker import Worker
from tests.log_capture import SENTINEL, chained_error, emitted, logged_errors

REFUSAL = "Object content storage bucket 'files' has versioning enabled or suspended"


def _quoting_its_cause(error: Exception) -> Exception:
    """`error`, raised from a driver error whose text must stay out of the log."""
    try:
        raise error from ValueError(f"SELECT {SENTINEL}")
    except Exception as raised:
        return raised


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Every service startup() starts, replaced so that none is connected to."""
    settings = SimpleNamespace(
        openapi_only_mode=False,
        database_url="postgresql+asyncpg://unused",
        testing=True,
        encryption_key="unused",
    )
    monkeypatch.setattr(lifespan_module, "get_settings", lambda: settings)
    runtime = lifespan_module.object_content_runtime
    validate, init_jobs = AsyncMock(), AsyncMock()
    monkeypatch.setattr(lifespan_module.process_scratch, "start", MagicMock())
    monkeypatch.setattr(lifespan_module.sessionmanager, "init", MagicMock())
    monkeypatch.setattr(lifespan_module.sessionmanager, "close", AsyncMock())
    monkeypatch.setattr(runtime, "start", MagicMock())
    monkeypatch.setattr(runtime, "validate_configuration", validate)
    monkeypatch.setattr(runtime, "stop", AsyncMock())
    monkeypatch.setattr(lifespan_module.aiohttp_client, "start", MagicMock())
    monkeypatch.setattr(lifespan_module.aiohttp_client, "stop", AsyncMock())
    monkeypatch.setattr(lifespan_module.job_manager, "init", init_jobs)
    monkeypatch.setattr(lifespan_module, "init_predefined_roles", AsyncMock())
    return SimpleNamespace(object_storage=validate, jobs=init_jobs)


@pytest.mark.asyncio
async def test_connection_table_outage_does_not_stop_startup(
    services: SimpleNamespace,
) -> None:
    services.object_storage.side_effect = ObjectStoreConnectionDatabaseUnavailable(
        "test connection-table outage"
    )

    await lifespan_module.startup()

    lifespan_module.object_content_runtime.stop.assert_not_awaited()
    lifespan_module.sessionmanager.close.assert_not_awaited()
    lifespan_module.aiohttp_client.stop.assert_not_awaited()
    services.jobs.assert_awaited_once()


async def _start_api() -> None:
    async with lifespan_module.lifespan(MagicMock()):
        pytest.fail("A failed startup must not serve requests")


async def _start_worker() -> None:
    await Worker().startup({})


@pytest.mark.parametrize("start", [_start_api, _start_worker])
@pytest.mark.parametrize(
    ("service", "failure", "line"),
    [
        (
            "object_storage",
            _quoting_its_cause(ObjectContentConfigurationError(REFUSAL)),
            f"Startup failed: {REFUSAL}: ObjectContentConfigurationError <- ValueError",
        ),
        (
            "object_storage",
            _quoting_its_cause(ObjectStoreCredentialDataInvalid("Unreadable key")),
            "Startup failed: Unreadable key: "
            "ObjectStoreCredentialDataInvalid <- ValueError",
        ),
        (
            "jobs",
            chained_error(),
            "Startup failed: RuntimeError <- ValueError",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_failed_start_is_logged_once_with_the_reason_eneo_wrote(
    monkeypatch: pytest.MonkeyPatch,
    services: SimpleNamespace,
    start: Callable[[], Awaitable[None]],
    service: str,
    failure: Exception,
    line: str,
) -> None:
    monkeypatch.setattr("eneo.main.observability.init_observability", MagicMock())
    getattr(services, service).side_effect = failure

    with (
        emitted(lifespan_module.logger) as records,
        pytest.raises(type(failure)) as caught,
    ):
        await start()

    assert caught.value is failure
    [record] = logged_errors(records, type(failure).__name__)
    assert record.getMessage().startswith(f"{line} at ")
    assert SENTINEL not in OTELJSONFormatter().format(record)


@pytest.mark.parametrize(
    ("environment", "named"),
    [
        (
            {
                "OBJECT_CONTENT_ENDPOINT_URL": f"https://storage.example/{SENTINEL}",
                "OBJECT_CONTENT_BUCKET": "files",
                "OBJECT_CONTENT_ACCESS_KEY_ID": SENTINEL,
                "OBJECT_CONTENT_SECRET_ACCESS_KEY": SENTINEL,
                "OBJECT_CONTENT_DEPLOYMENT_ID": "7cbf4d29-5f0b-4f8e-9c63-0a4c3a1f1f0e",
            },
            "OBJECT_CONTENT_ENDPOINT_URL: endpoint_url must not contain a path, query, "
            "or fragment; OBJECT_CONTENT_REGION: Field required",
        ),
        (
            {
                "OBJECT_CONTENT_ENDPOINT_URL": "http://storage.example",
                "OBJECT_CONTENT_REGION": "local",
                "OBJECT_CONTENT_BUCKET": "files",
                "OBJECT_CONTENT_ACCESS_KEY_ID": SENTINEL,
                "OBJECT_CONTENT_SECRET_ACCESS_KEY": SENTINEL,
                "OBJECT_CONTENT_DEPLOYMENT_ID": "7cbf4d29-5f0b-4f8e-9c63-0a4c3a1f1f0e",
            },
            "plain HTTP requires OBJECT_CONTENT_ALLOW_INSECURE_HTTP=true on a private "
            "trusted network",
        ),
        (
            {"FILE_ICON_BACKFILL_BATCH_ROWS": "0"},
            "FILE_ICON_BACKFILL_BATCH_ROWS: Input should be greater than or equal to 1",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_setting_object_storage_refuses_is_named(
    monkeypatch: pytest.MonkeyPatch,
    services: SimpleNamespace,
    environment: dict[str, str],
    named: str,
) -> None:
    """The settings are read when the runtime starts, before it connects."""
    monkeypatch.setattr(
        lifespan_module, "object_content_runtime", ObjectContentRuntime()
    )
    for name in os.environ:
        if name.upper().startswith(("OBJECT_CONTENT_", "FILE_ICON_BACKFILL_")):
            monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    with (
        emitted(lifespan_module.logger) as records,
        pytest.raises(ObjectContentConfigurationError),
    ):
        await lifespan_module.startup()

    [record] = logged_errors(records, "ObjectContentConfigurationError")
    assert record.getMessage().startswith(
        f"Startup failed: Object storage settings are not valid: {named}: "
        "ObjectContentConfigurationError <- ValidationError at "
    )


@pytest.mark.asyncio
async def test_a_failed_cleanup_neither_hides_the_refusal_nor_stops_the_rest(
    services: SimpleNamespace,
) -> None:
    refusal = ObjectContentConfigurationError(REFUSAL)
    services.object_storage.side_effect = refusal
    runtime = lifespan_module.object_content_runtime
    runtime.stop.side_effect = RuntimeError(SENTINEL)

    with (
        emitted(lifespan_module.logger) as records,
        pytest.raises(ObjectContentConfigurationError) as caught,
    ):
        await lifespan_module.startup()

    assert caught.value is refusal
    lifespan_module.sessionmanager.close.assert_awaited_once()
    lifespan_module.aiohttp_client.stop.assert_awaited_once()
    lines = [record.getMessage() for record in logged_errors(records, chain="")]
    # Two failures: neither line blames the other.
    assert [line.partition(" at ")[0] for line in lines] == [
        "Closing object storage failed: RuntimeError",
        f"Startup failed: {REFUSAL}: ObjectContentConfigurationError",
    ]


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
