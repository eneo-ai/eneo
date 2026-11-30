from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, AsyncGenerator, Optional

from eneo.completion_models.domain.request_preflight import (
    DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS,
    CompletionRequestPackage,
)

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import (
        Completion,
        CompletionModel,
        Context,
        ModelKwargs,
    )
    from eneo.completion_models.domain.skill_activation import SkillActivationRuntime
    from eneo.logging.logging import LoggingDetails


@dataclass(frozen=True)
class ProviderInput:
    """Canonical messages and tools sent to a completion provider."""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    built_in_tools: list[dict[str, Any]]


class CompletionModelAdapter(ABC):
    def __init__(self, model: "CompletionModel"):
        super().__init__()
        self.model = model

    def get_token_limit_of_model(self) -> int:
        raise NotImplementedError()

    def get_model_route(self) -> str:
        """Provider-qualified model identifier used for calls and token counting.

        Token counting must use the same identifier as the actual request,
        otherwise the tokenizer may silently resolve a different model.
        """
        return self.model.get_model_route()

    def get_logging_details(
        self,
        context: "Context",
        model_kwargs: "ModelKwargs | dict[str, Any] | None",
        *,
        prepared_request: CompletionRequestPackage | None = None,
    ) -> "LoggingDetails":
        raise NotImplementedError()

    @abstractmethod
    def prepare_provider_input(
        self,
        context: "Context",
        *,
        mcp_proxy: Any | None = None,
        skill_runtime: "SkillActivationRuntime | None" = None,
    ) -> ProviderInput:
        """Serialize the exact provider-visible messages and tool catalogue."""
        pass

    def package_request(
        self,
        provider_input: ProviderInput,
        *,
        model_kwargs: "ModelKwargs | dict[str, Any] | None" = None,
        useful_output_reserve_tokens: int = DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS,
    ) -> CompletionRequestPackage:
        raise NotImplementedError()

    async def get_response(
        self,
        context: "Context",
        model_kwargs: "ModelKwargs | dict[str, Any] | None",
        mcp_proxy: Any | None = None,
        skill_runtime: "SkillActivationRuntime | None" = None,
        **kwargs: Any,
    ) -> "Completion":
        raise NotImplementedError()

    def get_response_streaming(
        self, context: "Context", model_kwargs: "ModelKwargs | dict[str, Any] | None"
    ) -> Any:
        """
        Legacy streaming method for backward compatibility.

        New implementations should use the two-phase pattern:
        1. prepare_streaming() - creates stream connection (can raise exceptions)
        2. iterate_stream() - iterates the stream (yields error events for failures)

        Default implementation uses the two-phase pattern internally.
        """
        raise NotImplementedError()

    @abstractmethod
    async def prepare_streaming(
        self,
        context: "Context",
        model_kwargs: "ModelKwargs | dict[str, Any] | None" = None,
        mcp_proxy: Any | None = None,
        skill_runtime: "SkillActivationRuntime | None" = None,
        **kwargs: Any,
    ) -> Any:
        """
        Phase 1 (Pre-flight): Create streaming connection BEFORE EventSourceResponse.

        This method creates and validates the stream connection before any HTTP response
        is sent. Exceptions raised here will properly propagate as HTTP error responses.

        Can raise:
            - HTTPException: For proper HTTP error responses
            - APIKeyNotConfiguredException: Missing or invalid credentials
            - OpenAIException: Provider-specific errors (firewall, rate limit, etc.)
            - BadRequestException: Invalid parameters

        Args:
            context: The conversation context
            model_kwargs: Optional model parameters

        Returns:
            Stream object ready for iteration (provider-specific type)
        """
        pass

    @abstractmethod
    async def iterate_stream(
        self,
        stream: Any,
        context: Optional["Context"] = None,
        model_kwargs: "ModelKwargs | dict[str, Any] | None" = None,
        require_tool_approval: bool = False,
        approval_manager: Any | None = None,
        approval_context: dict[str, Any] | None = None,
        pending_approval_ids: set[str] | None = None,
    ) -> "AsyncGenerator[Completion, None]":
        """
        Phase 2 (Iteration): Iterate pre-created stream INSIDE EventSourceResponse.

        This async generator yields Completion objects from a stream that was already
        created and validated by prepare_streaming(). Called AFTER HTTP 200 is sent.

        For mid-stream failures (connection drops, etc.), this should yield error events
        instead of raising exceptions, since the HTTP response has already started.

        Example error event:
            yield Completion(
                text="",
                error="Stream error: Connection lost",
                error_code=500,
                response_type=ResponseType.ERROR,
                stop=True
            )

        Args:
            stream: The stream object from prepare_streaming()
            context: Optional conversation context (for logging)
            model_kwargs: Optional model parameters (for logging)

        Yields:
            Completion: Completion objects with text chunks or error events
        """
        # `if False: yield` keeps this abstract method an async *generator* so its
        # return type matches the async-generator overrides in subclasses (without
        # it, the base becomes a coroutine returning AsyncIterator — a pyright
        # reportIncompatibleMethodOverride). vulture flags the dead branch; the
        # file is excluded from vulture rather than dropping the typing shim.
        if False:  # pragma: no cover
            yield None  # type: ignore[misc]
