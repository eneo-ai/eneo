"""The date Eneo states to a model, and the limit on what else it may state."""

from dataclasses import fields
from datetime import date, datetime, timezone

import pytest

from eneo.completion_models.domain.ambient_context import AmbientContext


def _line(instant: datetime, zone: str = "Europe/Stockholm") -> str:
    return AmbientContext.at(timezone=zone, instant=instant).date_line()


def test_date_line_names_weekday_date_week_and_zone():
    line = _line(datetime(2026, 11, 27, 13, 32, tzinfo=timezone.utc))

    assert line.startswith("Current date: Friday 2026-11-27, ISO week 48. ")
    assert "Local time zone: Europe/Stockholm (UTC+01:00)." in line


def test_date_is_the_local_one_when_utc_is_still_on_the_day_before():
    line = _line(datetime(2026, 11, 27, 23, 30, tzinfo=timezone.utc))

    assert "Saturday 2026-11-28" in line


def test_offset_follows_daylight_saving_time():
    line = _line(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc))

    assert "(UTC+02:00)" in line


@pytest.mark.parametrize(
    "zone,offset",
    [
        ("UTC", "UTC+00:00"),
        ("Asia/Kolkata", "UTC+05:30"),
        ("America/St_Johns", "UTC-03:30"),
    ],
)
def test_offset_is_written_with_sign_hours_and_minutes(zone: str, offset: str):
    line = _line(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc), zone)

    assert f"Local time zone: {zone} ({offset})." in line


def test_week_is_the_iso_week_even_when_it_belongs_to_the_year_before():
    line = _line(datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc))

    assert "Friday 2027-01-01, ISO week 53." in line


def test_line_is_the_same_for_every_moment_of_a_day():
    morning = _line(datetime(2026, 11, 27, 5, 0, tzinfo=timezone.utc))
    evening = _line(datetime(2026, 11, 27, 21, 59, 59, tzinfo=timezone.utc))

    assert morning == evening


def _stockholm(instant: datetime) -> AmbientContext:
    return AmbientContext.at(timezone="Europe/Stockholm", instant=instant)


def test_the_message_being_answered_ends_with_the_local_time():
    ambient = _stockholm(datetime(2026, 11, 27, 8, 5, tzinfo=timezone.utc))

    assert ambient.time_tail() == "[Local time: 09:05]"
    assert (
        ambient.time_tail(state_day=True)
        == "[Sent Friday 2026-11-27, local time 09:05]"
    )


def test_an_earlier_message_is_marked_with_the_local_day_it_was_sent():
    ambient = _stockholm(datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc))
    late_on_the_second_in_utc = datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)

    day = ambient.local_date(late_on_the_second_in_utc)

    assert ambient.sent_marker(day) == "[Sent Tuesday 2026-11-03]"


def test_a_stored_time_without_a_zone_is_read_as_utc():
    ambient = _stockholm(datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc))

    assert ambient.local_date(datetime(2026, 11, 2, 23, 30)) == date(2026, 11, 3)


def test_what_was_stated_can_be_shown_to_the_reader_value_for_value():
    ambient = _stockholm(datetime(2026, 11, 27, 13, 32, 10, tzinfo=timezone.utc))

    assert ambient.stated(with_time=True) == {
        "at": "2026-11-27T14:32:10+01:00",
        "date": "2026-11-27",
        "time": "14:32",
        "iso_week": 48,
        "time_zone": "Europe/Stockholm",
        "utc_offset": "UTC+01:00",
    }
    # Every value shown is one of the lines the model was given.
    assert "Friday 2026-11-27, ISO week 48" in ambient.date_line()
    assert "Europe/Stockholm (UTC+01:00)" in ambient.date_line()
    assert ambient.time_tail() == "[Local time: 14:32]"


def test_a_turn_told_the_date_alone_shows_no_time():
    ambient = _stockholm(datetime(2026, 11, 27, 13, 32, tzinfo=timezone.utc))

    assert ambient.stated(with_time=False)["time"] is None


def test_a_datetime_without_a_zone_is_refused():
    with pytest.raises(ValueError, match="timezone-aware"):
        AmbientContext(now=datetime(2026, 11, 27, 12, 0))


def test_only_the_instant_can_reach_a_prompt():
    # Whatever this type holds is disclosed to anyone chatting, including an
    # anonymous widget visitor. A new field needs a decision per audience.
    assert [field.name for field in fields(AmbientContext)] == ["now"]
