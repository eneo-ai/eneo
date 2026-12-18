"""Catalog names served by ``GET /model-providers/capabilities/``.

The add-model wizard stores a picked catalog name as the model name, and
``resolve_model_route`` prefixes it with the provider type at call time. A
name that kept LiteLLM's own provider prefix was therefore routed as
``azure_ai/azure_ai/...`` (#1188).
"""

from collections import defaultdict
from typing import cast
from unittest.mock import MagicMock, patch

import litellm
import pytest

from eneo.model_providers.domain.model_defaults_lookup import (
    ModelCostInfo,
    resolve_model_defaults,
)
from eneo.model_providers.domain.model_provider_service import (
    _enrich_with_litellm_metadata,
)
from eneo.model_providers.infrastructure.provider_type_support import (
    bucket_placements,
    is_supported_provider_type,
)
from eneo.model_providers.presentation.model_provider_router import (
    ProviderCapabilities,
    get_model_defaults,
    get_provider_capabilities,
)
from eneo.tenants.provider_field_config import get_canonical_provider_type


async def _catalog(
    model_cost: dict[str, ModelCostInfo] | None = None,
) -> dict[str, ProviderCapabilities]:
    if model_cost is None:
        response = await get_provider_capabilities(_user=MagicMock())
    else:
        with patch("litellm.model_cost", model_cost):
            response = await get_provider_capabilities(_user=MagicMock())
    return response["providers"]


def _names(
    providers: dict[str, ProviderCapabilities], provider: str, mode: str
) -> list[str]:
    return [m["name"] for m in providers[provider]["models"][mode]]


async def test_catalog_names_leave_out_the_providers_own_prefix() -> None:
    providers = await _catalog(
        {
            "azure_ai/cohere-rerank-v4.0-fast": {
                "litellm_provider": "azure_ai",
                "mode": "rerank",
            },
            "mistral/codestral-2508": {"litellm_provider": "mistral", "mode": "chat"},
            "together_ai/Qwen/Qwen2.5-7B-Instruct-Turbo": {
                "litellm_provider": "together_ai",
                "mode": "chat",
            },
            # Upstream ids that merely contain a slash keep it.
            "accounts/fireworks/models/qwen3-embedding-4b": {
                "litellm_provider": "fireworks_ai",
                "mode": "embedding",
            },
            "rerank-v3.5": {"litellm_provider": "cohere", "mode": "rerank"},
            # OpenRouter's own id is "openrouter/auto": only one prefix goes.
            "openrouter/openrouter/auto": {
                "litellm_provider": "openrouter",
                "mode": "chat",
            },
        }
    )

    assert _names(providers, "azure_ai", "rerank") == ["cohere-rerank-v4.0-fast"]
    assert _names(providers, "mistral", "completion") == ["codestral-2508"]
    assert _names(providers, "together_ai", "completion") == [
        "Qwen/Qwen2.5-7B-Instruct-Turbo"
    ]
    assert _names(providers, "fireworks_ai", "embedding") == [
        "accounts/fireworks/models/qwen3-embedding-4b"
    ]
    assert _names(providers, "cohere", "rerank") == ["rerank-v3.5"]
    assert _names(providers, "openrouter", "completion") == ["openrouter/auto"]


@pytest.mark.parametrize("qualified_first", [True, False])
async def test_bare_and_qualified_entries_collapse_to_the_qualified_row(
    qualified_first: bool,
) -> None:
    bare: tuple[str, ModelCostInfo] = (
        "gemini-exp-1206",
        {"litellm_provider": "gemini", "mode": "chat", "max_input_tokens": 1048576},
    )
    qualified: tuple[str, ModelCostInfo] = (
        "gemini/gemini-exp-1206",
        {"litellm_provider": "gemini", "mode": "chat", "max_input_tokens": 2097152},
    )
    entries = [qualified, bare] if qualified_first else [bare, qualified]

    providers = await _catalog(dict(entries))

    models = providers["gemini"]["models"]["completion"]
    assert [m["name"] for m in models] == ["gemini-exp-1206"]
    assert models[0]["max_input_tokens"] == 2097152


async def test_the_raw_litellm_prefix_goes_too_under_the_canonical_provider() -> None:
    providers = await _catalog(
        {"vllm/x": {"litellm_provider": "vllm", "mode": "chat"}},
    )

    assert "vllm" not in providers
    assert _names(providers, "hosted_vllm", "completion") == ["x"]


