from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from litellm import get_llm_provider

from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    TenantModelAdapter,
)
from eneo.main.exceptions import BadRequestException
from eneo.model_providers.domain.model_route import (
    MAX_MODEL_ROUTE_LENGTH,
    resolve_model_route,
)
from tests.fixtures import TEST_MODEL_CHATGPT


def test_completion_model_route_uses_provider_qualified_name():
    model = TEST_MODEL_CHATGPT.model_copy(
        update={
            "name": "claude-sonnet-4",
            "provider_type": "anthropic",
        }
    )

    assert model.get_model_route() == "anthropic/claude-sonnet-4"


def test_completion_model_route_preserves_explicit_legacy_route():
    model = TEST_MODEL_CHATGPT.model_copy(
        update={
            "provider_type": None,
            "litellm_model_name": "azure/legacy-deployment",
        }
    )

    assert model.get_model_route() == "azure/legacy-deployment"


def test_tenant_adapter_uses_the_completion_models_canonical_route():
    model = TEST_MODEL_CHATGPT.model_copy(
        update={
            "name": "gpt-4.1",
            "provider_id": uuid4(),
            "provider_type": "azure",
        }
    )

    adapter = TenantModelAdapter(
        model=model,
        credential_resolver=MagicMock(),
        provider_type="azure",
    )

    assert adapter.get_model_route() == model.get_model_route()


@pytest.mark.parametrize(
    ("provider_type", "model_name"),
    [("openrouter", "openrouter/auto"), ("openai", "openai/gpt-oss-120b")],
)
def test_model_route_keeps_a_model_name_that_starts_with_the_provider(
    provider_type: str, model_name: str
):
    # LiteLLM strips only the first "<provider>/", so the provider receives the
    # name intact. Stripping a repeated prefix here would break these (#1188).
    route = resolve_model_route(provider_type=provider_type, model_name=model_name)

    assert route == f"{provider_type}/{model_name}"
    assert get_llm_provider(route)[:2] == (model_name, provider_type)


def test_model_route_accepts_the_maximum_length():
    route = "m" * MAX_MODEL_ROUTE_LENGTH

    assert resolve_model_route(model_name=route) == route


def test_model_route_rejects_an_oversized_route():
    with pytest.raises(ValueError, match="Model route cannot exceed"):
        resolve_model_route(model_name="m" * (MAX_MODEL_ROUTE_LENGTH + 1))


@pytest.mark.parametrize("provider", ["bedrock", "bedrock_mantle"])
@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "invoke/",
        "converse/",
        "chat_completions/",
        "openai/",
        "mantle/",
        "nova/",
        "nova-2/",
        "async_invoke/",
        "converse_like/",
        "llama/",
        "deepseek_r1/",
        "qwen3/",
        "imported/",
        "invoke/converse/",
    ],
)
@pytest.mark.parametrize(
    "region",
    [
        "ap-southeast-99",
        "eusc-de-east-1",
        "EU-NORTH-1",
        "Eu-North-1",
        "eu-north-1 ",
        " eu-north-1",
        "eu-north1",
        "eu_north_1",
        "eu-north-1a",
        "stockholm",
    ],
)
def test_unroutable_bedrock_region_never_falls_back_to_default(
    provider: str, prefix: str, region: str
):
    name = f"{prefix}{region}/qwen.qwen3-coder-next"
    with pytest.raises(BadRequestException, match="Bedrock region"):
        resolve_model_route(provider_type=provider, model_name=name)
    with pytest.raises(BadRequestException, match="Bedrock region"):
        resolve_model_route(
            model_name="legacy", litellm_model_name=f"{provider}/{name}"
        )
    assert (
        resolve_model_route(provider_type="azure", model_name=name) == f"azure/{name}"
    )


@pytest.mark.parametrize(
    "name",
    [
        "eu-west-1/deepseek.v3.2",
        "mantle/example",
        "claude_platform/claude-opus-4-6",
        "converse_like/example",
        "llama/arn:aws:bedrock:eu-west-1:123:imported-model/model",
        "us.example",
        "us.anthropic.claude-v2",
        "arn:aws:bedrock:eu-west-1:123:inference-profile/model",
    ],
)
def test_bedrock_supported_routes_are_preserved(name: str):
    assert (
        resolve_model_route(provider_type="bedrock", model_name=name)
        == f"bedrock/{name}"
    )
