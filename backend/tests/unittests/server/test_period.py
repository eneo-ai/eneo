"""What a date means when a request asks for statistics about a period."""

from datetime import datetime, timezone

import pytest
from pydantic import TypeAdapter

from eneo.main.config import get_settings, set_settings
from eneo.server.main import get_application
from eneo.server.protocol.period import InstallationDatetime


@pytest.fixture
def installation_in():
    original = get_settings()

    def in_zone(zone: str) -> None:
        set_settings(original.model_copy(update={"default_timezone": zone}))

    yield in_zone
    set_settings(original)


def _instant(value: str) -> datetime:
    read = TypeAdapter(InstallationDatetime).validate_python(value)
    return read.astimezone(timezone.utc)


@pytest.mark.parametrize(
    ("zone", "value", "instant"),
    [
        pytest.param(
            "Europe/Stockholm", "2026-12-22", "2026-12-21T23:00:00Z", id="winter"
        ),
        pytest.param(
            "Europe/Stockholm", "2026-07-01", "2026-06-30T22:00:00Z", id="summer"
        ),
        pytest.param(
            "Europe/Stockholm", "2026-03-29", "2026-03-28T23:00:00Z", id="23-hour-day"
        ),
        pytest.param(
            "Europe/Stockholm", "2026-03-30", "2026-03-29T22:00:00Z", id="day-after-23"
        ),
        pytest.param(
            "Europe/Stockholm", "2026-10-25", "2026-10-24T22:00:00Z", id="25-hour-day"
        ),
        pytest.param(
            "Europe/Stockholm", "2026-10-26", "2026-10-25T23:00:00Z", id="day-after-25"
        ),
        pytest.param(
            "America/New_York", "2026-12-22", "2026-12-22T05:00:00Z", id="another-zone"
        ),
        # The clocks go from 00:00 to 01:00, so the day begins at 01:00.
        pytest.param(
            "America/Havana", "2026-03-08", "2026-03-08T05:00:00Z", id="no-midnight"
        ),
        # The clocks go from 01:00 back to 00:00: the day begins at the first.
        pytest.param(
            "America/Havana", "2026-11-01", "2026-11-01T04:00:00Z", id="two-midnights"
        ),
        pytest.param(
            "Europe/Stockholm",
            "2026-12-22T08:30:00",
            "2026-12-22T07:30:00Z",
            id="time-without-offset",
        ),
    ],
)
def test_without_an_offset_it_is_the_installations_time(
    installation_in, zone: str, value: str, instant: str
):
    installation_in(zone)

    assert _instant(value) == datetime.fromisoformat(instant)


@pytest.mark.parametrize(
    "value",
    ["2026-12-22T00:00:00Z", "2026-12-22T00:00:00+05:30", "2026-12-22T00:00:00-08:00"],
)
def test_with_an_offset_it_is_that_instant(installation_in, value: str):
    installation_in("Europe/Stockholm")

    assert _instant(value) == datetime.fromisoformat(value)


@pytest.mark.parametrize(
    ("zone", "value"),
    [
        ("Europe/Stockholm", "0001-01-01"),
        ("America/New_York", "9999-12-31T23:59:59"),
    ],
)
def test_the_ends_of_the_calendar_can_be_asked_for(
    installation_in, zone: str, value: str
):
    """Clients send them for "since ever". The database driver turns the value into
    UTC, where an hour before the first day or after the last one cannot be written."""
    installation_in(zone)

    in_utc = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    assert _instant(value) == in_utc


def test_every_statistics_endpoint_reads_its_period_that_way():
    paths = get_application().openapi()["paths"]
    periods = {
        f"{method} {path} {parameter['name']}": parameter.get("description", "")
        for path, operations in paths.items()
        if path.startswith(("/api/v1/analysis/", "/api/v1/token-usage/"))
        for method, operation in operations.items()
        for parameter in operation.get("parameters", [])
        if "date-time" in str(parameter["schema"]) and parameter["name"] != "cursor"
    }

    assert periods
    for parameter, description in periods.items():
        assert "in the installation's time zone (`DEFAULT_TIMEZONE`)" in description, (
            f"{parameter} must be a PeriodStart or a PeriodEnd"
        )