async def test_only_a_whole_prefix_segment_is_stripped() -> None:
    providers = await _catalog(
        {
            "openai-whisper": {
                "litellm_provider": "openai",
                "mode": "audio_transcription",
            },
            "geminix/foo": {"litellm_provider": "gemini", "mode": "chat"},
        }
    )

    assert _names(providers, "openai", "transcription") == ["openai-whisper"]
    assert _names(providers, "gemini", "completion") == ["geminix/foo"]


@pytest.mark.parametrize(
    ("pricing_key", "provider", "litellm_mode"),
    [
        ("bedrock/*/1-month-commitment/cohere.command-text-v14", "bedrock", "chat"),
        (
            "bedrock/us-east-1/1-month-commitment/anthropic.claude-v2:1",
            "bedrock",
            "chat",
        ),
        (
            "bedrock/us-east-1/6-month-commitment/anthropic.claude-v2:1",
            "bedrock",
            "chat",
        ),
        ("1024-x-1024/gpt-image-1.5", "openai", "image_generation"),
        ("azure/hd/1024-x-1024/dall-e-3", "azure", "image_generation"),
        (
            "max-x-max/50-steps/stability.stable-diffusion-xl-v0",
            "bedrock",
            "image_generation",
        ),
        ("openai/container", "openai", "chat"),
        ("azure/container", "azure", "chat"),
        ("mistral/private-session", "mistral", "chat"),
        ("zoom_ai/add-on/diarization", "zoom_ai", "audio_transcription"),
        ("zoom_ai/add-on/language_detection", "zoom_ai", "audio_transcription"),
        ("zoom_ai/add-on/text_polishing", "zoom_ai", "audio_transcription"),
    ],
)
async def test_litellm_pricing_templates_are_not_offered(
    pricing_key: str, provider: str, litellm_mode: str
) -> None:
    name = pricing_key.removeprefix(f"{provider}/")
    row = {"litellm_provider": provider, "mode": litellm_mode}
    if name in {"container", "private-session"}:
        row["code_interpreter_cost_per_session"] = 0.03
    with patch("litellm.model_cost", {pricing_key: row}):
        providers = await _catalog()
        assert (
            _enrich_with_litellm_metadata(name, provider, mode_hint="transcription")
            is None
        )
        assert await get_model_defaults(name, MagicMock(), provider) == {"found": False}
        assert await get_model_defaults(pricing_key, MagicMock(), None) == {
            "found": False
        }

    # Providers with their own field definitions are listed even when empty.
    assert not any(
        models for data in providers.values() for models in data["models"].values()
    )


async def test_the_ids_that_pricing_templates_refer_to_stay() -> None:
    providers = await _catalog(
        {
            "bedrock/*/1-month-commitment/cohere.command-text-v14": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "cohere.command-text-v14": {"litellm_provider": "bedrock", "mode": "chat"},
            "bedrock/mantle/anthropic.claude-sonnet-5": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "zoom_ai/zoom-scribe-en": {
                "litellm_provider": "zoom_ai",
                "mode": "audio_transcription",
            },
            "1024-x-1024/gpt-image-1.5": {
                "litellm_provider": "openai",
                "mode": "image_generation",
            },
            "gpt-image-1.5": {"litellm_provider": "openai", "mode": "image_generation"},
            # "8x7" is part of the id; only a "<W>-x-<H>/" segment is a size.
            "together_ai/mistralai/Mixtral-8x7B-Instruct-v0.1": {
                "litellm_provider": "together_ai",
                "mode": "chat",
            },
        }
    )

    assert set(_names(providers, "bedrock", "completion")) == {
        "cohere.command-text-v14",
        "mantle/anthropic.claude-sonnet-5",
    }
    assert _names(providers, "zoom_ai", "transcription") == ["zoom-scribe-en"]
    assert _names(providers, "openai", "image") == ["gpt-image-1.5"]
    assert _names(providers, "together_ai", "completion") == [
        "mistralai/Mixtral-8x7B-Instruct-v0.1"
    ]


async def test_bedrock_suggestions_only_include_regions_the_sdk_can_route() -> None:
    # A price row can exist even when LiteLLM would send that model to its
    # default region. Use a fictitious region so future SDK additions still work.
    providers = await _catalog(
        {
            "bedrock/EU-NORTH-1/deepseek.v3.2": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "bedrock/mantle/eusc-de-east-1/deepseek.v3.2": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "bedrock/ap-southeast-99/deepseek.v3.2": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "bedrock/eu-west-1/deepseek.v3.2": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "bedrock/us-gov-west-1/amazon.nova-lite-v1:0": {
                "litellm_provider": "bedrock",
                "mode": "chat",
            },
            "azure/ap-southeast-99/my-deployment": {
                "litellm_provider": "azure",
                "mode": "chat",
            },
        }
    )

    assert set(_names(providers, "bedrock", "completion")) == {
        "eu-west-1/deepseek.v3.2",
        "us-gov-west-1/amazon.nova-lite-v1:0",
    }
    assert _names(providers, "azure", "completion") == ["ap-southeast-99/my-deployment"]


