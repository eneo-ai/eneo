from enum import Enum, unique
from typing import Any, Literal

from eneo.files.text import (
    CorruptFileError,
    EncryptedFileError,
    ExtractionError,
    UnsupportedFormatError,
)


@unique
class ErrorCodes(int, Enum):
    NOT_FOUND = 9000
    UNAUTHORIZED = 9001
    UNSUPPORTED_MODEL = 9002
    QUERY_ERROR = 9003
    UNIQUE_USER_ERROR = 9004
    AUTHENTICATION_ERROR = 9005
    USER_NOT_CREATED = 9006
    BAD_REQUEST = 9007
    QUOTA_EXCEEDED = 9008
    UNIQUE_ERROR = 9009
    OPENAI_ERROR = 9010
    CLAUDE_ERROR = 9011
    VALIDATION_ERROR = 9012
    PYDANTIC_PARSE_ERROR = 9013
    FILE_NOT_SUPPORTED = 9014
    FILE_TOO_LARGE = 9015
    CHUNK_EMBEDDING_MISMATCH = 9016
    NAME_COLLISION = 9017
    PROVISIONING_NOT_ENABLED = 9018
    USER_INACTIVE = 9019
    NO_MODEL_SELECTED = 9020
    CRAWL_ALREADY_RUNNING = 9021
    IAM_EXCEPTION = 9022
    INTERNAL_HTTP_ERROR = 9023
    INTERNAL_SERVER_ERROR = 9024
    TENANT_SUSPENDED = 9025
    API_KEY_NOT_CONFIGURED = 9026
    # File extraction errors
    FILE_EXTRACTION_ERROR = 9027
    FILE_ENCRYPTED = 9028
    FILE_CORRUPT = 9029
    FILE_FORMAT_UNSUPPORTED = 9030
    # Provider errors
    PROVIDER_INACTIVE = 9031
    PROVIDER_NOT_FOUND = 9032
    # Resource configuration errors
    MODEL_NOT_AVAILABLE = 9033
    KNOWLEDGE_MODEL_UNAVAILABLE = 9034
    SECURITY_CLASSIFICATION_MISMATCH = 9035
    # MCP upstream errors
    MCP_UPSTREAM_ERROR = 9036
    MCP_UPSTREAM_AUTH_ERROR = 9037
    # Resource readiness
    RESOURCE_NOT_READY = 9038
    RESOURCE_GONE = 9072
    # Model lifecycle — soft-delete blocked because the model is still
    # referenced by an active resource (assistants, apps, services,
    # assistant/app templates). Space membership alone does not block.
    MODEL_IN_USE = 9039
    CONFLICT = 9073
    # System user protection
    SYSTEM_USER_PROTECTED = 9040
    # AI provider deterministically rejected the request (4xx upstream)
    PROVIDER_REJECTED_REQUEST = 9041
    # Deployment configuration errors
    ENCRYPTION_NOT_CONFIGURED = 9042
    SKILL_REVISION_CONFLICT = 9043
    FILE_IN_USE = 9044
    FILE_ORIGINAL_NOT_FOUND = 9045
    DEPLOYMENT_POLICY_CONFLICT = 9046
    OBJECT_STORE_NOT_SELECTABLE = 9047
    # Skill lifecycle conflicts. Each one needs different client handling, so
    # they cannot share a code: the client picks its instruction from the code,
    # and not every blocker can be cleared. They are registered in
    # eneo.server.exception_handlers, which may depend on the Skills domain
    # without reversing the dependency.
    SKILL_SLUG_TAKEN = 9048
    SKILL_PUBLISHED_NOT_DELETABLE = 9049
    SKILL_IN_USE_BY_APP_RUN = 9050
    SKILL_STILL_ATTACHED = 9051
    SKILL_EXECUTION_BLOCK_CONFLICT = 9052
    SKILL_NOT_PUBLISHED_FOR_BINDING = 9053
    SKILL_BLOCKED_FOR_BINDING = 9054
    SKILL_RUNTIME_POLICY_CHANGED = 9055
    INVALID_FILENAME = 9056
    INFO_BLOB_ORIGINAL_UNAVAILABLE = 9057
    PASSWORD_REUSE = 9058
    PASSWORD_POLICY_VIOLATION = 9059
    LOCAL_PASSWORD_CHANGE_UNAVAILABLE = 9060
    CURRENT_PASSWORD_INCORRECT = 9061
    SKILL_REMOVAL_BUSY = 9062
    WEBSITE_CRAWL_ACTIVE = 9063
    WEBSITE_CRAWL_CLEANUP_PENDING = 9064
    ASSISTANT_PUBLISHED_AS_WIDGET = 9071
    UNKNOWN_MODEL_CAPACITY = 9074
    # A prompt library entry the personal assistant governance policy uses
    # cannot be deleted until the policy stops using it.
    PROMPT_IN_USE_BY_GOVERNANCE = 9069
    # A password session must replace its local password before other use.
    PASSWORD_CHANGE_REQUIRED = 9070
    # An icon cannot be deleted while an assistant, app, space or group chat
    # shows it.
    ICON_IN_USE = 9075
    # A resource can only show an icon the caller uploaded in their tenant.
    ICON_NOT_ATTACHABLE = 9076
    # OIDC sign-in refusals; the string ``code`` names the case for clients.
    OIDC_LOGIN_UNAVAILABLE = 9077
    OIDC_TRANSACTION_INVALID = 9078
    OIDC_RESPONSE_NOT_VERIFIED = 9079
    # A personal chat save whose own Skills would not run as configured. The
    # details carry the layer reason so clients can explain it in their language.
    PERSONAL_SKILLS_REJECTED = 9080
    SKILL_REFERENCED_BY_REVISION = 9081
    # A federated sign-in whose identity cannot be bound to the account its
    # email names (users.identity_binding_repo.IdentityConflictError).
    IDENTITY_CONFLICT = 9082
    # A conversation that holds content copied from a conversation that was
    # removed: the copy is no longer readable and is removed in turn.
    DERIVED_SOURCE_REMOVED = 9085
    # A retention period longer than the cap where it is written
    # (data_retention.domain.rules.RetentionExceedsSpaceError). The name stays
    # when the organisation or a flow set the cap; the context carries the cap
    # in days and the level that chose it.
    RETENTION_EXCEEDS_SPACE = 9086
    # A change of a retention time sent with the time it replaces, which another
    # change has replaced since (data_retention.domain.rules.
    # RetentionTimeChangedError). The context carries the time stored now.
    RETENTION_TIME_CHANGED = 9087
    # Browser-session protocol for the Vite app. Keep distinct from Skill errors
    # so a refused configuration save never triggers session recovery.
    SESSION_GENERATION_MISMATCH = 9090


