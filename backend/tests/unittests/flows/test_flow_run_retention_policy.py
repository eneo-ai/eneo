from __future__ import annotations

import pytest
from pydantic import ValidationError

from eneo.data_retention.domain.rules import RetentionExceedsSpaceError
from eneo.flows.domain.flow_run_retention_policy import (
    FlowRunInputFileRetention,
    FlowRunRetentionPolicy,
    FlowRunRetentionPolicySettings,
    require_input_files_within_run_time,
    resolve_flow_run_retention_policy,
)


@pytest.mark.parametrize(
    ("space_days", "flow_days", "effective", "source"),
    [
        (30, 7, 7, "flow"),
        (30, 30, 30, "flow"),
        (30, 90, 30, "space"),
        (30, None, 30, "space"),
        (None, 7, 7, "flow"),
    ],
)
def test_the_space_time_caps_the_flow_time(
    space_days: int | None, flow_days: int | None, effective: int, source: str
) -> None:
    resolved = resolve_flow_run_retention_policy(
        space_days=space_days, flow_days=flow_days
    )

    assert resolved.state == "configured"
    assert resolved.effective_days == effective
    assert resolved.source == source
    assert resolved.contributors.model_dump(mode="json") == {
        "space": None if space_days is None else {"days": space_days},
        "flow": None if flow_days is None else {"days": flow_days},
    }


def test_no_time_has_an_explicit_off_projection() -> None:
    resolved = resolve_flow_run_retention_policy(space_days=None, flow_days=None)

    assert resolved.state == "off"
    assert resolved.effective_days is None
    assert resolved.source == "none"


@pytest.mark.parametrize(
    "payload", [{"mode": "preserve", "days": 30}, {"mode": "automatic", "days": 30}]
)
def test_a_policy_with_a_mode_is_refused(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FlowRunRetentionPolicy.model_validate(payload)


@pytest.mark.parametrize("days", [0, 2556])
def test_policy_days_follow_the_existing_retention_bounds(days: int) -> None:
    with pytest.raises(ValidationError):
        FlowRunRetentionPolicy(days=days)


def test_the_settings_response_names_only_the_flow_scope() -> None:
    """Only a Flow's settings are read or written, so the response's scope is
    the Flow; the purge receipt and the audit keep the three levels."""
    scope = FlowRunRetentionPolicySettings.model_json_schema()["properties"]["scope"]

    assert scope.get("const", scope.get("enum")) in ("flow", ["flow"])


@pytest.mark.parametrize("hours", [0, 61321])
def test_hours_for_uploaded_files_span_an_hour_to_the_longest_run_time(
    hours: int,
) -> None:
    with pytest.raises(ValidationError):
        FlowRunInputFileRetention(hours=hours)
    assert FlowRunInputFileRetention(hours=1).hours == 1
    assert FlowRunInputFileRetention(hours=61320).hours == 61320


@pytest.mark.parametrize(
    ("space_days", "flow_days", "hours"),
    [
        (7, None, 168),
        (7, 2, 48),
        (None, 3, 72),
        (None, None, 61320),
        (7, 2, None),
    ],
)
def test_uploaded_files_may_stay_as_long_as_the_run(
    space_days: int | None, flow_days: int | None, hours: int | None
) -> None:
    require_input_files_within_run_time(
        space_days=space_days, flow_days=flow_days, hours=hours
    )


@pytest.mark.parametrize(
    ("space_days", "flow_days", "hours", "cap_days", "cap_origin"),
    [
        (7, None, 169, 7, "space"),
        (7, 2, 49, 2, "flow"),
        (7, 30, 169, 7, "space"),
        (None, 3, 73, 3, "flow"),
    ],
)
def test_uploaded_files_may_not_outlive_the_run(
    space_days: int | None,
    flow_days: int | None,
    hours: int,
    cap_days: int,
    cap_origin: str,
) -> None:
    with pytest.raises(RetentionExceedsSpaceError) as refused:
        require_input_files_within_run_time(
            space_days=space_days, flow_days=flow_days, hours=hours
        )
    assert refused.value.context == {"cap_days": cap_days, "cap_origin": cap_origin}
