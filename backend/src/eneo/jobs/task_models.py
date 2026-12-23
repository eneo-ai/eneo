from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from eneo.jobs.job_models import Task
from eneo.object_content.content import StorageKind


class TaskParams(BaseModel):
    user_id: UUID


class ResourceTaskParams(TaskParams):
    id: UUID


class KnowledgeTask(TaskParams):
    group_id: Optional[UUID] = None
    website_id: Optional[UUID] = None


class InfoBlobTask(TaskParams):
    group_id: UUID
    space_id: UUID


class KnowledgeOriginalAdmission(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_revision: int = Field(ge=1)
    storage_target: StorageKind
    maximum_bytes: int = Field(ge=1)


class UploadTask(InfoBlobTask):
    model_config = ConfigDict(extra="forbid")

    filename: str = Field(min_length=1, max_length=255)
    mimetype: str
    original_storage: KnowledgeOriginalAdmission


class UpdateUsageStatsTaskParams(TaskParams):
    """Parameters for updating completion model usage statistics."""

    tenant_id: UUID
    model_id: Optional[UUID] = None
    full_recalc: bool = False


class UploadInfoBlob(UploadTask):
    pass


class Transcription(UploadTask):
    pass


class AppDispatchEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    file_ids: list[UUID]


class UploadInfoBlobDispatchEnvelope(BaseModel):
    version: Literal[2] = 2
    task: Literal[Task.UPLOAD_FILE] = Task.UPLOAD_FILE
    params: UploadInfoBlob


class TranscriptionDispatchEnvelope(BaseModel):
    version: Literal[2] = 2
    task: Literal[Task.TRANSCRIPTION] = Task.TRANSCRIPTION
    params: Transcription


class SharePointImport(ResourceTaskParams):
    """Only stable references cross the commit boundary. Resolve access at start."""

    model_config = ConfigDict(extra="forbid")
    integration_knowledge_id: UUID


class SharePointImportDispatchEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    task: Literal[Task.PULL_SHAREPOINT_CONTENT] = Task.PULL_SHAREPOINT_CONTENT
    params: SharePointImport


DispatchEnvelope = (
    UploadInfoBlobDispatchEnvelope
    | TranscriptionDispatchEnvelope
    | SharePointImportDispatchEnvelope
)
_DISPATCH_ENVELOPE_ADAPTER: TypeAdapter[DispatchEnvelope] = TypeAdapter(
    DispatchEnvelope
)


def build_dispatch_envelope(
    task: Task, params: UploadInfoBlob | Transcription | SharePointImport
) -> DispatchEnvelope:
    if task == Task.UPLOAD_FILE and isinstance(params, UploadInfoBlob):
        return UploadInfoBlobDispatchEnvelope(params=params)
    if task == Task.TRANSCRIPTION and isinstance(params, Transcription):
        return TranscriptionDispatchEnvelope(params=params)
    if task == Task.PULL_SHAREPOINT_CONTENT and isinstance(params, SharePointImport):
        return SharePointImportDispatchEnvelope(params=params)
    raise ValueError(f"Unsupported durable dispatch task: {task.value}")


def validate_dispatch_envelope(
    value: object, *, task: Task, user_id: UUID
) -> DispatchEnvelope:
    """Bind the saved instructions to the task and user on the job row."""
    envelope = _DISPATCH_ENVELOPE_ADAPTER.validate_python(value)
    if envelope.task != task:
        raise ValueError("task does not match the persisted job")
    if envelope.params.user_id != user_id:
        raise ValueError("user does not match the persisted job")
    return envelope


class AnalyzeConversationInsightsTask(TaskParams):
    # The question lives in the analysis job record. Jobs queued by earlier
    # releases still carry it here; the task ignores this field.
    question: str | None = None
    from_date: str
    to_date: str
    include_followups: bool = False
    assistant_id: UUID | None = None
    group_chat_id: UUID | None = None
