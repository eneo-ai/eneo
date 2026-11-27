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
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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
        now = self.now
        offset = now.utcoffset()
        assert offset is not None
        zone = getattr(now.tzinfo, "key", None) or now.tzname() or "UTC"
        return (
            f"Current date: {_WEEKDAYS[now.weekday()]} {now.date().isoformat()}, "
            f"ISO week {now.isocalendar().week}. "
            f"Local time zone: {zone} ({_utc_offset(offset)}). "
            "Your training data may end well before this date; treat this date "
            "as the present."
        )
