"""Which provider types Eneo can use, decided statically from LiteLLM.

Never call ``litellm.get_llm_provider`` to answer this: for ``github_copilot``
and ``chatgpt`` it starts an OAuth device flow that waits for minutes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import get_args

import litellm
from botocore.utils import ArnParser
from litellm.constants import BEDROCK_INVOKE_PROVIDERS_LITERAL
from litellm.litellm_core_utils.aws_partition import is_bedrock_arn
from litellm.llms.bedrock.base_aws_llm import BaseAWSLLM
from litellm.llms.bedrock.common_utils import (
    BedrockRoute,
    split_bedrock_region_path,
)
from litellm.llms.bedrock_mantle.common_utils import split_mantle_region_prefix

# Imported without a fallback on purpose: if a LiteLLM upgrade moves this
# internal module, startup and CI must fail rather than silently reject every
# provider that only this registry knows (aihubmix, crusoe, gmi, ...).
from litellm.llms.openai_like.json_loader import JSONProviderRegistry

from eneo.tenants.provider_field_config import get_canonical_provider_type

# LiteLLM routes these, but only after a sign-in in a browser that a server
# process cannot complete.
INTERACTIVE_SIGN_IN_PROVIDERS = frozenset({"github_copilot", "chatgpt"})


class ProviderTypeProblem(Enum):
    UNKNOWN_ROUTE = "unknown_route"
    INTERACTIVE_SIGN_IN = "interactive_sign_in"


def provider_type_problem(provider_type: str) -> ProviderTypeProblem | None:
    """Why Eneo cannot use ``provider_type``, or None when it can.

    Aliases such as ``vllm`` are resolved to their canonical type first.
    """
    canonical = get_canonical_provider_type(provider_type)
    if canonical in INTERACTIVE_SIGN_IN_PROVIDERS:
        return ProviderTypeProblem.INTERACTIVE_SIGN_IN
    if canonical in litellm.provider_list or JSONProviderRegistry.exists(canonical):
        return None
    return ProviderTypeProblem.UNKNOWN_ROUTE


def is_supported_provider_type(provider_type: str) -> bool:
    return provider_type_problem(provider_type) is None


# SDK-declared transports and model families can qualify a model or ARN.
# They do not all parse a region. Never strip one and try parsing again:
# that would validate a different route from the one LiteLLM will send.
_BEDROCK_QUALIFIERS = frozenset(
    get_args(BedrockRoute) + get_args(BEDROCK_INVOKE_PROVIDERS_LITERAL)
)


def _valid_regional_arn(value: str, *, service: str) -> bool:
    # ARN parsing alone accepts an empty or uppercase region. LiteLLM can
    # then silently use the environment for routing or signing.
    if not value.startswith("arn:"):
        return False
    try:
        arn = ArnParser().parse_arn(value)
        BaseAWSLLM.validate_aws_region_name(arn["region"])
    except ValueError:
        return False
    return arn["service"] == service


def has_unsupported_bedrock_region(provider: str, model_name: str) -> bool:
    """Fail closed if the transport leaves an unexplained path in the ID."""
    if provider == "bedrock_mantle":
        _, model_id = split_mantle_region_prefix(model_name)
        return "/" in model_id
    if provider != "bedrock":
        return False

    # These are complete SDK routes. A Bedrock agent uses two AWS IDs
    # (Bedrock Agent Id and AgentAliasId), never a regional path. LiteLLM
    # would also accept "agent/eu-west-1/..." and use the default region.
    if model_name.startswith("agent/"):
        agent, _, alias = model_name.removeprefix("agent/").partition("/")
        return not all(
            len(part) == 10 and part.isascii() and part.isalnum()
            for part in (agent, alias)
        )
    if model_name.startswith("agentcore/"):
        return not _valid_regional_arn(
            model_name.removeprefix("agentcore/"), service="bedrock-agentcore"
        )

    region, model_id = split_bedrock_region_path(model_name)
    qualifier, separator, target = model_id.partition("/")
    if separator and qualifier in _BEDROCK_QUALIFIERS:
        model_id = target
    if is_bedrock_arn(model_id):
        return region is not None or not _valid_regional_arn(
            model_id, service="bedrock"
        )
    return "/" in model_id


def bucket_placements(
    models_by_provider: Mapping[str, Iterable[str]],
) -> dict[str, str]:
    """Map model keys to the one supported provider LiteLLM lists them under.

    The cost map files some rows under pricing buckets rather than provider
    types (``bedrock_converse``, ``vertex_ai-language-models``);
    ``litellm.models_by_provider`` is LiteLLM's own mapping of those rows to
    the provider that routes them. A key listed under more than one supported
    provider is left out, because its route would be a guess.
    """
    homes: dict[str, set[str]] = {}
    for provider, model_keys in models_by_provider.items():
        if not is_supported_provider_type(provider):
            continue
        canonical = get_canonical_provider_type(provider)
        for model_key in model_keys:
            homes.setdefault(model_key, set()).add(canonical)
    return {
        model_key: next(iter(providers))
        for model_key, providers in homes.items()
        if len(providers) == 1
    }


def pricing_bucket_provider(model_key: str) -> str | None:
    """Resolve one unqualified price using the same membership rule as the catalog."""
    providers: Mapping[str, Iterable[str]] = getattr(litellm, "models_by_provider")
    return bucket_placements(
        {
            provider: (model_key,)
            for provider, keys in providers.items()
            if model_key in keys
        }
    ).get(model_key)
