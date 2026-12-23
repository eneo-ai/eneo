import asyncio
from datetime import datetime, timedelta
from enum import Enum, StrEnum
from typing import Optional, Self
from uuid import UUID

from pydantic import BaseModel, field_validator, model_validator

from eneo.files.text import ExtractionError
from eneo.main.exceptions import (
    InfoBlobPublicationConflictError,
    QuotaExceededException,
    TenantQuotaExceededException,
    UserQuotaExceededException,
)
from eneo.main.models import InDB, Status
from eneo.object_content.content import (
    ContentTooLargeError,
    ObjectContentBusyError,
    ObjectContentIntegrityError,
    ObjectContentUnavailableError,
)
from eneo.observability.error_text import user_visible_error


class Task(str, Enum):
    UPLOAD_FILE = "upload_info_blob"
    TRANSCRIPTION = "transcription"
    CRAWL = "crawl"
    EMBED_GROUP = "embed_group"
    CRAWL_ALL_WEBSITES = "crawl_all_websites"
    RUN_APP = "run_app"
    PULL_CONFLUENCE_CONTENT = "pull_confluence_content"
    PULL_SHAREPOINT_CONTENT = "pull_sharepoint_content"
    SYNC_SHAREPOINT_DELTA = "sync_sharepoint_delta"
    # Nothing queues this any more: the statistics are recalculated nightly
    # without a job. The value stays so that old job rows still read.
    UPDATE_MODEL_USAGE_STATS = "update_model_usage_stats"
    ANALYZE_CONVERSATION_INSIGHTS = "analyze_conversation_insights"
    EXPORT_AUDIT_LOGS = "export_audit_logs"
    LOG_AUDIT_EVENT = "log_audit_event"


KNOWLEDGE_TASKS = (Task.UPLOAD_FILE, Task.TRANSCRIPTION)
SHAREPOINT_SYNC_QUEUE_TIMEOUT = timedelta(hours=2)
# A failure records only its code. A record from before keeps its text, shown
# to the person who started the sync once cleaned of URLs and SQL.
INTEGRATION_SYNC_TASKS = (
    Task.PULL_CONFLUENCE_CONTENT,
    Task.PULL_SHAREPOINT_CONTENT,
    Task.SYNC_SHAREPOINT_DELTA,
)


class JobFailureCode(StrEnum):
    EXTRACTION_FAILED = "extraction_failed"
    NO_EXTRACTABLE_TEXT = "no_extractable_text"
    ENCRYPTED = "encrypted"
    CORRUPT = "corrupt"
    UNSUPPORTED_FORMAT = "unsupported_format"
    PROCESSING_FAILED = "processing_failed"
    CANCELLED = "cancelled"
    PROCESSING_INTERRUPTED = "processing_interrupted"
    INVALID_JOB_PAYLOAD = "invalid_job_payload"
    QUOTA_EXCEEDED = "quota_exceeded"
    TENANT_QUOTA_EXCEEDED = "tenant_quota_exceeded"
    USER_QUOTA_EXCEEDED = "user_quota_exceeded"
    STORAGE_LIMIT_EXCEEDED = "storage_limit_exceeded"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    STORAGE_VERIFICATION_FAILED = "storage_verification_failed"
    KNOWLEDGE_SOURCE_CONFLICT = "knowledge_source_conflict"
    DISPATCH_FAILED = "dispatch_failed"
    INVALID_DISPATCH = "invalid_dispatch"
    WORKER_INTERRUPTED = "worker_interrupted"
    LEASE_EXPIRED = "lease_expired"
    REMOTE_UNREACHABLE = "remote_unreachable"
    REMOTE_BLOCKED = "remote_blocked"
    TIMED_OUT = "timed_out"
    RESOURCES_MISSING = "resources_missing"
    PAGE_LIMIT_REACHED = "page_limit_reached"
    CONTENT_SKIPPED = "content_skipped"