async def test_bundled_live_and_manual_models_have_identical_fields() -> None:
    user = MagicMock()
    providers = await _catalog()
    for provider, data in providers.items():
        for mode, models in data["models"].items():
            for model in models:
                live = _enrich_with_litellm_metadata(model["name"], provider)
                assert live == {"mode": mode, **model}, (provider, model["name"])
                defaults = await get_model_defaults(
                    model["name"], _user=user, provider_type=provider
                )
                assert {"name": model["name"], **defaults} == {
                    "found": True,
                    "mode": mode,
                    **model,
                }, (provider, model["name"])


async def test_transcription_suggestions_and_defaults_share_the_per_minute_price() -> (
    None
):
    prices: dict[str, ModelCostInfo] = {
        "zoom_ai/auto": {
            "litellm_provider": "zoom_ai",
            "mode": "audio_transcription",
            "input_cost_per_second": 0.000055,
        }
    }
    with patch("litellm.model_cost", prices):
        providers = await _catalog()
        defaults = await get_model_defaults(
            "auto", _user=MagicMock(), provider_type="zoom_ai"
        )

    [suggestion] = providers["zoom_ai"]["models"]["transcription"]
    assert suggestion["cost_per_minute"] == pytest.approx(0.0033)
    assert defaults["cost_per_minute"] == suggestion["cost_per_minute"]


async def test_bundled_chat_model_is_selectable_with_its_provider_defaults() -> None:
    providers = await _catalog()
    name = "gpt-6.2-astra"
    assert name in _names(providers, "openai", "completion")

    defaults = await get_model_defaults(name, _user=MagicMock(), provider_type="openai")

    assert defaults["found"] is True
    assert defaults["max_input_tokens"] == 922_000
    assert defaults["max_output_tokens"] == 128_000
    assert defaults["supports_function_calling"] is True
    assert defaults["supports_reasoning"] is True
    assert defaults["supports_vision"] is True


async def test_no_bundled_catalog_name_is_one_of_litellms_prefixed_keys() -> None:
    model_cost = cast(dict[str, ModelCostInfo], getattr(litellm, "model_cost"))

    # Keys LiteLLM lists under a provider with that provider's own prefix, raw
    # ("vllm/...") or canonical ("hosted_vllm/..."), and what they strip to.
    prefixed_keys: dict[str, set[str]] = defaultdict(set)
    stripped: set[tuple[str, str]] = set()
    for key, info in model_cost.items():
        raw_provider = info.get("litellm_provider", "")
        if not raw_provider:
            continue
        provider = get_canonical_provider_type(raw_provider)
        for prefix in (f"{provider}/", f"{raw_provider}/"):
            if key.startswith(prefix):
                prefixed_keys[provider].add(key)
                stripped.add((provider, key.removeprefix(prefix)))
                break

    providers = await _catalog()
    offered = {
        (provider, model["name"])
        for provider, data in providers.items()
        for models in data["models"].values()
        for model in models
    }

    # The bundled map must exercise the strip, or the check below is vacuous.
    assert offered & stripped

    for provider, name in offered:
        # The prefixed key itself is only a valid name when the upstream id
        # repeats the prefix ("openrouter/openrouter/auto" -> "openrouter/auto").
        if name in prefixed_keys[provider]:
            assert f"{provider}/{name}" in model_cost, (provider, name)


async def test_pricing_buckets_are_offered_under_the_provider_that_routes_them() -> (
    None
):
    model_cost: dict[str, ModelCostInfo] = {
        "us.writer.palmyra-x4-v1:0": {
            "litellm_provider": "bedrock_converse",
            "mode": "chat",
        },
        "gemini-2.5-flash": {
            "litellm_provider": "vertex_ai-language-models",
            "mode": "chat",
        },
        # LiteLLM lists no supported provider for this bucket's rows.
        "claude-opus-4": {
            "litellm_provider": "vertex_ai-anthropic_models",
            "mode": "chat",
        },
        "gpt-4.1": {"litellm_provider": "github_copilot", "mode": "chat"},
    }
    models_by_provider = {
        "bedrock": ["us.writer.palmyra-x4-v1:0"],
        "vertex_ai": ["gemini-2.5-flash"],
        "github_copilot": ["gpt-4.1"],
    }

    with patch("litellm.models_by_provider", models_by_provider):
        providers = await _catalog(model_cost)

    assert _names(providers, "bedrock", "completion") == ["us.writer.palmyra-x4-v1:0"]
    assert _names(providers, "vertex_ai", "completion") == ["gemini-2.5-flash"]
    assert not providers.keys() & {
        "bedrock_converse",
        "vertex_ai-language-models",
        "vertex_ai-anthropic_models",
        "github_copilot",
    }


