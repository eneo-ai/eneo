from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from eneo.files.mime_support import (
    canonicalize_mime,
    supported_audio_mimes,
    supported_text_mimes,
)
from eneo.flows.domain.flow import FlowRuntimeInputConfig
from eneo.flows.type_policies import INPUT_TYPE_POLICIES
from eneo.main.exceptions import BadRequestException

if TYPE_CHECKING:
    from eneo.flows.domain.flow import FlowStep
    from eneo.flows.domain.runtime import RuntimeStep


def parse_runtime_input_config(
    input_config: dict[str, Any] | None,
) -> FlowRuntimeInputConfig:
    if not isinstance(input_config, dict):
        return FlowRuntimeInputConfig()

    raw_runtime_input = input_config.get("runtime_input")
    if raw_runtime_input is None or raw_runtime_input is False:
        return FlowRuntimeInputConfig()
    if raw_runtime_input is True:
        return FlowRuntimeInputConfig(enabled=True)
    if not isinstance(raw_runtime_input, dict):
        raise BadRequestException("Step input_config.runtime_input must be an object.")

    try:
        parsed = FlowRuntimeInputConfig.model_validate(raw_runtime_input)
    except ValidationError as exc:
        raise BadRequestException(
            "Step input_config.runtime_input is invalid."
        ) from exc

    return parsed


def build_runtime_input_config(
    step_input_config: dict[str, Any] | None,
    *,
    default_required: bool = False,
) -> FlowRuntimeInputConfig:
    config = parse_runtime_input_config(step_input_config)
    if not config.enabled:
        return config
    if default_required and not config.required:
        config = config.model_copy(update={"required": True})
    return config


def runtime_input_for_step(step: RuntimeStep | FlowStep) -> FlowRuntimeInputConfig:
    """A per-source reader can skip files only when it also reads earlier steps."""
    config = parse_runtime_input_config(step.input_config)
    if not config.enabled or config.required or config.execution_mode != "per_source":
        return config
    policy = INPUT_TYPE_POLICIES.get(step.input_type)
    if policy is not None and policy.requires_extraction:
        return config.model_copy(update={"required": True})
    return config


def runtime_input_accept_mimetypes(config: FlowRuntimeInputConfig) -> list[str]:
    if config.accepted_mimetypes_override:
        accepted = list(config.accepted_mimetypes_override)
        canonical = {canonicalize_mime(value) for value in accepted}
        # Browsers name the same audio container differently. Advertise every
        # supported spelling so a file picker enforces the server's format policy.
        return list(
            dict.fromkeys(
                accepted
                + [
                    mime
                    for mime in supported_audio_mimes()
                    if canonicalize_mime(mime) in canonical
                ]
            )
        )
    if config.input_format == "audio":
        return supported_audio_mimes()
    return supported_text_mimes()
