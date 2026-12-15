import ipaddress
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, urlsplit

import tzdata
from pydantic import (
    Field,
    ValidationError,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from eneo.main.removed_env import (
    OIDC_STORED_MODE_GUIDE_URL,
    UPGRADE_GUIDE_URL,
    check_removed_variables,
)

# Version manifest lookup:
# - Docker: Package is installed with --no-editable, so __file__ points to site-packages.
#   The manifest is placed at /app/.release-please-manifest.json by inject-backend-version.sh
# - Local dev: __file__ points to source tree, so we traverse up from this file's location
#   (src/eneo/main/config.py -> 4 levels up -> backend/.release-please-manifest.json)
_DOCKER_MANIFEST = Path("/app/.release-please-manifest.json")
_LOCAL_MANIFEST = (
    Path(__file__).resolve().parent.parent.parent.parent
    / ".release-please-manifest.json"
)
_PROCESS_STARTED_AT = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
_BUILD_ID_ENV_VARS = ("GIT_COMMIT", "BUILD_ID")


# The IANA catalog includes aliases and excludes host-specific TZif files such as posixrules.
_IANA_TIME_ZONES = frozenset(
    files(tzdata).joinpath("zones").read_text(encoding="utf-8").splitlines()
)

URL_SIGNING_KEY_MINIMUM_BYTES = 32
# Absolute upper bound for a login session; a longer-lived captured token
# would stay replayable for as long. 1440 (24 hours) is the recommended value.
JWT_EXPIRY_TIME_MAXIMUM_MINUTES = 30 * 24 * 60

# The hosts that name this machine, as urlsplit reports them (lowercase, IPv6
# without brackets). A request to them stays on the machine, and a page served
# from them runs on the user's own machine.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


# Printable ASCII without space, backslash, "?" or "#": a browser reads the
# scheme and authority of such a URL as written, while it would encode, trim or
# reinterpret anything else, and the view links append a path and a query to it.
_BROWSER_LITERAL_URL = re.compile(r"[!-~]+")
_HOST_LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")
# WHATWG parses a host whose last label is a number (decimal or 0x hex) as IPv4.
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")


def serialize_origin(url: str) -> str | None:
    """The origin of an absolute http(s) URL, serialized as a browser does.

    Scheme and host lowercase, an IPv6 host compressed and in brackets, a
    default port dropped; credentials, path, query and fragment are not part of
    an origin. None when the URL has no http(s) origin. It normalizes, it does
    not validate: the validators below decide which origins are acceptable.
    """
    try:
        parts = urlsplit(url.strip())
        port = parts.port
        host = parts.hostname  # lowercased by urlsplit
        if parts.scheme not in ("http", "https") or not host:
            return None
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host).compressed}]"
    except ValueError:
        return None
    default_port = 443 if parts.scheme == "https" else 80
    authority = host if port in (None, default_port) else f"{host}:{port}"
    return f"{parts.scheme}://{authority}"


def validate_content_base_url(url: str) -> str:
    """An absolute http(s) URL whose origin is stored the way a browser serializes it.

    The content origin is framed, compared with the Host header and put in a
    CSP, so every reader must agree on it: the host is lowercased, an IPv6
    address compressed and a default port dropped, and any authority a browser
    would rewrite differently is refused. The path is kept as written; it is
    only the prefix of the view links. Non-ASCII hosts are refused rather than
    IDNA-encoded: Python's codec and the browser's UTS #46 mapping differ (ß).
    The check guarantees agreement, not reachability: a malformed punycode
    label fails closed in the browser like any host that does not resolve.
    Messages never repeat the URL.
    """
    url = url.strip()
    if not _BROWSER_LITERAL_URL.fullmatch(url) or any(c in url for c in "\\?#"):
        raise ValueError(
            "must be printable ASCII without spaces, backslashes, a query or a "
            "fragment; write an international host name in punycode (xn--...)"
        )
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("is not a valid URL") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an absolute http or https URL")
    if "@" in parts.netloc:
        raise ValueError("must not contain credentials")
    host = parts.hostname  # lowercased by urlsplit
    try:
        if parts.netloc.startswith("["):
            address = ipaddress.IPv6Address(host)
            if address.scope_id or address.ipv4_mapped:
                raise ValueError
            host = f"[{address.compressed}]"
        elif _NUMERIC_LABEL.fullmatch(host.rsplit(".", 1)[-1]):
            # Dotted decimal only: no hex, octal or shortened forms.
            host = str(ipaddress.IPv4Address(host))
        elif not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
            raise ValueError
    except ValueError:
        raise ValueError(
            "must name a DNS host, a dotted-decimal IPv4 address or a bracketed "
            "IPv6 address"
        ) from None
    default_port = 443 if parts.scheme == "https" else 80
    authority = host if port in (None, default_port) else f"{host}:{port}"
    return f"{parts.scheme}://{authority}{parts.path}"


def validate_public_origin(origin: str | None) -> str | None:
    """
    Validate and normalize public origin.

    Rules:
    - Must be HTTPS (production security); http only for a loopback host
    - Must have hostname, without wildcards
    - No path, query, or fragment allowed
    - Normalize: serialized as a browser does (serialize_origin)

    Args:
        origin: Raw origin string (e.g., "https://Example.com/")

    Returns:
        str | None: Normalized origin or None if input was None

    Raises:
        ValueError: Invalid origin format

    Examples:
        >>> validate_public_origin("https://Stockholm.Eneo.se/")
        "https://stockholm.eneo.se"

        >>> validate_public_origin("http://insecure.com")
        ValueError: public_origin must use https://
    """
    if origin is None:
        return None

    # Explicitly reject empty string (after stripping whitespace)
    origin = origin.strip()
    if not origin:
        raise ValueError("public_origin cannot be an empty string")
    parsed = urlparse(origin)
    # A wildcard host can never equal the origin of a request.
    if "*" in (parsed.hostname or ""):
        raise ValueError(f"public_origin must not include wildcards: {origin}")

    # Validate HTTPS scheme (allow http://localhost for development)
    is_localhost = parsed.hostname in LOOPBACK_HOSTS
    if parsed.scheme != "https" and not (parsed.scheme == "http" and is_localhost):
        raise ValueError(
            f"public_origin must use https:// (or http://localhost for development), got: {origin}"
        )

    # Validate hostname exists
    if not parsed.hostname:
        raise ValueError(f"public_origin missing hostname: {origin}")

    # Validate no path (except "/" which we'll strip)
    if parsed.path not in ("", "/"):
        raise ValueError(f"public_origin must not include path: {origin}")

    # Validate no query or fragment
    if parsed.query or parsed.fragment:
        raise ValueError(f"public_origin must not include query or fragment: {origin}")

    serialized = serialize_origin(origin)
    if serialized is None:
        raise ValueError(f"public_origin is not a valid URL: {origin}")
    return serialized


def validate_redirect_uri(uri: str | None) -> str | None:
    """
    Validate and normalize a full redirect URI for OIDC flows.

    Rules:
    - Must be HTTPS (or http://localhost for development)
    - Must include a hostname and a path
    - Must not include query parameters or fragment
    - Must not include wildcard hostnames
    - Normalize: lowercase scheme + host, strip trailing slash from path
    """
    if uri is None:
        return None

    uri = uri.strip()
    if not uri:
        raise ValueError("redirect_uri cannot be an empty string")

    parsed = urlparse(uri)
    if "*" in (parsed.hostname or ""):
        raise ValueError(f"redirect_uri must not include wildcards: {uri}")

    is_localhost = parsed.hostname in LOOPBACK_HOSTS
    if parsed.scheme != "https" and not (parsed.scheme == "http" and is_localhost):
        raise ValueError(
            "redirect_uri must use https:// "
            f"(or http://localhost for development), got: {uri}"
        )

    if not parsed.hostname:
        raise ValueError(f"redirect_uri missing hostname: {uri}")

    path = parsed.path or ""
    if not path or not path.startswith("/"):
        raise ValueError(f"redirect_uri must include an absolute path: {uri}")

    if parsed.query or parsed.fragment:
        raise ValueError(f"redirect_uri must not include query or fragment: {uri}")

    origin = serialize_origin(uri)
    if origin is None:
        raise ValueError(f"redirect_uri is not a valid URL: {uri}")
    return f"{origin}{path.rstrip('/') or '/'}"


def canonicalize_legacy_redirect_path(path: str | None) -> str | None:
    """Canonicalize legacy redirect paths before strict validation.

    This preserves strict validation for new writes while allowing reads/migrations
    to normalize old values that previously slipped through, such as trailing slashes
    or query/fragment suffixes.
    """
    if path is None:
        return None

    path = path.strip()
    if not path:
        return path

    parsed = urlparse(path)
    if parsed.scheme or parsed.netloc:
        return path

    normalized_path = parsed.path or ""
    if not normalized_path.startswith("/"):
        return path

    return normalized_path.rstrip("/") or "/"


def validate_redirect_path(path: str | None) -> str | None:
    """Validate and normalize a redirect path used to build redirect_uri."""
    if path is None:
        return None

    path = path.strip()
    if not path:
        raise ValueError("redirect_path cannot be an empty string")

    parsed = urlparse(path)
    if parsed.scheme or parsed.netloc:
        raise ValueError(f"redirect_path must be a path only, got: {path}")

    normalized_path = parsed.path or ""
    if not normalized_path.startswith("/"):
        raise ValueError("redirect_path must start with /")

    if parsed.query or parsed.fragment:
        raise ValueError("redirect_path must not include query or fragment")

    if normalized_path != "/" and normalized_path.endswith("/"):
        raise ValueError("redirect_path must not end with /")

    return normalized_path


