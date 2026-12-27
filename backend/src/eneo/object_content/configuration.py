import os
from pathlib import Path
from typing import Literal, Self, TypeVar
from urllib.parse import urlparse
from uuid import UUID

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from eneo.main.config import describe_configuration_errors
from eneo.main.logging import get_logger
from eneo.object_content.content import ObjectContentConfigurationError

_DEFAULT_PORTS = {"http": 80, "https": 443}


def canonical_endpoint_origin(endpoint_url: str) -> str:
    """Return an endpoint's identity, for deciding if two name one place.

    Hostnames are case-insensitive and a default port is implicit, so
    ``https://HOST``, ``https://host:443`` and ``https://host/`` all address
    the same destination. Comparing raw strings would let one of those pass
    as a different destination than another. This is used only to compare
    endpoints — never to rewrite what is stored or contacted.
    """
    parsed = urlparse(endpoint_url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if ":" in host:  # IPv6 literal, which needs its brackets back
        host = f"[{host}]"
    port = parsed.port
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


_MEBIBYTE = 1024 * 1024
_MINIMUM_MULTIPART_PART_BYTES = 5 * _MEBIBYTE
_MAXIMUM_MULTIPART_PART_BYTES = 5 * 1024 * _MEBIBYTE
_MAXIMUM_MULTIPART_PARTS = 10_000
_MAXIMUM_S3_OBJECT_BYTES = 5 * 1024 * 1024 * _MEBIBYTE
_MAXIMUM_S3_PAGE_SIZE = 1_000
# PostgreSQL byteaout doubles payload bytes; COPY (including pg_dump) must fit
# that text plus the row in MaxAllocSize (see varlena.c, stringinfo.c, copyto.c).
# The allowance covers UUID, storage kind, timestamps and COPY framing. Keep
# its column-set test in sync when inline_content_payloads gains columns.
_POSTGRES_MAX_ALLOC_SIZE = 2**30 - 1
_INLINE_ROW_TEXT_ALLOWANCE = 1024
INLINE_PAYLOAD_CAPACITY_BYTES = (
    _POSTGRES_MAX_ALLOC_SIZE - 1 - _INLINE_ROW_TEXT_ALLOWANCE
) // 2
_DEPRECATED_INLINE_LIMIT_VARIABLE = "OBJECT_CONTENT_INLINE_MAXIMUM_BYTES"

logger = get_logger(__name__)


class ObjectContentCoreSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OBJECT_CONTENT_",
        env_file=None,
        extra="forbid",
        hide_input_in_errors=True,
    )

    # Without a value, a file stored in the database may be as large as
    # PostgreSQL can hold and dump; the upload policy in Admin > File storage
    # is the business limit. A set value is deprecated, still lowers the
    # ceiling, and is capped at the capacity rather than refusing to start.
    inline_maximum_bytes: int = Field(default=INLINE_PAYLOAD_CAPACITY_BYTES, ge=1)
    inline_io_chunk_bytes: int = Field(default=256 * 1024, ge=1)
    reconciliation_batch_size: int = Field(
        default=100,
        ge=1,
        le=_MAXIMUM_S3_PAGE_SIZE,
    )
    reconciliation_concurrency: int = Field(default=4, ge=1, le=32)
    reconciliation_lease_seconds: int = Field(default=300, ge=1)
    reconciliation_retry_base_seconds: int = Field(default=30, ge=1)
    reconciliation_retry_max_seconds: int = Field(default=3600, ge=1)
    pending_stale_seconds: int = Field(default=300, ge=1)

    @field_validator("inline_maximum_bytes")
    @classmethod
    def cap_inline_maximum_at_capacity(cls, value: int) -> int:
        return min(value, INLINE_PAYLOAD_CAPACITY_BYTES)

    @model_validator(mode="after")
    def validate_core_bounds(self) -> Self:
        if self.inline_io_chunk_bytes > self.inline_maximum_bytes:
            raise ValueError(
                "OBJECT_CONTENT_INLINE_IO_CHUNK_BYTES must not exceed "
                "OBJECT_CONTENT_INLINE_MAXIMUM_BYTES"
            )
        if (
            self.reconciliation_retry_max_seconds
            < self.reconciliation_retry_base_seconds
        ):
            raise ValueError(
                "OBJECT_CONTENT_RECONCILIATION_RETRY_MAX_SECONDS must be at least "
                "OBJECT_CONTENT_RECONCILIATION_RETRY_BASE_SECONDS"
            )
        return self