class NotFoundException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context


class UnauthorizedException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str = "forbidden",
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context


class UnsupportedModelException(Exception):
    pass


class QueryException(Exception):
    def __init__(
        self,
        message: str | None = None,
        *,
        tokens_used: int | None = None,
        token_limit: int | None = None,
    ):
        self.tokens_used = tokens_used
        self.token_limit = token_limit

        if message is None:
            message = self._build_default_message()

        super().__init__(message)

    def _build_default_message(self) -> str:
        if self.tokens_used is not None and self.token_limit is not None:
            return (
                f"Input is too long for the selected model: "
                f"{self.tokens_used:,} tokens used, limit is {self.token_limit:,} tokens. "
                f"Try a shorter input, fewer attachments, or a model with a larger context window."
            )
        return "Query too long"

    @property
    def details(self) -> dict[str, Any]:
        details: dict[str, Any] = {}

        if self.tokens_used is not None:
            details["tokens_used"] = self.tokens_used

        if self.token_limit is not None:
            details["token_limit"] = self.token_limit

        return details


class UniqueUserException(Exception):
    pass


class AuthenticationException(Exception):
    pass


class FederatedLoginDenied(AuthenticationException):
    """A valid OIDC identity is not permitted to join or access this tenant."""


class BadRequestException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        # A subclass may declare its code as a class attribute; an unset code
        # must not shadow it.
        if code is not None or not hasattr(self, "code"):
            self.code = code
        self.context = context


class ResourceGoneException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context


class ConflictException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context


class UserDeletionBlocked(ConflictException):
    """Raised when retained Flow runtime history references a user."""


class TypedIOValidationException(BadRequestException):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message, code=code, context=context)
        self.input_payload_json: dict[str, Any] | None = None
        self.effective_prompt: str | None = None
        self.contract_validation: dict[str, Any] | None = None


class ModelInUseException(Exception):
    """Raised when deleting or semantically changing a model still in use.

    Surfaced as 400 with a dedicated error code so the frontend can show a
    localized "Model is in use" message and offer the migration flow as a
    follow-up action — the generic BAD_REQUEST code can't carry that
    context.
    """

    pass


