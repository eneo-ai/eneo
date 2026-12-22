from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from eneo.files.file_models import FileType
from eneo.files.text import is_workbook_mimetype
from eneo.flows.enums import FlowStepResultStatus
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.json_types import JsonObject

if TYPE_CHECKING:
    from eneo.flows.domain.flow import FlowStepResult


class FlowRunStepInputFileRef(BaseModel):
    """A file a step received, named for display. Name and MIME type are
    null when the file row cannot be read in the run's tenant."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file_id: UUID
    name: str | None
    mimetype: str | None


class FlowRunStepInputFileMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_id: UUID
    name: str
    checksum: str
    size: int
    mimetype: str | None
    file_type: FileType
    text_size_bytes: int | None
    has_text: bool
    has_transcription: bool

    def to_runtime_input_file_payload(self) -> JsonObject:
        return {
            "id": str(self.file_id),
            "name": self.name,
            "checksum": self.checksum,
            "size": self.size,
            "mimetype": self.mimetype,
            "file_type": self.file_type.value,
            "text_size_bytes": self.text_size_bytes,
            "has_text": self.has_text,
            "has_transcription": self.has_transcription,
        }


def document_text_evidence(
    result: FlowStepResult,
    retained_files: Sequence[FlowRunStepInputFileRef] = (),
) -> tuple[dict[UUID, bool], bool]:
    """Read the current result only. Other failures can share the extraction code."""
    payload: JsonObject = result.input_payload_json or {}
    runtime = payload.get("runtime_input")
    if not isinstance(runtime, dict) or runtime.get("input_format") not in (
        "document",
        "file",
    ):
        return {}, False
    missing = (
        result.status is FlowStepResultStatus.FAILED
        and result.error_code == FlowApiErrorCode.TYPED_IO_EMPTY_EXTRACTION.value
        and runtime.get("document_text_missing") is True
    )
    if not missing:
        if result.status is not FlowStepResultStatus.COMPLETED:
            return {}, False
        if (
            runtime["input_format"] == "file"
            and runtime.get("execution_mode") != "per_source"
        ):
            return {}, False
    files = runtime.get("files")
    if not isinstance(files, list):
        return {}, False
    # Older workers counted a workbook's filename as text. The stored
    # metadata can be incomplete even when the retained file identifies it.
    workbooks = {
        ref.file_id
        for ref in retained_files
        if is_workbook_mimetype(ref.mimetype)
        or (not ref.mimetype and (ref.name or "").lower().endswith((".xls", ".xlsx")))
    }
    by_id: dict[UUID, bool] = {}
    unverified: set[UUID] = set()
    for file in files:
        if not isinstance(file, dict):
            continue
        key, value = file.get("id"), file.get("has_text")
        if not isinstance(key, str) or not isinstance(value, bool):
            continue
        try:
            file_id = UUID(key)
        except ValueError:
            continue
        if file_id in by_id and by_id[file_id] != value:
            return {}, False
        by_id[file_id] = value
        if (
            not missing
            and file.get("workbook_text_checked") is not True
            and (file_id in workbooks or is_workbook_mimetype(file.get("mimetype")))
        ):
            unverified.add(file_id)
    for file_id in unverified:
        del by_id[file_id]
    if missing and False not in by_id.values():
        return {}, False
    return by_id, missing