class ObjectStoreOperatorSettings(BaseSettings):
    """Fixed deployment guardrails that are not administrator policy."""

    model_config = SettingsConfigDict(
        env_prefix="OBJECT_CONTENT_",
        env_file=None,
        extra="forbid",
        hide_input_in_errors=True,
    )

    allow_insecure_http: bool = False
    ca_bundle: Path | None = None
    connect_timeout_seconds: float = Field(default=5.0, gt=0)
    read_timeout_seconds: float = Field(default=60.0, gt=0)
    sdk_max_attempts: int = Field(default=3, ge=1)
    readiness_timeout_seconds: float = Field(default=2.0, gt=0)
    readiness_max_attempts: int = Field(default=1, ge=1)
    binding_claim_seconds: int = Field(default=30, ge=1)
    io_chunk_bytes: int = Field(default=256 * 1024, ge=1)
    spool_memory_bytes: int = Field(default=8 * _MEBIBYTE, ge=1)
    multipart_part_bytes: int = Field(
        default=8 * _MEBIBYTE,
        ge=_MINIMUM_MULTIPART_PART_BYTES,
        le=_MAXIMUM_MULTIPART_PART_BYTES,
    )
    multipart_threshold_bytes: int = Field(
        default=16 * _MEBIBYTE,
        ge=1,
        le=_MAXIMUM_MULTIPART_PART_BYTES,
    )
    delete_visibility_timeout_seconds: int = Field(default=30, ge=1)
    delete_poll_interval_seconds: float = Field(default=0.25, gt=0)
    orphan_grace_seconds: int = Field(default=3600, ge=1)

    @model_validator(mode="after")
    def validate_operator_bounds(self) -> Self:
        if self.ca_bundle is not None and not self.ca_bundle.is_file():
            raise ValueError(
                "OBJECT_CONTENT_CA_BUNDLE must name a readable regular file"
            )
        if self.multipart_threshold_bytes < self.multipart_part_bytes:
            raise ValueError(
                "OBJECT_CONTENT_MULTIPART_THRESHOLD_BYTES must be at least "
                "OBJECT_CONTENT_MULTIPART_PART_BYTES"
            )
        if self.io_chunk_bytes > self.spool_memory_bytes:
            raise ValueError(
                "OBJECT_CONTENT_IO_CHUNK_BYTES must not exceed "
                "OBJECT_CONTENT_SPOOL_MEMORY_BYTES"
            )
        if self.delete_poll_interval_seconds > self.delete_visibility_timeout_seconds:
            raise ValueError(
                "OBJECT_CONTENT_DELETE_POLL_INTERVAL_SECONDS must not exceed "
                "OBJECT_CONTENT_DELETE_VISIBILITY_TIMEOUT_SECONDS"
            )
        if self.binding_claim_seconds < self.readiness_request_budget_seconds:
            raise ValueError(
                "OBJECT_CONTENT_BINDING_CLAIM_SECONDS must cover the configured "
                "readiness request window"
            )
        return self

    @property
    def sdk_request_budget_seconds(self) -> float:
        """Bound one SDK request, including retries and a scheduling margin."""
        return (
            self.sdk_max_attempts
            * (self.connect_timeout_seconds + self.read_timeout_seconds)
            + 5
        )

    @property
    def readiness_request_budget_seconds(self) -> float:
        """Bound one binding probe or mutation, including scheduling margin."""
        return self.readiness_max_attempts * (2 * self.readiness_timeout_seconds) + 5

    @property
    def maximum_multipart_bytes(self) -> int:
        """Return the portable S3 multipart protocol envelope."""
        return min(
            self.multipart_part_bytes * _MAXIMUM_MULTIPART_PARTS,
            _MAXIMUM_S3_OBJECT_BYTES,
        )


