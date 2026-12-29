import io
import json
import logging
import os
import re
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import timedelta

import pytest

from eneo.database import database
from eneo.files import unused_file_cleanup
from eneo.info_blobs import replaced_versions
from eneo.main.logging import SimpleLogger, get_logger
from eneo.main.request_context import (
    clear_request_context,
    get_request_context,
    set_request_context,
)
from eneo.object_content import file_icon_migration
from eneo.observability import debug_toggle, redaction
from tests.log_capture import SENTINEL, emitted


def test_simple_logger_respects_level_changes_after_logging(
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.DEBUG)
    logger = SimpleLogger("test.level_changes", level=logging.INFO, console=False)
    logger.addHandler(caplog.handler)

    logger.debug("disabled before")
    logger.setLevel(logging.DEBUG)
    logger.debug("enabled")
    logger.setLevel(logging.INFO)
    logger.debug("disabled after")

    assert [
        record.getMessage() for record in caplog.records if record.name == logger.name
    ] == ["enabled"]


def test_a_module_logger_writes_one_json_line_at_the_default_level():
    """In its own process: what matters is which loggers exist before the setup
    runs, and that the root logger gets a plain handler of its own."""
    program = """
import logging
early = logging.getLogger("eneo.imported.before.the.setup")
import eneo.main.logging
logging.basicConfig()
early.error("early module")
logging.getLogger("eneo.imported.after").info("late module")
logging.getLogger("eneo.imported.after").debug("too detailed")
"""
    run = subprocess.run(
        [sys.executable, "-c", program],
        env={**os.environ, "LOGLEVEL": "INFO", "JSON_LOGS": "true"},
        capture_output=True,
        text=True,
        check=True,
    )

    lines = [json.loads(line) for line in run.stdout.splitlines()]
    assert [(line["severity_text"], line["body"]) for line in lines] == [
        ("ERROR", "early module"),
        ("INFO", "late module"),
    ]
    assert "module" not in run.stderr


def test_console_lines_follow_stdout_when_it_is_redirected():
    """Both kinds of logger exist before the redirect, as they do when a
    command imports the application first."""
    loggers = (get_logger("eneo.app"), logging.getLogger("eneo.module"))
    result, diagnostics = io.StringIO(), io.StringIO()

    with redirect_stdout(result):
        with redirect_stdout(diagnostics):
            for logger in loggers:
                logger.critical("while redirected")
        for logger in loggers:
            logger.critical("afterwards")

    assert diagnostics.getvalue().count("while redirected") == 2
    assert result.getvalue().count("afterwards") == 2
    assert "while redirected" not in result.getvalue()


@pytest.mark.parametrize(
    ("command", "argument", "work", "result", "printed", "exit_code"),
    [
        (
            unused_file_cleanup,
            "preview",
            "_run_from_cli",
            unused_file_cleanup.UnusedFileSweepResult(dry_run=True, families=2),
            {
                "dry_run": True,
                "families": 2,
                "managed_bytes": 0,
                "families_by_tenant": {},
            },
            0,
        ),
        (
            replaced_versions,
            "status",
            "_run",
            ({"outcome": "complete"}, 0),
            {"outcome": "complete"},
            0,
        ),
        (
            replaced_versions,
            "run",
            "_run",
            ({"outcome": "incomplete"}, 3),
            {"outcome": "incomplete"},
            3,
        ),
        (
            file_icon_migration,
            "status",
            "_run",
            '{"state": "legacy_cleaned"}',
            {"state": "legacy_cleaned"},
            0,
        ),
        (
            file_icon_migration,
            "preflight",
            "_preflight",
            ('{"outcome": "blocked"}', 2),
            {"outcome": "blocked"},
            2,
        ),
    ],
)
def test_a_maintenance_command_prints_nothing_but_its_json_result(
    command, argument, work, result, printed, exit_code, monkeypatch, capsys
):
    async def logs_then_finishes(*_args, **_kwargs):
        # The one level that every LOGLEVEL lets through.
        get_logger("eneo.app").critical("app diagnostic")
        logging.getLogger("eneo.module").critical("module diagnostic")
        return result

    monkeypatch.setattr(command, work, logs_then_finishes)
    monkeypatch.setattr(sys, "argv", ["command", argument])

    try:
        command.main()
        code = 0
    except SystemExit as ended:
        code = ended.code or 0

    output = capsys.readouterr()
    assert json.loads(output.out) == printed
    assert code == exit_code
    assert "app diagnostic" in output.err
    assert "module diagnostic" in output.err