async def test_every_offered_provider_type_is_supported() -> None:
    providers = await _catalog()

    assert providers
    assert [p for p in providers if not is_supported_provider_type(p)] == []


async def test_a_moved_bucket_row_still_resolves_its_defaults() -> None:
    """``/model-defaults/`` must find the row a moved catalog name came from."""
    model_cost = cast(dict[str, ModelCostInfo], getattr(litellm, "model_cost"))
    placements = bucket_placements(
        cast(dict[str, list[str]], getattr(litellm, "models_by_provider"))
    )
    moved = {
        (provider, key.removeprefix(f"{provider}/"))
        for key, provider in placements.items()
        if key in model_cost
        and not is_supported_provider_type(model_cost[key].get("litellm_provider", ""))
    }
    providers = await _catalog()
    offered = {
        (provider, model["name"])
        for provider, data in providers.items()
        for models in data["models"].values()
        for model in models
    }

    # The bundled map must have moved rows, or the check below is vacuous.
    assert moved & offered
    for provider, name in moved & offered:
        assert resolve_model_defaults(model_cost, name, provider) is not None, (
            provider,
            name,
        )


_REASONING_ROWS: dict[str, ModelCostInfo] = {
    "openai/gpt-5.2": {
        "litellm_provider": "openai",
        "mode": "chat",
        "supports_reasoning": True,
        "supports_minimal_reasoning_effort": True,
        "supports_max_reasoning_effort": True,
    },
    "openai/gpt-4o": {"litellm_provider": "openai", "mode": "chat"},
}


async def test_the_catalog_carries_each_models_reasoning_levels() -> None:
    providers = await _catalog(_REASONING_ROWS)

    levels = {
        model["name"]: model.get("reasoning_effort_options")
        for model in providers["openai"]["models"]["completion"]
    }
    assert levels == {
        "gpt-5.2": ["minimal", "low", "medium", "high", "max"],
        "gpt-4o": [],
    }


async def test_model_defaults_carry_the_reasoning_levels() -> None:
    with patch("litellm.model_cost", _REASONING_ROWS):
        known = await get_model_defaults(
            "gpt-5.2", _user=MagicMock(), provider_type="openai"
        )
        unknown = await get_model_defaults(
            "my-own-model", _user=MagicMock(), provider_type="hosted_vllm"
        )

    assert known["reasoning_effort_options"] == [
        "minimal",
        "low",
        "medium",
        "high",
        "max",
    ]
    # Nothing is said of a model the registry does not list: the form starts
    # its level boxes empty.
    assert unknown == {"found": False}


async def test_rolling_alias_keeps_provider_and_mode_for_manual_entry() -> None:
    providers = await _catalog(
        {
            "codestral/codestral-2405": {
                "litellm_provider": "codestral",
                "mode": "chat",
                "deprecation_date": "2025-06-16",
            },
            "codestral/codestral-latest": {
                "litellm_provider": "codestral",
                "mode": "chat",
            },
            "text-completion-codestral/codestral-latest": {
                "litellm_provider": "text-completion-codestral",
                "mode": "completion",
            },
        }
    )
    for name in ("codestral", "text-completion-codestral"):
        assert providers[name]["modes"] == ["completion"]
        assert providers[name]["models"]["completion"] == []


async def test_live_deployment_cannot_inherit_a_foreign_models_settings() -> None:
    name = "shared-id"
    row = {"litellm_provider": "openai", "mode": "chat", "input_cost_per_token": 0.1}
    with patch("litellm.model_cost", {name: row}):
        assert await get_model_defaults(name, MagicMock(), "hosted_vllm") == {
            "found": False
        }
        assert _enrich_with_litellm_metadata(name, "hosted_vllm", "embedding") == {
            "name": name,
            "mode": "embedding",
        }
        assert _enrich_with_litellm_metadata(name, "openai", "embedding") == {
            "name": name,
            "mode": "embedding",
        }


