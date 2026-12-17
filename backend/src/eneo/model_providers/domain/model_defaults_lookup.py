"""Provider-aware resolver for LiteLLM's ``model_cost`` map.

Runtime single source of truth used by:
  - ``/api/v1/admin/model-providers/model-defaults/`` (interactive lookup).
  - ``_enrich_with_litellm_metadata`` (live ``/v1/models`` listing enrichment).

The one-shot ``20260501_backfill_model_costs.py`` migration contains an
intentionally frozen copy of these resolution semantics so it stays runnable
without importing live application code. Runtime consumers therefore agree
structurally; changes here must still be checked against that migration copy.

Resolution order:
  1. If ``provider_type`` is known, prefer the prefixed entry
     ``{provider_type}/{name}`` so Azure-served ``gpt-4o`` picks up
     ``azure/gpt-4o`` prices and not the bare ``gpt-4o`` (OpenAI) entry.
  2. Exact ``name`` match — LiteLLM lists many models (esp. OpenAI
     embeddings) only by bare name.
  3. When provider context is missing, accept a prefixed variant only when
     *exactly one* provider prefix matches. Multiple matches → skip,
     because picking alphabetically silently writes wrong prices to billing
     columns and the data integrity cost outweighs the convenience.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict


class ModelCostInfo(TypedDict, total=False):
    litellm_provider: str
    mode: str
    deprecation_date: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    output_vector_size: int | None
    supports_vision: bool
    supports_function_calling: bool
    supports_reasoning: bool
    reasoning_effort_levels: list[str]
    supports_none_reasoning_effort: bool
    supports_minimal_reasoning_effort: bool
    supports_low_reasoning_effort: bool
    supports_xhigh_reasoning_effort: bool
    supports_max_reasoning_effort: bool
    # Cost fields. Token-based for chat/completion/embedding; per-second for
    # most audio_transcription entries (Whisper et al.).
    input_cost_per_token: float | None
    output_cost_per_token: float | None
    input_cost_per_second: float | None
    output_cost_per_second: float | None
    # Per-image for image_generation entries (Imagen: output_, DALL-E: input_).
    input_cost_per_image: float | None
    output_cost_per_image: float | None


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
    candidates: list[str] = [
        n for n in ([names] if isinstance(names, str) else names) if n
    ]
    if not candidates:
        return None

    if provider_type:
        for n in candidates:
            info = model_cost.get(f"{provider_type}/{n}")
            if info is not None:
                return info

    for n in candidates:
        info = model_cost.get(n)
        if info is not None:
            return info

    if provider_type is None:
        prefixes = {key.split("/", 1)[0] for key in model_cost if "/" in key}
        for n in candidates:
            matching = [p for p in prefixes if f"{p}/{n}" in model_cost]
            if len(matching) == 1:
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