@pytest.mark.parametrize("password", [SENTINEL, f"first@{SENTINEL}"])
async def test_the_database_password_is_not_logged_when_the_pool_starts(password):
    """An unquoted "@" makes the rest of the password part of the host."""
    manager = database.DatabaseSessionManager()

    with emitted(database.logger) as records:
        manager.init(f"postgresql+asyncpg://eneo:{password}@db:5432/eneo")
        await manager.close()

    messages = [record.getMessage() for record in records]
    assert "Database pool initialized" in messages
    assert SENTINEL not in repr([record.__dict__ for record in records])


@pytest.mark.parametrize(
    ("loglevel", "printed"),
    [
        ("INFO", set()),
        (
            "DEBUG",
            {
                "MCP transport",
                "MCP session",
                "Pydantic",
                "LiteLLM",
                "LiteLLM Proxy",
                "LiteLLM Router",
            },
        ),
    ],
)
def test_other_packages_print_no_answer_they_cannot_read(
    loglevel: str, printed: set[str]
):
    """In its own process: the packages are imported after the setup has run."""
    program = """
import logging
import eneo.main.logging
import mcp.client.streamable_http, mcp.shared.session
from litellm._logging import verbose_logger, verbose_proxy_logger, verbose_router_logger
from pydantic import BaseModel

class Answer(BaseModel):
    tokens: int

mcp.client.streamable_http.logger.error("private answer: %s", "MCP transport")
session = compile("logging.warning('private answer: MCP session')", mcp.shared.session.__file__, "exec")
exec(session)
Answer.model_construct(tokens="private answer: Pydantic").model_dump()
for litellm in (verbose_logger, verbose_proxy_logger, verbose_router_logger):
    litellm.error("private answer: %s", litellm.name)
logging.error("a setting is missing")
"""
    run = subprocess.run(
        [sys.executable, "-c", program],
        env={**os.environ, "LOGLEVEL": loglevel, "JSON_LOGS": "true"},
        capture_output=True,
        text=True,
        check=True,
    )

    output = run.stdout + run.stderr
    assert set(re.findall(r"private answer: ([\w ]+)", output)) == printed
    # Eneo's settings report through the root logger.
    assert "a setting is missing" in output


class FakeRedisSuccess:
    def __init__(self):
        self.store: dict[str, str] = {}

    async def set(self, key, value, ex=None):  # noqa: ARG002
        self.store[key] = value

    async def delete(self, key):  # noqa: ARG002
        self.store.pop(key, None)

    async def get(self, key):
        return self.store.get(key)


class FakeRedisBroken(FakeRedisSuccess):
    def __init__(self):
        super().__init__()
        self.fail = True

    async def set(self, *args, **kwargs):  # noqa: ARG002
        raise RuntimeError("redis unavailable")


@pytest.mark.asyncio
async def test_debug_toggle_fallback_on_storage_failure():
    redis = FakeRedisBroken()

    # Should not raise even though redis.set fails
    flag = await debug_toggle.set_debug_flag(
        redis,
        enabled=True,
        enabled_by="test",
        duration=timedelta(minutes=5),
        reason="unit-test",
    )

    assert not flag.enabled

    # is_debug_enabled should also remain false
    assert not await debug_toggle.is_debug_enabled(redis)


def test_request_context_isolation():
    clear_request_context()
    set_request_context(correlation_id="abc", tenant_slug="tenant-a")
    snap_one = get_request_context()

    clear_request_context()
    snap_two = get_request_context()

    assert snap_one == {"correlation_id": "abc", "tenant_slug": "tenant-a"}
    assert snap_two == {}


def test_sanitize_payload_masks_sensitive_tokens():
    payload = {
        "client_secret": "super-secret",
        "email": "user@example.com",
        "nested": {"refresh_token": "bar"},
    }

    sanitized = redaction.sanitize_payload(payload)

    assert sanitized["client_secret"] == "[REDACTED]"
    assert sanitized["email"] == "user@example.com"
    # nested dicts currently pass through (future recursion can extend this)
    assert sanitized["nested"]["refresh_token"] == "bar"