async def test_manual_embedding_defaults_share_alias_and_dimension_with_catalog():
    costs: dict[str, ModelCostInfo] = {
        "vllm/vector": {
            "litellm_provider": "vllm",
            "mode": "embedding",
            "output_vector_size": 384,
        }
    }
    providers = await _catalog(costs)
    [model] = providers["hosted_vllm"]["models"]["embedding"]
    with patch("litellm.model_cost", costs):
        defaults = await get_model_defaults(model["name"], MagicMock(), "hosted_vllm")
    assert defaults["mode"] == "embedding"
    assert defaults["output_vector_size"] == model["output_vector_size"] == 384


@pytest.mark.parametrize(
    ("provider", "name"),
    [
        ("bedrock", "ap-southeast-99/qwen.qwen3-coder-next"),
        ("bedrock", "llama/eu-north-1/model"),
        ("bedrock_mantle", "ap-southeast-99/deepseek.v3.1"),
        ("bedrock", "chat_completions/ap-southeast-99/openai.gpt-oss-20b-1:0"),
        ("bedrock", "mantle/ap-southeast-99/qwen.qwen3-coder-next"),
    ],
)
async def test_unroutable_ids_are_excluded_from_all_model_sources(
    provider: str, name: str
):
    key = f"{provider}/{name}"
    with patch(
        "litellm.model_cost", {key: {"litellm_provider": provider, "mode": "chat"}}
    ):
        catalog = await _catalog()
        assert not catalog.get(provider, {}).get("models", {}).get("completion")
        assert _enrich_with_litellm_metadata(name, provider) is None
        for candidate, owner in [(key, None), (name, None), (name, provider)]:
            assert await get_model_defaults(candidate, MagicMock(), owner) == {
                "found": False
            }


def test_provider_specific_fees_do_not_hide_models_at_other_providers():
    assert _enrich_with_litellm_metadata("container", "hosted_vllm") == {
        "name": "container",
        "mode": "completion",
    }
    assert _enrich_with_litellm_metadata(
        "add-on/private", "openai", mode_hint="transcription"
    ) == {"name": "add-on/private", "mode": "transcription"}
    assert (
        _enrich_with_litellm_metadata("zoom-scribe-en", "zoom_ai")["mode"]
        == "transcription"
    )


def test_bare_or_case_insensitive_lookups_still_apply_the_registry_owner_rules():
    rows: dict[str, ModelCostInfo] = {
        "add-on/diarization": {
            "litellm_provider": "zoom_ai",
            "mode": "audio_transcription",
        },
        "ap-southeast-99/example": {
            "litellm_provider": "bedrock_mantle",
            "mode": "chat",
        },
    }
    for name in rows:
        assert resolve_model_defaults(rows, name, None) is None
        assert (
            resolve_model_defaults(rows, name, rows[name]["litellm_provider"].upper())
            is None
        )


async def test_installed_session_prices_are_never_completion_suggestions() -> None:
    providers = await _catalog()
    prices = [
        (key, row["litellm_provider"])
        for key, row in litellm.model_cost.items()
        if "code_interpreter_cost_per_session" in row
        and "input_cost_per_token" not in row
    ]
    assert prices
    for key, provider in prices:
        name = key.removeprefix(f"{provider}/")
        assert name not in _names(providers, provider, "completion")
        assert _enrich_with_litellm_metadata(name, provider) is None
        assert await get_model_defaults(name, MagicMock(), provider) == {"found": False}


async def test_responses_defaults_agree_across_lookup_discovery_and_suggestions():
    provider, name = "azure", "gpt-5-pro"
    defaults = await get_model_defaults(name, MagicMock(), provider)
    assert defaults["found"] and defaults["mode"] == "completion"
    assert defaults["reasoning_effort_options"] == ["high"]
    assert defaults["max_input_tokens"] and defaults["max_output_tokens"]
    live = _enrich_with_litellm_metadata(name, provider)
    assert live and live == {
        "name": name,
        **{k: v for k, v in defaults.items() if k != "found"},
    }
    catalog = await _catalog()
    suggestion = next(
        m for m in catalog[provider]["models"]["completion"] if m["name"] == name
    )
    assert {"mode": "completion", **suggestion} == live


@pytest.mark.parametrize("limit", ["max_input_tokens", "max_output_tokens"])
async def test_incomplete_responses_rows_are_manual_only(limit):
    row = {"litellm_provider": "azure", "mode": "responses", limit: 32768}
    with patch("litellm.model_cost", {"azure/example": row}):
        catalog = await _catalog()
        assert _names(catalog, "azure", "completion") == []
        defaults = await get_model_defaults("example", MagicMock(), "azure")
        assert defaults["found"] and defaults[limit] == 32768
