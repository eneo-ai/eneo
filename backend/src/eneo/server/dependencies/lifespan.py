import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic import ValidationError

from eneo.database.database import sessionmanager
from eneo.internal_mcp import internal_mcp_lifespan
from eneo.jobs.job_manager import job_manager
from eneo.main import process_scratch
from eneo.main.aiohttp_client import aiohttp_client
from eneo.main.config import describe_configuration_errors, get_settings
from eneo.main.logging import get_logger
from eneo.main.stream_lifecycle import FINALIZATION_BUDGET_SECONDS
from eneo.mcp_servers.infrastructure.client.mcp_client import (
    drain_connection_hosts,
)
from eneo.object_content.content import (
    ObjectContentConfigurationError,
    ObjectContentUnavailableError,
)
from eneo.object_content.object_store_connection import (
    ObjectStoreConnectionDatabaseUnavailable,
    ObjectStoreConnectionError,
)
from eneo.object_content.runtime import object_content_runtime
from eneo.observability.error_log import log_error
from eneo.server.dependencies.predefined_roles import init_predefined_roles
from eneo.server.websockets.websocket_manager import websocket_manager
from eneo.sessions.session_service import drain_background_saves
from eneo.settings.encryption_service import EncryptionService

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await startup()
    # The loopback internal-MCP servers are mounted sub-apps; Starlette does
    # not run a mounted app's lifespan, so the parent must drive their session
    # managers. Skip in OpenAPI-only mode (no startup deps, no requests served).
    if get_settings().openapi_only_mode:
        yield
    else:
        async with internal_mcp_lifespan():
            yield
            # Streamed turns cut off by the shutdown finish their cleanup
            # while everything they use is still up: a connection host
            # attached to a loopback server ends gracefully only while that
            # server still answers, and the pools close in shutdown().
            await drain_streamed_turns()
    await shutdown()


async def startup():
    """Start the services the API and the workers share.

    A failure stops the process, so it is logged here, once for each of them.
    """
    try:
        await _start_services()
    except (ObjectContentConfigurationError, ObjectStoreConnectionError) as error:
        # Eneo's own sentence: it tells the operator what to change.
        log_error(logger, logging.ERROR, "Startup failed: %s", str(error), error=error)
        raise
    except Exception as error:
        # Any other message can quote a driver and its query parameters.
        log_error(logger, logging.ERROR, "Startup failed", error=error)
        raise


async def _start_services():
    settings = get_settings()
    # Skip all startup dependencies when in OpenAPI-only mode
    if settings.openapi_only_mode:
        return

    process_scratch.start()
    sessionmanager.init(settings.database_url)
    # PostgreSQL owns the optional administrator-managed connection, so it must
    # be available before object-content imports or loads that configuration.
    # The root encryption key remains deployment bootstrap material.
    encryption_key = None if settings.testing else settings.encryption_key
    try:
        object_content_runtime.start(encryption=EncryptionService(encryption_key))
    except ValidationError as error:
        problems = "; ".join(describe_configuration_errors(error, "OBJECT_CONTENT_"))
        raise ObjectContentConfigurationError(
            f"Object storage settings are not valid: {problems}"
        ) from error
    aiohttp_client.start()
    refusal: Exception | None = None
    try:
        await object_content_runtime.validate_configuration()
    except ObjectStoreConnectionDatabaseUnavailable:
        # Connection metadata lives in PostgreSQL. Treat an outage there like
        # any other transient storage dependency failure and retry through
        # readiness and reconciliation after startup.
        pass
    except (ObjectContentConfigurationError, ObjectStoreConnectionError) as error:
        refusal = error
    except ObjectContentUnavailableError:
        # A transient database/store outage is a readiness failure. The process
        # remains live and retries the binding check on readiness and every
        # reconciliation attempt.
        pass
    if refusal is not None:
        # Not in the handler: an error while closing would be logged as if the
        # refusal had caused it.
        await _close_after_refused_start()
        raise refusal
    await job_manager.init()

    # init predefined roles
    await init_predefined_roles()


async def _close_after_refused_start():
    """Close what the start had opened. One that cannot close is logged: it must
    neither replace the refusal nor keep the others open."""
    for service, close in (
        ("object storage", object_content_runtime.stop),
        ("the database pool", sessionmanager.close),
        ("the HTTP client", aiohttp_client.stop),
    ):
        try:
            await close()
        except Exception as error:
            log_error(logger, logging.ERROR, "Closing %s failed", service, error=error)


async def drain_streamed_turns():
    """Finish the cleanup of turns cut off by the shutdown.

    The saves scheduled on abort need the database, the MCP connections
    their HTTP clients and the loopback internal-MCP servers: this runs
    before any of them close.
    """
    await drain_background_saves(FINALIZATION_BUDGET_SECONDS)
    await drain_connection_hosts(FINALIZATION_BUDGET_SECONDS)


async def shutdown():
    settings = get_settings()
    # Skip all shutdown dependencies when in OpenAPI-only mode
    if settings.openapi_only_mode:
        return

    await object_content_runtime.stop()
    await sessionmanager.close()
    await aiohttp_client.stop()
    await job_manager.close()
    await websocket_manager.shutdown()
    process_scratch.stop()
