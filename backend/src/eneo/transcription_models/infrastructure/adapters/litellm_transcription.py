from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx
import litellm
from openai import AsyncOpenAI
from tenacity import (
    retry,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from eneo.files.audio import AudioFile
from eneo.main.logging import get_logger
from eneo.model_providers.domain.model_route import resolve_model_route
from eneo.model_providers.infrastructure import litellm_transport
from eneo.model_providers.infrastructure.litellm_provider import (
    build_litellm_provider_kwargs,
)
from eneo.model_providers.infrastructure.outbound_headers_runtime import (
    apply_outbound_headers,
)
from eneo.observability.error_log import error_facts

if TYPE_CHECKING:
    from eneo.model_providers.infrastructure.outbound_headers_runtime import (
        ProviderOutboundHeaders,
    )
    from eneo.model_providers.infrastructure.tenant_model_credential_resolver import (
        TenantModelCredentialResolver,
    )
    from eneo.transcription_models.domain import TranscriptionModel

logger = get_logger(__name__)


class LiteLLMTranscriptionAdapter:
    """
    LiteLLM-based transcription adapter.

    Routes through LiteLLM for consistent provider handling.
    Constructs model name as {provider_type}/{model.model_name}.
    """

    def __init__(
        self,
        model: "TranscriptionModel",
        credential_resolver: "TenantModelCredentialResolver",
        provider_type: str,
        outbound_headers: "ProviderOutboundHeaders | None" = None,
    ) -> None:
        super().__init__()
        self.model = model
        self.credential_resolver = credential_resolver
        self.provider_type = provider_type
        # Decrypted when the adapter is built (inside the job's session
        # scope); resolved per chunk request, which needs no database.
        self.outbound_headers = outbound_headers

        # Construct LiteLLM model name with provider prefix
        # LiteLLM requires the provider prefix to know which client to use
        # Users should set provider_type to a LiteLLM-compatible value
        # (e.g., "openai", "hosted_vllm" for OpenAI-compatible APIs)
        self.litellm_model = resolve_model_route(
            provider_type=provider_type,
            model_name=model.model_name,
        )

        logger.debug(
            f"[LiteLLM] Initializing transcription adapter for model: {model.name} -> {self.litellm_model}"
        )

    def _mask_api_key(self, api_key: str) -> str:
        """Mask API key for safe logging."""
        return f"...{api_key[-4:]}" if len(api_key) > 4 else "***"

    def _client_with_headers(
        self, kwargs: dict[str, Any], headers: dict[str, str]
    ) -> AsyncOpenAI:
        """The client LiteLLM would build for this route, with ``headers`` on
        every request. It follows no redirect, so they reach no other host."""
        _, _, api_key, api_base = litellm.get_llm_provider(
            model=self.litellm_model,
            api_base=kwargs.get("api_base"),
            api_key=kwargs.get("api_key"),
        )
        return AsyncOpenAI(
            api_key=api_key,
            base_url=api_base,
            default_headers=headers,
            http_client=httpx.AsyncClient(follow_redirects=False),
        )

    def _prepare_kwargs(self) -> dict[str, Any]:
        """
        Prepare kwargs for LiteLLM transcription call with credentials.
        """
        kwargs = build_litellm_provider_kwargs(self.credential_resolver)
        apply_outbound_headers(kwargs, self.outbound_headers)
        headers = cast("dict[str, str] | None", kwargs.pop("extra_headers", None))
        if headers:
            # LiteLLM's OpenAI-compatible transcription route drops
            # extra_headers (transport-capture tests pin this), so they are
            # sent by a client of our own.
            kwargs["client"] = self._client_with_headers(kwargs, headers)

        api_key = kwargs.get("api_key")
        if isinstance(api_key, str):
            logger.debug(
                f"[LiteLLM] {self.litellm_model}: Prepared kwargs "
                f"with api_key={self._mask_api_key(api_key)}"
            )

        return kwargs

    async def get_text_from_file(self, audio_file: AudioFile) -> str:
        """
        Transcribe an audio file, splitting into 5-minute chunks with timestamps.
        """
        text = ""
        five_minutes = 60 * 5
        chunk_index = 0
        total_duration_seconds = int(audio_file.duration)

        async with audio_file.asplit_file(seconds=five_minutes) as files:
            total_chunks = len(files)

            for i, path in enumerate(files):
                block_text = await self._transcribe_chunk(path)
                start_time = chunk_index * five_minutes

                # For the last chunk, calculate the correct end time based on total duration
                if i == total_chunks - 1:
                    end_time = total_duration_seconds
                else:
                    end_time = (chunk_index + 1) * five_minutes

                start_time_formatted = f"{start_time // 60}:{start_time % 60:02d}"
                end_time_formatted = f"{end_time // 60}:{end_time % 60:02d}"

                # Add markdown formatting with timestamp
                if chunk_index > 0:
                    text += "\n\n"
                text += (
                    f"### {start_time_formatted} - {end_time_formatted}\n\n{block_text}"
                )
                chunk_index += 1

        return text

    @retry(
        wait=wait_random_exponential(min=1, max=20),
        stop=stop_after_attempt(3),
        retry=retry_if_not_exception_type(
            litellm_transport.NON_RETRYABLE_PROVIDER_ERRORS
        ),
        reraise=True,
    )
    async def _transcribe_chunk(self, file_path: Path) -> str:
        """
        Transcribe a single audio chunk using LiteLLM.
        """
        kwargs = self._prepare_kwargs()

        # Set language for Swedish models (KB-Whisper)
        if "kb-whisper" in self.model.model_name.lower():
            kwargs["language"] = "sv"
            logger.debug(
                f"[LiteLLM] {self.litellm_model}: Setting language=sv for KB-Whisper"
            )

        logger.info(
            f"[LiteLLM] {self.litellm_model}: Making transcription request for chunk"
        )

        client = cast("AsyncOpenAI | None", kwargs.get("client"))
        try:
            with open(file_path, "rb") as audio_file:
                response = await litellm_transport.atranscription(
                    model=self.litellm_model,
                    file=audio_file,
                    **kwargs,
                )

            logger.debug(f"[LiteLLM] {self.litellm_model}: Transcription successful")
            return response.text  # type: ignore[return-value]

        except Exception as e:
            # A provider's error can echo what was said in the recording.
            facts = error_facts(e)
            logger.error(
                "[LiteLLM] %s: transcription request failed: %s (status %s)",
                self.litellm_model,
                facts["error_type"],
                facts["error_status"],
                extra={
                    "provider": self.provider_type,
                    "operation": "transcription",
                    **facts,
                },
            )
            litellm_transport.raise_public_litellm_error(
                e,
                provider_type=self.provider_type,
                is_unavailable=litellm_transport.is_provider_unavailable_error,
                raise_unavailable=litellm_transport.raise_provider_unavailable,
            )
        finally:
            if client is not None:
                await client.close()
