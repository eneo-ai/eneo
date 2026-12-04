"""What Eneo tells a model about the present.

A model knows nothing after its training data ends and assumes that moment is
now. Eneo therefore states the date in the system prompt of every completion,
rather than offering a tool the model would have to suspect it needs.

Everything rendered here must be safe to disclose to whoever is chatting. A
prompt can be coaxed out of a model, passed by it into an external tool call,
and is read by the model provider. An assistant published as a widget answers
anonymous visitors, and a visitor or service key acts through a synthetic user
whose name and role are internal labels. So this type is an allowlist: its
fields are the only facts that reach the prompt, and it holds the instant
alone. A fact about the user, the space or the organisation needs a decision
per audience before it is added here; it must never be read off the acting
user.

The day an earlier message of the same conversation was sent is rendered here
too. It is passed in, not held: a conversation is replayed only to the party
that wrote it, so it tells the reader nothing they did not already know.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from typing_extensions import TypedDict

# Named here rather than through strftime, which follows the process locale.
_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _utc_offset(offset: timedelta) -> str:
    minutes = int(offset.total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    hours, remainder = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours:02d}:{remainder:02d}"


def _weekday_and_date(day: date) -> str:
    return f"{_WEEKDAYS[day.weekday()]} {day.isoformat()}"


class StatedContext(TypedDict):
    """What one turn told the model about the present, for showing the reader.

    The reader of an answer can open this next to it, so a wrong clock or the
    wrong zone is theirs to see rather than the model's to hide.
    """

    at: str
    """The instant, ISO 8601 with the zone's offset."""
    date: str
    time: str | None
    """HH:MM, or None for a turn that was told the date alone."""
    iso_week: int
    time_zone: str
    utc_offset: str


@dataclass(frozen=True)
class AmbientContext:
    """The instant a turn starts, in the zone its dates are told in."""

    now: datetime

    def __post_init__(self) -> None:
        if self.now.utcoffset() is None:
            raise ValueError("AmbientContext needs a timezone-aware datetime.")

    @classmethod
    def at(cls, *, timezone: str, instant: datetime | None = None) -> AmbientContext:
        """The context for ``instant`` (now when omitted) in an IANA zone."""
        zone = ZoneInfo(timezone)
        if instant is None:
            return cls(now=datetime.now(zone))
        return cls(now=instant.astimezone(zone))

    def date_line(self) -> str:
        """The sentence stating today's date.

        It holds nothing finer than the day, so the system prompt stays the
        same for every request of that day and a provider's prompt cache keeps
        the conversation that follows it.
        """
        return (
            f"Current date: {_weekday_and_date(self.today)}, "
            f"ISO week {self._iso_week}. "
            f"Local time zone: {self._zone} ({self._offset}). "
            "Your training data may end well before this date; treat this date "
            "as the present."
        )

    @property
    def _zone(self) -> str:
        return getattr(self.now.tzinfo, "key", None) or self.now.tzname() or "UTC"

    @property
    def _offset(self) -> str:
        offset = self.now.utcoffset()
        assert offset is not None
        return _utc_offset(offset)

    @property
    def _iso_week(self) -> int:
        return self.now.isocalendar().week

    @property
    def _clock(self) -> str:
        return f"{self.now.hour:02d}:{self.now.minute:02d}"

    @property
    def today(self) -> date:
        return self.now.date()

    def local_date(self, instant: datetime) -> date:
        """The day ``instant`` fell on in this context's zone.

        A stored instant without a zone is read as UTC.
        """
        if instant.utcoffset() is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return instant.astimezone(self.now.tzinfo).date()

    def sent_marker(self, day: date) -> str:
        """The last line of an earlier message that was sent on another day."""
        return f"[Sent {_weekday_and_date(day)}]"

    def time_tail(self, *, state_day: bool = False) -> str:
        """The last line of the message being answered: the time it was sent.

        ``state_day`` adds the date, for a message that opens a new day in its
        conversation. Minute precision belongs here and never in the system
        prompt, which would then differ on every request.
        """
        if state_day:
            return f"[Sent {_weekday_and_date(self.today)}, local time {self._clock}]"
        return f"[Local time: {self._clock}]"

    def stated(self, *, with_time: bool) -> StatedContext:
        """The facts the prompt lines above state, as values.

        ``with_time`` is whether the turn carried ``time_tail`` as well as
        ``date_line``. Every value here is one the model was given, and every
        value the model was given is here.
        """
        return StatedContext(
            at=self.now.isoformat(timespec="seconds"),
            date=self.today.isoformat(),
            time=self._clock if with_time else None,
            iso_week=self._iso_week,
            time_zone=self._zone,
            utc_offset=self._offset,
        )
