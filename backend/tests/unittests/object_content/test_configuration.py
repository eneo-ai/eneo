import logging
import os
from uuid import UUID

import pytest
from pydantic import ValidationError

from eneo.database.tables.object_content_table import InlineContentPayloads
from eneo.object_content import configuration
from eneo.object_content.configuration import (
    INLINE_PAYLOAD_CAPACITY_BYTES,
    ObjectContentCoreSettings,
    ObjectContentSettings,
    load_object_content_core_settings,
    load_object_content_settings,
    load_object_store_operator_settings,
)
from eneo.object_content.content import ObjectContentConfigurationError


def _clear_object_content_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.upper().startswith("OBJECT_CONTENT_"):
            monkeypatch.delenv(name, raising=False)


def test_explicit_object_content_settings_are_mandatory_and_fail_closed() -> None:
    with pytest.raises(ValidationError):
        ObjectContentSettings(_env_file=None)


def test_absent_object_store_environment_keeps_inline_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_object_content_environment(monkeypatch)

    assert load_object_content_settings() is None
    assert (
        load_object_content_core_settings().inline_maximum_bytes
        == INLINE_PAYLOAD_CAPACITY_BYTES
    )


def test_inline_capacity_fits_one_postgres_copy_row() -> None:
    """pg_dump writes each payload as hex text, two characters per byte."""

    assert 400 * 1024**2 < INLINE_PAYLOAD_CAPACITY_BYTES
    assert 2 * INLINE_PAYLOAD_CAPACITY_BYTES + 1024 < 1024**3


def test_inline_row_allowance_covers_the_payload_table_columns() -> None:
    """The capacity reserves room for these columns; a new one needs a review."""

    assert {column.name for column in InlineContentPayloads.__table__.columns} == {
        "content_id",
        "storage_kind",
        "payload",
        "created_at",
        "updated_at",
    }


_DEPRECATED_INLINE_LIMIT = "OBJECT_CONTENT_INLINE_MAXIMUM_BYTES"


@pytest.fixture(autouse=True)
def _capturable_configuration_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    # The application logger does not propagate to the root logger caplog reads.
    monkeypatch.setattr(
        configuration, "logger", logging.getLogger("test_object_content_configuration")
    )


def _deprecation_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and _DEPRECATED_INLINE_LIMIT in record.getMessage()
    ]


def test_unset_inline_limit_logs_no_deprecation_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _clear_object_content_environment(monkeypatch)

    with caplog.at_level(logging.WARNING):
        load_object_content_core_settings()

    assert _deprecation_warnings(caplog) == []