class QuotaExceededException(Exception):
    """A storage quota refused the write.

    Subclasses name which limit was hit so the 403 payload's ``code`` and the
    job failure code let the client say whether the organisation or the user
    has to act.
    """

    code: str | None = None


class TenantQuotaExceededException(QuotaExceededException):
    code = "tenant_quota_exceeded"


class UserQuotaExceededException(QuotaExceededException):
    code = "user_quota_exceeded"


class UniqueException(Exception):
    pass


class OpenAIException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
        details: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context
        self.details = details


class ProviderRejectedRequestException(OpenAIException):
    """The AI provider deterministically rejected the request (upstream 4xx).

    Subclasses OpenAIException so existing provider-error handling keeps
    catching it, but maps to 400 instead of 503: the request/configuration is
    at fault, not provider availability, and retrying cannot succeed.
    """

    pass


class ProviderCapabilityRejectedException(ProviderRejectedRequestException):
    """The provider rejected a request parameter it does not support."""

    def __init__(
        self,
        message: str = "",
        *,
        capability: Literal["response_format"],
        retry_without_capability_safe: bool,
        code: str | None = None,
        context: dict[str, object] | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(
            message,
            code=code,
            context=context,
            details=details,
        )
        self.capability = capability
        self.retry_without_capability_safe = retry_without_capability_safe


class ClaudeException(Exception):
    pass


class ValidationException(Exception):
    pass


class PydanticParseError(Exception):
    pass


class NotReadyException(Exception):
    pass


class FileNotSupportedException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context


class FileTooLargeException(Exception):
    DEFAULT_DOCS_HINT = (
        "Ask an administrator with the Storage permission to review the "
        "object-content deployment policy."
    )

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str = "file_too_large",
        context: dict[str, object] | None = None,
        file_size: int | None = None,
        max_size: int | None = None,
        limit_name: str | None = None,
        docs_hint: str | None = None,
    ):
        self.code = code
        self.context = context
        self.file_size = file_size
        self.max_size = max_size
        self.limit_name = limit_name
        self.docs_hint = docs_hint or self.DEFAULT_DOCS_HINT

        if message is None:
            message = self._build_default_message()

        super().__init__(message)

    @staticmethod
    def _format_bytes(value: int) -> str:
        if value < 1024:
            return f"{value} bytes"

        size = float(value)
        units = ("KB", "MB", "GB", "TB")

        for unit in units:
            size /= 1024
            if size < 1024 or unit == units[-1]:
                return f"{size:.1f} {unit}"

        return f"{value} bytes"

    def _build_default_message(self) -> str:
        if self.file_size is not None and self.max_size is not None:
            message = (
                "File size limit exceeded: "
                f"got {self.file_size} bytes ({self._format_bytes(self.file_size)}), "
                f"maximum allowed is {self.max_size} bytes ({self._format_bytes(self.max_size)})."
            )
        elif self.max_size is not None:
            message = (
                "File size limit exceeded: "
                f"maximum allowed is {self.max_size} bytes ({self._format_bytes(self.max_size)})."
            )
        else:
            message = "File size limit exceeded."

        if self.limit_name:
            message += f" The active limit is {self.limit_name}."

        if self.docs_hint:
            message += f" {self.docs_hint}"

        return message

    @property
    def details(self) -> dict[str, Any]:
        details: dict[str, Any] = {}

        if self.file_size is not None:
            details["file_size_bytes"] = self.file_size
            details["file_size_human"] = self._format_bytes(self.file_size)

        if self.max_size is not None:
            details["max_size_bytes"] = self.max_size
            details["max_size_human"] = self._format_bytes(self.max_size)

        if self.limit_name is not None:
            details["limit_name"] = self.limit_name

        return details


class InvalidFilenameException(Exception):
    pass


class InfoBlobPublicationConflictError(RuntimeError):
    """The locked publication identities resolve to different active sources."""


class ChunkEmbeddingMisMatchException(Exception):
    pass


class CrawlerException(Exception):
    pass


