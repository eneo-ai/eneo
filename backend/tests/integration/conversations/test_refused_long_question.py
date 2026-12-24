"""A question the AI provider does not take is refused with its reason, and the
conversation it was asked in goes on."""

from typing import Any
from uuid import uuid4

import litellm
import pytest
from litellm.exceptions import ContentPolicyViolationError, ContextWindowExceededError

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


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    """Every prompt the provider was sent. It refuses those that are too long,
    and those that mention weapons."""
    received: list[list[dict[str, Any]]] = []

    async def acompletion(**kwargs: Any) -> Any:
        messages = kwargs["messages"]
        received.append(messages)
        text = " ".join(str(message["content"]) for message in messages)
        if len(text.split()) > _PROVIDER_LIMIT_WORDS:
            raise ContextWindowExceededError(
                message="This model's maximum context length is 3000 tokens.",
                model=kwargs["model"],
                llm_provider="openai",
            )
        if "vapen" in text:
            raise ContentPolicyViolationError(
                message="The response was filtered.",
                model=kwargs["model"],
                llm_provider="openai",
            )
        return litellm.ModelResponse(
            choices=[
                {
                    "message": {"role": "assistant", "content": "Ett tillstånd."},
                    "finish_reason": "stop",
                }
            ],
            usage={"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27},
        )

    monkeypatch.setattr(litellm_transport, "acompletion", acompletion)
    return received


@pytest.fixture
async def ask(
    client,
    admin_user_api_key,
    completion_model_factory,
    transcription_model_factory,
    db_container,
    encryption_service,
):
    """Ask an assistant whose model has room for 100,000 tokens, says Eneo."""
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
    assistant_id = assistant.json()["id"]
    updated = await client.post(
        f"/api/v1/assistants/{assistant_id}/",
        json={"completion_model": {"id": str(model_id)}},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text

    async def send(question: str, session_id: str | None = None, stream: bool = False):
        target = (
            {"session_id": session_id} if session_id else {"assistant_id": assistant_id}
        )
        return await client.post(
            "/api/v1/conversations/",
            json={"question": question, "stream": stream, **target},
            headers=headers,
        )

    return send


@pytest.mark.parametrize("stream", [False, True])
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
    client, admin_user_api_key, ask, prompts, question, code, stream
) -> None:
    first = await ask("Vad är ett bygglov?")
    assert first.status_code == 200, first.text
    session_id = first.json()["session_id"]

    refused = await ask(question, session_id, stream)

    assert refused.status_code == 400, refused.text
    assert refused.json()["eneo_error_code"] == ErrorCodes.PROVIDER_REJECTED_REQUEST
    assert refused.json()["code"] == code

    following = await ask("Vad kostar det?", session_id)

    assert following.status_code == 200, following.text
    conversation = [m for m in prompts[-1] if m["role"] != "system"]
    assert [m["role"] for m in conversation] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert conversation[0]["content"].startswith("Vad är ett bygglov?")
    assert conversation[1]["content"] == "Ett tillstånd."
    assert question not in conversation[2]["content"]
    assert conversation[4]["content"].startswith("Vad kostar det?")

    # Nothing the person wrote is lost: only the model is spared the question.
    stored = await client.get(
        f"/api/v1/conversations/{session_id}/",
        headers={"X-API-Key": admin_user_api_key.key},
    )
    assert stored.status_code == 200, stored.text
    assert [m["question"] for m in stored.json()["messages"]] == [
        "Vad är ett bygglov?",
        question,
        "Vad kostar det?",
    ]
