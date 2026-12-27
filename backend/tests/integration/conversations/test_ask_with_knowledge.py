"""An assistant that searches its knowledge before it answers does so on every
version of the chat API. The apps ask with different versions."""

import json
import re
from itertools import product
from typing import Any
from uuid import uuid4

import litellm
import pytest
import sqlalchemy as sa

from eneo.database.tables.model_providers_table import ModelProviders
from eneo.model_providers.infrastructure import litellm_transport

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch, tag: str) -> list[str]:
    """What the model was sent. It cites the source it was given, if it can."""
    received: list[str] = []

    async def acompletion(**kwargs: Any) -> Any:
        prompt = "\n".join(str(message["content"]) for message in kwargs["messages"])
        received.append(prompt)
        source = re.search(r"source_id: (\w{8})", prompt)
        citation = f" {tag.format(source.group(1))}" if source else ""
        return await litellm.acompletion(
            model=kwargs["model"],
            messages=kwargs["messages"],
            stream=kwargs.get("stream", False),
            mock_response=f"Tio veckor.{citation}",
        )

    async def aembedding(**kwargs: Any) -> Any:
        return litellm.EmbeddingResponse(
            data=[
                {"object": "embedding", "index": index, "embedding": [1.0] * 1536}
                for index, _ in enumerate(kwargs["input"])
            ]
        )

    monkeypatch.setattr(litellm_transport, "acompletion", acompletion)
    monkeypatch.setattr(litellm_transport, "aembedding", aembedding)
    return received


@pytest.fixture
async def assistant_id(
    client,
    admin_user_api_key,
    transcription_model_factory,
    db_container,
    encryption_service,
    prompts,
) -> str:
    """An assistant with one document and otherwise the settings a new one gets."""
    headers = {"X-API-Key": admin_user_api_key.key}
    async with db_container() as container:
        session = container.session()
        await transcription_model_factory(session, "fixture-whisper", is_default=True)
        for provider in await session.scalars(sa.select(ModelProviders)):
            provider.credentials = {"api_key": encryption_service.encrypt("test-key")}

    async def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = await client.post(f"/api/v1/{path}", json=body, headers=headers)
        assert response.status_code in (200, 201), response.text
        return response.json()

    space = await post("spaces/", {"name": f"bygglov-{uuid4().hex[:8]}"})
    collection = await post(
        f"spaces/{space['id']}/knowledge/groups/", {"name": "Regler"}
    )
    await post(
        f"groups/{collection['id']}/info-blobs/",
        {
            "info_blobs": [
                {
                    "text": "Ansökan om bygglov avgörs inom tio veckor.",
                    "metadata": {"title": "Regler för bygglov"},
                }
            ]
        },
    )
    assistant = await post("assistants/", {"name": "Bygglov", "space_id": space["id"]})
    await post(
        f"assistants/{assistant['id']}/",
        {"groups": [{"id": collection["id"]}]},
    )
    return assistant["id"]


AS_ASKED_FOR = '<inref id="{}"/>'


@pytest.mark.parametrize(
    ("version", "stream", "tag"),
    [
        *product((1, 2, 3), (False, True), (AS_ASKED_FOR,)),
        # The apps show this as a citation too, so its source has to stay.
        (3, True, '<inref id="{}" />'),
    ],
)
async def test_an_assistant_with_knowledge_answers_from_it(
    client, admin_user_api_key, assistant_id, prompts, version, stream, tag
) -> None:
    headers = {"X-API-Key": admin_user_api_key.key}

    response = await client.post(
        f"/api/v1/conversations/?version={version}",
        json={
            "question": "Hur lång är handläggningstiden?",
            "assistant_id": assistant_id,
            "stream": stream,
        },
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert "avgörs inom tio veckor" in prompts[0]
    if version == 3 and stream:
        # The React app reads no other framing than this one.
        assert response.headers["x-vercel-ai-ui-message-stream"] == "v1"
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        titles = [e["title"] for e in events if e["type"] == "source-document"]
        assert titles == ["Regler för bygglov"]
    history = await client.get(
        f"/api/v1/conversations/?assistant_id={assistant_id}", headers=headers
    )
    (conversation,) = history.json()["items"]
    stored = await client.get(
        f"/api/v1/conversations/{conversation['id']}/", headers=headers
    )
    (message,) = stored.json()["messages"]
    (source,) = message["references"]
    assert source["metadata"]["title"] == "Regler för bygglov"
    # From version 2 on, the model can point out what it answers from.
    citation = "" if version == 1 else f" {tag.format(source['id'][:8])}"
    assert message["answer"] == f"Tio veckor.{citation}"
