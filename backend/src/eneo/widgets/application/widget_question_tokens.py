"""Admission and provider receipts shared by every model call of one visitor question."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from eneo.completion_models.domain.execution_budget import ExecutionLimitReached


@dataclass
class WidgetModelCall:
    input_tokens: int
    output_tokens: int
    finished: bool = False
    reported_input: int = 0
    reported_output: int = 0

    def finish(self, prompt: int | None, output: int | None) -> None:
        # Without provider usage the admission estimate keeps its place.
        if prompt is not None:
            self.input_tokens = self.reported_input = max(0, prompt)
        if output is not None:
            self.output_tokens = self.reported_output = max(0, output)
        self.finished = True


@dataclass
class WidgetQuestionTokens:
    limit: int
    calls: list[WidgetModelCall] = field(default_factory=list[WidgetModelCall])

    def admit(self, prompt: int, maximum: int, *, specialist: bool) -> WidgetModelCall:
        spent = sum(call.input_tokens + call.output_tokens for call in self.calls)
        # Keep a quarter of the question for the parent's final provider request.
        available = self.limit - spent - (self.limit // 4 if specialist else 0)
        if prompt >= available or maximum < 1:
            raise ExecutionLimitReached("widget_question_tokens")
        call = WidgetModelCall(prompt, min(maximum, available - prompt))
        self.calls.append(call)
        return call

    def charge(self, stored: tuple[int, int], *, completed: bool) -> tuple[int, int]:
        if not completed:
            return sum(c.input_tokens for c in self.calls), sum(
                c.output_tokens for c in self.calls
            )
        # Stored usage includes successful providers that omit usage (the
        # adapter counts their messages and output). Dispatched, unfinished
        # attempts are absent from history and keep their reserved amount.
        return (
            max(stored[0], sum(c.reported_input for c in self.calls))
            + sum(c.input_tokens for c in self.calls if not c.finished),
            max(stored[1], sum(c.reported_output for c in self.calls))
            + sum(c.output_tokens for c in self.calls if not c.finished),
        )

    @contextmanager
    def bind(self) -> Generator[None]:
        token = _QUESTION.set(self)
        try:
            yield
        finally:
            _QUESTION.reset(token)


_QUESTION: ContextVar[WidgetQuestionTokens | None] = ContextVar(
    "widget_question_tokens", default=None
)


def current_widget_question_tokens() -> WidgetQuestionTokens | None:
    return _QUESTION.get()
