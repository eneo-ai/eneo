"""How a request states the period its statistics are for.

One rule for every statistics endpoint, so that the same period is the same days
on every page, whoever asks and wherever the server runs: a date or a time without
a UTC offset is read on the installation's clock, ``DEFAULT_TIMEZONE``.
"""

from datetime import datetime, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Query
from pydantic import AfterValidator

from eneo.main.config import get_settings


def _on_installation_clock(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value
    local = value.replace(tzinfo=ZoneInfo(get_settings().default_timezone))
    try:
        local.astimezone(timezone.utc)
    except OverflowError:
        # The calendar's first or last day, sent for "since ever": it has no room
        # for an offset, and nothing happened there that one could move.
        return value.replace(tzinfo=timezone.utc)
    return local


InstallationDatetime = Annotated[datetime, AfterValidator(_on_installation_clock)]

_HOW_READ = (
    "A date is the midnight it begins with. A value without a UTC offset is in the "
    "installation's time zone (`DEFAULT_TIMEZONE`)."
)

PeriodStart = Annotated[
    InstallationDatetime | None,
    Query(description=f"Start of the period, included. {_HOW_READ}"),
]
PeriodEnd = Annotated[
    InstallationDatetime | None,
    Query(
        description="End of the period, not included: for whole days, send the day "
        f"after the last one. {_HOW_READ}"
    ),
]