_EXTRACTION_FAILURE_CODES = {
    "EXTRACTION_FAILED": JobFailureCode.EXTRACTION_FAILED,
    "NO_EXTRACTABLE_TEXT": JobFailureCode.NO_EXTRACTABLE_TEXT,
    "ENCRYPTED": JobFailureCode.ENCRYPTED,
    "CORRUPT": JobFailureCode.CORRUPT,
    "UNSUPPORTED_FORMAT": JobFailureCode.UNSUPPORTED_FORMAT,
}


def failure_code_for_exception(error: BaseException) -> JobFailureCode:
    if isinstance(error, asyncio.CancelledError):
        return JobFailureCode.CANCELLED
    if isinstance(error, TenantQuotaExceededException):
        return JobFailureCode.TENANT_QUOTA_EXCEEDED
    if isinstance(error, UserQuotaExceededException):
        return JobFailureCode.USER_QUOTA_EXCEEDED
    if isinstance(error, QuotaExceededException):
        return JobFailureCode.QUOTA_EXCEEDED
    if isinstance(error, ContentTooLargeError):
        return JobFailureCode.STORAGE_LIMIT_EXCEEDED
    if isinstance(error, ObjectContentIntegrityError):
        return JobFailureCode.STORAGE_VERIFICATION_FAILED
    if isinstance(error, (ObjectContentUnavailableError, ObjectContentBusyError)):
        return JobFailureCode.STORAGE_UNAVAILABLE
    if isinstance(error, InfoBlobPublicationConflictError):
        return JobFailureCode.KNOWLEDGE_SOURCE_CONFLICT
    if isinstance(error, ExtractionError):
        return _EXTRACTION_FAILURE_CODES.get(
            error.code,
            JobFailureCode.EXTRACTION_FAILED,
        )
    return JobFailureCode.PROCESSING_FAILED


class JobBase(BaseModel):
    name: Optional[str] = None
    status: Status
    task: Task
    result_location: Optional[str] = None
    finished_at: Optional[datetime] = None


class Job(JobBase):
    # The owner: a person, or the service principal of the service key that
    # queued the job (api_key_id). See Jobs in the table module.
    user_id: UUID | None = None
    service_principal_id: UUID | None = None
    api_key_id: UUID | None = None
    acting_space_id: UUID | None = None

    def owned_by(self, user_id: UUID | None, service_principal_id: UUID | None) -> bool:
        """Whether the job belongs to exactly this owner; a job with no owner
        belongs to nobody."""
        if self.user_id is not None:
            return self.user_id == user_id
        if self.service_principal_id is not None:
            return self.service_principal_id == service_principal_id
        return False


class JobUpdate(BaseModel):
    status: Optional[Status] = None
    result_location: Optional[str] = None
    failure_code: JobFailureCode | None = None
    finished_at: Optional[datetime] = None


class JobInDb(Job, InDB):
    # Persisted values stay open so an older API replica can read a code written
    # by a newer worker during a rolling deployment. JobPublic closes the API
    # contract and normalizes unknown values to its generic fallback.
    failure_code: str | None = None


class JobPublic(JobBase, InDB):
    failure_code: JobFailureCode | None = None

    @field_validator("failure_code", mode="before")
    @classmethod
    def normalize_failure_code(cls, value: object) -> JobFailureCode | None:
        if value is None:
            return None
        try:
            return JobFailureCode(value)
        except (TypeError, ValueError):
            return None

    @model_validator(mode="after")
    def hide_failed_internal_result_location(self) -> Self:
        if self.status == Status.FAILED and (
            self.task in KNOWLEDGE_TASKS or self.task == Task.CRAWL
        ):
            self.result_location = None
        elif (
            self.status == Status.FAILED
            and self.task in INTEGRATION_SYNC_TASKS
            and self.result_location is not None
        ):
            self.result_location = user_visible_error(self.result_location)
        return self
