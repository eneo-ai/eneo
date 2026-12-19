from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from eneo.flows.domain.step_output import inline_transcript
from eneo.flows.flow_run_input_envelope import (
    FLOW_INPUT_TRANSCRIPTION_KEY,
    FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS,
    FlowRunInputEnvelopePatch,
    build_initial_run_input_envelope,
    read_admitted_audio_seconds,
    read_semantic_flow_input_payload,
    with_admitted_audio_seconds,
)
from eneo.flows.flow_run_payload_validation import (
    ensure_inline_payload_size_allowed,
    reject_reserved_input_payload_keys,
)
from eneo.flows.runtime.step_input_resolution import resolve_input_source_text
from eneo.main.config import get_settings
from eneo.main.exceptions import BadRequestException


def test_reserved_keys_include_runtime_transcription_cache() -> None:
    assert FLOW_INPUT_TRANSCRIPTION_KEY in FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS


def test_initial_run_input_envelope_stores_version_without_step_inputs() -> None:
    payload = build_initial_run_input_envelope(
        normalized_inline_payload={"case_id": "A-123"},
        flow_version=4,
    )

    assert payload == {
        "case_id": "A-123",
        "expected_flow_version": 4,
    }
    assert "file_ids" not in payload
    assert "step_inputs" not in payload


def test_read_semantic_flow_input_payload_strips_runtime_keys_and_returns_copy() -> (
    None
):
    payload = {
        "case_id": "A-123",
        "expected_flow_version": 4,
        "step_inputs": {
            "00000000-0000-0000-0000-000000000017": {
                "file_ids": ["00000000-0000-0000-0000-000000000018"]
            }
        },
        "file_ids": ["removed-top-level-file"],
        FLOW_INPUT_TRANSCRIPTION_KEY: "cached transcript",
    }

    semantic_payload = read_semantic_flow_input_payload(payload)
    semantic_payload["case_id"] = "changed"

    assert semantic_payload == {"case_id": "changed"}
    assert payload["case_id"] == "A-123"


def test_transcription_patch_has_named_merge_shape() -> None:
    transcript = inline_transcript(
        text="transcribed text", source_step_id=uuid4(), source_attempt_no=1
    )
    patch = FlowRunInputEnvelopePatch.transcription(transcript=transcript)

    assert isinstance(patch, FlowRunInputEnvelopePatch)
    assert patch.to_merge_dict() == {
        FLOW_INPUT_TRANSCRIPTION_KEY: transcript.model_dump(mode="json")
    }
    assert patch.apply_to({"case_id": "A-123"}) == {
        "case_id": "A-123",
        FLOW_INPUT_TRANSCRIPTION_KEY: transcript.model_dump(mode="json"),
    }


@pytest.mark.parametrize("reserved_key", sorted(FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS))
def test_reserved_input_payload_keys_are_rejected_and_stripped(
    reserved_key: str,
) -> None:
    with pytest.raises(BadRequestException):
        reject_reserved_input_payload_keys({reserved_key: "value"})

    run = SimpleNamespace(
        id=uuid4(),
        input_payload_json={
            "case_id": "A-123",
            reserved_key: "value",
        },
    )

    resolved = resolve_input_source_text(
        input_source="flow_input",
        run=run,
        step_order=1,
        prior_results=[],
        state=None,
        logger=MagicMock(),
    )

    assert resolved == '{"case_id": "A-123"}'


def test_the_run_keeps_the_limit_each_audio_step_was_admitted_under() -> None:
    step_id = uuid4()

    payload = with_admitted_audio_seconds(
        build_initial_run_input_envelope(
            normalized_inline_payload=None, flow_version=1
        ),
        {step_id: 18_000},
    )

    assert payload["step_inputs"] == {
        str(step_id): {"audio_max_duration_seconds": 18_000}
    }
    assert read_admitted_audio_seconds(payload) == {step_id: 18_000}
    assert read_admitted_audio_seconds(None) == {}


def test_mixed_input_limit_includes_audio_metadata_and_utf8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step_id = uuid4()
    flow_id = uuid4()
    payload = with_admitted_audio_seconds(
        build_initial_run_input_envelope(
            normalized_inline_payload={"case": "Å", "json": [0.25], "text": "Mätning"},
            flow_version=12,
            speaker_labels=True,
            max_speakers=2,
            single_recording_steps=frozenset({step_id}),
        ),
        {step_id: 1800},
    )
    expected = (
        '{"case":"Å","expected_flow_version":12,"json":[0.25],"max_speakers":2,'
        '"speaker_labels":true,"step_inputs":{"'
        + str(step_id)
        + '":{"audio_max_duration_seconds":1800,"single_recording":true}},"text":"Mätning"}'
    )
    monkeypatch.setattr(
        get_settings(), "flow_max_inline_text_bytes", len(expected.encode())
    )
    ensure_inline_payload_size_allowed(flow_id=flow_id, input_payload_json=payload)
    with pytest.raises(BadRequestException) as exc:
        ensure_inline_payload_size_allowed(
            flow_id=flow_id, input_payload_json={**payload, "case": "Å1"}
        )
    assert exc.value.code == "flow_run_input_payload_too_large"


@pytest.mark.parametrize("number", [float("1e999"), float("-1e999"), float("nan")])
def test_admission_rejects_nonfinite_numbers_like_the_json_check(number: float) -> None:
    with pytest.raises(BadRequestException) as exc:
        ensure_inline_payload_size_allowed(
            flow_id=uuid4(), input_payload_json={"json": [{"value": number}]}
        )
    assert exc.value.code == "typed_io_validation_failed"
