"""Admission and provider receipts shared by every model call of one visitor question."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from eneo.completion_models.domain.execution_budget import (
    ExecutionBudget,
    ExecutionLimitReached,
)


@dataclass
class WidgetModelCall:
    input_tokens: int
    output_tokens: int
    finished: bool = False
    response: object | None = field(default=None, repr=False, compare=False)

    def finish(self, prompt: int, output: int) -> None:
        self.input_tokens = max(0, prompt)
        self.output_tokens = max(0, output)
        self.response = None
        self.finished = True


@dataclass
class WidgetQuestionTokens:
    limit: int
    orchestrated: bool = False
    calls: list[WidgetModelCall] = field(default_factory=list[WidgetModelCall])

    def _available(self, *, child: bool, spent: int) -> int:
        # Keep a quarter of the question for the parent's final provider request.
        return self.limit - spent - (self.limit // 4 if child else 0)

    def can_consult(self, *, parent_prompt: int, specialist_prompt: int) -> bool:
        """Can the fixed prompts fit even before history, tools and the question?

        At least one output token is needed on each of the initial, specialist
        and final requests. Actual provider payloads still go through admit().
        """
        first = parent_prompt + 1
        child = specialist_prompt + 1
        return child <= self._available(
            child=True, spent=first
        ) and first <= self._available(child=False, spent=first + child)

    def admit(
        self, prompt: int, maximum: int, *, budget: ExecutionBudget, input_bytes: int
    ) -> WidgetModelCall:
        spent = sum(call.input_tokens + call.output_tokens for call in self.calls)
        available = self._available(child=budget.child_active, spent=spent)
        if prompt >= available or maximum < 1:
            raise ExecutionLimitReached("widget_question_tokens")
        budget.reserve_model_request(input_bytes)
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
            max(stored[0], sum(c.input_tokens for c in self.calls if c.finished))
            + sum(c.input_tokens for c in self.calls if not c.finished),
            max(stored[1], sum(c.output_tokens for c in self.calls if c.finished))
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


def finish_widget_model_call(response: object, prompt: int, output: int) -> None:
    """Settle the exact provider round using the adapter's measured or estimated usage."""
    question = current_widget_question_tokens()
    if question is not None:
        for call in question.calls:
            if call.response is response:
                call.finish(prompt, output)
                return