class CrawlTimeoutError(CrawlerException):
    """Raised when a crawl times out but may have partial results.

    This is a controlled termination, not a failure. The crawler ran for
    the configured max_length but didn't complete naturally. Partial results
    in the JSONL spool file should be preserved and persisted.

    Attributes:
        url: The URL that was being crawled
        timeout_seconds: The timeout value that was exceeded
        pages_collected: Number of pages in the spool file (if known)
    """

    def __init__(
        self,
        url: str,
        timeout_seconds: int,
        pages_collected: int = 0,
        message: str | None = None,
    ):
        self.url = url
        self.timeout_seconds = timeout_seconds
        self.pages_collected = pages_collected
        msg = message or f"Crawl timeout: exceeded {timeout_seconds}s for {url}"
        if pages_collected > 0:
            msg += f" ({pages_collected} pages collected)"
        super().__init__(msg)


class NameCollisionException(Exception):
    pass


class PromptInUseException(Exception):
    """Raised when deleting a prompt library entry that the personal assistant
    governance policy still uses.

    Surfaced as 409 with its own error code, so a client can say what blocks
    the delete and how to clear it; it used to borrow NAME_COLLISION, whose
    text is about a taken name.
    """

    pass


class SkillRevisionConflictException(Exception):
    pass


class UserNotCreatedInEneoError(Exception):
    pass


class ProvisioningNotAllowed(Exception):
    pass


class UserInactiveException(Exception):
    pass


class NoModelSelectedException(Exception):
    pass


class CrawlAlreadyRunningException(Exception):
    pass


class IAMException(Exception):
    pass


class InternalHTTPException(Exception):
    pass


class InternalServerException(Exception):
    pass


