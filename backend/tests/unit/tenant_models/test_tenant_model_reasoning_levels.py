from __future__ import annotations

import pytest
from pydantic import ValidationError

from eneo.completion_models.domain.model_kwargs_capabilities import (
    SupportedModelKwargs,
    manual_reasoning_effort_options,
    resolve_supported_model_kwargs,
    snapshot_supported_model_kwargs,
    with_manual_reasoning_effort_options,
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
    _with_reasoning_levels_from,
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
def test_a_snapshot_guesses_three_levels_for_a_model_it_cannot_look_up():
    snapshot = _snapshot_completion_capabilities(
        "hosted_vllm", "google/gemma-4-31B-it", reasoning=True
    )

    assert snapshot["reasoning_effort"] == {
        "supported": True,
        "control": "select",
        "minimum": None,
        "maximum": None,
        "step": None,
        "options": ["low", "medium", "high"],
        "manual": False,
    }


@pytest.mark.usefixtures("unknown_model")
def test_a_snapshot_takes_the_levels_set_by_hand_over_its_guess():
    snapshot = _snapshot_completion_capabilities(
        "hosted_vllm",
        "google/gemma-4-31B-it",
        reasoning=True,
        manual_reasoning_effort_options=["none", "high"],
    )

    assert manual_reasoning_effort_options(snapshot) == ["none", "high"]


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
    stored = snapshot_supported_model_kwargs(
        ["temperature", "top_k", "reasoning_effort"], reasoning=True
    ).model_dump()
    stored["top_k"]["maximum"] = 5
    refreshed = with_manual_reasoning_effort_options(
        _discovered(), ["none", "high"]
    ).model_dump()

    merged = _with_reasoning_levels_from(stored, refreshed)

    assert merged["reasoning_effort"] == refreshed["reasoning_effort"]
    assert merged["top_k"] == stored["top_k"]
    assert merged["temperature"] == stored["temperature"]


def test_a_refreshed_snapshot_stands_where_the_stored_one_cannot_be_read():
    refreshed = _discovered().model_dump()

    assert _with_reasoning_levels_from(None, refreshed) == refreshed
    assert _with_reasoning_levels_from({"top_k": "broken"}, refreshed) == refreshed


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
