"""Provider-aware resolver for LiteLLM's ``model_cost`` map.

The catalog, manual defaults, live discovery, deprecation dates and supported
parameters must agree on which provider owns a model. The older data migration
20260501_backfill_model_costs.py is frozen and is not run again on upgrades.

Resolution order:
  1. If ``provider_type`` is known, prefer the prefixed entry
     ``{provider_type}/{name}`` so Azure-served ``gpt-4o`` picks up
     ``azure/gpt-4o`` prices and not the bare ``gpt-4o`` (OpenAI) entry.
  2. Exact ``name`` match — LiteLLM lists many models (esp. OpenAI
     embeddings) only by bare name. A known provider must own the row,
     directly or through an unambiguous LiteLLM pricing bucket.
  3. When provider context is missing, accept a prefixed variant only when
     *exactly one* provider prefix matches. Multiple matches → skip,
     because picking alphabetically silently writes wrong prices to billing
     columns and the data integrity cost outweighs the convenience.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TypedDict, cast

import litellm

from eneo.model_providers.domain.model_route import model_route_issue
from eneo.model_providers.infrastructure.provider_type_support import (
    is_supported_provider_type,
    pricing_bucket_provider,
)
from eneo.tenants.provider_field_config import (
    PROVIDER_ALIASES,
    get_canonical_provider_type,
)

# LiteLLM mode → our model_type. Anything else (tts, moderation, ...) is
# filtered out. Shared with the capabilities endpoint so the two cannot drift.
LITELLM_MODE_TO_OUR_MODE: dict[str, str] = {
    "responses": "completion",
    "chat": "completion",
    "completion": "completion",
    "embedding": "embedding",
    "audio_transcription": "transcription",
    "image_generation": "image",
    "rerank": "rerank",
}


class ModelCostInfo(TypedDict, total=False):
    litellm_provider: str
    mode: str
    deprecation_date: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    output_vector_size: int | None
    supports_vision: bool
    supports_function_calling: bool
    supports_sampling_params: bool
    supports_reasoning: bool
    reasoning_effort_levels: list[str]
    supports_none_reasoning_effort: bool
    supports_minimal_reasoning_effort: bool
    supports_low_reasoning_effort: bool
    supports_xhigh_reasoning_effort: bool
    supports_max_reasoning_effort: bool
    # Cost fields. Token-based for chat/completion/embedding; per-second for
    # most audio_transcription entries (Whisper et al.).
    code_interpreter_cost_per_session: float | None
    input_cost_per_token: float | None
    output_cost_per_token: float | None
    input_cost_per_second: float | None
    output_cost_per_second: float | None
    # Per-image for image_generation entries (Imagen: output_, DALL-E: input_).
    input_cost_per_image: float | None
    output_cost_per_image: float | None


_IMAGE_SIZE_SEGMENT = re.compile(r"(?:^|/)(?:\d+-x-\d+|max-x-max)/")


def is_model_candidate(
    name: str,
    provider_type: str | None,
    registry: Mapping[str, ModelCostInfo] | None = None,
) -> bool:
    """Exclude unroutable IDs and billing rows before live type inference too."""
    if model_route_issue(model_name=name, provider_type=provider_type):
        return False
    # The catalog has already removed the provider prefix, whereas manual
    # lookup also accepts full keys. Match provider-specific fees by full key
    # so a private deployment named "container" remains selectable.
    key = name
    if provider_type:
        prefix = f"{get_canonical_provider_type(provider_type)}/"
        if not name.startswith(prefix):
            key = prefix + name

    if registry is None:
        registry = cast(Mapping[str, ModelCostInfo], getattr(litellm, "model_cost"))
    info = registry.get(key)
    if (
        info is not None
        and "code_interpreter_cost_per_session" in info
        and "input_cost_per_token" not in info
    ):
        return False

    # LiteLLM's general pricing-only predicate also matches valid named
    # Bedrock transports. Only exclude explicit price templates and add-ons.
    return not (
        "*" in key
        or "month-commitment" in key
        or _IMAGE_SIZE_SEGMENT.search(key)
        # Zoom bills add-ons as transcription rows without a distinct mode.
        or key.startswith("zoom_ai/add-on/")
    )


def lookup_model_defaults(name: str, provider_type: str | None) -> ModelCostInfo | None:
    """Use the installed registry for an exact deployment name."""
    costs = cast(Mapping[str, ModelCostInfo], getattr(litellm, "model_cost"))
    return resolve_model_defaults(costs, name, provider_type)


def resolve_model_defaults(
    model_cost: Mapping[str, ModelCostInfo],
    names: list[str | None] | str,
    provider_type: str | None,
) -> ModelCostInfo | None:
    """Resolve a LiteLLM cost entry for the given candidate name(s).

    ``names`` accepts either a single string or a list; the list form lets
    callers try multiple candidates in priority order (e.g.
    ``[litellm_model_name, display_name]`` so an operator override wins over
    the display name).

    Returns the raw ``model_cost`` row, or ``None`` if no unambiguous match.
    """
    if provider_type:
        provider_type = get_canonical_provider_type(provider_type)
    candidates: list[str] = [
        n
        for n in ([names] if isinstance(names, str) else names)
        if n and is_model_candidate(n, provider_type, model_cost)
    ]
    if not candidates:
        return None

    if provider_type:
        prefixes = [
            provider_type,
            *(
                alias
                for alias, canonical in PROVIDER_ALIASES.items()
                if canonical == provider_type
            ),
        ]
        for n in candidates:
            for prefix in prefixes:
                info = model_cost.get(f"{prefix}/{n}")
                if info is not None:
                    return info

    for n in candidates:
        info = model_cost.get(n)
        if info is None:
            continue
        owner = get_canonical_provider_type(info.get("litellm_provider", ""))
        if not provider_type:
            if owner and not is_model_candidate(
                n.removeprefix(f"{owner}/"), owner, model_cost
            ):
                continue
            return info
        if owner == provider_type:
            return info
        if (
            owner
            and not is_supported_provider_type(owner)
            and pricing_bucket_provider(n) == provider_type
        ):
            return info

    if provider_type is None:
        all_prefixes = {key.split("/", 1)[0] for key in model_cost if "/" in key}
        for n in candidates:
            matching = [p for p in all_prefixes if f"{p}/{n}" in model_cost]
            if len(matching) == 1 and is_model_candidate(n, matching[0], model_cost):
                return model_cost[f"{matching[0]}/{n}"]
    return None


def is_ambiguous(model_cost: Mapping[str, object], name: str | None) -> bool:
    """True iff ``name`` appears under more than one provider prefix and is
    not listed without prefix. Used by the backfill to count rows that were
    deliberately skipped so admins can disambiguate via the UI."""
    if not name or name in model_cost:
        return False
    prefixes = {
        key.split("/", 1)[0]
        for key in model_cost
        if "/" in key and key.split("/", 1)[1] == name
    }
    return len(prefixes) > 1
