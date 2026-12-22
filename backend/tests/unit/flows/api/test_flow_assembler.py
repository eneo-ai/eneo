"""Step outputs name their input files next to the ids, and only files whose
row could be read; a run's terminal error carries the taxonomy's guidance."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from eneo.files.text import TextMimeTypes
from eneo.flows.api.flow_assembler import FlowAssembler
from eneo.flows.api.flow_models import FlowRunErrorPublic
from eneo.flows.domain.flow import FlowStepResult
from eneo.flows.enums import FlowStepResultStatus
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_error_taxonomy import FLOW_ERROR_TAXONOMY
from eneo.flows.flow_run_error import FlowRunError
from eneo.flows.flow_run_step_input_file import FlowRunStepInputFileRef


def _step_result() -> FlowStepResult:
    now = datetime.now(timezone.utc)
    return FlowStepResult(
        id=uuid4(),
        flow_run_id=uuid4(),
        flow_id=uuid4(),
        tenant_id=uuid4(),
        step_id=uuid4(),
        step_order=1,
        assistant_id=uuid4(),
        status=FlowStepResultStatus.COMPLETED,
        created_at=now,
        updated_at=now,
    )


def test_step_outputs_name_the_readable_input_files_in_order():
    named = FlowRunStepInputFileRef(
        file_id=uuid4(), name="underlag.pdf", mimetype="application/pdf"
    )
    unnamed = FlowRunStepInputFileRef(file_id=uuid4(), name=None, mimetype=None)
    untyped = FlowRunStepInputFileRef(file_id=uuid4(), name="notes", mimetype=None)

    public = FlowAssembler().to_step_public(
        _step_result(),
        runtime_input_file_ids=[named.file_id, unnamed.file_id, untyped.file_id],
        runtime_input_files=[named, unnamed, untyped],
    )

    assert public.runtime_input_file_ids == [
        named.file_id,
        unnamed.file_id,
        untyped.file_id,
    ]
    assert [file.model_dump() for file in public.runtime_input_files or []] == [
        {
            "file_id": named.file_id,
            "name": "underlag.pdf",
            "mimetype": "application/pdf",
            "has_text": None,
        },
        {
            "file_id": untyped.file_id,
            "name": "notes",
            "mimetype": None,
            "has_text": None,
        },
    ]


@pytest.mark.parametrize(
    ("name", "retained_type", "recorded_type", "checked", "has_text", "expected"),
    [
        ("a", TextMimeTypes.XLSX, TextMimeTypes.PDF, None, True, None),
        ("a", TextMimeTypes.XLS, None, "true", True, None),
        ("a", None, TextMimeTypes.XLS, None, True, None),
        ("a.XLSX", None, None, None, True, None),
        ("a", TextMimeTypes.XLSX, None, True, True, True),
        ("a", TextMimeTypes.XLSX, None, True, False, False),
        ("a", TextMimeTypes.PDF, TextMimeTypes.PDF, None, True, True),
    ],
)
def test_completed_workbook_needs_evidence_beyond_the_filename(
    name, retained_type, recorded_type, checked, has_text, expected
):
    file_id = uuid4()
    result = _step_result()
    metadata = {"id": str(file_id), "mimetype": recorded_type, "has_text": has_text}
    if checked is not None:
        metadata["workbook_text_checked"] = checked
    result.input_payload_json = {
        "runtime_input": {"input_format": "document", "files": [metadata]}
    }
    public = FlowAssembler().to_step_public(
        result,
        runtime_input_file_ids=[file_id],
        runtime_input_files=[
            FlowRunStepInputFileRef(file_id=file_id, name=name, mimetype=retained_type)
        ],
    )
    assert public.runtime_input_files
    assert public.runtime_input_files[0].has_text is expected
    assert not public.document_text_missing


@pytest.mark.parametrize("name", ["same.pdf", "same.xlsx"])
@pytest.mark.parametrize(
    ("failed", "input_format"),
    [(False, "document"), (True, "document"), (True, "file")],
)
def test_document_evidence_follows_visible_ids_after_removal(
    failed: bool, input_format: str, name: str
):
    removed, empty, readable, hidden, other = (uuid4() for _ in range(5))
    result = _step_result()
    result.current_attempt_no = 1
    result.runtime_input_files_removed_at = result.updated_at
    runtime = {
        "input_format": input_format,
        "files": [
            {"id": str(removed), "has_text": True},
            {"id": str(readable), "has_text": True},
            {"id": str(empty), "has_text": False},
            {"id": str(hidden), "has_text": False, "name": "private.pdf"},
        ],
    }
    if failed:
        result.status = FlowStepResultStatus.FAILED
        result.error_code = "typed_io_empty_extraction"
        runtime["document_text_missing"] = True
    elif name.endswith(".xlsx"):
        for file in runtime["files"]:
            file["workbook_text_checked"] = True
    result.input_payload_json = {"runtime_input": runtime}
    ids = [empty, hidden, readable, other]
    public = FlowAssembler().to_step_public(
        result,
        runtime_input_file_ids=ids,
        runtime_input_files=[
            FlowRunStepInputFileRef(
                file_id=key, name=None if key == hidden else name, mimetype=None
            )
            for key in ids
        ],
    )
    assert public.document_text_missing is failed
    assert [(f.file_id, f.has_text) for f in public.runtime_input_files or []] == [
        (empty, False),
        (readable, True),
        (other, None),
    ]
    after_removal = FlowAssembler().to_step_public(result, runtime_input_files=[])
    assert after_removal.document_text_missing is failed
    assert after_removal.runtime_input_files == []


@pytest.mark.parametrize(
    ("input_format", "values", "failed", "marker"),
    [
        ("audio", [False], False, None),
        ("file", [False], False, None),
        (None, [False], False, None),
        ("document", [False, True], False, None),
        ("document", ["false"], False, None),
        ("document", [0], False, None),
        ("document", [False], True, None),
        ("document", [False], True, "true"),
        ("document", [True], True, True),
    ],
)
def test_uncertain_evidence_does_not_identify_a_document_failure(
    input_format, values, failed, marker
):
    file_id = uuid4()
    result = _step_result()
    result.current_attempt_no = 1
    if failed:
        result.status = FlowStepResultStatus.FAILED
        result.error_code = "typed_io_empty_extraction"
    result.input_payload_json = {
        "runtime_input": {
            "input_format": input_format,
            "files": [{"id": str(file_id), "has_text": value} for value in values],
            "document_text_missing": marker,
        }
    }
    public = FlowAssembler().to_step_public(
        result,
        runtime_input_file_ids=[file_id],
        runtime_input_files=[
            FlowRunStepInputFileRef(file_id=file_id, name="a", mimetype=None)
        ],
    )
    assert public.document_text_missing is False
    assert public.runtime_input_files and public.runtime_input_files[0].has_text is None


def test_step_outputs_without_read_names_leave_the_list_null():
    public = FlowAssembler().to_step_public(
        _step_result(), runtime_input_file_ids=[uuid4()]
    )

    assert public.runtime_input_files is None


def test_a_run_error_carries_the_taxonomys_guidance_for_its_code():
    error = FlowRunError(
        code=FlowApiErrorCode.STEP_TIMEOUT,
        message="Step 2 exceeded its execution budget.",
        step_order=2,
    )

    public = FlowRunErrorPublic.with_guidance(error)

    entry = FLOW_ERROR_TAXONOMY[FlowApiErrorCode.STEP_TIMEOUT]
    assert (public.user_action, public.consumer_action) == (
        entry.user_action,
        entry.consumer_action,
    )
    assert public.model_dump(exclude={"user_action", "consumer_action"}) == (
        error.model_dump()
    )