class ObjectContentSettings(ObjectContentCoreSettings, ObjectStoreOperatorSettings):
    endpoint_url: str
    region: str = Field(min_length=1, max_length=128)
    bucket: str = Field(min_length=3, max_length=63)
    access_key_id: SecretStr
    secret_access_key: SecretStr
    deployment_id: UUID
    addressing_style: Literal["path", "virtual"] = "path"

    @field_validator("endpoint_url")
    @classmethod
    def validate_endpoint_url(cls, value: str) -> str:
        try:
            parsed = urlparse(value)
        except ValueError:
            # The parser's own message can quote the URL with its credentials.
            raise ValueError("endpoint_url must be an absolute HTTP(S) URL") from None
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("endpoint_url must be an absolute HTTP(S) URL")
        try:
            # urlparse defers port parsing to this access, so a malformed
            # port would otherwise surface later, outside the typed
            # validation contract every consumer of this field relies on.
            parsed.port
        except ValueError:
            raise ValueError(
                "endpoint_url port must be a number between 1 and 65535"
            ) from None
        if parsed.username or parsed.password:
            raise ValueError("endpoint_url must not contain credentials")
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError("endpoint_url must not contain a path, query, or fragment")
        return value.removesuffix("/")

    @field_validator("bucket")
    @classmethod
    def validate_bucket(cls, value: str) -> str:
        if not value[0].isalnum() or not value[-1].isalnum():
            raise ValueError("bucket must start and end with a letter or digit")
        if any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789.-"
            for character in value
        ):
            raise ValueError("bucket must use the portable S3 bucket-name subset")
        if ".." in value:
            raise ValueError("bucket must not contain adjacent periods")
        return value

    @field_validator("access_key_id", "secret_access_key")
    @classmethod
    def validate_credentials(cls, value: SecretStr) -> SecretStr:
        credential = value.get_secret_value()
        if not credential or len(credential) > 1024:
            raise ValueError("object-content credentials must be non-empty and bounded")
        return value

    @model_validator(mode="after")
    def validate_transport(self) -> Self:
        if (
            urlparse(self.endpoint_url).scheme == "http"
            and not self.allow_insecure_http
        ):
            raise ValueError(
                "plain HTTP requires OBJECT_CONTENT_ALLOW_INSECURE_HTTP=true on a "
                "private trusted network"
            )
        if self.reconciliation_lease_seconds < self.sdk_request_budget_seconds:
            raise ValueError(
                "OBJECT_CONTENT_RECONCILIATION_LEASE_SECONDS must cover the configured "
                "SDK retry window"
            )
        return self

    @property
    def signing_region(self) -> str:
        """Return the endpoint's signing scope, not a data-residency choice."""
        return self.region

    @property
    def object_key_prefix(self) -> str:
        return f"v1/{self.deployment_id.hex}/"


SettingsT = TypeVar("SettingsT", bound=BaseSettings)


def read_settings(model: type[SettingsT]) -> SettingsT:
    """``model`` from the environment; refuses naming the variables that are wrong."""
    try:
        return model()
    except ValidationError as error:
        prefix = model.model_config.get("env_prefix", "")
        problems = "; ".join(describe_configuration_errors(error, prefix))
        raise ObjectContentConfigurationError(
            f"Object storage settings are not valid: {problems}"
        ) from error


def load_object_content_settings() -> ObjectContentSettings | None:
    connection_fields = {
        "endpoint_url",
        "region",
        "bucket",
        "access_key_id",
        "secret_access_key",
        "deployment_id",
        "addressing_style",
    }
    remote_environment_names = {
        f"OBJECT_CONTENT_{name.upper()}" for name in connection_fields
    }
    if not any(name.upper() in remote_environment_names for name in os.environ):
        return None
    return read_settings(ObjectContentSettings)


def load_object_content_core_settings() -> ObjectContentCoreSettings:
    settings = read_settings(ObjectContentCoreSettings)
    if any(name.upper() == _DEPRECATED_INLINE_LIMIT_VARIABLE for name in os.environ):
        _warn_deprecated_inline_limit(settings.inline_maximum_bytes)
    return settings


def _warn_deprecated_inline_limit(inline_maximum_bytes: int) -> None:
    if inline_maximum_bytes == INLINE_PAYLOAD_CAPACITY_BYTES:
        effect = (
            "Its value is at or above the most PostgreSQL holds per file, so "
            f"the ceiling is capped at {INLINE_PAYLOAD_CAPACITY_BYTES} bytes."
        )
    else:
        effect = (
            "It still limits each file stored in the database to "
            f"{inline_maximum_bytes} bytes, below the upload policy if the "
            "policy is higher."
        )
    logger.warning(
        "%s is deprecated. %s Set upload limits in Admin > File storage and "
        "remove the variable from the environment.",
        _DEPRECATED_INLINE_LIMIT_VARIABLE,
        effect,
    )


def load_object_store_operator_settings() -> ObjectStoreOperatorSettings:
    return read_settings(ObjectStoreOperatorSettings)
