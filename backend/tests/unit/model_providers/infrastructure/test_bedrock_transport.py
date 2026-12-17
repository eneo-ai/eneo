"""Exercise the installed SDK up to the HTTP boundary with synthetic credentials."""

import json
import os
import re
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
from eneo.model_providers.infrastructure.litellm_transport import acompletion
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
        m["name"] for m in models if re.match(r"^[a-z]{2}(?:-[a-z]+)+-\d+/", m["name"])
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
        "mantle/ap-southeast-3/qwen.qwen3-coder-next",
        "openai/ap-southeast-3/openai.gpt-oss-20b-1:0",
    ],
)
async def test_unsupported_manual_region_never_reaches_transport(name, requests_sent):
    with pytest.raises(BadRequestException) as error:
        await _prepare("bedrock", name)
    assert error.value.code == "unsupported_bedrock_region"
    assert requests_sent == []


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
