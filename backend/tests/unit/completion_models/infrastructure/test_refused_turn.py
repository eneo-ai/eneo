"""What happens to a conversation when the AI provider refuses a question in it.

Eneo's own token count is an estimate and the model's limit is a number that an
administrator typed, so only the provider knows what it takes in. A question it
refuses stays in the conversation. The service, the context builder and the
adapter are the real ones here; only the provider is a stand-in.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from litellm.exceptions import ContentPolicyViolationError, ContextWindowExceededError

from eneo.ai_models.completion_models.completion_model import (
    CompletionModel,
    ResponseType,
)
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    TenantModelAdapter,
)
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.completion_models.infrastructure.context_builder import ContextBuilder
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore
from eneo.main.exceptions import ProviderRejectedRequestException
from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
from eneo.model_providers.infrastructure import litellm_transport
from eneo.questions.question import ToolCallInfo

pytestmark = pytest.mark.asyncio

TOO_LONG = "provider_context_window_exceeded"
REJECTED = "provider_rejected_request"

_ANSWER = "Det kostar 2 000 kronor."


class _Chunks:
    """A provider stream of ready-made chunks."""

    def __init__(self, *chunks: Any) -> None:
        self._chunks = iter(chunks)

    def __aiter__(self) -> "_Chunks":
        return self

    async def __anext__(self) -> Any:
        try:
            return next(self._chunks)
        except StopIteration:
            raise StopAsyncIteration from None


class _Provider:
    """Takes in ``words`` words, and nothing that contains ``unwanted``."""

    def __init__(self, *, words: int = 1_000_000, unwanted: str | None = None) -> None:
        self.words = words
        self.unwanted = unwanted
        self.prompts: list[list[dict[str, Any]]] = []
        # Asked for in the answer to the first request it takes in.
        self.tool_call: str | None = None

    async def __call__(self, **kwargs: Any) -> Any:
        self.prompts.append(copy.deepcopy(kwargs["messages"]))
        prompt = self.last_prompt
        refusal = {"model": kwargs["model"], "llm_provider": "openai"}
        if self.unwanted is not None and self.unwanted in prompt:
            raise ContentPolicyViolationError(message="content_filter", **refusal)
        if len(prompt.split()) > self.words:
            raise ContextWindowExceededError(message="too long", **refusal)
        tool, self.tool_call = self.tool_call, None
        return _answer(tool, stream=kwargs["stream"])

    @property
    def last_prompt(self) -> str:
        return json.dumps(self.prompts[-1], ensure_ascii=False)


def _answer(tool: str | None, *, stream: bool) -> Any:
    call = SimpleNamespace(
        index=0, id="call-1", function=SimpleNamespace(name=tool, arguments="{}")
    )
    fields = {
        "content": None if tool else _ANSWER,
        "tool_calls": [call] if tool else None,
    }
    finish_reason = "tool_calls" if tool else "stop"
    if not stream:
        message = SimpleNamespace(**fields, reasoning_content=None)
        choice = SimpleNamespace(message=message, finish_reason=finish_reason)
        return SimpleNamespace(choices=[choice], usage=None)
    choice = SimpleNamespace(
        delta=SimpleNamespace(**fields), finish_reason=finish_reason
    )
    return _Chunks(SimpleNamespace(choices=[choice]))


class _Tools:
    """A tool server with one tool, which counts how often it runs."""

    tool_context_without_uploads = True
    name = "register__write"

    def __init__(self) -> None:
        self.runs = 0
        self.close = AsyncMock()
        self.prepare_tools_for_context = AsyncMock()

    def __getattr__(self, name: str) -> Any:
        # Everything a turn asks of its tools that does not matter here.
        return MagicMock(return_value=None)

    def get_tools_for_llm(self) -> list[dict[str, Any]]:
        parameters = {"type": "object", "properties": {}}
        function = {"name": self.name, "description": "", "parameters": parameters}
        return [{"type": "function", "function": function}]

    def get_allowed_tool_names(self) -> set[str]:
        return {self.name}

    def get_tool_info(self, _name: str) -> tuple[str, str, str | None]:
        return "register", "write", None

    def is_internal_tool(self, _name: str) -> bool:
        return False

    is_bundled_tool = is_internal_tool

    def model_result_text(self, text: str) -> str:
        return text

    async def call_tools_parallel(self, calls: list[Any]) -> list[dict[str, Any]]:
        self.runs += len(calls)
        text = "protokoll " * 4_000
        return [{"content": [{"type": "text", "text": text}], "is_error": False}]

    async def refresh_tools(self, *_args: Any, **_kwargs: Any) -> bool:
        return False


def _model() -> CompletionModel:
    now = datetime.now(timezone.utc)
    return CompletionModel(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="test-model",
        nickname="Testmodellen",
        family="openai",
        # Far more than the provider takes in, as when a model is served with a
        # smaller context than its maker says.
        max_input_tokens=100_000,
        max_output_tokens=4_000,
        is_deprecated=False,
        stability="stable",
        hosting="eu",
        vision=False,
        reasoning=False,
        supports_tool_calling=True,
        is_org_enabled=True,
        is_org_default=False,
        tenant_id=uuid4(),
        provider_id=uuid4(),
    )


def _said(question: str, answer: str, **turn: Any) -> SimpleNamespace:
    """A stored question and its answer, empty when it never got one."""
    fields = {"files": [], "generated_files": [], "tool_calls": [], "created_at": None}
    return SimpleNamespace(question=question, answer=answer, **{**fields, **turn})


@pytest.fixture(params=[False, True], ids=["whole answer", "stream"])
def stream(request: pytest.FixtureRequest) -> bool:
    return request.param


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch, stream: bool) -> Callable[..., Any]:
    """Ask "Vad kostar det?" after the given turns and read the whole answer."""

    async def send(provider: _Provider, *turns: SimpleNamespace, **kwargs: Any):
        monkeypatch.setattr(litellm_transport, "acompletion", provider)
        model = _model()
        adapter = TenantModelAdapter(
            model=model, credential_resolver=Mock(), provider_type="openai"
        )
        adapter._prepare_kwargs = kwargs.pop("prepare_kwargs", lambda **_: {})
        service = CompletionService(
            context_builder=ContextBuilder(),
            tenant=SimpleNamespace(id=uuid4()),
            session=AsyncMock(),
            redis_client=AsyncMock(),
        )
        service._get_adapter = AsyncMock(return_value=adapter)
        if (tools := kwargs.pop("tools", None)) is not None:
            service._mcp_proxy_factory = Mock(create=Mock(return_value=tools))
            kwargs["mcp_servers"] = [
                MCPServer(
                    id=uuid4(),
                    tenant_id=uuid4(),
                    name="register",
                    http_url="https://register.example",
                    is_enabled=True,
                )
            ]
        response = await service.get_response(
            model=model,
            text_input="Vad kostar det?",
            session=SimpleNamespace(
                id=uuid4(),
                user_id=uuid4(),
                assistant=SimpleNamespace(id=uuid4()),
                questions=list(turns),
            ),
            stream=stream,
            **kwargs,
        )
        if not stream:
            return response, response.completion.text
        chunks = [chunk async for chunk in response.completion]
        for chunk in chunks:
            if chunk.response_type == ResponseType.ERROR:
                raise AssertionError(chunk.error)
        return response, "".join(chunk.text or "" for chunk in chunks)

    return send


async def test_a_conversation_goes_on_after_a_question_that_was_too_long(ask) -> None:
    provider = _Provider(words=3_000)

    response, answer = await ask(
        provider,
        _said("Vad är ett bygglov?", "Ett tillstånd."),
        _said("protokoll " * 4_000, ""),
    )

    assert answer == _ANSWER
    assert "protokoll" not in provider.last_prompt
    # The rest of the conversation is still there.
    assert "Vad är ett bygglov?" in provider.last_prompt
    assert "Ett tillstånd." in provider.last_prompt
    # What is counted is what was answered.
    assert response.total_token_count < 1_000


async def test_a_conversation_goes_on_after_a_question_refused_for_what_it_says(
    ask,
) -> None:
    provider = _Provider(unwanted="vapen")

    _, answer = await ask(
        provider,
        _said("Vad är ett bygglov?", "Ett tillstånd."),
        _said("Får jag förvara vapen i boden?", ""),
    )

    assert answer == _ANSWER
    assert "Ett tillstånd." in provider.last_prompt


async def test_a_long_conversation_goes_on_when_the_provider_takes_in_less_than_eneo_thinks(
    ask,
) -> None:
    provider = _Provider(words=5_000)

    _, answer = await ask(
        provider,
        *(_said(f"fråga-{n} " + "ord " * 300, f"svar-{n} " * 200) for n in range(12)),
    )

    assert answer == _ANSWER
    # As when Eneo's own count finds it too long: the oldest questions go first.
    assert "svar-11" in provider.last_prompt
    assert "svar-0 " not in provider.last_prompt


async def test_a_tool_result_that_was_too_long_does_not_block_the_conversation(
    ask,
) -> None:
    provider = _Provider(words=3_000)
    # The model wrote a line and looked something up. That was too long, so the
    # question ended there, with the line as its answer.
    lookup = ToolCallInfo(
        server_name="files",
        tool_name="read_file",
        tool_call_id="call-1",
        arguments={"name": "beslut.pdf"},
        result="protokoll " * 4_000,
        mcp_tool_name="files__read_file",
    )

    _, answer = await ask(
        provider,
        _said("Vad beslutade nämnden?", "Jag läser protokollet.", tool_calls=[lookup]),
    )

    assert answer == _ANSWER
    prompt = provider.last_prompt
    assert "protokoll protokoll" not in prompt
    # The model still knows what it was asked, what it said and what it did.
    assert "Vad beslutade nämnden?" in prompt
    assert "Jag läser protokollet." in prompt
    assert "beslut.pdf" in prompt


async def test_knowledge_gives_way_when_the_provider_takes_in_less_than_eneo_thinks(
    ask,
) -> None:
    provider = _Provider(words=5_000)
    chunks = [
        InfoBlobChunkInDBWithScore(
            id=uuid4(),
            text=f"stycke-{n} " + "regel " * 200,
            chunk_no=n,
            info_blob_id=uuid4(),
            info_blob_title=f"Dokument {n}",
            tenant_id=uuid4(),
            embedding=[0.0],
            score=1 - n / 100,
        )
        for n in range(40)
    ]

    _, answer = await ask(provider, info_blob_chunks=chunks, version=2)

    assert answer == _ANSWER
    # The best match is the last to go.
    assert "stycke-0 " in provider.last_prompt
    assert "stycke-39 " not in provider.last_prompt


async def test_the_detailed_log_holds_the_request_that_was_answered(ask) -> None:
    provider = _Provider(words=3_000)

    response, _ = await ask(
        provider, _said("protokoll " * 4_000, ""), extended_logging=True
    )

    assert json.loads(response.extended_logging.json_body) == provider.prompts[-1]


@pytest.mark.parametrize(
    ("limits", "code"),
    [({"words": 2}, TOO_LONG), ({"unwanted": "kostar"}, REJECTED)],
    ids=["too long", "for what it says"],
)
async def test_a_question_the_provider_does_not_want_is_refused_with_its_reason(
    ask, limits: dict[str, Any], code: str
) -> None:
    provider = _Provider(**limits)

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(provider)

    assert refusal.value.code == code
    # Nothing could be left out, so asking again would change nothing.
    assert len(provider.prompts) == 1


async def test_a_question_is_sent_at_most_twice(ask) -> None:
    provider = _Provider(words=2)
    tools = _Tools()

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(provider, _said("protokoll " * 4_000, ""), tools=tools)

    assert refusal.value.code == TOO_LONG
    assert len(provider.prompts) == 2
    tools.close.assert_awaited_once()


async def test_a_question_is_not_started_over_once_a_tool_has_run(ask, stream) -> None:
    # The tool's answer makes the turn's second request too long. There is a
    # question to leave out, but starting over would run the tool again.
    provider = _Provider(words=3_000)
    provider.tool_call = _Tools.name
    tools = _Tools()

    with pytest.raises((ProviderRejectedRequestException, AssertionError)):
        await ask(provider, _said("ord " * 1_000, ""), tools=tools)

    assert tools.runs == 1
    assert len(provider.prompts) == 2


async def test_a_request_that_eneo_stopped_itself_is_not_sent_again(ask) -> None:
    provider = _Provider()
    attempts: list[None] = []

    def blocked(**_: Any) -> dict[str, Any]:
        attempts.append(None)
        raise ProviderRejectedRequestException("", code="outbound_headers_blocked")

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(provider, _said("Hur söker jag?", ""), prepare_kwargs=blocked)

    assert refusal.value.code == "outbound_headers_blocked"
    assert len(attempts) == 1
    assert provider.prompts == []
