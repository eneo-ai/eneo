"""What a log line may say about an exception: its kinds, a status code and
where it was raised, never its message.

An exception's message can quote what it failed on: a provider's answer can
echo the input, a parser the file. A logged traceback prints that message
for the exception and every cause, so a log that removed content must not
outlive carries these facts instead.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Mapping
from typing import cast

from eneo.observability.error_text import http_response


def log_error(
    log: logging.Logger,
    level: int,
    message: str,
    *args: object,
    error: BaseException,
    extra: Mapping[str, object] | None = None,
) -> None:
    """Log `message % args`, then the error's kinds and where it was raised.

    The record carries `error_facts` and `extra`, never the error's message or
    traceback, and points at the caller.
    """
    facts = error_facts(error)
    log.log(
        level,
        message + ": %s at %s",
        *args,
        facts["error_type"],
        facts["error_at"],
        extra={**(extra or {}), **facts},
        stacklevel=2,
    )


def error_facts(error: BaseException) -> dict[str, object]:
    """Fields for a log record's `extra`.

    `error_type` names the exception and its causes, outermost first. An
    exception group gives one such chain for each exception it holds.
    `error_status` is the first HTTP status code found there, if any: an
    HTTP client's response status or an integer `status_code`.
    `error_stack` lists where each exception was raised, as
    `file:line in function`.
    `error_at` is where the failure with that status began, or else the first.
    """
    failures = _failures(error)
    reported, status = next(
        (
            (failure, status)
            for failure in failures
            for exception in failure
            if isinstance(status := _status(exception), int)
        ),
        (failures[0], None),
    )
    exceptions = {id(each): each for failure in failures for each in failure}
    began = [place for exception in reported for place in _places(exception)]
    return {
        "error_type": " | ".join(
            " <- ".join(type(exception).__name__ for exception in failure)
            for failure in failures
        ),
        "error_status": status,
        "error_stack": [
            place for exception in exceptions.values() for place in _places(exception)
        ],
        "error_at": began[-1] if began else None,
    }


def _places(exception: BaseException) -> list[str]:
    return [
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(exception.__traceback__)
    ]


def _status(exception: BaseException) -> object:
    response = http_response(exception)
    if response is not None:
        return response[0]
    return getattr(exception, "status_code", None)


def _failures(error: BaseException) -> list[list[BaseException]]:
    """Each failure in `error`, from `error` inwards to where it began.

    An exception is one failure, together with everything it was raised from.
    What a group holds failed separately: a status or a place in one of them
    says nothing about the others.
    """
    failures: list[list[BaseException]] = []
    described: set[int] = set()
    pending = [[error]]
    while pending:
        failure = pending.pop()
        # What a group holds, or what that was raised from, can also be what the
        # group was raised from.
        if id(failure[-1]) in described:
            continue
        described.add(id(failure[-1]))
        inner = [
            each for each in _raised_from(failure[-1]) if id(each) not in described
        ]
        if not inner:
            failures.append(failure)
        pending.extend([*failure, each] for each in reversed(inner))
    return failures


def _raised_from(exception: BaseException) -> list[BaseException]:
    """What a group holds, and the exception that caused this one."""
    found: list[BaseException] = []
    if isinstance(exception, BaseExceptionGroup):
        found.extend(cast("BaseExceptionGroup[BaseException]", exception).exceptions)
    cause = exception.__cause__ or (
        None if exception.__suppress_context__ else exception.__context__
    )
    if cause is not None:
        found.append(cause)
    return found