class AuditLoggingUnavailableException(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        context: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.context = context


class TenantSuspendedException(Exception):
    pass


class APIKeyNotConfiguredException(Exception):
    pass


class EncryptionNotConfiguredException(Exception):
    pass


class SystemUserProtected(Exception):
    """Raised when an admin path tries to delete or mutate a system user.

    Per-tenant system users (``users.is_system_user = true``) own seeded
    Help Assistant rows; deleting them would cascade-destroy the org-space's
    Prompt Guide and audit history. The marker is authoritative — no admin
    path is allowed to remove it.
    """

    pass


class ProviderInactiveException(Exception):
    """Raised when attempting to use a model whose provider is inactive/disabled."""

    pass


class ProviderNotFoundException(Exception):
    """Raised when the model's provider cannot be found in the database."""

    pass


class ModelNotAvailableException(Exception):
    """Raised when a model is assigned to a resource but not available in the space."""

    pass


class KnowledgeModelUnavailableException(Exception):
    """Raised when a knowledge source uses an embedding model that is not available."""

    pass


class SecurityClassificationMismatchException(Exception):
    """Raised when a resource does not meet the space's security classification."""

    pass


class MCPClientError(Exception):
    """Raised when an upstream MCP service fails."""

    pass


class MCPAuthenticationError(MCPClientError):
    """Raised when upstream MCP authentication fails."""

    pass


class MCPToolCallTimedOut(MCPClientError):
    """Raised when a tool call did not finish within its time."""


class MCPToolAnswerTooLarge(MCPClientError):
    """Raised when a server sends more for a tool call than the caller accepts.

    The response was stopped while it arrived: nothing of it was decoded, so
    what it carried, the answer or something else, is not known.
    """


# Map exceptions to response codes
# Set message to None to use the internal message
# Set error codes in the range 9000 - 9999
EXCEPTION_MAP = {
    NotFoundException: (404, "Not found", ErrorCodes.NOT_FOUND),
    UnauthorizedException: (403, None, ErrorCodes.UNAUTHORIZED),
    UnsupportedModelException: (400, None, ErrorCodes.UNSUPPORTED_MODEL),
    QueryException: (400, None, ErrorCodes.QUERY_ERROR),
    UniqueUserException: (400, None, ErrorCodes.UNIQUE_USER_ERROR),
    AuthenticationException: (401, "Unauthenticated", ErrorCodes.AUTHENTICATION_ERROR),
    UserNotCreatedInEneoError: (
        401,
        "User is not created",
        ErrorCodes.USER_NOT_CREATED,
    ),
    BadRequestException: (400, None, ErrorCodes.BAD_REQUEST),
    ResourceGoneException: (410, None, ErrorCodes.RESOURCE_GONE),
    ConflictException: (409, None, ErrorCodes.CONFLICT),
    ModelInUseException: (
        400,
        "Model is currently in use and cannot be deleted.",
        ErrorCodes.MODEL_IN_USE,
    ),
    QuotaExceededException: (403, None, ErrorCodes.QUOTA_EXCEEDED),
    UniqueException: (400, None, ErrorCodes.UNIQUE_ERROR),
    OpenAIException: (503, None, ErrorCodes.OPENAI_ERROR),
    # Starlette resolves handlers via MRO, so this subclass entry wins over
    # the OpenAIException one for deterministic upstream rejections.
    ProviderRejectedRequestException: (
        400,
        None,
        ErrorCodes.PROVIDER_REJECTED_REQUEST,
    ),
    ClaudeException: (503, None, ErrorCodes.CLAUDE_ERROR),
    ValidationException: (422, None, ErrorCodes.VALIDATION_ERROR),
    PydanticParseError: (500, None, ErrorCodes.PYDANTIC_PARSE_ERROR),
    FileNotSupportedException: (415, None, ErrorCodes.FILE_NOT_SUPPORTED),
    FileTooLargeException: (413, None, ErrorCodes.FILE_TOO_LARGE),
    InvalidFilenameException: (400, None, ErrorCodes.INVALID_FILENAME),
    ChunkEmbeddingMisMatchException: (
        500,
        "Something went wrong.",
        ErrorCodes.CHUNK_EMBEDDING_MISMATCH,
    ),
    NameCollisionException: (409, None, ErrorCodes.NAME_COLLISION),
    PromptInUseException: (409, None, ErrorCodes.PROMPT_IN_USE_BY_GOVERNANCE),
    SkillRevisionConflictException: (
        409,
        None,
        ErrorCodes.SKILL_REVISION_CONFLICT,
    ),
    ProvisioningNotAllowed: (403, None, ErrorCodes.PROVISIONING_NOT_ENABLED),
    UserInactiveException: (403, None, ErrorCodes.USER_INACTIVE),
    NoModelSelectedException: (400, None, ErrorCodes.NO_MODEL_SELECTED),
    CrawlAlreadyRunningException: (429, None, ErrorCodes.CRAWL_ALREADY_RUNNING),
    IAMException: (500, None, ErrorCodes.IAM_EXCEPTION),
    InternalHTTPException: (
        500,
        "Something went wrong.",
        ErrorCodes.INTERNAL_HTTP_ERROR,
    ),
    InternalServerException: (
        500,
        "Something went wrong.",
        ErrorCodes.INTERNAL_SERVER_ERROR,
    ),
    AuditLoggingUnavailableException: (503, None, ErrorCodes.INTERNAL_SERVER_ERROR),
    TenantSuspendedException: (403, "Tenant is suspended", ErrorCodes.TENANT_SUSPENDED),
    APIKeyNotConfiguredException: (503, None, ErrorCodes.API_KEY_NOT_CONFIGURED),
    EncryptionNotConfiguredException: (
        503,
        None,
        ErrorCodes.ENCRYPTION_NOT_CONFIGURED,
    ),
    # File extraction errors - use None to pass through the exception's own message
    ExtractionError: (400, None, ErrorCodes.FILE_EXTRACTION_ERROR),
    EncryptedFileError: (400, None, ErrorCodes.FILE_ENCRYPTED),
    CorruptFileError: (400, None, ErrorCodes.FILE_CORRUPT),
    UnsupportedFormatError: (415, None, ErrorCodes.FILE_FORMAT_UNSUPPORTED),
    # Provider errors - use None to pass through the exception's own message
    ProviderInactiveException: (503, None, ErrorCodes.PROVIDER_INACTIVE),
    ProviderNotFoundException: (404, None, ErrorCodes.PROVIDER_NOT_FOUND),
    # Resource configuration errors - use None to pass through the exception's own message
    ModelNotAvailableException: (400, None, ErrorCodes.MODEL_NOT_AVAILABLE),
    KnowledgeModelUnavailableException: (
        400,
        None,
        ErrorCodes.KNOWLEDGE_MODEL_UNAVAILABLE,
    ),
    SecurityClassificationMismatchException: (
        400,
        None,
        ErrorCodes.SECURITY_CLASSIFICATION_MISMATCH,
    ),
    # MCP upstream errors
    MCPClientError: (
        502,
        "MCP upstream service unavailable.",
        ErrorCodes.MCP_UPSTREAM_ERROR,
    ),
    MCPAuthenticationError: (
        502,
        "MCP upstream authentication failed.",
        ErrorCodes.MCP_UPSTREAM_AUTH_ERROR,
    ),
    NotReadyException: (
        503,
        "Resource is not ready yet.",
        ErrorCodes.RESOURCE_NOT_READY,
    ),
    SystemUserProtected: (403, None, ErrorCodes.SYSTEM_USER_PROTECTED),
}
