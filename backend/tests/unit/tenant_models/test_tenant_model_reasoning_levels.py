from __future__ import annotations

import pytest
from pydantic import ValidationError

from eneo.completion_models.domain.model_kwargs_capabilities import (
    SupportedModelKwargs,
    manual_reasoning_effort_options,
    persist_discovered_model_kwargs_capabilities,
    persist_explicit_model_kwargs_capabilities,
    resolve_supported_model_kwargs,
    snapshot_supported_model_kwargs,
    with_manual_reasoning_effort_options,
    with_reasoning_levels_from,
)
from eneo.completion_models.presentation.tenant_completion_models_router import (
    TenantCompletionModelCreate,
    TenantCompletionModelUpdate,
)
from eneo.main.exceptions import BadRequestException
from eneo.tenant_models.application import tenant_model_service
from eneo.tenant_models.application.tenant_model_service import (
    _manual_levels_after_update,
    _snapshot_completion_capabilities,
)


def _discovered() -> SupportedModelKwargs:
    return snapshot_supported_model_kwargs(
        ["temperature", "reasoning_effort"], reasoning=True
    )


def test_levels_set_by_hand_replace_the_discovered_ones_in_effort_order():
    snapshot = with_manual_reasoning_effort_options(
        _discovered(), ["xhigh", "none", "high"]
    )

    assert snapshot.reasoning_effort.options == ["none", "high", "xhigh"]
    assert snapshot.reasoning_effort.control == "select"
    assert snapshot.reasoning_effort.manual is True
    assert snapshot.temperature.supported is True


def test_no_level_set_by_hand_means_the_model_takes_none():
    stored = with_manual_reasoning_effort_options(_discovered(), []).model_dump()

    resolved = resolve_supported_model_kwargs(
        model_kwargs_capabilities=stored, reasoning=True
    )

    assert resolved.reasoning_effort.supported is False
    assert resolved.reasoning_effort.accepts("low") is False
    assert manual_reasoning_effort_options(stored) == []


def test_discovered_levels_are_not_reported_as_set_by_hand():
    assert manual_reasoning_effort_options(_discovered().model_dump()) is None
    assert manual_reasoning_effort_options(None) is None


@pytest.fixture
def unknown_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model the registry has parameters for but no reasoning levels."""

    def no_model_info(_route: str) -> dict[str, object]:
        raise ValueError("model is not mapped")

    monkeypatch.setattr(
        tenant_model_service,
        "get_supported_openai_params",
        lambda _route: ["temperature", "reasoning_effort"],
    )
    monkeypatch.setattr(tenant_model_service, "get_model_info", no_model_info)


@pytest.mark.usefixtures("unknown_model")
def test_a_snapshot_records_unknown_levels_for_a_model_it_cannot_look_up():
    snapshot = _snapshot_completion_capabilities("hosted_vllm", "google/gemma-4-31B-it")

    assert snapshot is not None
    assert snapshot["reasoning_effort"] == {
        "supported": False,
        "control": None,
        "minimum": None,
        "maximum": None,
        "step": None,
        "options": None,
        "manual": False,
        "unknown": True,
    }


@pytest.mark.usefixtures("unknown_model")
def test_levels_set_by_hand_settle_the_unknown_ones():
    snapshot = _snapshot_completion_capabilities(
        "hosted_vllm",
        "google/gemma-4-31B-it",
        manual_reasoning_effort_options=["none", "high"],
    )

    assert snapshot is not None
    assert manual_reasoning_effort_options(snapshot) == ["none", "high"]
    levels = SupportedModelKwargs.model_validate(snapshot).reasoning_effort
    assert (levels.supported, levels.unknown) == (True, False)


def test_levels_set_by_hand_are_kept_when_nothing_can_be_discovered(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        tenant_model_service, "get_supported_openai_params", lambda _route: None
    )

    snapshot = _snapshot_completion_capabilities(
        "hosted_vllm", "opaque", manual_reasoning_effort_options=["low"]
    )

    assert manual_reasoning_effort_options(snapshot) == ["low"]
    assert SupportedModelKwargs.model_validate(snapshot).temperature.supported is False


def test_levels_set_by_hand_outlive_an_update_that_does_not_name_them():
    stored = with_manual_reasoning_effort_options(
        _discovered(), ["none", "high"]
    ).model_dump()

    kept = _manual_levels_after_update(
        reasoning=True,
        provided=False,
        payload_levels=None,
        stored_capabilities=stored,
    )

    assert kept == ["none", "high"]


def test_null_goes_back_to_the_discovered_levels():
    stored = with_manual_reasoning_effort_options(
        _discovered(), ["none", "high"]
    ).model_dump()

    assert (
        _manual_levels_after_update(
            reasoning=True,
            provided=True,
            payload_levels=None,
            stored_capabilities=stored,
        )
        is None
    )


def test_a_model_that_stops_reasoning_loses_its_levels_set_by_hand():
    stored = with_manual_reasoning_effort_options(
        _discovered(), ["none", "high"]
    ).model_dump()

    assert (
        _manual_levels_after_update(
            reasoning=False,
            provided=False,
            payload_levels=None,
            stored_capabilities=stored,
        )
        is None
    )


def test_a_stored_snapshot_takes_only_its_levels_from_a_refreshed_one():
    stored = persist_explicit_model_kwargs_capabilities(
        snapshot_supported_model_kwargs(
            ["temperature", "top_k", "reasoning_effort"], reasoning=True
        )
    )
    stored["top_k"]["maximum"] = 5
    refreshed = persist_discovered_model_kwargs_capabilities(
        with_manual_reasoning_effort_options(_discovered(), ["none", "high"])
    )

    merged = with_reasoning_levels_from(stored, refreshed)

    assert merged == {**stored, "reasoning_effort": refreshed["reasoning_effort"]}


def test_a_stored_snapshot_keeps_its_controls_when_no_level_is_discovered():
    stored = persist_discovered_model_kwargs_capabilities(_discovered())

    merged = with_reasoning_levels_from(stored, None)

    assert merged is not None
    assert merged["temperature"] == stored["temperature"]
    assert merged["reasoning_effort"]["supported"] is False


def test_a_refreshed_snapshot_stands_where_the_stored_one_cannot_be_read():
    refreshed = persist_discovered_model_kwargs_capabilities(_discovered())

    assert with_reasoning_levels_from(None, refreshed) == refreshed
    assert with_reasoning_levels_from({"top_k": "broken"}, refreshed) == refreshed


def test_levels_are_refused_for_a_model_that_does_not_reason():
    with pytest.raises(BadRequestException):
        _manual_levels_after_update(
            reasoning=False,
            provided=True,
            payload_levels=["low"],
            stored_capabilities=None,
        )


def test_payloads_take_only_the_levels_a_model_can_be_sent():
    update = TenantCompletionModelUpdate(reasoning_effort_options=["xhigh", "max"])
    assert update.reasoning_effort_options == ["xhigh", "max"]
    assert (
        "reasoning_effort_options" not in TenantCompletionModelUpdate().model_fields_set
    )

    with pytest.raises(ValidationError):
        TenantCompletionModelUpdate.model_validate(
            {"reasoning_effort_options": ["ultra"]}
        )
    with pytest.raises(ValidationError):
        TenantCompletionModelCreate.model_validate(
            {
                "provider_id": "5f0e1f4e-3d0b-4b0e-9d43-0c2f4d1c7f11",
                "name": "gemma",
                "display_name": "Gemma",
                "max_input_tokens": 1,
                "max_output_tokens": 1,
                "reasoning": True,
                "reasoning_effort_options": ["ultra"],
            }
        )
