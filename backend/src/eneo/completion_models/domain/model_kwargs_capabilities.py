"""Completion-model parameter controls.

Choose a stored snapshot first. Without one, use the reasoning, tenant or
legacy fallback for the model. Apply the administrator's model flags and
intersect automatic controls with explicit declarations from the installed
registry. A manual reasoning level selection (including none) wins while
reasoning is enabled. Resolution never writes the result back to storage.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from eneo.model_providers.domain.model_defaults_lookup import (
    LITELLM_MODE_TO_OUR_MODE,
    lookup_model_defaults,
)
from eneo.model_providers.infrastructure.litellm_transport import (
    get_supported_openai_params,
)
from eneo.tenants.provider_field_config import get_canonical_provider_type

logger = logging.getLogger(__name__)

ReasoningEffortLevel = Literal[
    "none", "minimal", "low", "medium", "high", "xhigh", "max"
]

# Least to most effort: the order a model's levels are stored and listed in.
REASONING_EFFORT_LEVELS: tuple[ReasoningEffortLevel, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)


class ModelKwargCapability(BaseModel):
    supported: bool = False
    control: Literal["slider", "select"] | None = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    options: list[str] | None = None
    # Set by an administrator instead of discovered: a refreshed snapshot keeps it.
    manual: bool = False

    def accepts(self, value: object | None) -> bool:
        """Whether a typed model-setting value is allowed by this capability."""
        if value is None:
            return True
        if not self.supported:
            return False
        if self.control == "select":
            return self.options is not None and value in self.options
        return True


class SupportedModelKwargs(BaseModel):
    temperature: ModelKwargCapability = Field(default_factory=ModelKwargCapability)
    top_p: ModelKwargCapability = Field(default_factory=ModelKwargCapability)
    reasoning_effort: ModelKwargCapability = Field(default_factory=ModelKwargCapability)
    verbosity: ModelKwargCapability = Field(default_factory=ModelKwargCapability)
    presence_penalty: ModelKwargCapability = Field(default_factory=ModelKwargCapability)
    frequency_penalty: ModelKwargCapability = Field(
        default_factory=ModelKwargCapability
    )
    top_k: ModelKwargCapability = Field(default_factory=ModelKwargCapability)


def _slider_capability(
    *, minimum: float, maximum: float, step: float
) -> ModelKwargCapability:
    return ModelKwargCapability(
        supported=True,
        control="slider",
        minimum=minimum,
        maximum=maximum,
        step=step,
    )


def _reasoning_effort_select() -> ModelKwargCapability:
    return ModelKwargCapability(
        supported=True,
        control="select",
        options=["low", "medium", "high"],
    )


def order_reasoning_effort_levels(options: Sequence[str]) -> list[str]:
    """Order levels from least to most effort, each once.

    A level this module has no name for comes after the named ones, in the
    order it was given: there is nothing to rank it by.
    """
    given = list(dict.fromkeys(options))
    named = [level for level in REASONING_EFFORT_LEVELS if level in given]
    return named + [level for level in given if level not in named]


def reasoning_effort_options_from_model_info(
    model_info: Mapping[str, object],
) -> list[str]:
    """Project LiteLLM reasoning levels, using its standard levels as fallback."""
    if model_info.get("supports_reasoning") is not True:
        return []

    # The registry's own list of a model's levels says more than the flags,
    # which cannot leave out `medium` or `high`. It is taken as written, so a
    # level LiteLLM adds reaches the model without a change here. An empty
    # list is left to the flags: it does not say why no level is listed.
    listed = model_info.get("reasoning_effort_levels")
    if isinstance(listed, list):
        levels = [
            level
            for level in cast("list[object]", listed)
            if isinstance(level, str) and level
        ]
        if levels:
            return order_reasoning_effort_levels(levels)

    options: list[str] = []
    if model_info.get("supports_none_reasoning_effort") is True:
        options.append("none")
    if model_info.get("supports_minimal_reasoning_effort") is True:
        options.append("minimal")
    if model_info.get("supports_low_reasoning_effort") is not False:
        options.append("low")
    options.extend(("medium", "high"))
    if model_info.get("supports_xhigh_reasoning_effort") is True:
        options.append("xhigh")
    if model_info.get("supports_max_reasoning_effort") is True:
        options.append("max")
    return options


def _default_supported_model_kwargs(*, reasoning: bool) -> SupportedModelKwargs:
    if reasoning:
        return SupportedModelKwargs(reasoning_effort=_reasoning_effort_select())

    return SupportedModelKwargs(
        temperature=_slider_capability(minimum=0, maximum=2, step=0.01)
    )


def _tenant_supported_model_kwargs() -> SupportedModelKwargs:
    return SupportedModelKwargs(
        temperature=_slider_capability(minimum=0, maximum=2, step=0.01),
        top_p=_slider_capability(minimum=0, maximum=1, step=0.01),
        presence_penalty=_slider_capability(minimum=-2, maximum=2, step=0.1),
        frequency_penalty=_slider_capability(minimum=-2, maximum=2, step=0.1),
        top_k=ModelKwargCapability(
            supported=True,
            control="slider",
            minimum=1,
            maximum=100,
            step=1,
        ),
    )


def snapshot_supported_model_kwargs(
    supported_params: list[str] | None,
    *,
    reasoning: bool,
    reasoning_effort_options: list[str] | None = None,
) -> SupportedModelKwargs:
    """Convert LiteLLM discovery data into persisted Eneo capabilities.

    This is intended for model creation/update, not request-time lookup. The
    resulting snapshot preserves configured ranges. Explicit SDK restrictions
    are applied separately when resolving the effective controls.

    `reasoning` is the admin-declared model flag. It must be honored here:
    discovery is name-based, so opaque routes (e.g. Azure deployment names)
    miss reasoning support entirely, and the persisted snapshot acts as an
    explicit override at resolve time which is never widened again.
    """
    if supported_params is None:
        return _default_supported_model_kwargs(reasoning=reasoning)

    supported = set(supported_params)
    reasoning_options = (
        reasoning_effort_options
        if reasoning_effort_options is not None
        else ["low", "medium", "high"]
    )
    snapshot = SupportedModelKwargs(
        temperature=(
            _slider_capability(minimum=0, maximum=2, step=0.01)
            if "temperature" in supported
            else ModelKwargCapability()
        ),
        top_p=(
            _slider_capability(minimum=0, maximum=1, step=0.01)
            if "top_p" in supported
            else ModelKwargCapability()
        ),
        reasoning_effort=(
            ModelKwargCapability(
                supported=True,
                control="select",
                options=reasoning_options,
            )
            if "reasoning_effort" in supported and reasoning_options
            else ModelKwargCapability()
        ),
        verbosity=(
            ModelKwargCapability(
                supported=True,
                control="select",
                options=["low", "medium", "high"],
            )
            if "verbosity" in supported
            else ModelKwargCapability()
        ),
        presence_penalty=(
            _slider_capability(minimum=-2, maximum=2, step=0.1)
            if "presence_penalty" in supported
            else ModelKwargCapability()
        ),
        frequency_penalty=(
            _slider_capability(minimum=-2, maximum=2, step=0.1)
            if "frequency_penalty" in supported
            else ModelKwargCapability()
        ),
        top_k=(
            ModelKwargCapability(
                supported=True,
                control="slider",
                minimum=1,
                maximum=100,
                step=1,
            )
            if "top_k" in supported
            else ModelKwargCapability()
        ),
    )
    if reasoning and not snapshot.reasoning_effort.supported:
        snapshot = snapshot.model_copy(
            update={"reasoning_effort": _reasoning_effort_select()}
        )
    return snapshot


def manual_reasoning_effort_options(
    model_kwargs_capabilities: object | None,
) -> list[str] | None:
    """The levels an administrator set by hand; None when they are discovered."""
    snapshot = coerce_model_kwargs_capabilities(
        model_kwargs_capabilities,
        completion_model_id=None,
        tenant_id=None,
    )
    if snapshot is None or not snapshot.reasoning_effort.manual:
        return None
    return list(snapshot.reasoning_effort.options or [])


def with_manual_reasoning_effort_options(
    snapshot: SupportedModelKwargs,
    options: Sequence[str],
) -> SupportedModelKwargs:
    """Replace a snapshot's discovered reasoning levels with an administrator's.

    An empty list is a choice too: the model reasons but takes no level, so no
    level is offered and none is sent.
    """
    ordered: list[str] = [
        level for level in REASONING_EFFORT_LEVELS if level in options
    ]
    return snapshot.model_copy(
        update={
            "reasoning_effort": ModelKwargCapability(
                supported=bool(ordered),
                control="select" if ordered else None,
                options=ordered,
                manual=True,
            )
        }
    )


def _apply_model_capability_flags(
    supported_model_kwargs: SupportedModelKwargs,
    *,
    reasoning: bool,
) -> SupportedModelKwargs:
    if reasoning:
        return supported_model_kwargs

    return supported_model_kwargs.model_copy(
        update={"reasoning_effort": ModelKwargCapability()}
    )


def coerce_model_kwargs_capabilities(
    model_kwargs_capabilities: object | None,
    *,
    completion_model_id: UUID | None,
    tenant_id: UUID | None,
) -> SupportedModelKwargs | None:
    if model_kwargs_capabilities is None:
        return None

    if isinstance(model_kwargs_capabilities, SupportedModelKwargs):
        return model_kwargs_capabilities

    try:
        return SupportedModelKwargs.model_validate(model_kwargs_capabilities)
    except ValidationError:
        logger.warning(
            "Invalid completion model kwargs capabilities; using default fallback",
            extra={
                "completion_model_id": str(completion_model_id)
                if completion_model_id
                else None,
                "tenant_id": str(tenant_id) if tenant_id else None,
            },
        )
        return None


@lru_cache(maxsize=1024)
def _registry_parameters(route: str) -> frozenset[str] | None:
    """Cache only installed model metadata, never tenant choices or credentials."""
    params = get_supported_openai_params(route)
    return frozenset(params) if params is not None else None


def _apply_registry_constraints(
    capabilities: SupportedModelKwargs,
    *,
    provider_type: str | None,
    model_name: str | None,
    litellm_model_name: str | None,
) -> SupportedModelKwargs:
    """Reconcile only explicit SDK declarations, without rewriting stored ranges.

    Unknown deployment names have no registry constraints. A manual selection
    of reasoning levels (including an empty selection) remains authoritative.
    """
    if not (provider_type and model_name) and litellm_model_name:
        provider_type, _, model_name = litellm_model_name.partition("/")
    if not provider_type or not model_name:
        return capabilities
    provider_type = get_canonical_provider_type(provider_type)
    info = lookup_model_defaults(model_name, provider_type)
    if not info or LITELLM_MODE_TO_OUR_MODE.get(info.get("mode", "")) != "completion":
        return capabilities

    # A previous SDK may have advertised controls the installed transport
    # now silently drops. Intersect, never widen a stored range or enable
    # a disabled control. Reasoning has its own level and override rules.
    route = f"{provider_type}/{model_name}"
    try:
        current = _registry_parameters(route)
    except Exception:
        logger.warning(
            "Cannot refresh supported parameters for %s", route, exc_info=True
        )
        current = None
    changes: dict[str, ModelKwargCapability] = {}
    if current is not None:
        for name in SupportedModelKwargs.model_fields:
            if name == "reasoning_effort" or name in current:
                continue
            control: ModelKwargCapability = getattr(capabilities, name)
            if control.supported and not control.manual:
                changes[name] = ModelKwargCapability()
    if info.get("supports_sampling_params") is False:
        for name in ("temperature", "top_p", "top_k"):
            changes[name] = ModelKwargCapability()
    effort = capabilities.reasoning_effort
    declared_levels = info.get("reasoning_effort_levels") or any(
        flag.endswith("_reasoning_effort") for flag in info
    )
    if effort.supported and not effort.manual and declared_levels:
        levels = reasoning_effort_options_from_model_info(info)
        if levels and levels != effort.options:
            changes["reasoning_effort"] = effort.model_copy(update={"options": levels})
    return capabilities.model_copy(update=changes) if changes else capabilities


def resolve_supported_model_kwargs(
    *,
    model_kwargs_capabilities: object | None = None,
    reasoning: bool,
    provider_type: str | None = None,
    model_name: str | None = None,
    litellm_model_name: str | None = None,
    completion_model_id: UUID | None = None,
    tenant_id: UUID | None = None,
) -> SupportedModelKwargs:
    override = coerce_model_kwargs_capabilities(
        model_kwargs_capabilities,
        completion_model_id=completion_model_id,
        tenant_id=tenant_id,
    )
    if override is not None:
        capabilities = _apply_model_capability_flags(override, reasoning=reasoning)
    elif reasoning:
        capabilities = _default_supported_model_kwargs(reasoning=True)
    elif provider_type or litellm_model_name:
        capabilities = _tenant_supported_model_kwargs()
    else:
        capabilities = _default_supported_model_kwargs(reasoning=False)
    return _apply_registry_constraints(
        capabilities,
        provider_type=provider_type,
        model_name=model_name,
        litellm_model_name=litellm_model_name,
    )
