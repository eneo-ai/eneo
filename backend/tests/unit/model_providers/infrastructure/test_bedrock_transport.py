"""Exercise the installed SDK up to the HTTP boundary with synthetic credentials."""

import json
import os
import socket
from unittest.mock import MagicMock

import httpx
import litellm
import pytest

from eneo.ai_models.completion_models.completion_model import ModelKwargs
from eneo.completion_models.domain.model_kwargs_capabilities import (
    resolve_supported_model_kwargs,
    snapshot_supported_model_kwargs,
)
from eneo.main.exceptions import BadRequestException
from eneo.model_providers.domain.model_route import resolve_model_route
from eneo.model_providers.infrastructure.litellm_transport import (
    acompletion,
    aembedding,
    aimage_generation,
    arerank,
)
from eneo.model_providers.presentation.model_provider_router import (
    get_provider_capabilities,
)


@pytest.fixture
def requests_sent(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    for key in list(os.environ):
        if key.startswith(("AWS_", "BEDROCK_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_REGION", "us-west-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    requests: list[httpx.Request] = []

    async def record(self, request: httpx.Request, **kwargs: object) -> httpx.Response:
        requests.append(request)
        return httpx.Response(403, json={"message": "test denial"}, request=request)

    def reject_network(*args: object) -> None:
        pytest.fail("The SDK tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setattr(httpx.AsyncClient, "send", record)
    return requests


async def _prepare(provider: str, name: str, params: ModelKwargs | None = None) -> None:
    route = resolve_model_route(provider_type=provider, model_name=name)
    with pytest.raises(litellm.PermissionDeniedError):
        await acompletion(
            model=route,
            api_key="local-test",
            messages=[{"role": "user", "content": "test"}],
            num_retries=0,
            timeout=2,
            drop_params=True,
            max_completion_tokens=10,
            **(params.model_dump(exclude_none=True) if params else {}),
        )


@pytest.mark.parametrize("provider", ["bedrock", "bedrock_mantle"])
async def test_every_regional_suggestion_targets_its_own_region(
    provider, requests_sent
):
    catalog = await get_provider_capabilities(_user=MagicMock())
    models = catalog["providers"][provider]["models"]["completion"]
    regional = [
        m["name"]
        for m in models
        if "/" in m["name"] and m["name"].split("/")[0][-1:].isdigit()
    ]
    assert regional
    for name in regional:
        requests_sent.clear()
        await _prepare(provider, name)
        region = name.partition("/")[0]
        assert requests_sent and all(
            f".{region}." in request.url.host for request in requests_sent
        ), (name, [r.url.host for r in requests_sent])


@pytest.mark.parametrize(
    "name",
    [
        "chat_completions/ap-southeast-3/openai.gpt-oss-20b-1:0",
        "chat_completions/eusc-de-east-1/openai.gpt-oss-20b-1:0",
        "mantle/EU-NORTH-1/qwen.qwen3-coder-next",
        "converse_like/eusc-de-east-1/anthropic.claude-3-5-sonnet-20240620-v1:0",
        "llama/eu-north-1/meta.llama3",
        "invoke/converse/eu-north-1/anthropic.claude-3-5-sonnet-20240620-v1:0",
        "deepseek_r1/EU-NORTH-1/deepseek.v3.2",
        "qwen2/eu-north-1/example",
        "qwen3/eu-north-1/example",
        "moonshot/eu-north-1/example",
        "imported/eu-north-1/example",
        "stockholm/amazon.titan",
        "agent/eu-west-1/TSTALIASID",
        "agent/ABCDEF1234/eu-north-1",
        "agentcore/arn:aws:bedrock-agentcore:EU-WEST-1:111122223333:runtime/abc-X12DEF1234",
        "agentcore/arn:aws:bedrock-agentcore::111122223333:runtime/abc-X12DEF1234",
        "agentcore/eu-west-1/arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/abc-X12DEF1234",
        "eu-west-1/arn:aws:bedrock:us-east-1:123:inference-profile/model",
        "arn:aws:bedrock:EU-WEST-1:123:inference-profile/model",
        "arn:aws:bedrock::123:inference-profile/model",
        "llama/arn:aws:bedrock:eu_west_1:123:imported-model/model",
        "mantle/ap-southeast-3/qwen.qwen3-coder-next",
        "openai/ap-southeast-3/openai.gpt-oss-20b-1:0",
    ],
)
async def test_unsupported_manual_region_never_reaches_transport(name, requests_sent):
    with pytest.raises(BadRequestException) as error:
        await _prepare("bedrock", name)
    assert error.value.code == "unsupported_bedrock_region"
    assert requests_sent == []


@pytest.mark.parametrize(
    "name",
    [
        "arn:aws:bedrock:eu-west-1:123456789012:inference-profile/eu.anthropic.claude-3-5-sonnet-20240620-v1:0",
        "converse/eu-west-1/anthropic.claude-3-5-sonnet-20240620-v1:0",
        "invoke/eu-west-1/amazon.titan-text-lite-v1",
    ],
)
async def test_bedrock_destination_takes_priority_over_environment(
    name, requests_sent, monkeypatch
):
    monkeypatch.setenv("AWS_REGION_NAME", "us-east-1")
    await _prepare("bedrock", name)
    [request] = requests_sent
    assert request.url.host == "bedrock-runtime.eu-west-1.amazonaws.com"


@pytest.mark.parametrize(
    ("name", "service", "region"),
    [
        ("agent/ABCDEF1234/TSTALIASID", "bedrock-agent-runtime", "us-east-1"),
        (
            "agentcore/arn:aws:bedrock-agentcore:eu-west-1:111122223333:runtime/abc-X12DEF1234",
            "bedrock-agentcore",
            "eu-west-1",
        ),
        (
            "arn:aws-us-gov:bedrock:us-gov-west-1:111122223333:inference-profile/x",
            "bedrock-runtime",
            "us-gov-west-1",
        ),
    ],
)
async def test_bedrock_destination_and_signature_agree(
    name, service, region, requests_sent, monkeypatch
):
    monkeypatch.setenv("AWS_REGION_NAME", "us-east-1")
    route = resolve_model_route(provider_type="bedrock", model_name=name)
    with pytest.raises(litellm.PermissionDeniedError):
        await acompletion(
            model=route,
            messages=[{"role": "user", "content": "test"}],
            num_retries=0,
            timeout=2,
        )
    [request] = requests_sent
    assert request.url.host == f"{service}.{region}.amazonaws.com"
    assert f"/{region}/" in request.headers["authorization"]


async def test_old_mantle_controls_agree_with_the_outgoing_claude_body(requests_sent):
    name = "anthropic.claude-haiku-4-5"
    old = snapshot_supported_model_kwargs(
        ["temperature", "presence_penalty", "frequency_penalty"], reasoning=False
    )
    effective = resolve_supported_model_kwargs(
        model_name=name,
        provider_type="bedrock_mantle",
        model_kwargs_capabilities=old,
        reasoning=False,
    )
    selected = ModelKwargs(temperature=0.4, presence_penalty=0.3, frequency_penalty=0.2)
    filtered = selected.filter_unsupported(effective)
    await _prepare("bedrock_mantle", name, filtered)
    [request] = requests_sent
    sent = json.loads(request.content)
    assert sent["temperature"] == filtered.temperature == 0.4
    for key in ("presence_penalty", "frequency_penalty"):
        assert not getattr(effective, key).supported
        assert key not in filtered.model_dump(exclude_none=True)
        assert key not in sent
    assert old.presence_penalty.supported and old.frequency_penalty.supported


@pytest.mark.parametrize("provider", ["bedrock", "bedrock_mantle"])
@pytest.mark.parametrize("fallback", [None, "eu-west-1"])
async def test_explicit_region_with_and_without_aws_default(
    provider, fallback, requests_sent, monkeypatch
):
    monkeypatch.delenv("AWS_REGION")
    if fallback:
        monkeypatch.setenv("AWS_REGION_NAME", fallback)
    for region in ("eusc-de-east-1", "EU-NORTH-1", "Eu-North-1"):
        with pytest.raises(BadRequestException) as error:
            await _prepare(provider, f"{region}/deepseek.v3.2")
        assert error.value.code == "unsupported_bedrock_region"
    assert not requests_sent
    await _prepare(provider, "eu-north-1/deepseek.v3.2")
    assert requests_sent and all(".eu-north-1." in r.url.host for r in requests_sent)

    requests_sent.clear()
    await _prepare(provider, "deepseek.v3.2")
    expected = fallback or (
        "us-east-1" if provider == "bedrock_mantle" else "us-west-2"
    )
    assert requests_sent and all(f".{expected}." in r.url.host for r in requests_sent)


@pytest.mark.parametrize(
    ("invoke", "name", "payload", "service"),
    [
        (
            aembedding,
            "amazon.titan-embed-text-v2:0",
            {"input": ["test"]},
            "bedrock-runtime",
        ),
        (
            arerank,
            "cohere.rerank-v3-5:0",
            {"query": "test", "documents": ["a", "b"], "top_n": 1},
            "bedrock-agent-runtime",
        ),
        (
            aimage_generation,
            "amazon.titan-image-generator-v1",
            {"prompt": "test"},
            "bedrock-runtime",
        ),
    ],
)
async def test_non_chat_bedrock_region_reaches_the_intended_service(
    invoke, name, payload, service, requests_sent
):
    route = resolve_model_route(
        provider_type="bedrock", model_name=f"eu-north-1/{name}"
    )
    with pytest.raises(litellm.PermissionDeniedError):
        await invoke(
            model=route, api_key="local-test", timeout=2, num_retries=0, **payload
        )
    [request] = requests_sent
    assert request.url.host == f"{service}.eu-north-1.amazonaws.com"