def test_set_inline_limit_still_applies_and_warns_that_it_is_deprecated(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _clear_object_content_environment(monkeypatch)
    monkeypatch.setenv(_DEPRECATED_INLINE_LIMIT, "10485760")

    with caplog.at_level(logging.WARNING):
        settings = load_object_content_core_settings()

    assert settings.inline_maximum_bytes == 10 * 1024**2
    [warning] = _deprecation_warnings(caplog)
    assert "deprecated" in warning
    assert "Admin > File storage" in warning
    assert "10485760" in warning
    assert "capped" not in warning


@pytest.mark.parametrize(
    "configured", [INLINE_PAYLOAD_CAPACITY_BYTES, INLINE_PAYLOAD_CAPACITY_BYTES + 1]
)
def test_inline_limit_at_or_above_capacity_starts_at_the_capacity(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    configured: int,
) -> None:
    _clear_object_content_environment(monkeypatch)
    monkeypatch.setenv(_DEPRECATED_INLINE_LIMIT.lower(), str(configured))

    with caplog.at_level(logging.WARNING):
        settings = load_object_content_core_settings()

    assert settings.inline_maximum_bytes == INLINE_PAYLOAD_CAPACITY_BYTES
    [warning] = _deprecation_warnings(caplog)
    assert "deprecated" in warning
    assert str(INLINE_PAYLOAD_CAPACITY_BYTES) in warning
    assert "capped" in warning


def test_every_settings_path_caps_the_inline_limit_at_the_capacity() -> None:
    """Direct construction (as the preflight does) caps like the loader."""

    settings = ObjectContentCoreSettings(
        _env_file=None, inline_maximum_bytes=INLINE_PAYLOAD_CAPACITY_BYTES + 1
    )

    assert settings.inline_maximum_bytes == INLINE_PAYLOAD_CAPACITY_BYTES


def test_inline_tuning_does_not_require_object_store_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_object_content_environment(monkeypatch)
    monkeypatch.setenv("OBJECT_CONTENT_INLINE_MAXIMUM_BYTES", "2097152")
    monkeypatch.setenv("OBJECT_CONTENT_INLINE_IO_CHUNK_BYTES", "65536")

    assert load_object_content_settings() is None
    assert load_object_content_core_settings() == ObjectContentCoreSettings(
        _env_file=None,
        inline_maximum_bytes=2 * 1024**2,
        inline_io_chunk_bytes=64 * 1024,
    )


def test_operator_guardrails_do_not_trigger_legacy_connection_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_object_content_environment(monkeypatch)
    monkeypatch.setenv("OBJECT_CONTENT_CONNECT_TIMEOUT_SECONDS", "7")

    assert load_object_content_settings() is None
    assert load_object_store_operator_settings().connect_timeout_seconds == 7


def test_partial_object_content_environment_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_object_content_environment(monkeypatch)
    monkeypatch.setenv("OBJECT_CONTENT_ENDPOINT_URL", "https://objects.example.test")

    with pytest.raises(
        ObjectContentConfigurationError, match="OBJECT_CONTENT_REGION: Field required"
    ):
        load_object_content_settings()


@pytest.mark.parametrize(
    ("variable", "value", "named"),
    [
        (
            "INLINE_IO_CHUNK_BYTES",
            str(INLINE_PAYLOAD_CAPACITY_BYTES + 1),
            ("INLINE_IO_CHUNK_BYTES", "INLINE_MAXIMUM_BYTES"),
        ),
        (
            "RECONCILIATION_RETRY_MAX_SECONDS",
            "1",
            ("RECONCILIATION_RETRY_MAX_SECONDS", "RECONCILIATION_RETRY_BASE_SECONDS"),
        ),
        ("CA_BUNDLE", "/no/such/bundle.pem", ("CA_BUNDLE",)),
        (
            "MULTIPART_THRESHOLD_BYTES",
            "1",
            ("MULTIPART_THRESHOLD_BYTES", "MULTIPART_PART_BYTES"),
        ),
        ("SPOOL_MEMORY_BYTES", "1", ("IO_CHUNK_BYTES", "SPOOL_MEMORY_BYTES")),
        (
            "DELETE_VISIBILITY_TIMEOUT_SECONDS",
            "1",
            ("DELETE_POLL_INTERVAL_SECONDS", "DELETE_VISIBILITY_TIMEOUT_SECONDS"),
        ),
        ("BINDING_CLAIM_SECONDS", "1", ("BINDING_CLAIM_SECONDS",)),
        ("RECONCILIATION_LEASE_SECONDS", "1", ("RECONCILIATION_LEASE_SECONDS",)),
        ("ENDPOINT_URL", "http://objects.example.test", ("ALLOW_INSECURE_HTTP=true",)),
    ],
)
def test_a_rule_between_settings_names_the_variables_to_change(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str, named: tuple[str, ...]
) -> None:
    _clear_object_content_environment(monkeypatch)
    environment = {
        "ENDPOINT_URL": "https://objects.example.test",
        "REGION": "local",
        "BUCKET": "eneo-content",
        "ACCESS_KEY_ID": "test-access",
        "SECRET_ACCESS_KEY": "test-secret",
        "DEPLOYMENT_ID": "a2d539af-fef0-42aa-a7f8-14376947be2c",
        "DELETE_POLL_INTERVAL_SECONDS": "1.5",
        variable: value,
    }
    for name, setting in environment.items():
        monkeypatch.setenv(f"OBJECT_CONTENT_{name}", setting)

    with pytest.raises(ObjectContentConfigurationError) as refused:
        load_object_content_settings()

    assert [
        name for name in named if f"OBJECT_CONTENT_{name}" in str(refused.value)
    ] == (list(named))


def test_object_content_configuration_accepts_private_reference_endpoint() -> None:
    settings = ObjectContentSettings(
        _env_file=None,
        endpoint_url="http://object-content:8333",
        region="local",
        bucket="eneo-content",
        access_key_id="test-access",
        secret_access_key="test-secret",
        deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
        allow_insecure_http=True,
    )

    assert settings.endpoint_url == "http://object-content:8333"
    assert settings.bucket == "eneo-content"
    assert settings.secret_access_key.get_secret_value() == "test-secret"
    assert "test-secret" not in repr(settings)


@pytest.mark.parametrize(
    "host",
    [
        "objects.example.test",
        # A full-width colon: the URL parser itself refuses it, quoting the URL.
        "objects.example.test\uff1a9000",
    ],
)
def test_rejected_endpoint_credentials_are_not_rendered_by_startup(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    # Keep both sentinels short enough that Pydantic cannot hide them through
    # its generic middle-of-value truncation.
    sentinel_username = "s3usr"
    sentinel_password = "p4ss"

    _clear_object_content_environment(monkeypatch)
    monkeypatch.setenv(
        "OBJECT_CONTENT_ENDPOINT_URL",
        f"https://{sentinel_username}:{sentinel_password}@{host}",
    )
    monkeypatch.setenv("OBJECT_CONTENT_REGION", "local")
    monkeypatch.setenv("OBJECT_CONTENT_BUCKET", "eneo-content")
    monkeypatch.setenv("OBJECT_CONTENT_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("OBJECT_CONTENT_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setenv(
        "OBJECT_CONTENT_DEPLOYMENT_ID",
        "a2d539af-fef0-42aa-a7f8-14376947be2c",
    )

    with pytest.raises(ObjectContentConfigurationError) as captured:
        load_object_content_settings()

    # A traceback shows the cause as well.
    rendered = f"{captured.value} {captured.value.__cause__}"
    assert "OBJECT_CONTENT_ENDPOINT_URL" in rendered
    assert sentinel_username not in rendered
    assert sentinel_password not in rendered


def test_binding_claim_covers_the_readiness_request_window() -> None:
    with pytest.raises(ValidationError, match="OBJECT_CONTENT_BINDING_CLAIM_SECONDS"):
        ObjectContentSettings(
            _env_file=None,
            endpoint_url="https://objects.example.test",
            region="local",
            bucket="eneo-content",
            access_key_id="test-access",
            secret_access_key="test-secret",
            deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
            readiness_timeout_seconds=10,
            binding_claim_seconds=24,
        )


@pytest.mark.parametrize(
    "endpoint_url",
    ("http://object-content:8333", "HTTP://object-content:8333"),
)
def test_object_content_configuration_rejects_unapproved_plain_http(
    monkeypatch: pytest.MonkeyPatch,
    endpoint_url: str,
) -> None:
    _clear_object_content_environment(monkeypatch)
    with pytest.raises(
        ValidationError, match="OBJECT_CONTENT_ALLOW_INSECURE_HTTP=true"
    ):
        ObjectContentSettings(
            _env_file=None,
            endpoint_url=endpoint_url,
            region="local",
            bucket="eneo-content",
            access_key_id="test-access",
            secret_access_key="test-secret",
            deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
        )


@pytest.mark.parametrize(
    "endpoint_url",
    (
        "https://objects.example.test:not-a-port",
        "https://objects.example.test:99999",
    ),
)
def test_endpoint_url_with_a_malformed_port_fails_typed_validation(
    endpoint_url: str,
) -> None:
    """A bad port is a validation error, not a later crash.

    urlparse defers port parsing, so without this check the malformed value
    passes validation and blows up wherever the port is first read — outside
    the typed contract, as an internal server error.
    """
    with pytest.raises(ValidationError, match="endpoint_url port"):
        ObjectContentSettings(
            _env_file=None,
            endpoint_url=endpoint_url,
            region="local",
            bucket="eneo-content",
            access_key_id="test-access",
            secret_access_key="test-secret",
            deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
        )


def test_deployment_tuning_has_no_hidden_business_ceiling() -> None:
    settings = ObjectContentSettings(
        _env_file=None,
        endpoint_url="http://object-content:8333",
        region="local",
        bucket="eneo-content",
        access_key_id="test-access",
        secret_access_key="test-secret",
        deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
        allow_insecure_http=True,
        connect_timeout_seconds=3_600,
        read_timeout_seconds=86_400,
        reconciliation_batch_size=1_000,
        reconciliation_lease_seconds=300_000,
        reconciliation_retry_max_seconds=86_400,
    )

    assert "maximum_size_bytes" not in ObjectContentSettings.model_fields
    assert settings.reconciliation_batch_size == 1_000
    assert settings.reconciliation_retry_max_seconds == 86_400


def test_reconciliation_batch_respects_the_portable_s3_page_bound() -> None:
    with pytest.raises(ValidationError, match="less than or equal to 1000"):
        ObjectContentSettings(
            _env_file=None,
            endpoint_url="http://object-content:8333",
            region="local",
            bucket="eneo-content",
            access_key_id="test-access",
            secret_access_key="test-secret",
            deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
            allow_insecure_http=True,
            reconciliation_batch_size=1_001,
        )


def test_multipart_envelope_respects_the_s3_object_size_bound() -> None:
    gibibyte = 1024**3
    tebibyte = 1024**4
    settings = ObjectContentSettings(
        _env_file=None,
        endpoint_url="http://object-content:8333",
        region="local",
        bucket="eneo-content",
        access_key_id="test-access",
        secret_access_key="test-secret",
        deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
        allow_insecure_http=True,
        multipart_part_bytes=5 * gibibyte,
        multipart_threshold_bytes=5 * gibibyte,
    )

    assert settings.maximum_multipart_bytes == 5 * tebibyte


def test_multipart_threshold_cannot_bypass_the_single_put_limit() -> None:
    gibibyte = 1024**3
    with pytest.raises(ValidationError, match="less than or equal to 5368709120"):
        ObjectContentSettings(
            _env_file=None,
            endpoint_url="http://object-content:8333",
            region="local",
            bucket="eneo-content",
            access_key_id="test-access",
            secret_access_key="test-secret",
            deployment_id=UUID("a2d539af-fef0-42aa-a7f8-14376947be2c"),
            allow_insecure_http=True,
            multipart_threshold_bytes=5 * gibibyte + 1,
        )
