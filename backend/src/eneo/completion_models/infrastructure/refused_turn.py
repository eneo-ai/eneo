"""What is sent instead when the AI provider refuses a turn."""

import logging
from collections.abc import Callable

from eneo.ai_models.completion_models.completion_model import Context
from eneo.completion_models.infrastructure.context_builder import Refusal
from eneo.main.exceptions import ProviderRejectedRequestException
from eneo.main.logging import get_logger
from eneo.model_providers.infrastructure.litellm_transport import (
    PROVIDER_CONTEXT_WINDOW_EXCEEDED,
    PROVIDER_REJECTED_REQUEST,
)

logger = get_logger(__name__)

_REASONS = {
    PROVIDER_CONTEXT_WINDOW_EXCEEDED.code: Refusal.TOO_LONG,
    PROVIDER_REJECTED_REQUEST.code: Refusal.OTHER,
}


class RefusedTurn:
    """Leaves something out of a turn each time the provider refuses it.

    Only the provider knows what it takes in, and what it refuses stays in the
    conversation. Repeated with every later question, it would get each of them
    refused as well.
    """

    # Each time only half is left of what can give way. That is an eighth in the
    # end: enough even when the limit in Eneo is several times too high.
    TIMES_SENT_AGAIN = 3

    def __init__(
        self,
        build_context: Callable[..., Context],
        *,
        max_tokens: int,
        model: str,
        has_sources: bool,
    ) -> None:
        super().__init__()
        self._build_context = build_context
        self._has_sources = has_sources
        self._limit = max_tokens
        self._max_tokens = max_tokens
        self._model = model
        self._refused = Refusal.NONE
        self._times_left = self.TIMES_SENT_AGAIN

    def leaner(
        self, context: Context, refusal: ProviderRejectedRequestException
    ) -> Context:
        """The turn with less in it than the ``context`` that was refused.

        Raises the refusal when it must not be sent again: Eneo stopped the
        request itself, or the turn has got so far that starting over could run
        its tools twice. Raises it too when there is no use in sending it again.
        """
        reason = _REASONS.get(refusal.code or "")
        if reason is None or refusal.turn_started:
            raise refusal

        leaner = None
        if self._times_left > 0:
            self._times_left -= 1
            leaner = self._without_a_part(context, reason)
        # The two numbers tell an operator whether the limit in Eneo is too high.
        logger.log(
            logging.WARNING if leaner is not None else logging.ERROR,
            "The provider refused a request to %s (%s) of %d estimated tokens. "
            "The model's limit in Eneo is %d. %s",
            self._model,
            refusal.code,
            context.token_count,
            self._limit,
            f"Sending it again with {leaner.token_count}."
            if leaner is not None
            else "It is not sent again.",
        )
        if leaner is None:
            raise refusal
        return leaner

    def _without_a_part(self, context: Context, reason: Refusal) -> Context | None:
        self._refused |= reason
        if reason is Refusal.TOO_LONG:
            # The provider does not say in Eneo's own tokens what it has room for.
            required = context.required_token_count
            can_give_way = min(context.token_count, self._max_tokens) - required
            self._max_tokens = required + max(can_give_way, 0) // 2

        leaner = self._build_context(max_tokens=self._max_tokens, refused=self._refused)
        if self._has_sources and not leaner.knowledge_token_count:
            # No source has room, and without one the model would answer from
            # what it happens to know. A source is never cut, so those that were
            # sent stay and the conversation gives way alone.
            if not context.knowledge_token_count:
                return None
            leaner = context.model_copy(
                update={
                    "messages": leaner.messages,
                    "token_count": leaner.token_count + context.knowledge_token_count,
                }
            )
        return None if leaner == context else leaner
