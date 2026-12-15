"""Prompt and attachment context-fit policy — the single source of truth."""

from collections.abc import Sequence

from eneo.completion_models.domain.model_capacity import ModelCapacity
from eneo.completion_models.infrastructure.context_builder import (
    count_attachment_tokens,
    count_tokens,
)
from eneo.files.file_models import File, FileType
from eneo.main.config import get_settings
from eneo.main.exceptions import BadRequestException


def attachment_token_ceiling(max_input_tokens: int | None) -> int:
    """The most tokens the system prompt + attachments may use and still leave
    room to ask a question: the model's input window minus a small reserve."""
    max_input_tokens = ModelCapacity(max_input_tokens, None).require_input_tokens()
    reserve = get_settings().attachment_context_reserve_tokens
    return max(max_input_tokens - reserve, 0)


def _attachment_tokens(files: Sequence[File], model_name: str) -> int:
    return count_attachment_tokens(
        text_files=[file for file in files if file.file_type == FileType.TEXT],
        image_files=[file for file in files if file.file_type == FileType.IMAGE],
        model_name=model_name,
    )


def prompt_and_files_fit_context(
    *,
    max_input_tokens: int | None,
    model_name: str,
    prompt_text: str,
    files: Sequence[File],
) -> bool:
    """The same check as ``assert_prompt_and_files_fit_context``, as a value."""
    used = count_tokens(prompt_text, model_name) + _attachment_tokens(files, model_name)
    return used <= attachment_token_ceiling(max_input_tokens)


def assert_prompt_and_files_fit_context(
    *,
    max_input_tokens: int | None,
    model_name: str,
    prompt_text: str,
    files: Sequence[File],
    alternative_prompts: Sequence[tuple[str, str]] = (),
) -> int:
    """Validate all variants and return the baseline cost, excluding the reserve."""
    ceiling = attachment_token_ceiling(max_input_tokens)
    attachment_tokens = _attachment_tokens(files, model_name)
    baseline_used = count_tokens(prompt_text, model_name) + attachment_tokens
    if baseline_used > ceiling:
        raise BadRequestException(
            f"The prompt and attachments need ~{baseline_used} tokens, but only "
            f"{ceiling} fit this model's context window. Remove content or "
            f"choose a model with a larger context."
        )

    for label, prompt_variant in alternative_prompts:
        used = count_tokens(prompt_variant, model_name) + attachment_tokens
        if used > ceiling:
            raise BadRequestException(
                f"The prompt for {label} and attachments need ~{used} tokens, "
                f"but only {ceiling} fit this model's context window. Remove "
                f"content or choose a model with a larger context."
            )
    return baseline_used
