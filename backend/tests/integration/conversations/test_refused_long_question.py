"""A question the AI provider does not take is refused with its reason, and the
conversation it was asked in goes on."""

from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import litellm
import pytest
from httpx_sse import EventSource
from litellm.exceptions import (
    ContentPolicyViolationError,
    ContextWindowExceededError,
    MidStreamFallbackError,
)

from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import Assistants, AssistantSpecialists
from eneo.database.tables.model_providers_table import ModelProviders
from eneo.main.exceptions import ErrorCodes
from eneo.model_providers.infrastructure import litellm_transport

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

# The provider's own limit in its own count. Far lower than the limit the model
# has in Eneo, so that nothing Eneo counts tells which questions were refused.
_PROVIDER_LIMIT_WORDS = 3_000

_LONG = "Sammanfatta: " + " ".join(["protokoll"] * 5_000)
_VERY_LONG = "Sammanfatta: " + " ".join(["protokoll"] * 20_000)
_UNWANTED = "Får jag förvara vapen i boden?"
_ANSWER = "Ett tillstånd."


class _Provider:
    """Refuses a prompt that is too long, and one that mentions weapons."""

    def __init__(self) -> None:
        self.prompts: list[list[dict[str, Any]]] = []
        # Whether it opens the stream before it looks at the request, as Gemini
        # does, and OpenAI and Azure for a newer model with tools.
        self.answers_first = False
        # What happens in Eneo while it looks at a request that it refuses.
        self.meanwhile: Callable[[], Awaitable[None]] | None = None

    async def acompletion(self, **kwargs: Any) -> Any:
        self.prompts.append(kwargs["messages"])
        refusal = self._refusal(kwargs["model"])
        if refusal is not None and self.meanwhile is not None:
            await self.meanwhile()
        if refusal is not None and not self.answers_first:
            raise refusal
        if kwargs["stream"]:
            return self._stream(refusal)
        return litellm.ModelResponse(
            choices=[
                {
                    "message": {"role": "assistant", "content": _ANSWER},
                    "finish_reason": "stop",
                }
            ],
            usage={"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27},
        )

    def _refusal(self, model: str) -> Exception | None:
        text = " ".join(str(message["content"]) for message in self.prompts[-1])
        about = {"model": model, "llm_provider": "openai"}
        if len(text.split()) > _PROVIDER_LIMIT_WORDS:
            return ContextWindowExceededError(message="Too long.", **about)
        if "vapen" in text:
            filtered = ContentPolicyViolationError(message="Filtered.", **about)
            if not self.answers_first:
                return filtered
            # In an open stream LiteLLM wraps a filter's refusal, and only that.
            return MidStreamFallbackError(
                message=str(filtered), original_exception=filtered, **about
            )
        return None

    async def _stream(self, refusal: Exception | None) -> AsyncIterator[Any]:
        if refusal is not None:
            raise refusal
        delta = SimpleNamespace(content=_ANSWER, tool_calls=None)
        choice = SimpleNamespace(delta=delta, finish_reason="stop")
        yield SimpleNamespace(choices=[choice])


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> _Provider:
    provider = _Provider()
    monkeypatch.setattr(litellm_transport, "acompletion", provider.acompletion)
    return provider


@pytest.fixture
async def assistant(
    client,
    admin_user_api_key,
    completion_model_factory,
    transcription_model_factory,
    db_container,
    encryption_service,
) -> dict[str, Any]:
    """An assistant whose model has room for 100,000 tokens, says Eneo."""
    headers = {"X-API-Key": admin_user_api_key.key}
    async with db_container() as container:
        await transcription_model_factory(
            container.session(), "fixture-whisper", is_default=True
        )
        model = await completion_model_factory(
            container.session(),
            f"ask-{uuid4().hex[:8]}",
            is_default=True,
            max_input_tokens=100_000,
        )
        model_id = model.id
        provider = await container.session().get_one(ModelProviders, model.provider_id)
        provider.credentials = {"api_key": encryption_service.encrypt("test-key")}
    space = await client.post(
        "/api/v1/spaces/",
        json={"name": f"bygglov-{uuid4().hex[:8]}"},
        headers=headers,
    )
    assert space.status_code == 201, space.text
    assistant = await client.post(
        "/api/v1/assistants/",
        json={"name": "Bygglov", "space_id": space.json()["id"]},
        headers=headers,
    )
    assert assistant.status_code == 200, assistant.text
    updated = await client.post(
        f"/api/v1/assistants/{assistant.json()['id']}/",
        json={"completion_model": {"id": str(model_id)}},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    return updated.json()


@pytest.fixture
async def ask(client, admin_user_api_key, assistant):
    key = {"X-API-Key": admin_user_api_key.key}

    async def send(
        question: str,
        session_id: str | None = None,
        stream: bool = False,
        headers: dict[str, str] = key,
    ):
        target = (
            {"session_id": session_id}
            if session_id
            else {"assistant_id": assistant["id"]}
        )
        return await client.post(
            "/api/v1/conversations/",
            json={"question": question, "stream": stream, **target},
            headers=headers,
        )

    return send


@pytest.fixture
async def person(db_container, patch_auth_service_jwt, admin_user) -> dict[str, str]:
    """Someone signed in: an API key's assistant cannot ask specialists."""
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin_user)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def specialist(client, admin_user_api_key, assistant, db_container) -> None:
    """The assistant can ask another one in its space."""
    created = await client.post(
        "/api/v1/assistants/",
        json={"name": "Taxor", "space_id": assistant["space_id"]},
        headers={"X-API-Key": admin_user_api_key.key},
    )
    assert created.status_code == 200, created.text
    async with db_container() as container:
        db = container.session()
        model_id = UUID(assistant["completion_model"]["id"])
        (await db.get_one(CompletionModels, model_id)).supports_tool_calling = True
        taxor = await db.get_one(Assistants, UUID(created.json()["id"]))
        taxor.completion_model_id = model_id
        taxor.published = True
        db.add(
            AssistantSpecialists(
                assistant_id=UUID(assistant["id"]), specialist_id=taxor.id
            )
        )


@pytest.mark.parametrize("way", ["whole answer", "stream", "stream, refused when read"])
@pytest.mark.parametrize(
    ("question", "code"),
    [
        (_LONG, "provider_context_window_exceeded"),
        (_VERY_LONG, "provider_context_window_exceeded"),
        (_UNWANTED, "provider_rejected_request"),
    ],
    ids=["long", "very long", "unwanted"],
)
async def test_a_conversation_goes_on_after_a_question_that_was_refused(
    client, admin_user_api_key, ask, provider, question, code, way
) -> None:
    stream = way != "whole answer"
    provider.answers_first = way == "stream, refused when read"
    first = await ask("Vad är ett bygglov?")
    assert first.status_code == 200, first.text
    session_id = first.json()["session_id"]

    refused = await ask(question, session_id, stream)

    if provider.answers_first:
        assert refused.status_code == 200, refused.text
        assert code in refused.text
        assert _ANSWER not in refused.text
    else:
        assert refused.status_code == 400, refused.text
        assert refused.json()["eneo_error_code"] == ErrorCodes.PROVIDER_REJECTED_REQUEST
        assert refused.json()["code"] == code

    following = await ask("Vad kostar det?", session_id, stream)

    assert following.status_code == 200, following.text
    assert _ANSWER in following.text
    assert code not in following.text
    conversation = [m for m in provider.prompts[-1] if m["role"] != "system"]
    assert [m["role"] for m in conversation] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert conversation[0]["content"].startswith("Vad är ett bygglov?")
    assert conversation[1]["content"] == _ANSWER
    assert question not in conversation[2]["content"]
    assert conversation[4]["content"].startswith("Vad kostar det?")

    # Nothing the person wrote is lost: only the model is spared the question.
    stored = await client.get(
        f"/api/v1/conversations/{session_id}/",
        headers={"X-API-Key": admin_user_api_key.key},
    )
    assert stored.status_code == 200, stored.text
    assert [(m["question"], m["answer"]) for m in stored.json()["messages"]] == [
        ("Vad är ett bygglov?", _ANSWER),
        (question, ""),
        ("Vad kostar det?", _ANSWER),
    ]


@pytest.mark.parametrize("way", ["whole answer", "stream", "stream, refused when read"])
async def test_an_assistant_that_changed_meanwhile_is_not_blamed_on_the_provider(
    client, person, assistant, specialist, ask, provider, way
) -> None:
    """A turn with specialists checks that it may go on before it asks again."""
    stream = way != "whole answer"
    provider.answers_first = way == "stream, refused when read"
    first = await ask("Vad är ett bygglov?", headers=person)
    assert first.status_code == 200, first.text
    session_id = first.json()["session_id"]
    refused = await ask(_LONG, session_id, headers=person)
    assert refused.status_code == 400, refused.text
    asked = len(provider.prompts)

    async def rename() -> None:
        renamed = await client.post(
            f"/api/v1/assistants/{assistant['id']}/",
            json={"name": "Bygga och bo"},
            headers=person,
        )
        assert renamed.status_code == 200, renamed.text

    provider.meanwhile = rename
    stopped = await ask("Vad kostar det?", session_id, stream, headers=person)

    assert len(provider.prompts) == asked + 1
    if stream:
        assert stopped.status_code == 200, stopped.text
        assert "assistant_access_changed" in stopped.text
    else:
        assert stopped.status_code == 403, stopped.text
        assert stopped.json()["code"] == "assistant_access_changed"


@pytest.mark.parametrize("reason", ["content_filter", "stop"])
async def test_an_answer_already_started_is_never_retried(
    client, admin_user_api_key, assistant, monkeypatch, reason
):
    """The same text followed by usage can be a partial or a complete answer."""
    calls = 0

    async def stream():
        delta = SimpleNamespace(content="Only if", tool_calls=None)
        choice = SimpleNamespace(delta=delta, finish_reason=reason)
        yield SimpleNamespace(choices=[choice])
        usage = SimpleNamespace(prompt_tokens=30, completion_tokens=7, total_tokens=37)
        yield SimpleNamespace(choices=[], usage=usage)

    async def answer(**kwargs: object):
        nonlocal calls
        calls += 1
        return stream()

    monkeypatch.setattr(litellm_transport, "acompletion", answer)
    headers = {"X-API-Key": admin_user_api_key.key}
    start = f"/api/v1/assistants/{assistant['id']}/sessions/"
    session_id = None
    filtered = reason == "content_filter"

    for turn, question in enumerate(["Can I build here?", "And next door?"], start=1):
        response = await client.post(
            f"{start}{session_id}/" if session_id else start,
            params={"version": 2},
            json={"question": question, "stream": True},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert calls == turn
        events = [event async for event in EventSource(response).aiter_sse()]
        assert [e.event for e in events] == (
            ["message", "error"] if filtered else ["message"]
        )
        text = events[0].json()
        assert text["answer"] == "Only if"
        if session_id is None:
            session_id = text["session_id"]
        assert text["session_id"] == session_id
        if filtered:
            error = events[-1].json()
            assert error["session_id"] == session_id
            assert error["code"] == "provider_rejected_request"
            assert error["error_code"] == 400

        history = await client.get(f"{start}{session_id}/", headers=headers)
        assert history.status_code == 200, history.text
        messages = history.json()["messages"]
        assert len(messages) == turn
        saved = messages[-1]
        assert saved["question"] == question
        assert saved["answer"] == "Only if"
        assert saved["answer_status"] == ("incomplete" if filtered else "complete")
        assert (saved["num_tokens_question"], saved["num_tokens_answer"]) == (30, 7)
