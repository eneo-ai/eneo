import asyncio
import hashlib
import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from openai import AsyncOpenAI
from tenacity import (
    retry,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from eneo.files.audio import AudioFile
from eneo.files.transcript import TranscriptSegment

# The flow attempt's budget, when a flow step is what runs this adapter; the
# scope is ambient (like the run-cancel probe) so no caller threads it.
from eneo.flows.enums import FlowStepPhase
from eneo.flows.runtime.step_deadline import (
    budget_refusal,
    current_step_deadline_scope,
    mark_provider_request_in_flight,
    record_step_phase,
    require_step_budget,
    settle_provider_request,
)
from eneo.main.exceptions import (
    ProviderRejectedRequestException,
    TypedIOValidationException,
)
from eneo.main.logging import get_logger
from eneo.model_providers.domain.model_route import resolve_model_route
from eneo.model_providers.domain.provider_call_observer import (
    ProviderCallObserver,
    ProviderCallObserverError,
    TranscriptionCallResultFacts,
    build_transcription_call_request_facts,
)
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


@dataclass(frozen=True, slots=True)
class EmptyTranscriptionInterval:
    """Measured chunk with no provider text; file identity is attached by the flow."""

    start: float
    end: float
    file_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AdapterTranscription:
    """A whole file's transcript and the chunk windows it was decoded in.

    ``segments`` holds one entry per non-empty chunk, spanning the chunk's
    measured duration. Those boundaries come from the audio Eneo itself split
    and measured, so they are the only timestamps in the transcript that can be
    trusted; the provider's own word and segment timings are never surfaced.
    """

    text: str
    segments: tuple[TranscriptSegment, ...]
    empty_intervals: tuple[EmptyTranscriptionInterval, ...] = ()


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
            kwargs["client"] = litellm_transport.openai_client_without_redirects(
                self.litellm_model, kwargs, headers
            )

        api_key = kwargs.get("api_key")
        if isinstance(api_key, str):
            logger.debug(
                f"[LiteLLM] {self.litellm_model}: Prepared kwargs "
                f"with api_key={self._mask_api_key(api_key)}"
            )

        return kwargs

    async def get_text_from_file(
        self,
        audio_file: AudioFile,
        *,
        language: str | None = None,
        observer: "ProviderCallObserver | None" = None,
    ) -> AdapterTranscription:
        """
        Transcribe an audio file, splitting into 5-minute chunks with timestamps.

        Each chunk's measured length is accumulated so the returned segments
        and the transcript's chunk headings place every chunk's text in its
        absolute window of the whole file, including the shorter final chunk.
        """
        record_step_phase(FlowStepPhase.TRANSCRIPTION)
        text_blocks: list[str] = []
        five_minutes = 60 * 5
        segments: list[TranscriptSegment] = []
        empty_intervals: list[EmptyTranscriptionInterval] = []
        offset_seconds = 0.0

        async with audio_file.asplit_file(seconds=five_minutes) as files:
            chunk_index = -1
            async for path in files:
                chunk_index += 1
                require_step_budget(phase=f"transcription chunk {chunk_index + 1}")
                measured_seconds = await asyncio.to_thread(_measure_seconds, path)
                block_text = await self._transcribe_chunk(
                    path,
                    language=language,
                    observer=observer,
                    audio_seconds=measured_seconds,
                )
                chunk_start = offset_seconds
                offset_seconds += measured_seconds
                chunk_text = block_text.strip()
                if not chunk_text:
                    empty_intervals.append(
                        EmptyTranscriptionInterval(chunk_start, offset_seconds)
                    )
                    continue
                segments.append(
                    TranscriptSegment(
                        text=chunk_text,
                        start=chunk_start,
                        end=offset_seconds,
                    )
                )
                text_blocks.append(
                    f"### {_clock(chunk_start)} - {_clock(offset_seconds)}\n\n"
                    f"{block_text}"
                )

        return AdapterTranscription(
            text="\n\n".join(text_blocks),
            segments=tuple(segments),
            empty_intervals=tuple(empty_intervals),
        )

    @retry(
        wait=wait_random_exponential(min=1, max=20),
        stop=stop_after_attempt(3),
        retry=retry_if_not_exception_type(
            # A failure to record what a request did must never send that request
            # again: the provider already did the work and may already have
            # charged for it. Neither may a cancelled attempt (the step's budget
            # ran out) or a typed refusal: retrying would send a request the
            # runtime has already decided not to send.
            litellm_transport.NON_RETRYABLE_PROVIDER_ERRORS
            + (
                ProviderCallObserverError,
                asyncio.CancelledError,
                TypedIOValidationException,
            )
        ),
        reraise=True,
    )
    async def _transcribe_chunk(
        self,
        file_path: Path,
        *,
        language: str | None = None,
        observer: "ProviderCallObserver | None" = None,
        audio_seconds: float,
    ) -> str:
        """
        Transcribe a single audio chunk using LiteLLM.

        Each network attempt is its own recorded request, so a retry after an
        unknown outcome is visible rather than folded into the attempt it
        replaced.
        """
        kwargs = self._prepare_kwargs()
        # The client that carries configured headers belongs to this attempt
        # and is closed however it ends, a refusal before the request included.
        client = cast("AsyncOpenAI | None", kwargs.get("client"))
        try:
            return await self._request_chunk(
                file_path,
                kwargs,
                language=language,
                observer=observer,
                audio_seconds=audio_seconds,
            )
        finally:
            if client is not None:
                await client.close()

    async def _request_chunk(
        self,
        file_path: Path,
        kwargs: dict[str, Any],
        *,
        language: str | None,
        observer: "ProviderCallObserver | None",
        audio_seconds: float,
    ) -> str:
        if language is not None:
            kwargs["language"] = language
            logger.debug(
                f"[LiteLLM] {self.litellm_model}: Setting language=%s from flow/app input",
                language,
            )
        # Keep legacy default for KB-Whisper when no explicit language hint is provided.
        elif "kb-whisper" in self.model.model_name.lower():
            kwargs["language"] = "sv"
            logger.debug(
                f"[LiteLLM] {self.litellm_model}: Setting language=sv fallback for KB-Whisper"
            )

        logger.info(
            f"[LiteLLM] {self.litellm_model}: Making transcription request for chunk"
        )

        # Guards every retry: no receipt and no request once the step's
        # budget ran out.
        record_step_phase(FlowStepPhase.TRANSCRIPTION)
        require_step_budget(phase="transcription request")
        call_id: UUID | None = None
        if observer is not None:
            effective_language = kwargs.get("language")
            call_id = await observer.started(
                build_transcription_call_request_facts(
                    requested_model=self.litellm_model,
                    provider=self.provider_type,
                    language=(
                        effective_language
                        if isinstance(effective_language, str)
                        else None
                    ),
                    audio_digest=await asyncio.to_thread(_digest_file, file_path),
                    audio_seconds=audio_seconds,
                )
            )

        # Writing the receipt may itself have consumed the budget; the request
        # is admitted only against the clock as it is now, and a receipt that
        # then cannot be honoured is settled as the refusal it is.
        refusal = budget_refusal(phase="transcription request (not sent)")
        if refusal is not None:
            if observer is not None and call_id is not None:
                await observer.rejected(call_id, "budget_exhausted")
            raise refusal
        scope = current_step_deadline_scope()
        if scope is not None:
            kwargs["timeout"] = scope.deadline.remaining()
        try:
            with open(file_path, "rb") as audio_file:
                mark_provider_request_in_flight(True)
                response = await litellm_transport.atranscription(
                    model=self.litellm_model,
                    file=audio_file,
                    **kwargs,
                )
        except asyncio.CancelledError:
            settle_provider_request(known=False)
            if observer is not None and call_id is not None:
                await observer.outcome_unknown(call_id, "request_cancelled")
            raise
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
            try:
                litellm_transport.raise_public_litellm_error(
                    e,
                    provider_type=self.provider_type,
                    is_unavailable=litellm_transport.is_provider_unavailable_error,
                    raise_unavailable=litellm_transport.raise_provider_unavailable,
                )
            except ProviderRejectedRequestException:
                settle_provider_request(known=True)
                # The provider answered and refused. That is a known outcome, so
                # it must not leave the run's audio total marked incomplete.
                if observer is not None and call_id is not None:
                    await observer.rejected(call_id, "provider_rejected")
                raise
            except Exception:
                settle_provider_request(known=False)
                if observer is not None and call_id is not None:
                    await observer.outcome_unknown(call_id, "provider_error")
                raise
            raise AssertionError("Provider error mapping unexpectedly returned.")

        settle_provider_request(known=True)
        logger.debug(f"[LiteLLM] {self.litellm_model}: Transcription successful")
        if observer is not None and call_id is not None:
            await observer.completed(
                call_id,
                TranscriptionCallResultFacts(
                    response_model=getattr(response, "model", None),
                    provider_response_id=getattr(response, "id", None),
                ),
            )
        return _decode_entities(cast(str, response.text))  # type: ignore[reportUnknownMemberType]


# A complete named or numeric entity. Whisper models trained on subtitles
# write them ("120&nbsp;000&nbsp;kr"); a bare "&" ("R&D") is what was said.
_ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")


def _decode_entities(text: str) -> str:
    return _ENTITY.sub(lambda match: html.unescape(match.group(0)), text)


def _clock(seconds: float) -> str:
    """M:SS from a measured offset, floored like the segment windows."""
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def _measure_seconds(file_path: Path) -> float:
    return AudioFile(str(file_path)).duration


def _digest_file(file_path: Path) -> str:
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
