import json
import logging
import os
import subprocess
import sys
from datetime import timedelta

import pytest

from eneo.main.logging import SimpleLogger
from eneo.main.request_context import (
    clear_request_context,
    get_request_context,
    set_request_context,
)
from eneo.observability import debug_toggle, redaction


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
