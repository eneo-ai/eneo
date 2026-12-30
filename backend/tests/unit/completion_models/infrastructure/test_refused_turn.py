"""What happens to a conversation when the AI provider refuses a question in it.

Eneo's own token count is an estimate and the model's limit is a number that an
administrator typed, so only the provider knows what it takes in. A question it
refuses stays in the conversation. The service, the context builder and the
adapter are the real ones here; only the provider is a stand-in.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from contextlib import AbstractContextManager, suppress
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from litellm.exceptions import (
    ContentPolicyViolationError,
    ContextWindowExceededError,
    MidStreamFallbackError,
)

from eneo.ai_models.completion_models.completion_model import (
    CompletionModel,
    ResponseType,
)
from eneo.assistants.references import ReferencesService
from eneo.completion_models.infrastructure import refused_turn
from eneo.completion_models.infrastructure.adapters import tenant_model_adapter
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    TenantModelAdapter,
)
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.completion_models.infrastructure.context_builder import ContextBuilder
from eneo.completion_models.infrastructure.static_prompts import SHOW_REFERENCES_PROMPT
from eneo.embedding_models.infrastructure.adapters.litellm_embeddings import (
    LiteLLMEmbeddingAdapter,
)
from eneo.files.file_models import File, FileType
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore, InfoBlobInDB
from eneo.main.exceptions import ProviderRejectedRequestException
from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
from eneo.model_providers.infrastructure import litellm_transport
from eneo.questions.question import ToolCallInfo
from tests.log_capture import emitted

pytestmark = pytest.mark.asyncio

TOO_LONG = "provider_context_window_exceeded"
REJECTED = "provider_rejected_request"

_QUESTION = "Vad kostar det?"
_ANSWER = "Det kostar 2 000 kronor."


class _Chunks:
    """A provider stream of ready-made chunks, or of nothing but a refusal."""

    def __init__(self, *chunks: Any, refusal: Exception | None = None) -> None:
        self._chunks = iter(chunks)
        self._refusal = refusal
        self.aclose = AsyncMock()

    def __aiter__(self) -> "_Chunks":
        return self

    async def __anext__(self) -> Any:
        if self._refusal is not None:
            raise self._refusal
        try:
            return next(self._chunks)
        except StopIteration:
            raise StopAsyncIteration from None


class _Provider:
    """Takes in ``words`` words, and nothing that contains ``unwanted``.

    With ``silent`` it answers what it does not want with nothing but the reason
    why it ended. That is how a question that Gemini blocks reaches Eneo.
    """

    def __init__(
        self,
        *,
        words: int = 1_000_000,
        unwanted: str | None = None,
        silent: bool = False,
    ) -> None:
        self.words = words
        self.unwanted = unwanted
        self.silent = silent
        # Whether it opens the stream before it looks at the request.
        self.answers_first = False
        self.prompts: list[list[dict[str, Any]]] = []
        self.streams: list[_Chunks] = []
        # Asked for in the answer to the first request it takes in.
        self.tool_call: str | None = None

    async def __call__(self, **kwargs: Any) -> Any:
        self.prompts.append(copy.deepcopy(kwargs["messages"]))
        refusal = self._refusal(kwargs["model"])
        blocked = self.silent and refusal is not None
        if refusal is not None and not blocked and not self.answers_first:
            raise refusal
        if blocked:
            answer = _blocked(stream=kwargs["stream"])
        elif refusal is not None:
            answer = _Chunks(refusal=refusal)
        else:
            tool, self.tool_call = self.tool_call, None
            answer = _answer(tool, stream=kwargs["stream"])
        if kwargs["stream"]:
            self.streams.append(answer)
        return answer

    def _refusal(self, model: str) -> Exception | None:
        prompt = self.last_prompt
        about = {"model": model, "llm_provider": "openai"}
        if self.unwanted is not None and self.unwanted in prompt:
            filtered = ContentPolicyViolationError(message="content_filter", **about)
            if not self.answers_first:
                return filtered
            # In an open stream LiteLLM wraps a filter's refusal, and only that.
            return MidStreamFallbackError(
                message=str(filtered), original_exception=filtered, **about
            )
        if len(prompt.split()) > self.words:
            return ContextWindowExceededError(message="too long", **about)
        return None

    @property
    def last_prompt(self) -> str:
        return json.dumps(self.prompts[-1], ensure_ascii=False)


def _answer(tool: str | None, *, stream: bool) -> Any:
    call = SimpleNamespace(
        index=0, id="call-1", function=SimpleNamespace(name=tool, arguments="{}")
    )
    return _ended(
        "tool_calls" if tool else "stop",
        stream=stream,
        content=None if tool else _ANSWER,
        tool_calls=[call] if tool else None,
    )


def _blocked(*, stream: bool) -> Any:
    return _ended("content_filter", stream=stream, content=None, tool_calls=None)


def _ended(finish_reason: str, *, stream: bool, **fields: Any) -> Any:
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


def _model(max_input_tokens: int) -> CompletionModel:
    now = datetime.now(timezone.utc)
    return CompletionModel(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="test-model",
        nickname="Testmodellen",
        family="openai",
        max_input_tokens=max_input_tokens,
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


def _looked_up(result: str) -> ToolCallInfo:
    """The model read a file in the turn."""
    return ToolCallInfo(
        server_name="files",
        tool_name="read_file",
        tool_call_id="call-1",
        arguments={"name": "beslut.pdf"},
        result=result,
        result_status="succeeded",
        mcp_tool_name="files__read_file",
    )


def _file(name: str, text: str) -> File:
    now = datetime.now(timezone.utc)
    return File(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name=name,
        checksum="0",
        size=1,
        mimetype="application/pdf",
        file_type=FileType.TEXT,
        text=text,
        user_id=uuid4(),
        tenant_id=uuid4(),
    )


def _knowledge(chunks: int, *, words: int = 200) -> list[InfoBlobChunkInDBWithScore]:
    """What was found for the question, the best match first."""
    return [
        InfoBlobChunkInDBWithScore(
            id=uuid4(),
            text=f"stycke-{n} " + "regel " * words,
            chunk_no=n,
            info_blob_id=uuid4(),
            info_blob_title=f"Dokument {n}",
            tenant_id=uuid4(),
            embedding=[0.0],
            score=1 - n / 100,
        )
        for n in range(chunks)
    ]


def _logged() -> AbstractContextManager[list[logging.LogRecord]]:
    return emitted(refused_turn.logger, tenant_model_adapter.logger)


def _errors(records: list[logging.LogRecord]) -> list[str]:
    return [r.getMessage() for r in records if r.levelno >= logging.ERROR]


@pytest.fixture(params=["whole answer", "stream", "stream, refused when read"])
def way(request: pytest.FixtureRequest) -> str:
    """How the answer is given, and when a refusal of it comes.

    Gemini, and OpenAI and Azure for a newer model with tools, refuse a request
    first when its stream is read.
    """
    return request.param


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch, way: str) -> Callable[..., Any]:
    """Ask a question after the given turns and read the whole answer.

    Eneo counts with far more room than the provider has, as when a model is
    served with a smaller context than its maker says.
    """
    stream = way != "whole answer"

    async def send(
        provider: _Provider,
        *turns: SimpleNamespace,
        question: str = _QUESTION,
        max_input_tokens: int = 100_000,
        **kwargs: Any,
    ):
        provider.answers_first = way == "stream, refused when read"
        monkeypatch.setattr(litellm_transport, "acompletion", provider)
        model = _model(max_input_tokens)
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
            text_input=question,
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
                raise ProviderRejectedRequestException(
                    chunk.error, code=chunk.error_reason
                )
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


async def test_a_new_topic_after_a_refused_paste_uses_its_own_source(ask) -> None:
    pasted = _said("protokoll " * 4_000, "")
    question = "Vad kostar ett bygglov?"
    model = MagicMock(max_input=128, family="e5")
    adapter = LiteLLMEmbeddingAdapter(model)

    async def embed(texts: list[str]) -> list[list[float]]:
        return [[float(question in text)] for text in texts]

    adapter._get_embeddings = embed
    prices, minutes = _knowledge(2)
    prices.text = "Bygglov kostar 2 000 kronor."
    minutes.text = "Mötesprotokoll från april."

    async def search(query: str, **_options: object):
        [about_prices] = await adapter.get_embedding_for_query(query)
        return [prices if about_prices else minutes]

    repo = AsyncMock()
    repo.get_by_ids.return_value = [
        InfoBlobInDB(
            id=chunk.info_blob_id,
            embedding_model_id=uuid4(),
            user_id=uuid4(),
            tenant_id=chunk.tenant_id,
            size=len(chunk.text),
            source_id=uuid4(),
            version_state="active",
            text=chunk.text,
        )
        for chunk in (prices, minutes)
    ]
    references = ReferencesService(repo, SimpleNamespace(semantic_search=search))
    result = await references.get_references(
        question=question,
        session=SimpleNamespace(questions=[pasted]),
        collections=[SimpleNamespace(embedding_model=model)],
    )
    provider = _Provider(words=3_000)
    _, answer = await ask(
        provider, pasted, question=question, info_blob_chunks=result.chunks, version=2
    )
    assert answer == _ANSWER
    assert len(provider.prompts) == 2
    assert prices.text in provider.last_prompt
    assert minutes.text not in provider.last_prompt
    assert "protokoll" not in provider.last_prompt


@pytest.mark.parametrize("silent", [False, True], ids=["with an error", "silently"])
async def test_a_conversation_goes_on_after_a_question_refused_for_what_it_says(
    ask, silent: bool
) -> None:
    provider = _Provider(unwanted="vapen", silent=silent)

    _, answer = await ask(
        provider,
        _said("Vad är ett bygglov?", "Ett tillstånd."),
        _said("Får jag förvara vapen i boden?", ""),
    )

    assert answer == _ANSWER
    assert "Ett tillstånd." in provider.last_prompt


async def test_a_refused_question_gives_way_even_if_it_is_not_long(ask) -> None:
    # The new question takes nearly all of the room.
    provider = _Provider(words=3_600)

    _, answer = await ask(
        provider, _said("inklistrat " + "ord " * 400, ""), question="ord " * 3_400
    )

    assert answer == _ANSWER
    assert "inklistrat" not in provider.last_prompt


@pytest.mark.parametrize("answer", ["De är lika.", ""], ids=["answered", "refused"])
async def test_many_short_files_do_not_block_the_conversation(ask, answer: str) -> None:
    # None of them is long. Together they are more than the provider takes in.
    provider = _Provider(words=3_000)
    files = [_file(f"bilaga-{n}.pdf", "ord " * 80) for n in range(40)]

    _, reply = await ask(provider, _said("Jämför bilagorna.", answer, files=files))

    assert reply == _ANSWER
    assert "Jämför bilagorna." in provider.last_prompt
    assert all(file.name in provider.last_prompt for file in files)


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


@pytest.mark.parametrize(
    ("answered", "unanswered"),
    [(30, []), (12, [_said("protokoll " * 20_000, "")])],
    ids=["many questions", "and one that was refused"],
)
async def test_the_conversation_goes_on_even_if_the_limit_in_eneo_is_several_times_too_high(
    ask, answered: int, unanswered: list[SimpleNamespace]
) -> None:
    provider = _Provider(words=3_000)

    _, answer = await ask(
        provider,
        *(
            _said(f"fråga-{n} " + "ord " * 300, f"svar-{n} " * 200)
            for n in range(answered)
        ),
        *unanswered,
    )

    assert answer == _ANSWER
    assert f"svar-{answered - 1} " in provider.last_prompt
    assert len(provider.prompts) > 2


async def test_a_long_question_does_not_cost_the_whole_conversation(ask) -> None:
    # Most of the request is the question itself, which is always sent whole.
    # There is room for more than half of the conversation next to it.
    provider = _Provider(words=5_000)

    _, answer = await ask(
        provider,
        *(_said(f"fråga-{n} " + "ord " * 300, f"svar-{n} " * 200) for n in range(6)),
        question="protokoll " * 2_500,
    )

    assert answer == _ANSWER
    assert "svar-5 " in provider.last_prompt
    assert "svar-4 " in provider.last_prompt


async def test_the_last_answer_is_never_left_out_unseen(ask) -> None:
    # "Shorter, please" means nothing without it. If not even that has room, the
    # person is told so instead.
    turn = _said("Skriv en rapport.", "rapport " * 4_000)

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(_Provider(words=3_000), turn, question="Kortare, tack.")
    assert refusal.value.code == TOO_LONG

    provider = _Provider(words=4_500)
    older = _said("ord " * 1_000, "Ett svar.")
    _, answer = await ask(provider, older, turn, question="Kortare, tack.")

    assert answer == _ANSWER
    assert turn.answer.strip() in provider.last_prompt


async def test_the_conversation_goes_on_without_an_answer_that_is_too_long_itself(
    ask,
) -> None:
    # As after a change to a smaller model. The person was told so at the
    # question after it, which got no answer.
    provider = _Provider(words=3_000)

    _, answer = await ask(
        provider,
        _said("Skriv en rapport.", "rapport " * 4_000),
        _said("Kortare, tack.", ""),
    )

    assert answer == _ANSWER
    assert "rapport" not in provider.last_prompt
    assert "Kortare, tack." in provider.last_prompt


async def test_short_results_are_not_made_longer_next_to_a_long_answer(ask) -> None:
    # There is room for the last answer with all that its tools returned, so
    # the older question is all that has to go.
    calls = [
        _looked_up("OK").model_copy(update={"tool_call_id": f"call-{n}"})
        for n in range(20)
    ]
    latest = _said("Skapa ärendena.", "klart " * 2_000, tool_calls=calls)
    alone = _Provider()
    await ask(alone, latest)
    provider = _Provider(words=len(alone.last_prompt.split()))

    _, answer = await ask(provider, _said("Hej!", "Hej!"), latest)

    assert answer == _ANSWER
    assert provider.last_prompt == alone.last_prompt


async def test_a_conversation_goes_on_when_it_was_refused_for_two_reasons(ask) -> None:
    # What was refused for what it says stays out when the rest is cut.
    provider = _Provider(words=3_000, unwanted="vapen")

    _, answer = await ask(
        provider,
        *(_said(f"fråga-{n} " + "ord " * 300, f"svar-{n} " * 200) for n in range(8)),
        _said("Får jag förvara vapen i boden?", ""),
    )

    assert answer == _ANSWER
    assert "svar-7 " in provider.last_prompt


@pytest.mark.parametrize(
    ("limits", "result"),
    [({"words": 3_000}, "protokoll " * 4_000), ({"unwanted": "vapen"}, "Om vapen.")],
    ids=["too long", "for what it says"],
)
async def test_a_tool_result_that_was_refused_does_not_block_the_conversation(
    ask, limits: dict[str, Any], result: str
) -> None:
    provider = _Provider(**limits)
    # The model wrote a line and read a file. The provider refused what was in
    # it, so the question ended there, with the line as its answer.
    turn = _said(
        "Vad beslutade nämnden?",
        "Jag läser protokollet.",
        tool_calls=[_looked_up(result)],
    )

    _, answer = await ask(provider, turn)

    assert answer == _ANSWER
    prompt = provider.last_prompt
    assert result not in prompt
    # The model still knows what it was asked, what it said and what it did.
    assert "Vad beslutade nämnden?" in prompt
    assert "Jag läser protokollet." in prompt
    assert "beslut.pdf" in prompt
    assert "succeeded" in prompt


async def test_knowledge_gives_way_when_the_provider_takes_in_less_than_eneo_thinks(
    ask,
) -> None:
    provider = _Provider(words=5_000)

    _, answer = await ask(provider, info_blob_chunks=_knowledge(40), version=2)

    assert answer == _ANSWER
    # The best match is the last to go.
    assert "stycke-0 " in provider.last_prompt
    assert "stycke-39 " not in provider.last_prompt


@pytest.mark.parametrize(
    ("refused", "sources"),
    [(["protokoll " * 600], 1), (["ord " * 200], 1), ([], 2)],
    ids=["a long question", "a short question", "another source"],
)
async def test_everything_else_gives_way_before_the_best_source(
    ask, refused: list[str], sources: int
) -> None:
    # A source is never cut. This one is larger than half of all that is sent.
    earlier = _said("Vad är ett bygglov?", "Ett tillstånd.")
    best, *others = _knowledge(sources, words=1_200)
    alone = _Provider()
    never_asked, _ = await ask(alone, earlier, info_blob_chunks=[best], version=2)
    provider = _Provider(words=len(alone.last_prompt.split()) + 50)

    response, answer = await ask(
        provider,
        earlier,
        *(_said(question, "") for question in refused),
        info_blob_chunks=[best, *others],
        version=2,
    )

    assert answer == _ANSWER
    assert "stycke-0 " in provider.last_prompt
    assert "Ett tillstånd." in provider.last_prompt
    for left_out in ("protokoll", "ord ord", "stycke-1 "):
        assert left_out not in provider.last_prompt
    # What is counted is what was answered, with a note for a refused question.
    notes = response.total_token_count - never_asked.total_token_count
    assert 0 <= notes < 100


@pytest.mark.parametrize(
    ("limits", "requests"),
    [({}, 1), ({"words": 5_000}, 2)],
    ids=["the provider has room", "the provider refuses first"],
)
async def test_the_best_source_goes_along_where_eneo_finds_no_room_for_it(
    ask, limits: dict[str, Any], requests: int
) -> None:
    # What fits is an estimate, and the provider can take in more. Its answer has
    # to build on what was found then too.
    provider = _Provider(**limits)

    _, answer = await ask(
        provider,
        _said("protokoll " * 1_600, ""),
        question="ord " * 3_500,
        info_blob_chunks=_knowledge(2, words=1_000),
        version=2,
        max_input_tokens=5_000,
    )

    assert answer == _ANSWER
    assert len(provider.prompts) == requests
    for messages in provider.prompts:
        [instructions, *_] = [message["content"] for message in messages]
        assert "stycke-0 " in instructions
        assert "stycke-1 " not in instructions
        assert SHOW_REFERENCES_PROMPT in instructions


async def test_no_answer_is_asked_for_without_the_sources_it_should_build_on(
    ask,
) -> None:
    # There is room for the question, but not for what was found for it too. An
    # answer without that would be the model's own, and look like any other.
    provider = _Provider(words=3_600)

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(
            provider,
            question="ord " * 3_500,
            info_blob_chunks=_knowledge(3),
            version=2,
        )

    assert refusal.value.code == TOO_LONG
    assert "stycke-0 " in provider.last_prompt


async def test_nothing_is_left_out_until_the_provider_has_refused(ask) -> None:
    # The person stopped the answer before its first word. With what was found
    # for the next question there is still room for all of it, and the next
    # question can be about it.
    document = "protokoll " * 3_000
    provider = _Provider()

    await ask(
        provider,
        _said(document, ""),
        question="Sammanfatta det.",
        info_blob_chunks=_knowledge(1),
        version=2,
        max_input_tokens=16_000,
    )

    assert len(provider.prompts) == 1
    assert document.strip() in provider.last_prompt
    assert "stycke-0 " in provider.last_prompt


async def test_the_detailed_log_holds_the_request_that_was_answered(ask) -> None:
    provider = _Provider(words=3_000)

    response, _ = await ask(
        provider, _said("protokoll " * 4_000, ""), extended_logging=True
    )

    assert json.loads(response.extended_logging.json_body) == provider.prompts[-1]


@pytest.mark.parametrize(
    ("limits", "request_", "code"),
    [
        ({"words": 2}, {}, TOO_LONG),
        ({"unwanted": "kostar"}, {}, REJECTED),
        ({"unwanted": "kostar", "silent": True}, {}, REJECTED),
        # The best source is not left out, so this one is no reason to ask again.
        (
            {"unwanted": "kostar"},
            {"info_blob_chunks": _knowledge(1), "version": 2, "max_input_tokens": 100},
            REJECTED,
        ),
    ],
    ids=[
        "too long",
        "for what it says",
        "for what it says, silently",
        "for what it says, next to a source",
    ],
)
async def test_a_question_the_provider_does_not_want_is_refused_with_its_reason(
    ask, limits: dict[str, Any], request_: dict[str, Any], code: str
) -> None:
    provider = _Provider(**limits)

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(provider, **request_)

    assert refusal.value.code == code
    # Nothing could be left out, so asking again would change nothing.
    assert len(provider.prompts) == 1
    assert ("stycke-0 " in provider.last_prompt) == ("info_blob_chunks" in request_)


async def test_a_question_is_sent_at_most_four_times(ask) -> None:
    provider = _Provider(words=2)
    tools = _Tools()
    turns = [_said("ord " * 300, "svar " * 200) for _ in range(100)]

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await ask(provider, *turns, tools=tools)

    assert refusal.value.code == TOO_LONG
    assert len(provider.prompts) == 4
    tools.close.assert_awaited_once()
    # No refused request is left open.
    assert all(stream.aclose.await_count for stream in provider.streams)


@pytest.mark.parametrize(
    ("blocked", "code"),
    [(False, TOO_LONG), (True, REJECTED)],
    ids=["length error", "content filter without an error"],
)
async def test_a_question_is_not_started_over_once_a_tool_has_run(
    ask, blocked: bool, code: str
) -> None:
    # The tool's answer makes the provider refuse the second request. There is a
    # question to leave out, but starting over would run the tool again.
    provider = (
        _Provider(unwanted="protokoll", silent=True)
        if blocked
        else _Provider(words=3_000)
    )
    provider.tool_call = _Tools.name
    tools = _Tools()

    with (
        _logged() as records,
        pytest.raises(ProviderRejectedRequestException) as refusal,
    ):
        await ask(provider, _said("ord " * 1_000, ""), tools=tools)

    assert refusal.value.code == code
    assert tools.runs == 1
    assert len(provider.prompts) == 2
    assert _errors(records)


@pytest.mark.parametrize(
    ("limit", "turns", "expected"),
    [
        (3_000, [_said("protokoll " * 4_000, "")], ["Sending it again with"]),
        (2, [], ["It is not sent again."]),
        (
            2,
            [_said("protokoll " * 4_000, "")],
            ["Sending it again with", "It is not sent again."],
        ),
    ],
    ids=["answered with less", "nothing to leave out", "refused twice"],
)
async def test_the_log_tells_how_large_every_refused_request_was(
    ask, limit: int, turns: list[SimpleNamespace], expected: list[str]
) -> None:
    # So that an operator can see that the model's limit in Eneo is too high.
    with _logged() as records, suppress(ProviderRejectedRequestException):
        await ask(_Provider(words=limit), *turns)

    lines = [
        record.getMessage()
        for record in records
        if "refused a request" in record.getMessage()
    ]
    assert len(lines) == len(expected)
    for line, outcome in zip(lines, expected):
        assert f"openai/test-model ({TOO_LONG})" in line
        assert re.search(r"\d+ estimated tokens", line)
        assert "limit in Eneo is 100000" in line
        assert outcome in line
        # Nothing of what was written.
        assert "protokoll" not in line and "kostar" not in line
    # A question that got its answer in the end is no error.
    assert bool(_errors(records)) == ("It is not sent again." in expected)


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