def _set_app_version():
    # Try Docker path first, then local dev path
    manifest_path = _DOCKER_MANIFEST if _DOCKER_MANIFEST.exists() else _LOCAL_MANIFEST

    try:
        with open(manifest_path) as f:
            manifest_data = json.load(f)

        version = manifest_data["."]
        if os.environ.get("DEV", False):
            return f"{version}-dev"

        return version
    except FileNotFoundError:
        for env_var in _BUILD_ID_ENV_VARS:
            build_id = os.environ.get(env_var)
            if build_id:
                return f"DEV-{build_id[:12]}"
        return f"DEV-{_PROCESS_STARTED_AT}"


_DEVELOPMENT_ENVIRONMENTS = frozenset({"development", "local", "dev"})
_SHAREPOINT_FIXTURE_ALLOWED_ENVIRONMENTS = _DEVELOPMENT_ENVIRONMENTS | {"test"}


class Settings(BaseSettings):
    # Never echo settings values in validation errors: the environment holds
    # secrets, and a failed startup must not print them.
    model_config = SettingsConfigDict(
        env_file=".env", extra="allow", hide_input_in_errors=True
    )

    app_version: str = _set_app_version()
    app_revision: str = "unknown"

    # Environment setting (development, staging, production)
    # Controls error detail exposure in API responses
    environment: str = "production"

    @property
    def is_development(self) -> bool:
        """Local development or test: verbose errors and developer tools."""
        return self.environment.strip().lower() in _DEVELOPMENT_ENVIRONMENTS

    # Explicit opt-in for the development-only SharePoint fixture API. Runtime
    # environment checks provide a second guard so fixture data cannot be
    # enabled in staging or production by setting this flag alone.
    sharepoint_fixture_mode_enabled: bool = False

    @property
    def sharepoint_fixture_mode_active(self) -> bool:
        """Whether every safety guard for SharePoint fixture data is active."""
        return (
            self.sharepoint_fixture_mode_enabled
            and self.environment.strip().lower()
            in _SHAREPOINT_FIXTURE_ALLOWED_ENVIRONMENTS
        )

    # OpenAPI-only mode flag
    openapi_only_mode: bool = False

    # Api keys and model urls
    infinity_url: Optional[str] = None
    vllm_model_url: Optional[str] = None
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    ovhcloud_api_key: Optional[str] = None
    mistral_api_key: Optional[str] = None
    vllm_api_key: Optional[str] = None
    eneo_super_api_key: Optional[str] = None

    # Infrastructure dependencies
    postgres_user: str
    postgres_host: str
    postgres_password: str
    postgres_port: int
    postgres_db: str
    redis_host: str
    redis_port: int
    redis_db: int = 0
    # Optional Redis authentication. Unset or blank connects without
    # credentials; a username requires a password (Redis ACL user).
    redis_username: str | None = None
    redis_password: str | None = None
    # Redis connection resilience defaults
    # Safe defaults avoid aggressive timeouts during transient network blips
    redis_conn_timeout: int = 5
    redis_conn_retries: int = 5
    redis_conn_retry_delay: int = 2
    redis_retry_on_timeout: bool = True
    redis_socket_keepalive: bool = True
    redis_health_check_interval: int = 30
    redis_max_connections: int | None = None
    # How long a command waits for a free connection when REDIS_MAX_CONNECTIONS
    # bounds its pool. Unset waits up to REDIS_CONN_TIMEOUT.
    redis_pool_wait_timeout: int | None = None
    # MCP tool approval configuration
    mcp_tool_approval_timeout_seconds: int = 300
    mcp_tool_approval_ttl_seconds: int = 305
    mcp_tool_approval_denial_reason_max_length: int = 200
    mcp_client_connect_timeout_seconds: int = 30
    mcp_client_list_tools_timeout_seconds: int = 30
    mcp_client_call_timeout_seconds: int = 60
    # Shared execution budget of one orchestrated group-chat question. The
    # orchestrator and its serial specialists spend the same counters; the
    # reserves are kept for the orchestrator's own final synthesis so an
    # exhausted budget still ends in an answer that names its gaps. Time
    # spent waiting for a user's tool approval does not count.
    orchestration_max_consultations: int = 6
    orchestration_max_model_requests: int = 24
    orchestration_max_tool_calls: int = 48
    orchestration_max_request_bytes: int = 4 * 1024 * 1024
    orchestration_max_output_characters: int = 100_000
    orchestration_timeout_seconds: float = 180
    orchestration_consultation_timeout_seconds: float = 60
    orchestration_reserved_model_requests: int = 2
    orchestration_reserved_output_characters: int = 8_000
    orchestration_reserved_seconds: float = 20
    # Tool-call budget for the built-in image generation provider. Image
    # models routinely take longer than a general MCP tool call.
    image_generation_timeout_seconds: int = 240
    # Upper bound for one rerank call to a provider, starting with the
    # registration-time connection test.
    rerank_request_timeout_seconds: int = 10
    # Model responses with tool calls that one chat turn may make before the
    # model must answer from what it gathered. Parallel calls in one response
    # count once.
    max_tool_rounds: int = Field(default=40, gt=0)
    # Tool calls one model response may run. Further calls in the same response
    # are refused, so a burst of parallel calls cannot flood a server.
    max_tool_calls_per_round: int = Field(default=10, gt=0)
    # Tool calls one chat turn may run in total before the model must answer
    # from what it gathered.
    max_tool_calls_per_turn: int = Field(default=60, gt=0)
    # Upper bound for each wait on a completion provider: connecting, the
    # response, and in a stream each next chunk. A slow model that keeps
    # streaming is never cut off; a provider that stops answering is.
    completion_request_timeout_seconds: float = Field(default=600, gt=0)
    # The deployment's time zone, as an IANA name. No user, tenant or client
    # supplies a zone, so every completion is told today's date in this one,
    # and the bundled tool runtime is sent it to date the document templates
    # it fills.
    default_timezone: str = "Europe/Stockholm"
    mcp_tool_output_max_chars: int = 32768
    # Decoded size cap for a single MCP image content block; larger images
    # are dropped before they can be persisted as generated files.
    mcp_tool_image_max_bytes: int = 10 * 1024 * 1024
    # Image content blocks admitted from a single tool result; the rest are
    # dropped with a notice so one call cannot flood the file store.
    mcp_tool_image_max_count: int = 4
    # Generated documents (DOCX, PDF, XLSX) a document or spreadsheet provider
    # returns as embedded binary resources: largest accepted file and how many
    # one tool result may carry. Larger or further ones are dropped with a
    # notice to the model.
    mcp_tool_file_max_bytes: int = 20 * 1024 * 1024
    mcp_tool_file_max_count: int = 4
    mcp_circuit_breaker_failure_threshold: int = 5
    mcp_circuit_breaker_cooldown_seconds: int = 60
    # How long a backend process keeps the bundled runtime's tool catalog
    # before listing it again. A rebuilt view or a changed tool reaches chats
    # only after the next listing, so development installs set this low.
    bundled_catalog_ttl_seconds: int = 300

    # MCP Apps (io.modelcontextprotocol/ui): interactive HTML views declared
    # by MCP tools and rendered in sandboxed iframes in assistant chat.
    mcp_apps_enabled: bool = False
    # Origin the view HTML is served from. Must be a DIFFERENT origin than
    # public_origin for real browser isolation; dev may point at the backend
    # directly (e.g. http://localhost:8123). Views refuse to render while unset.
    mcp_app_content_base_url: Optional[str] = None
    # Ceiling for one decoded ui:// HTML resource.
    mcp_app_resource_max_bytes: int = 2 * 1024 * 1024
    mcp_app_view_token_expiry_seconds: int = 3600
    # Addresses besides public_origin that may frame a view and talk to it: a
    # second frontend served alongside the first, as a JSON list of origins
    # (e.g. ["https://next.your-domain.com"]). Each is held to the rules of
    # public_origin.
    mcp_app_host_origins: list[str] = Field(default_factory=list)

    @field_validator("mcp_app_content_base_url")
    @classmethod
    def validate_mcp_app_content_base_url(cls, v: str | None) -> str | None:
        return None if v is None else validate_content_base_url(v)

    @field_validator("mcp_app_host_origins")
    @classmethod
    def validate_mcp_app_host_origins(cls, v: list[str]) -> list[str]:
        origins: list[str] = []
        for index, entry in enumerate(v):
            try:
                origin = validate_public_origin(entry)
            except ValueError as exc:
                raise ValueError(f"MCP_APP_HOST_ORIGINS entry {index}: {exc}") from exc
            if origin is not None and origin not in origins:
                origins.append(origin)
        return origins

    def mcp_app_view_host_origins(self) -> list[str]:
        """Every address a view may be framed by, each once: the public
        origin first, then the extra hosts. Empty where none is known, and a
        view can then be framed by nothing."""
        origins: list[str] = []
        for origin in [self.public_origin, *self.mcp_app_host_origins]:
            if origin and origin not in origins:
                origins.append(origin)
        return origins

    # Database connection pool configuration
    # Why: Controls PostgreSQL connection pooling behavior for SQLAlchemy async engine
    # See pool exhaustion analysis in plans/fuzzy-skipping-cray.md
    # NOTE: Defaults preserve current behavior (20/10/30). Change via env vars:
    #   DB_POOL_SIZE=25 DB_POOL_TIMEOUT=60 DB_POOL_PRE_PING=true DB_POOL_RECYCLE=3600
    db_pool_size: int = Field(default=20, gt=0)
    db_pool_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout: float = Field(default=30, gt=0)
    db_pool_pre_ping: bool = (
        True  # Verify connections before use - prevents stale connection errors
    )
    db_pool_recycle: int = Field(default=-1, ge=-1)
    db_pool_debug: bool = (
        False  # Enable checkout duration logging (overhead; use for debugging only)
    )

    # Background worker configuration
    worker_max_jobs: int = 15
    # Optional cluster-wide crawl admission limit. The dedicated crawler queue
    # uses WORKER_MAX_JOBS when unset.
    crawl_job_concurrency_limit: int | None = Field(default=None, gt=0)
    # Leave headroom on shared installations. Single-tenant deployments can raise
    # this ceiling to the global limit; existing work is not stopped.
    crawl_job_tenant_concurrency_limit: int | None = Field(default=4, gt=0)
    flow_max_concurrent_runs_per_tenant: int = 4
    # Platform task runtime capacity classes. Each queue is consumed by its own
    # ARQ worker process with an independent max_jobs budget.
    task_execution_queue: str = "tasks:execution"
    task_maintenance_queue: str = "tasks:maintenance"
    task_execution_max_jobs: int = 4
    task_maintenance_max_jobs: int = 2
    task_execution_timeout_seconds: int = 28800
    task_maintenance_timeout_seconds: int = 120
    # Contract checks one event loop runs at once, each in its own process; at
    # most TASK_EXECUTION_MAX_JOBS, since a run checks one value at a time.
    flow_contract_check_slots: int = Field(default=2, gt=0)
    # The memory each contract check's process may take on Linux (its heap and
    # private mappings); a check past it ends as not checked, whether the value
    # is valid or not. At least 128 MiB: the largest request at the default
    # FLOW_MAX_INLINE_TEXT_BYTES needs 80 MiB to arrive. The default holds a
    # value at that ceiling in its costliest decoded shape (about 420 MiB of
    # data measured, 21.5 MiB of it the idle process); that value peaked at
    # about 440 MiB resident while checked, under an anyOf, uniqueItems or a
    # recursive $ref alike. anyOf and oneOf keep only a failing branch's first
    # error, so a valid 3 MiB array of 400,000 integers under a two-branch anyOf
    # or oneOf passes. A value past a raised ceiling can still exceed it: raise
    # it with that ceiling.
    flow_contract_check_child_memory_bytes: int = Field(
        default=512 * 1024 * 1024, ge=128 * 1024 * 1024
    )
    # Seconds between sweeps that cancel the runs of deleted flows; a divisor of
    # 60, since the sweep runs at fixed seconds of every minute.
    flow_retired_run_drain_interval_seconds: int = 60
    # Minutes without a question or mode change after which turning on a flow
    # chat's edit mode starts a new conversation.
    flow_authoring_chat_idle_minutes: int = Field(default=45, gt=0)
    flow_max_inline_text_bytes: int = 8 * 1024 * 1024
    flow_pdf_max_pages: int = Field(default=2000, gt=0)
    flow_pdf_max_extracted_bytes: int = Field(default=128 * 1024 * 1024, gt=0)
    flow_pdf_extraction_timeout_seconds: int = Field(default=900, gt=0)
    flow_http_request_timeout_seconds: int = 30
    flow_http_max_timeout_seconds: int = 120
    flow_http_allow_private_networks: bool = False
    # Private networks for the MCP servers whose tools flows call. On by default,
    # unlike the HTTP setting above: only an instance administrator registers an
    # MCP server, and a server on the internal network is the normal case, while
    # an HTTP address is written by a flow author. Loopback, link-local and
    # metadata addresses are refused whatever this says. The registered address
    # is vetted before the call, and every connection the call opens is to an
    # address this policy allows when it is opened; the call follows no
    # redirect.
    flow_tool_allow_private_networks: bool = True
    # Threads that resolve host names for flow HTTP. A lookup that stalls holds
    # its thread, so this bounds how much name resolution a burst of unreachable
    # flow destinations can occupy; a lookup past it fails at once and is retried.
    flow_http_dns_workers: int = Field(default=16, gt=0)
    # The default longest recording for flows (an admin changes it in Flow
    # settings), and the longest audio other transcription takes.
    flow_audio_max_duration_seconds: int = 5 * 60 * 60
    # Audio is decoded to a 16 kHz mono 16-bit WAV file on disk before it is
    # transcribed; this bounds that file. What it holds, and at most what one WAV
    # file holds (37 h 16 min), is the longest recording an admin can set for
    # flows: the default holds 18 h 38 min.
    flow_audio_max_decoded_bytes: int = 2 * 1024 * 1024 * 1024
    # How long an audio upload may wait for and take its measuring decode (a few
    # run at a time); past it the upload is refused as busy, to retry.
    flow_audio_measurement_timeout_seconds: int = Field(default=600, gt=0)
    # Live transcription preview. A recording streams audio, silence included,
    # the whole time, so the idle timeout only ends a paused or stalled client.
    # The final-text wait covers the audio the model server has not decoded yet
    # when the recording stops; a server that falls behind (a CPU server, a busy
    # GPU) needs longer.
    flow_live_transcription_idle_timeout_seconds: int = Field(default=300, gt=0)
    flow_live_transcription_final_text_timeout_seconds: int = Field(default=60, gt=0)
    flow_transcription_include_speaker_review: bool = False

    # Deployment fallback for the per-mapped-step model-call ceiling. Applies when
    # an organization has never configured its own value; None sets no ceiling
    # beyond each mapped step's own file or item bound.
    flow_mapped_step_max_provider_calls_default: int | None = 1000

    crawl_heartbeat_interval_seconds: int = (
        300  # Heartbeat every 5 minutes (time-based, not count-based)
    )
    crawl_heartbeat_max_failures: int = (
        3  # Terminate after N consecutive heartbeat failures (3 * 5min = 15min max)
    )
    crawl_page_batch_size: int = (
        100  # Commit after every N pages during crawl (bounds data loss)
    )

    # Audit log export configuration
    export_batch_size: int = 20000  # Records per DB fetch for streaming exports
    export_buffer_size: int = 50000  # Records to buffer before disk write
    export_dir: Path = Path(
        "/tmp/exports"
    )  # Default: /tmp/exports (writable in Docker without special permissions)
    export_max_age_hours: int = 24  # File retention period before cleanup
    export_max_concurrent_per_tenant: int = 2  # Max concurrent exports per tenant
    export_progress_interval: int = 5000  # Update progress every N records

    # Scheduled retention shares one bounded runner across domain adopters.
    retention_cron_hour: int = Field(default=3, ge=0, le=23)
    retention_cron_minute: int = Field(default=30, ge=0, le=59)
    retention_conversations_history_enabled: bool = True
    retention_empty_sessions_enabled: bool = True
    retention_unused_files_enabled: bool = True
    retention_job_history_enabled: bool = True
    retention_derived_copies_enabled: bool = True
    # Removes only Flow runs that started while their space had a time.
    retention_flow_run_history_enabled: bool = True
    # Removes the files uploaded to a flow's runs once the flow's time for
    # them has passed.
    retention_flow_run_input_files_enabled: bool = True
    retention_overdue_window_days: int = Field(default=1, ge=1, le=365)
    retention_overdue_max_rows: int = Field(default=1000, gt=0)
    retention_max_rows_per_run: int = Field(default=50_000, gt=0)
    retention_conversations_max_rows_per_run: int = Field(default=250_000, gt=0)
    # A question with a session and its help-assistant helper charges four unit
    # rows (root DELETE, the session's lock and proof, the session, the helper);
    # a smaller cap would block every such question as unit_exceeds_budget.
    retention_conversations_max_unit_rows: int = Field(default=5000, ge=4)
    retention_max_files_per_run: int = Field(default=10_000, gt=0)
    retention_max_seconds_per_run: int = Field(default=1800, gt=0)
    # Steps reserve a share of a chunk per unit (empty sessions a quarter, job
    # history a half); with chunks below four rows they would defer every night.
    # At four, a chunk holds one conversation root per transaction.
    retention_chunk_rows: int = Field(default=500, ge=4, le=2000)
    # A chunk stops admitting conversation roots and File families after this
    # long, so the row locks it holds do not keep users waiting.
    retention_chunk_gather_seconds: float = Field(default=1.0, gt=0)
    # A singleton needs one lock, one fresh proof and one deleted row.
    retention_max_family_rows: int = Field(default=5000, ge=3, le=100_000)
    retention_unused_file_grace_hours: int = Field(default=24, gt=0)
    # A session without a question is kept this long after it was created, so
    # a chat that was just opened is not deleted before its first question.
    retention_empty_session_grace_hours: int = Field(default=24, gt=0)
    retention_chunk_statement_timeout_ms: int = Field(default=30_000, gt=0)
    retention_chunk_lock_timeout_ms: int = Field(default=2_000, gt=0)
    # A running execution whose heartbeat is older than this has lost its lease:
    # the next run takes the task over and health reads it as abandoned.
    retention_lease_stale_seconds: int = Field(default=3600, gt=0)
    retention_health_timeout_seconds: float = Field(default=1.0, gt=0)
    # /api/healthz is public: one database read per window, however many probes.
    retention_health_cache_seconds: float = Field(default=30, gt=0)

    # Federation feature flag. Supports both single-tenant and multi-tenant setups.
    federation_enabled: bool = False
    federation_per_tenant_enabled: Optional[bool] = Field(
        default=None,
        description="Deprecated alias for federation_enabled.",
    )

    # OIDC redirect safety controls
    oidc_state_ttl_seconds: int = 600
    oidc_redirect_grace_period_seconds: int = 900
    strict_oidc_redirect_validation: bool = True
    oidc_clock_leeway_seconds: int = 120

    # OIDC resource-server mode: accept IdP-issued access tokens as bearer auth
    # alongside the HS256 Eneo JWT. The issuer is a discovery base URL
    # ({issuer}/.well-known/openid-configuration must resolve).
    oidc_resource_server_enabled: bool = False
    oidc_accepted_issuer: Optional[str] = None
    oidc_accepted_audience: Optional[str] = None
    oidc_jwks_cache_ttl_seconds: int = 3600

    # Global OIDC sign-in (FEDERATION_ENABLED=false)
    oidc_discovery_endpoint: Optional[str] = None
    oidc_client_id: Optional[str] = None
    oidc_client_secret: Optional[str] = None
    oidc_tenant_id: Optional[str] = None
    oidc_allowed_domains: list[str] = Field(
        default_factory=list,
        description="Allowed email domains for global OIDC; required for JIT provisioning.",
    )

    # Public-facing origin for OIDC redirect_uri (single-tenant fallback)
    # This is the externally-reachable URL for the application
    # May be a proxy URL (e.g., https://m00-https-eneo-test.login.sundsvall.se)
    # or a direct URL (e.g., https://eneo.sundsvall.se)
    # Must match what users see in their browser and what's registered in IdP

    # Used for sharepoint integration so dont remove if you restructure logic for OIDC
    public_origin: Optional[str] = None

    # Web app served by the backend (web-next on Vite; plan §2.3, §3.6).
    browser_session_enabled: bool = Field(
        default=False,
        description=(
            "Accept the browser session cookie. Migration flag. "
            "POST-retire-browser-flags removes it once the main host is served "
            "by the backend."
        ),
    )
    browser_session_max_age: int = Field(
        default=JWT_EXPIRY_TIME_MAXIMUM_MINUTES,
        description=(
            "Minutes a browser session may last in total, counted from sign-in, "
            "however often the person chooses to stay signed in. At least "
            "JWT_EXPIRY_TIME (equal turns renewal off), at most 30 days."
        ),
    )
    web_app_enabled: bool = Field(
        default=False,
        description=(
            "Serve the web app build (server/web_app.py) for every path no "
            "route claims. Migration flag. POST-retire-browser-flags removes it "
            "once the main host is served by the backend."
        ),
    )
    # Runtime links and switches, under the env names web-next reads today.
    show_help_center: bool = False
    help_center_url: Optional[str] = "https://www.eneo.ai/en/external-support-assistant"
    legacy_app_url: Optional[str] = None
    accessibility_statement_url: Optional[str] = None
    request_integration_form_url: Optional[str] = None

    @field_validator(
        "help_center_url",
        "legacy_app_url",
        "accessibility_statement_url",
        "request_integration_form_url",
        "mcp_app_content_base_url",
        mode="before",
    )
    @classmethod
    def blank_link_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def validate_widget_token_grace(self):
        # The grace window extends a token's usefulness past its expiry; longer
        # than the lifetime itself, a leaked token would outlive its purpose.
        if (
            self.widget_visitor_token_grace_seconds
            > self.widget_visitor_token_ttl_seconds
        ):
            raise ValueError(
                "WIDGET_VISITOR_TOKEN_GRACE_SECONDS must not exceed "
                "WIDGET_VISITOR_TOKEN_TTL_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def validate_browser_session_host(self):
        # A development cookie (eneo_web, not Secure) only on a local host: the
        # hosts validate_public_origin accepts over http.
        if (
            self.browser_session_enabled
            and self.is_development
            and urlparse(self.public_origin or "").hostname not in LOOPBACK_HOSTS
        ):
            raise ValueError(
                "BROWSER_SESSION_ENABLED with ENVIRONMENT=development needs "
                "PUBLIC_ORIGIN set to a localhost origin"
            )
        # One token already lasts JWT_EXPIRY_TIME; a shorter maximum would be
        # outlived by the first token.
        if self.browser_session_max_age < self.jwt_expiry_time:
            raise ValueError(
                "BROWSER_SESSION_MAX_AGE must be at least JWT_EXPIRY_TIME; set them "
                "equal to turn off staying signed in"
            )
        # The web app signs in only through the browser session.
        if self.web_app_enabled and not self.browser_session_enabled:
            raise ValueError(
                "WEB_APP_ENABLED needs BROWSER_SESSION_ENABLED, the web app's only "
                "sign-in. To serve the Svelte app instead, set WEB_APP_ENABLED=false "
                "and route pages to Svelte (FRONTEND_ROUTER_PRIORITY=7 in the "
                "reference Compose deployment)"
            )
        return self

    # Visual content in document attachments (PDF pages with images/graphics,
    # DOCX/PPTX embedded images) is extracted as derived image files so vision
    # models can read it (capped per document to bound token cost)
    attachment_image_extraction: bool = True
    attachment_max_extracted_images: int = 8

    # Persistent assistant attachments are sent whole on every question,
    # alongside the system prompt. The binding limit is that they must FIT the
    # model's input window with room left to ask (enforced on save, see
    # attachment_token_ceiling); a file that doesn't fit is rejected, never
    # silently truncated. The file count is only an abuse guardrail and the byte
    # cap only bounds storage.
    attachment_max_files: int = 100
    attachment_max_size_bytes: int = 26214400  # 25 MiB
    # Tokens kept free in the input window for the live question (and a little
    # history) when checking whether the prompt + attachments fit.
    attachment_context_reserve_tokens: int = 2000

    # The Skill attachment guardrail lives in the stored tenant runtime
    # policy (skill_runtime_policies). The historical SKILL_MAX_BINDINGS
    # environment value is read once by migration 202607240310 as a seed and
    # has no runtime effect.

    # Temporary directory for file uploads
    upload_tmp_dir: Path = Path("/tmp")

    # Azure models
    using_azure_models: bool = False
    azure_api_key: Optional[str] = None
    azure_endpoint: Optional[str] = None
    azure_api_version: Optional[str] = None

    # Feature flags
    using_access_management: bool = True
    using_iam: bool = False

    # Max concurrent embedding API calls across all crawls (module-level semaphore)
    # Controls parallelism during page batch persistence to avoid overwhelming embedding APIs
    crawl_embedding_concurrency: int = 3

    # Security
    api_prefix: str
    api_key_length: int
    api_key_header_name: str
    api_key_hash_secret: Optional[str] = None
    api_key_last_used_min_interval_seconds: int = 900
    api_key_used_audit_sample_rate: float = 1.0
    api_key_rotation_grace_hours: int = 24
    # Module auth broker (SSO handoff from the Eneo session to module BFFs).
    # All three lifetimes must be positive: a zero/negative value would pass
    # startup only to break every module login at runtime (Redis SETEX rejects
    # non-positive TTLs; the token window becomes empty or already expired).
    module_auth_ticket_ttl_seconds: int = Field(default=30, gt=0)
    # Must comfortably exceed a module's longest single request. Modules do
    # long uploads (e.g. speech-to-text audio); a request that starts inside
    # the token's lifetime is never aborted mid-flight, but the next request
    # needs a valid token, so modules refresh proactively before long work.
    module_auth_token_expiry_minutes: int = Field(default=60, gt=0)
    # Absolute ceiling on one module session, measured from the original
    # ticket exchange. Refresh slides the 60-minute token window but can never
    # extend past handoff + this ceiling; after that the module must run a new
    # login handoff (cheap while the Eneo session is alive).
    module_auth_max_session_hours: int = Field(default=8, gt=0)
    api_key_rate_limit_window_seconds: int = 3600
    api_key_rate_limit_fail_open: bool = False
    api_key_rate_limit_tenant_default: int = 10000
    api_key_rate_limit_space_default: int = 5000
    api_key_rate_limit_assistant_default: int = 1000
    api_key_rate_limit_app_default: int = 1000
    api_key_enforce_resource_permissions: bool = True
    # Embeddable widgets: anonymous visitor access.
    # The image supplies these assets; native Vite development points this
    # explicitly at frontend/packages/widget-loader after building the package.
    widget_loader_dir: Path = Path("/app/widget-loader")
    # Tokens are short-lived and re-minted silently; the grace window lets an
    # expired token prove the visitor's identity without a new proof of work.
    # It never exceeds the lifetime: a token is usable for at most twice its
    # TTL, after which the visitor's stored key re-mints with a fresh proof.
    widget_visitor_token_ttl_seconds: int = Field(default=900, gt=0)
    widget_visitor_token_grace_seconds: int = Field(default=900, ge=0)
    # The preview token is a bearer in the admin page's DOM and iframe URL;
    # the preview re-mints it before it expires, so it lives no longer than
    # a visitor token.
    widget_preview_token_ttl_seconds: int = Field(default=900, gt=0)
    # ALTCHA v2 proof of work: each attempt derives a key with `cost` hash
    # iterations and must land on `key_prefix`, so the expected work is
    # 16**len(key_prefix) * cost iterations and the attempt count is
    # geometric. Measured: one attempt at cost 1000 took ~0.24 s in headless
    # Chromium on a GitHub runner, far less on a laptop. The defaults keep a
    # first message under a few seconds on a phone while still charging a
    # script one solve per visitor identity; raise them for abused widgets.
    widget_altcha_cost: int = Field(default=1_000, ge=1_000)
    widget_altcha_key_prefix: str = Field(default="0", pattern=r"^[0-9a-f]{1,4}$")
    widget_altcha_challenge_ttl_seconds: int = Field(default=300, gt=0)
    widget_challenge_rate_limit_per_minute: int = Field(default=60, gt=0)
    # Fail closed by default: an unmetered public LLM endpoint is a cost
    # incident, so Redis loss blocks widget traffic unless overridden. Open
    # also skips the ALTCHA replay check, so one solved proof of work can be
    # reused while Redis is down.
    widget_rate_limit_fail_open: bool = False
    widget_question_token_limit: int = Field(default=64000, ge=4)
    widget_budget_timezone: str = "Europe/Stockholm"
    # Tokens reserved against the daily budget before a widget answer starts;
    # settled to the real usage afterwards. Sized for a RAG prompt plus a
    # full answer. This admission estimate does not bound actual model usage.
    widget_budget_reservation_tokens: int = Field(default=8_000, gt=0)
    # Knowledge chunks retrieved per widget question. Widgets use the citing
    # protocol (version 2), whose default retrieval fills half the context
    # window; a fixed count keeps visitor questions inside the budget.
    widget_retrieval_chunks: int = Field(default=30, gt=0)
    trusted_proxy_count: int = 0
    trusted_proxy_headers: list[str] = ["x-forwarded-for", "x-real-ip"]
    jwt_audience: str
    jwt_issuer: str
    # Session token lifetime in minutes. The value has always been applied as
    # minutes; it is not reinterpreted on upgrade, but it may not exceed
    # JWT_EXPIRY_TIME_MAXIMUM_MINUTES.
    jwt_expiry_time: int
    jwt_algorithm: str
    jwt_secret: str
    jwt_token_prefix: str
    url_signing_key: str

    # Signed file references (original-download URLs surfaced to the LLM so it
    # can hand them to URL-accepting MCP tools).
    # Expiry of the minted URL; clamped to the original-download token maximum
    # (1 hour) at mint time. Links are minted again on every request, so one
    # only has to outlast its own turn, tool-approval wait included.
    file_reference_url_expiry_seconds: int = 900
    # Base URL used to build the signed download links handed to MCP tools.
    # Defaults to public_origin, but a remote tool (server-to-server) often needs
    # a different, internally-reachable host than the browser-facing origin (e.g.
    # http://host.docker.internal:8123 in dev, or an internal service URL in prod).
    # Unlike public_origin this is NOT restricted to https/localhost. Must point
    # at the Eneo backend's /api/v1 and be reachable from the tool's network.
    file_reference_base_url: Optional[str] = None

    # Base URL Eneo uses to reach its OWN loopback MCP servers (mounted under
    # /internal-mcp) during a completion. Must be reachable from within the
    # backend process/container. Dev default is the local server.
    internal_mcp_base_url: str = "http://localhost:8123"

    # Bundled tool runtime (tool-runtime/ in this repository): an isolated
    # container in the standard stack that serves Eneo-maintained MCP tools.
    # Unset where a deployment omits it. When the URL is set, Admin > Tools
    # offers to add its servers; the token is the shared bearer both sides are
    # configured with and is never stored in the DB.
    tool_runtime_url: Optional[str] = None
    tool_runtime_token: Optional[str] = None

    # Relevance floor (cosine similarity, -1..1) for inject-mode knowledge
    # retrieval: chunks scoring below it are dropped instead of injected.
    # Off by default because useful values depend on the embedding model in
    # use; set per deployment where that model is known.
    inject_knowledge_min_score: Optional[float] = Field(default=None, ge=-1.0, le=1.0)

    # Dev
    testing: bool = False
    dev: bool = False

    # Crawl - in-process async Python crawler settings
    crawl_max_length: int = 60 * 60 * 10  # 10 hour crawls max (large municipal sites)
    # Shared budget for pages and linked files; the actual mix follows the site.
    closespider_itemcount: int = 20000
    download_max_size: int = 10485760  # Max file download size in bytes (10MB default)
    obey_robots: bool = True  # Respect robots.txt rules
    crawl_fetch_concurrency: int = Field(default=4, gt=0, le=32)
    crawl_global_http_concurrency: int = Field(default=20, gt=0, le=512)
    crawl_request_delay_seconds: float = Field(default=0.0, ge=0.0, le=60.0)
    crawl_page_max_size: int = Field(
        default=10 * 1024 * 1024, ge=64 * 1024, le=1024 * 1024 * 1024
    )
    # The website crawler never reaches loopback, link-local (cloud metadata),
    # unspecified or multicast addresses. Private (intranet) ranges are allowed
    # by default; set to True to refuse them too. Operator-only, never
    # tenant-configurable.
    crawler_block_private_networks: bool = False
    autothrottle_enabled: bool = True  # Pace bounded request batches conservatively
    # Migration
    migration_auto_recalc_threshold: int = (
        30  # Auto-recalculate usage stats for migrations <= this threshold
    )

    # integration callback
    oauth_callback_url: Optional[str] = None
    oauth_callback_urls: list[str] = Field(default_factory=list)

    def integration_callback_uri(self, requested: str | None = None) -> str:
        """Select an exact operator-registered callback, preserving its path."""
        default = self.oauth_callback_url
        if not default and self.public_origin:
            default = self.public_origin + "/integrations/callback/token/"
        allowed = set(self.oauth_callback_urls)
        if default:
            allowed.add(default)
        if requested is not None and requested not in allowed:
            raise ValueError("The integration callback is not registered.")
        selected = requested if requested is not None else default
        if selected is None:
            raise ValueError("OAUTH_CALLBACK_URL or PUBLIC_ORIGIN must be set.")
        if selected != selected.strip() or any(ord(char) < 32 for char in selected):
            raise ValueError(
                "The integration callback must not contain whitespace controls."
            )
        validate_redirect_uri(selected)
        parsed = urlparse(selected)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("The integration callback must not contain credentials.")
        return selected

    # Confluence
    confluence_client_id: Optional[str] = None
    confluence_client_secret: Optional[str] = None

    # Sharepoint
    sharepoint_client_id: Optional[str] = None
    sharepoint_client_secret: Optional[str] = None
    sharepoint_tenant_id: Optional[str] = None
    sharepoint_scopes: Optional[str] = None
    sharepoint_webhook_client_state: Optional[str] = None
    sharepoint_webhook_notification_url: Optional[str] = None
    # Where Graph posts subscription lifecycle events (reauthorization, removal,
    # missed notifications). Defaults to the notification URL itself; the
    # webhook's "lifecycle/" path serves them too.
    sharepoint_webhook_lifecycle_notification_url: Optional[str] = None
    # Max SharePoint/OneDrive file size to download and process (bytes)
    # Default: 50 MB
    sharepoint_max_download_bytes: int = 50 * 1024 * 1024
    # Most items the import picker lists for one folder before asking to narrow
    sharepoint_browse_max_items: int = 2000
    # Hours without any sync after which the periodic catch-up queues a delta
    # sync for a SharePoint source, in case Graph dropped its notifications.
    # 0 turns the catch-up off; markers left by interrupted syncs are then only
    # picked up by the next sync of that source.
    sharepoint_catch_up_after_hours: int = 6
    # Most syncs one catch-up run (every 15 minutes) queues
    sharepoint_catch_up_max_syncs_per_run: int = 25

    # Generic encryption key for sensitive data (HTTP auth, tenant API keys, etc.)
    # Required when TENANT_CREDENTIALS_ENABLED=true or FEDERATION_ENABLED=true
    # Also needed for worker/crawler HTTP authentication
    # Generate with: uv run python -m eneo.cli.generate_encryption_key
    encryption_key: Optional[str] = None

    # Tenant credential management
    tenant_credentials_enabled: bool = False

    # Endpoints that configured outbound provider headers may be sent to, as a
    # JSON list of URLs (e.g. ["https://gateway.internal/v1"]). Empty (default):
    # any explicitly configured provider endpoint. See
    # model_providers/domain/outbound_header_destinations.py for matching.
    outbound_headers_allowed_destinations: list[str] = []

    @field_validator("outbound_headers_allowed_destinations")
    @classmethod
    def validate_outbound_headers_allowed_destinations(cls, v: list[str]) -> list[str]:
        from eneo.model_providers.domain.outbound_header_destinations import (
            InvalidDestination,
            parse_destination,
        )

        for index, entry in enumerate(v):
            try:
                parse_destination(entry)
            except InvalidDestination as exc:
                # The entry is not echoed: a malformed URL may carry credentials.
                raise ValueError(
                    f"OUTBOUND_HEADERS_ALLOWED_DESTINATIONS entry {index}: {exc}"
                ) from exc
        return v

    @field_validator("export_dir", mode="before")
    @classmethod
    def validate_export_dir_not_empty(cls, v: object) -> object:
        """
        Handle empty EXPORT_DIR env var by falling back to default.

        When EXPORT_DIR="" (empty string), Path("") becomes "." (current dir),
        which resolves to /app in Docker. This causes permission errors.
        Fall back to default "exports" path instead.
        """
        if v is None or (isinstance(v, str) and not v.strip()):
            return Path("exports")
        return v

    @field_validator("jwt_expiry_time")
    @classmethod
    def validate_jwt_expiry_time(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(
                "JWT_EXPIRY_TIME must be a positive number of minutes "
                "(for example 1440 for 24 hours)"
            )
        if v > JWT_EXPIRY_TIME_MAXIMUM_MINUTES:
            raise ValueError(
                "JWT_EXPIRY_TIME is the session lifetime in minutes and may not "
                f"exceed {JWT_EXPIRY_TIME_MAXIMUM_MINUTES} (30 days). "
                "Set 1440 for 24-hour sessions."
            )
        return v

    @field_validator("browser_session_max_age")
    @classmethod
    def validate_browser_session_max_age(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(
                "BROWSER_SESSION_MAX_AGE must be a positive number of minutes"
            )
        if v > JWT_EXPIRY_TIME_MAXIMUM_MINUTES:
            raise ValueError(
                "BROWSER_SESSION_MAX_AGE may not exceed "
                f"{JWT_EXPIRY_TIME_MAXIMUM_MINUTES} minutes (30 days)"
            )
        return v

    @field_validator("default_timezone")
    @classmethod
    def validate_default_timezone(cls, v: str) -> str:
        zone = v.strip()
        if zone not in _IANA_TIME_ZONES:
            raise ValueError(
                "DEFAULT_TIMEZONE must be an IANA time zone name "
                "(for example: Europe/Stockholm)"
            )
        return zone

    @field_validator("url_signing_key")
    @classmethod
    def validate_url_signing_key(cls, v: str) -> str:
        """Signed download links are HMAC bearer credentials; a blank or short
        key would let anyone forge them. The key value is never logged."""
        if len(v.strip().encode("utf-8")) < URL_SIGNING_KEY_MINIMUM_BYTES:
            raise ValueError(
                "URL_SIGNING_KEY must be set to at least "
                f"{URL_SIGNING_KEY_MINIMUM_BYTES} bytes of random data "
                "(for example: openssl rand -hex 32)"
            )
        return v

    @field_validator(
        "sharepoint_max_download_bytes",
        "sharepoint_browse_max_items",
        "sharepoint_catch_up_max_syncs_per_run",
    )
    @classmethod
    def validate_sharepoint_positive_limits(cls, v: int, info: ValidationInfo):
        if v <= 0:
            raise ValueError(f"{info.field_name} must be greater than 0")
        return v

    @field_validator("sharepoint_catch_up_after_hours")
    @classmethod
    def validate_sharepoint_catch_up_after_hours(cls, v: int):
        if v < 0:
            raise ValueError(
                "sharepoint_catch_up_after_hours must be 0 (off) or a number of hours"
            )
        return v

    @field_validator("flow_mapped_step_max_provider_calls_default", mode="before")
    @classmethod
    def parse_optional_mapped_calls_default(cls, v: object) -> object:
        """Make the documented platform-wide opt-out reachable from the
        environment: FLOW_MAPPED_STEP_MAX_PROVIDER_CALLS_DEFAULT set to an
        empty string, "none", or "null" disables the deployment fallback."""
        if isinstance(v, str) and v.strip().lower() in {"", "none", "null"}:
            return None
        return v

    @model_validator(mode="after")
    def validate_retention_unit_budgets(self):
        from eneo.data_retention.constants import validate_conversation_unit_budget

        if self.retention_max_family_rows + 1 > self.retention_max_rows_per_run:
            raise ValueError(
                "RETENTION_MAX_FAMILY_ROWS plus discovery must fit "
                "RETENTION_MAX_ROWS_PER_RUN."
            )
        # Each File member charges at least three rows (lock, fresh proof,
        # delete). A family cap above three rows per budgeted file would admit a
        # family with more members than the file budget: refused as
        # insufficient_budget every pass, never as family_exceeds_budget.
        if self.retention_max_family_rows > 3 * self.retention_max_files_per_run:
            raise ValueError(
                "RETENTION_MAX_FAMILY_ROWS must not exceed three times "
                "RETENTION_MAX_FILES_PER_RUN."
            )
        validate_conversation_unit_budget(
            unit_rows=self.retention_conversations_max_unit_rows,
            execution_rows=self.retention_conversations_max_rows_per_run,
        )
        return self

    @model_validator(mode="after")
    def resolve_deprecated_federation_flag(self):
        """Support FEDERATION_PER_TENANT_ENABLED as a deprecated fallback alias."""
        explicit_fields = self.model_fields_set
        has_primary = "federation_enabled" in explicit_fields
        has_deprecated = (
            "federation_per_tenant_enabled" in explicit_fields
            and self.federation_per_tenant_enabled is not None
        )

        if not has_deprecated:
            return self

        logging.warning(
            "FEDERATION_PER_TENANT_ENABLED is deprecated and will be removed in a future release. "
            "Use FEDERATION_ENABLED instead."
        )

        if has_primary:
            if self.federation_per_tenant_enabled != self.federation_enabled:
                logging.warning(
                    "FEDERATION_ENABLED and deprecated FEDERATION_PER_TENANT_ENABLED are both set with "
                    "different values. Using FEDERATION_ENABLED."
                )
            return self

        self.federation_enabled = bool(self.federation_per_tenant_enabled)
        return self

    @model_validator(mode="after")
    def warn_about_ignored_sign_in_variables(self):
        """Name the OIDC_* sign-in variables that FEDERATION_ENABLED ignores.

        Browser sign-in then reads only the provider stored in Eneo, and these
        values are never a fallback. Runs after the flag alias is resolved and
        logs names only, never values.
        """
        if not self.federation_enabled:
            return self
        ignored = {
            "OIDC_DISCOVERY_ENDPOINT": self.oidc_discovery_endpoint,
            "OIDC_CLIENT_ID": self.oidc_client_id,
            "OIDC_CLIENT_SECRET": self.oidc_client_secret,
            # Access tokens read the stored provider's domains too.
            "OIDC_ALLOWED_DOMAINS": self.oidc_allowed_domains,
        }
        names = [name for name, value in ignored.items() if value]
        if names:
            logging.warning(
                "FEDERATION_ENABLED is true. Browser sign-in uses the identity "
                "provider stored in Eneo and ignores %s; they are no fallback. "
                "Remove them once the settings are stored in Eneo. See %s",
                ", ".join(names),
                OIDC_STORED_MODE_GUIDE_URL,
            )
        return self

    @model_validator(mode="after")
    def validate_encryption_key_requirements(self):
        """
        Validate that encryption_key is present and valid when features requiring it are enabled.

        Encryption is required for:
        - TENANT_CREDENTIALS_ENABLED=true (tenant-specific API keys)
        - FEDERATION_ENABLED=true (tenant-specific IdPs)
        - Worker/crawler HTTP authentication
        """
        encryption_required = self.tenant_credentials_enabled or self.federation_enabled

        if encryption_required:
            if not self.encryption_key or not self.encryption_key.strip():
                logging.error(
                    "ENCRYPTION_KEY is required when TENANT_CREDENTIALS_ENABLED=true "
                    "or FEDERATION_ENABLED=true.\n"
                    "Generate key: uv run python -m eneo.cli.generate_encryption_key"
                )
                sys.exit(1)

            # Validate Fernet key format
            try:
                from cryptography.fernet import Fernet

                Fernet(self.encryption_key.encode("utf-8"))
            except Exception as e:
                logging.error(
                    f"Invalid ENCRYPTION_KEY format: {e}\n"
                    f"The key must be a 32-byte URL-safe base64-encoded string.\n"
                    f"Generate a valid key: uv run python -m eneo.cli.generate_encryption_key"
                )
                sys.exit(1)

        # HTTP authentication for protected crawl targets requires encryption.
        if not self.encryption_key or not self.encryption_key.strip():
            logging.warning(
                "⚠️  ENCRYPTION_KEY not set. HTTP authentication for crawling will be disabled.\n"
                "To enable HTTP auth for protected websites, generate key:\n"
                "  uv run python -m eneo.cli.generate_encryption_key"
            )

        return self

    @model_validator(mode="before")
    @classmethod
    def reject_removed_variables(cls, values: dict[str, object]) -> dict[str, object]:
        check_removed_variables(os.environ, values)
        return values

    @model_validator(mode="after")
    def validate_worker_settings(self):
        """Ensure worker-related configuration values are sane."""
        from eneo.flows.flow_runtime_policy import MIN_TASK_EXECUTION_TIMEOUT_SECONDS

        if self.worker_max_jobs <= 0:
            logging.error(
                "ENEO_WORKER_MAX_JOBS must be greater than zero. Current value: %s",
                self.worker_max_jobs,
            )
            sys.exit(1)

        if self.flow_max_inline_text_bytes <= 0:
            logging.error(
                "FLOW_MAX_INLINE_TEXT_BYTES must be greater than zero. Current value: %s",
                self.flow_max_inline_text_bytes,
            )
            sys.exit(1)

        # The admin's shortest setting is a minute: the decoded-byte bound
        # (16 kHz mono 16-bit, 32 000 bytes a second) must hold one.
        if self.flow_audio_max_decoded_bytes // 32_000 < 60:
            logging.error(
                "FLOW_AUDIO_MAX_DECODED_BYTES must allow at least a minute of audio "
                "(1920000 bytes). Current value: %s",
                self.flow_audio_max_decoded_bytes,
            )
            sys.exit(1)
        for name in (
            "flow_audio_max_duration_seconds",
            "flow_audio_max_decoded_bytes",
        ):
            if getattr(self, name) <= 0:
                logging.error(
                    "%s must be greater than zero. Current value: %s",
                    name.upper(),
                    getattr(self, name),
                )
                sys.exit(1)

        if (
            self.flow_mapped_step_max_provider_calls_default is not None
            and self.flow_mapped_step_max_provider_calls_default < 2
        ):
            logging.error(
                "FLOW_MAPPED_STEP_MAX_PROVIDER_CALLS_DEFAULT must be at least 2"
                " (one call is reserved for the native-JSON fallback) or unset."
                " Current value: %s",
                self.flow_mapped_step_max_provider_calls_default,
            )
            sys.exit(1)

        if self.task_execution_timeout_seconds < MIN_TASK_EXECUTION_TIMEOUT_SECONDS:
            logging.error(
                "TASK_EXECUTION_TIMEOUT_SECONDS must be at least %s to fund "
                "step execution and finalization. Current value: %s",
                MIN_TASK_EXECUTION_TIMEOUT_SECONDS,
                self.task_execution_timeout_seconds,
            )
            sys.exit(1)

        if self.task_maintenance_timeout_seconds <= 0:
            logging.error(
                "TASK_MAINTENANCE_TIMEOUT_SECONDS must be greater than zero. Current value: %s",
                self.task_maintenance_timeout_seconds,
            )
            sys.exit(1)

        drain_interval = self.flow_retired_run_drain_interval_seconds
        if not 0 < drain_interval <= 60 or 60 % drain_interval:
            logging.error(
                "FLOW_RETIRED_RUN_DRAIN_INTERVAL_SECONDS must divide 60. "
                "Current value: %s",
                drain_interval,
            )
            sys.exit(1)

        if self.task_execution_max_jobs <= 0 or self.task_maintenance_max_jobs <= 0:
            logging.error(
                "Task worker concurrency must be greater than zero. Execution=%s maintenance=%s",
                self.task_execution_max_jobs,
                self.task_maintenance_max_jobs,
            )
            sys.exit(1)

        if self.oidc_state_ttl_seconds <= 0:
            logging.error(
                "OIDC_STATE_TTL_SECONDS must be greater than zero. Current value: %s",
                self.oidc_state_ttl_seconds,
            )
            sys.exit(1)

        if self.oidc_redirect_grace_period_seconds < 0:
            logging.error(
                "OIDC_REDIRECT_GRACE_PERIOD_SECONDS cannot be negative. Current value: %s",
                self.oidc_redirect_grace_period_seconds,
            )
            sys.exit(1)

        if self.oidc_clock_leeway_seconds < 0:
            logging.error(
                "OIDC_CLOCK_LEEWAY_SECONDS cannot be negative. Current value: %s",
                self.oidc_clock_leeway_seconds,
            )
            sys.exit(1)

        if (
            self.oidc_redirect_grace_period_seconds
            and self.oidc_redirect_grace_period_seconds > self.oidc_state_ttl_seconds
        ):
            logging.warning(
                "OIDC_REDIRECT_GRACE_PERIOD_SECONDS (%s) exceeds state TTL (%s). "
                "Grace period will be capped to TTL to avoid accepting expired state.",
                self.oidc_redirect_grace_period_seconds,
                self.oidc_state_ttl_seconds,
            )

        return self

    @property
    def effective_crawl_job_concurrency_limit(self) -> int:
        """Cluster-wide crawl admission limit.

        An explicit value represents aggregate admission capacity when the
        dedicated crawler worker is scaled horizontally.
        """
        if self.crawl_job_concurrency_limit is not None:
            return self.crawl_job_concurrency_limit
        return self.worker_max_jobs

    @field_validator("redis_username", "redis_password", mode="before")
    @classmethod
    def blank_redis_credential_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def validate_redis_settings(self):
        """Ensure Redis connection settings are sane."""
        if self.redis_username is not None and self.redis_password is None:
            raise ValueError("REDIS_USERNAME requires REDIS_PASSWORD to be set.")
        if self.redis_conn_timeout <= 0:
            logging.error(
                "REDIS_CONN_TIMEOUT must be greater than zero. Current value: %s",
                self.redis_conn_timeout,
            )
            sys.exit(1)

        if self.redis_conn_retries < 0:
            logging.error(
                "REDIS_CONN_RETRIES cannot be negative. Current value: %s",
                self.redis_conn_retries,
            )
            sys.exit(1)

        if self.redis_conn_retry_delay < 0:
            logging.error(
                "REDIS_CONN_RETRY_DELAY cannot be negative. Current value: %s",
                self.redis_conn_retry_delay,
            )
            sys.exit(1)

        if self.redis_health_check_interval < 0:
            logging.error(
                "REDIS_HEALTH_CHECK_INTERVAL cannot be negative. Current value: %s",
                self.redis_health_check_interval,
            )
            sys.exit(1)

        if self.redis_max_connections is not None and self.redis_max_connections <= 0:
            logging.error(
                "REDIS_MAX_CONNECTIONS must be positive when set. Current value: %s",
                self.redis_max_connections,
            )
            sys.exit(1)

        if (
            self.redis_pool_wait_timeout is not None
            and self.redis_pool_wait_timeout <= 0
        ):
            logging.error(
                "REDIS_POOL_WAIT_TIMEOUT must be greater than zero when set. Current value: %s",
                self.redis_pool_wait_timeout,
            )
            sys.exit(1)

        if self.mcp_tool_approval_timeout_seconds <= 0:
            logging.error(
                "MCP_TOOL_APPROVAL_TIMEOUT_SECONDS must be greater than zero. Current value: %s",
                self.mcp_tool_approval_timeout_seconds,
            )
            sys.exit(1)

        if self.mcp_tool_approval_ttl_seconds <= 0:
            logging.error(
                "MCP_TOOL_APPROVAL_TTL_SECONDS must be greater than zero. Current value: %s",
                self.mcp_tool_approval_ttl_seconds,
            )
            sys.exit(1)

        if self.mcp_tool_approval_ttl_seconds < self.mcp_tool_approval_timeout_seconds:
            logging.error(
                "MCP_TOOL_APPROVAL_TTL_SECONDS (%s) must be >= MCP_TOOL_APPROVAL_TIMEOUT_SECONDS (%s).",
                self.mcp_tool_approval_ttl_seconds,
                self.mcp_tool_approval_timeout_seconds,
            )
            sys.exit(1)

        orchestration_limits = {
            "ORCHESTRATION_MAX_CONSULTATIONS": self.orchestration_max_consultations,
            "ORCHESTRATION_MAX_MODEL_REQUESTS": self.orchestration_max_model_requests,
            "ORCHESTRATION_MAX_TOOL_CALLS": self.orchestration_max_tool_calls,
            "ORCHESTRATION_MAX_REQUEST_BYTES": self.orchestration_max_request_bytes,
            "ORCHESTRATION_MAX_OUTPUT_CHARACTERS": (
                self.orchestration_max_output_characters
            ),
            "ORCHESTRATION_TIMEOUT_SECONDS": self.orchestration_timeout_seconds,
            "ORCHESTRATION_CONSULTATION_TIMEOUT_SECONDS": (
                self.orchestration_consultation_timeout_seconds
            ),
        }
        for name, value in orchestration_limits.items():
            if value <= 0:
                logging.error(
                    "%s must be greater than zero. Current value: %s", name, value
                )
                sys.exit(1)
        orchestration_reserves = {
            "ORCHESTRATION_RESERVED_MODEL_REQUESTS": (
                self.orchestration_reserved_model_requests,
                "ORCHESTRATION_MAX_MODEL_REQUESTS",
                self.orchestration_max_model_requests,
            ),
            "ORCHESTRATION_RESERVED_OUTPUT_CHARACTERS": (
                self.orchestration_reserved_output_characters,
                "ORCHESTRATION_MAX_OUTPUT_CHARACTERS",
                self.orchestration_max_output_characters,
            ),
            "ORCHESTRATION_RESERVED_SECONDS": (
                self.orchestration_reserved_seconds,
                "ORCHESTRATION_TIMEOUT_SECONDS",
                self.orchestration_timeout_seconds,
            ),
        }
        for name, (reserve, limit_name, limit) in orchestration_reserves.items():
            if reserve < 0 or reserve >= limit:
                logging.error(
                    "%s (%s) must be between 0 and %s (%s).",
                    name,
                    reserve,
                    limit_name,
                    limit,
                )
                sys.exit(1)

        if self.mcp_tool_approval_denial_reason_max_length <= 0:
            logging.error(
                "MCP_TOOL_APPROVAL_DENIAL_REASON_MAX_LENGTH must be greater than zero. Current value: %s",
                self.mcp_tool_approval_denial_reason_max_length,
            )
            sys.exit(1)

        if self.mcp_client_connect_timeout_seconds <= 0:
            logging.error(
                "MCP_CLIENT_CONNECT_TIMEOUT_SECONDS must be greater than zero. Current value: %s",
                self.mcp_client_connect_timeout_seconds,
            )
            sys.exit(1)

        if self.mcp_client_list_tools_timeout_seconds <= 0:
            logging.error(
                "MCP_CLIENT_LIST_TOOLS_TIMEOUT_SECONDS must be greater than zero. Current value: %s",
                self.mcp_client_list_tools_timeout_seconds,
            )
            sys.exit(1)

        if self.mcp_client_call_timeout_seconds <= 0:
            logging.error(
                "MCP_CLIENT_CALL_TIMEOUT_SECONDS must be greater than zero. Current value: %s",
                self.mcp_client_call_timeout_seconds,
            )
            sys.exit(1)

        if self.image_generation_timeout_seconds <= 0:
            logging.error(
                "IMAGE_GENERATION_TIMEOUT_SECONDS must be greater than zero. "
                "Current value: %s",
                self.image_generation_timeout_seconds,
            )
            sys.exit(1)

        if self.mcp_tool_output_max_chars <= 0:
            logging.error(
                "MCP_TOOL_OUTPUT_MAX_CHARS must be greater than zero. Current value: %s",
                self.mcp_tool_output_max_chars,
            )
            sys.exit(1)

        if self.mcp_tool_image_max_bytes <= 0:
            logging.error(
                "MCP_TOOL_IMAGE_MAX_BYTES must be greater than zero. Current value: %s",
                self.mcp_tool_image_max_bytes,
            )
            sys.exit(1)

        if self.mcp_tool_image_max_count <= 0:
            logging.error(
                "MCP_TOOL_IMAGE_MAX_COUNT must be greater than zero. Current value: %s",
                self.mcp_tool_image_max_count,
            )
            sys.exit(1)

        if self.mcp_tool_file_max_bytes <= 0:
            logging.error(
                "MCP_TOOL_FILE_MAX_BYTES must be greater than zero. Current value: %s",
                self.mcp_tool_file_max_bytes,
            )
            sys.exit(1)

        if self.mcp_tool_file_max_count <= 0:
            logging.error(
                "MCP_TOOL_FILE_MAX_COUNT must be greater than zero. Current value: %s",
                self.mcp_tool_file_max_count,
            )
            sys.exit(1)

        if self.mcp_circuit_breaker_failure_threshold <= 0:
            logging.error(
                "MCP_CIRCUIT_BREAKER_FAILURE_THRESHOLD must be greater than zero. Current value: %s",
                self.mcp_circuit_breaker_failure_threshold,
            )
            sys.exit(1)

        if self.mcp_circuit_breaker_cooldown_seconds <= 0:
            logging.error(
                "MCP_CIRCUIT_BREAKER_COOLDOWN_SECONDS must be greater than zero. Current value: %s",
                self.mcp_circuit_breaker_cooldown_seconds,
            )
            sys.exit(1)

        if self.bundled_catalog_ttl_seconds < 0:
            logging.error(
                "BUNDLED_CATALOG_TTL_SECONDS must be zero or greater. Current value: %s",
                self.bundled_catalog_ttl_seconds,
            )
            sys.exit(1)

        if self.mcp_app_resource_max_bytes <= 0:
            logging.error(
                "MCP_APP_RESOURCE_MAX_BYTES must be greater than zero. Current value: %s",
                self.mcp_app_resource_max_bytes,
            )
            sys.exit(1)

        # The upper bound is the token's maximum lifetime (signed_urls).
        if not 0 < self.mcp_app_view_token_expiry_seconds <= 3600:
            logging.error(
                "MCP_APP_VIEW_TOKEN_EXPIRY_SECONDS must be between 1 and 3600. Current value: %s",
                self.mcp_app_view_token_expiry_seconds,
            )
            sys.exit(1)

        if self.mcp_apps_enabled and not self.mcp_app_content_base_url:
            logging.warning(
                "MCP_APPS_ENABLED is set without MCP_APP_CONTENT_BASE_URL; "
                "app views will not render until the content origin is configured."
            )

        # Views are another party's HTML; served from Eneo's own address they
        # would not be isolated from it.
        if (
            self.mcp_app_content_base_url
            and self.public_origin
            and serialize_origin(self.mcp_app_content_base_url)
            == serialize_origin(self.public_origin)
        ):
            logging.error(
                "MCP_APP_CONTENT_BASE_URL must be a different origin than "
                "PUBLIC_ORIGIN. Current value: %s",
                self.mcp_app_content_base_url,
            )
            sys.exit(1)

        return self

    @model_validator(mode="after")
    def validate_public_origin_format(self):
        """Validate and normalize public_origin."""
        if self.public_origin:
            try:
                self.public_origin = validate_public_origin(self.public_origin)
            except ValueError as e:
                logging.error(
                    f"Invalid PUBLIC_ORIGIN configuration: {e}\n"
                    f"Example: PUBLIC_ORIGIN=https://eneo.sundsvall.se"
                )
                sys.exit(1)
        return self

    @computed_field
    @property
    def sync_database_url(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:"
            f"{self.postgres_password}@{self.postgres_host}:"
            f"{self.postgres_port}/{self.postgres_db}"
        )

    @computed_field
    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:"
            f"{self.postgres_password}@{self.postgres_host}:"
            f"{self.postgres_port}/{self.postgres_db}"
        )

    @model_validator(mode="after")
    def ensure_export_dir_exists(self):
        """
        Ensure export directory exists for audit log exports.
        Creates the directory if it doesn't exist (great for local dev).

        Logs detailed information about export directory configuration
        to help with debugging when exports aren't working.
        """
        original_path = self.export_dir

        try:
            # Resolve relative paths to absolute based on CWD
            self.export_dir = self.export_dir.resolve()

            # Create if it doesn't exist
            self.export_dir.mkdir(parents=True, exist_ok=True)

            # Verify the directory is writable by creating a test file
            test_file = self.export_dir / ".write_test"
            try:
                test_file.touch()
                test_file.unlink()
            except (PermissionError, OSError) as e:
                logging.warning(
                    f"[EXPORT CONFIG] Export directory exists but is NOT writable: "
                    f"{self.export_dir}. Error: {e}. "
                    f"Audit log exports will fail. "
                    f"Set EXPORT_DIR env var to a writable path."
                )
                return self

            # Success - log the configured path for debugging
            logging.info(
                f"[EXPORT CONFIG] Export directory configured: {self.export_dir} "
                f"(from {'env EXPORT_DIR' if str(original_path) != 'exports' else 'default'})"
            )

        except PermissionError as e:
            logging.warning(
                f"[EXPORT CONFIG] Cannot create export directory {self.export_dir}: "
                f"Permission denied. Error: {e}. "
                f"Audit log exports will fail. "
                f"Set EXPORT_DIR env var to a writable path (e.g., /tmp/exports)."
            )
        except OSError as e:
            logging.warning(
                f"[EXPORT CONFIG] Cannot create export directory {self.export_dir}: "
                f"OS error: {e}. "
                f"Audit log exports will fail. "
                f"Set EXPORT_DIR env var to a valid, writable path."
            )
        except Exception as e:
            logging.error(
                f"[EXPORT CONFIG] Unexpected error setting up export directory "
                f"{self.export_dir}: {type(e).__name__}: {e}. "
                f"Audit log exports may not work correctly."
            )

        return self


def has_env_oidc_client(settings: Settings) -> bool:
    """Whether the OIDC_* settings name a whole client.

    Sign-in needs the discovery URL, the client ID and the secret. With any of
    them missing, env sign-in is neither offered nor resolved, and there is
    nothing to move into Eneo.
    """
    return bool(
        settings.oidc_discovery_endpoint
        and settings.oidc_client_id
        and settings.oidc_client_secret
    )


_settings: Optional[Settings] = None


class InvalidConfiguration(SystemExit):
    """The settings could not be loaded; the reasons were already logged.

    A ``SystemExit`` so that a service stops with exit code 1 and no traceback.
    Command-line tools that report their own outcome catch it explicitly.
    """

    def __init__(self) -> None:
        super().__init__(1)


def _describe_configuration_errors(error: ValidationError) -> list[str]:
    """One line per problem, naming the environment variable, never its value."""
    lines: list[str] = []
    for problem in error.errors(include_url=False, include_input=False):
        variable = "_".join(str(part) for part in problem["loc"]).upper()
        message = problem["msg"].removeprefix("Value error, ")
        lines.append(
            message if message.startswith(variable) else f"{variable}: {message}"
        )
    return lines


def get_settings() -> Settings:
    """Get settings singleton, creating it if needed.

    Exits with one readable message per configuration problem instead of a
    traceback, so an operator reading the service log sees what to change.

    Returns:
        Settings: The application settings instance.
    """
    global _settings
    if _settings is None:
        try:
            _settings = Settings()  # pyright: ignore[reportCallIssue]
        except ValidationError as error:
            logging.error(
                "Eneo cannot start until its configuration is corrected:\n  %s\nSee %s",
                "\n  ".join(_describe_configuration_errors(error)),
                UPGRADE_GUIDE_URL,
            )
            raise InvalidConfiguration() from None
    return _settings


def set_settings(settings: Settings) -> None:
    """Override settings (primarily for testing).

    Args:
        settings: The Settings instance to use.
    """
    global _settings
    _settings = settings


def reset_settings() -> None:
    """Reset settings to None (for test cleanup)."""
    global _settings
    _settings = None


def __getattr__(name: str):
    """Support backward compatibility for SETTINGS access.

    This allows existing code using `from eneo.main.config import SETTINGS`
    to continue working during migration to get_settings().
    """
    if name == "SETTINGS":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_loglevel():
    loglevel = os.getenv("LOGLEVEL", "INFO")

    match loglevel:
        case "INFO":
            return logging.INFO
        case "WARNING":
            return logging.WARNING
        case "ERROR":
            return logging.ERROR
        case "CRITICAL":
            return logging.CRITICAL
        case "DEBUG":
            return logging.DEBUG
        case _:
            return logging.INFO
