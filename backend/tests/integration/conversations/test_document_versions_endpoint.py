"""Saving a reader's edit of a conversation document over the HTTP API.

The new version is a Markdown file that revises the one edited from and joins
that turn's generated files, so the conversation shows it and export knows
it. Unchanged text makes no version.
"""

import asyncio
import io
import json
import zipfile
from uuid import UUID, uuid4
from xml.etree import ElementTree

import sqlalchemy as sa
from httpx import AsyncClient
from pptx import Presentation

from eneo.conversations.presentation_versions import validate_edit
from eneo.database.database import sessionmanager
from eneo.database.tables.files_table import Files
from eneo.mcp_servers.domain.entities.mcp_server import PPTX_MIME_TYPE
from eneo.questions.question import QuestionAdd
from eneo.users.user import UserInDB
from tests.integration.fixtures.locks import settle, wait_until_blocked

MARKDOWN = "# Plan\n\nFas ett startar i maj.\n"
EDITED = "# Plan\n\nFas ett startar i juni.\n"
RENDER_EDIT = "eneo.conversations.presentation_versions.render_edit"


def _model(title: str) -> str:
    slide = {"id": "intro", "layout": "1.1", "fields": [{"slot": 0, "text": title}]}
    return json.dumps({"schema": 1, "template_version": "eneo-v1", "slides": [slide]})


def _deck(title: str) -> bytes:
    document = Presentation()
    document.slides.add_slide(document.slide_layouts[0]).shapes.title.text = title
    data = io.BytesIO()
    document.save(data)
    root = ElementTree.Element("{urn:eneo:presentation:1}presentation")
    root.text = _model(title)
    with zipfile.ZipFile(data, "a") as package:
        package.writestr("customXml/eneo.xml", ElementTree.tostring(root))
    return data.getvalue()


async def _render(data: bytes, content: str) -> bytes | None:
    """What the tool runtime does with an edit."""
    changes = validate_edit(data, content)
    return _deck(changes.slides[0].fields[0].text or "") if changes else None


def _question(user: UserInDB, session_id: UUID, assistant_id: UUID) -> QuestionAdd:
    return QuestionAdd(
        question="vad tycker du?",
        answer="bra",
        num_tokens_question=0,
        num_tokens_answer=0,
        tenant_id=user.tenant_id,
        session_id=session_id,
        assistant_id=assistant_id,
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _token(db_container, patch_auth_service_jwt, user: UserInDB) -> str:
    async with db_container() as container:
        return container.auth_service().create_access_token_for_user(user)


async def _assistant(client: AsyncClient, token: str) -> UUID:
    space = await client.post(
        "/api/v1/spaces/",
        json={"name": f"versions-space-{uuid4().hex[:8]}"},
        headers=_auth(token),
    )
    assert space.status_code == 201, space.text
    created = await client.post(
        "/api/v1/assistants/",
        json={
            "name": f"versions-assistant-{uuid4().hex[:8]}",
            "space_id": space.json()["id"],
        },
        headers=_auth(token),
    )
    assert created.status_code == 200, created.text
    return UUID(created.json()["id"])


async def _conversation_with_document(
    db_container,
    owner: UserInDB,
    assistant_id: UUID,
    *,
    data: bytes = MARKDOWN.encode(),
    name: str = "Plan.md",
    mime: str = "text/markdown",
) -> tuple[UUID, UUID]:
    """A conversation whose one turn made a document; returns (session, file)."""
    async with db_container() as container:
        document = await container.file_service().save_generated_document(
            data, name=name, mimetype=mime
        )
        session = await container.session_service().create_session(
            name="plan", assistant_id=assistant_id
        )
        await container.question_repo().add(
            QuestionAdd(
                question="skriv en plan",
                answer="här",
                num_tokens_question=0,
                num_tokens_answer=0,
                tenant_id=owner.tenant_id,
                session_id=session.id,
                assistant_id=assistant_id,
            ),
            generated_files=[document],
        )
    return session.id, document.id


def _url(session_id: UUID, file_id: UUID) -> str:
    return f"/api/v1/conversations/{session_id}/documents/{file_id}/versions/"


async def _file_count() -> int:
    async with sessionmanager.session() as session, session.begin():
        return await session.scalar(sa.select(sa.func.count()).select_from(Files))


async def test_powerpoint_edit_persists_the_new_original_and_survives_reload(
    client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
):
    original = _deck("Plan")
    monkeypatch.setattr(RENDER_EDIT, _render)
    token = await _token(db_container, patch_auth_service_jwt, admin_user)
    assistant_id = await _assistant(client, token)
    session_id, base = await _conversation_with_document(
        db_container,
        admin_user,
        assistant_id,
        data=original,
        name="Plan.pptx",
        mime=PPTX_MIME_TYPE,
    )
    response = await client.post(
        _url(session_id, base),
        json={"content": _model("Ny plan")},
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    version = response.json()
    assert version["revises_file_id"] == str(base)
    assert version["mimetype"] == PPTX_MIME_TYPE
    conversation = await client.get(
        f"/api/v1/conversations/{session_id}/", headers=_auth(token)
    )
    generated = conversation.json()["messages"][0]["generated_files"]
    assert {file["id"] for file in generated} == {str(base), version["id"]}
    async with db_container() as container:
        service = container.file_service()
        assert await service.presentation_original(base) == original
        saved = await service.presentation_original(UUID(version["id"]))
        assert validate_edit(saved, _model("Ny plan")) is None
        assert Presentation(io.BytesIO(saved)).slides[0].shapes.title.text == "Ny plan"
    stale = await client.post(
        _url(session_id, base),
        json={"content": _model("Annan plan")},
        headers=_auth(token),
    )
    assert stale.status_code == 400
    assert stale.json()["detail"]["code"] == "document_version_rejected"

    async def edit(from_id, title):
        answer = await client.post(
            _url(session_id, UUID(from_id)),
            json={"content": _model(title)},
            headers=_auth(token),
        )
        listed = await client.get(
            f"/api/v1/conversations/{session_id}/", headers=_auth(token)
        )
        files = listed.json()["messages"][0]["generated_files"]
        return answer, {file["id"] for file in files}

    # The reader keeps editing: the next save takes the place of the last one,
    # whose file is gone, and the assistant's version is untouched.
    files_before = await _file_count()
    again, listed = await edit(version["id"], "Nyare plan")
    assert again.status_code == 201, again.text
    second = again.json()
    assert second["revises_file_id"] == str(base)
    assert listed == {str(base), second["id"]}
    assert await _file_count() == files_before
    late, _ = await edit(version["id"], "Från en annan flik")
    assert late.status_code == 404

    # A question may be about the version on show, which then stays.
    async with db_container() as container:
        await container.question_repo().add(
            _question(admin_user, session_id, assistant_id)
        )
    third, listed = await edit(second["id"], "Nyaste plan")
    assert third.status_code == 201, third.text
    assert third.json()["revises_file_id"] == second["id"]
    assert listed == {str(base), second["id"], third.json()["id"]}


async def _edited_deck(client, db_container, user, patch_auth_service_jwt, monkeypatch):
    """A conversation whose deck the reader has saved an edit of."""
    monkeypatch.setattr(RENDER_EDIT, _render)
    token = await _token(db_container, patch_auth_service_jwt, user)
    assistant_id = await _assistant(client, token)
    session_id, base = await _conversation_with_document(
        db_container,
        user,
        assistant_id,
        data=_deck("Plan"),
        name="Plan.pptx",
        mime=PPTX_MIME_TYPE,
    )

    async def save(from_id, title):
        return await client.post(
            _url(session_id, UUID(str(from_id))),
            json={"content": _model(title)},
            headers=_auth(token),
        )

    async def listed():
        answer = await client.get(
            f"/api/v1/conversations/{session_id}/", headers=_auth(token)
        )
        files = answer.json()["messages"][0]["generated_files"]
        return {file["id"]: file["revises_file_id"] for file in files}

    first = await save(base, "Min plan")
    assert first.status_code == 201, first.text
    return session_id, assistant_id, str(base), first.json()["id"], save, listed


async def test_a_version_in_use_elsewhere_stays_and_takes_one_successor_only(
    client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
):
    session_id, assistant_id, base, mine, save, listed = await _edited_deck(
        client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
    )
    async with db_container() as container:
        elsewhere = await container.session_service().create_session(
            name="annan", assistant_id=assistant_id
        )
        file = await container.file_service().get_file_by_id(UUID(mine))
        await container.question_repo().add(
            _question(admin_user, elsewhere.id, assistant_id), files=[file]
        )

    second = await save(mine, "Nyare plan")
    assert second.status_code == 201, second.text
    newer = second.json()["id"]
    assert await listed() == {base: None, mine: base, newer: mine}

    # Another window that edited the same version does not get to save beside it.
    late = await save(mine, "Från ett annat fönster")
    assert late.status_code == 400, late.text
    assert late.json()["detail"]["reason"] == "presentation_newer_version"
    assert await listed() == {base: None, mine: base, newer: mine}


async def test_a_revision_of_a_stopped_answer_is_not_taken_for_a_readers_save(
    client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
):
    session_id, assistant_id, _, mine, save, _ = await _edited_deck(
        client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
    )
    # The answer was stopped before the step that made its file was recorded.
    async with db_container() as container:
        revision = await container.file_service().save_generated_document(
            _deck("Assistentens"),
            name="Plan.pptx",
            mimetype=PPTX_MIME_TYPE,
            revises_file_id=UUID(mine),
        )
        await container.question_repo().add(
            _question(admin_user, session_id, assistant_id), generated_files=[revision]
        )
    before = await _file_count()

    edited = await save(revision.id, "Rättad")

    assert edited.status_code == 201, edited.text
    assert edited.json()["revises_file_id"] == str(revision.id)
    assert await _file_count() == before + 1


async def test_a_question_waits_for_a_save_that_replaces_a_version(
    client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
):
    session_id, assistant_id, _, _, _, _ = await _edited_deck(
        client, db_container, admin_user, patch_auth_service_jwt, monkeypatch
    )

    async def ask():
        async with db_container() as container:
            await container.question_repo().add(
                _question(admin_user, session_id, assistant_id)
            )

    async with db_container() as container:
        repo = container.question_repo()
        await repo.lock_conversation(session_id)
        asking = asyncio.create_task(ask())
        try:
            await wait_until_blocked(repo.session, asking)
        except BaseException:
            asking.cancel()
            raise
    await settle(asking)
    assert asking.exception() is None


async def test_saved_edit_is_a_new_version_on_the_documents_turn(
    client, db_container, admin_user, patch_auth_service_jwt
):
    token = await _token(db_container, patch_auth_service_jwt, admin_user)
    assistant_id = await _assistant(client, token)
    session_id, base = await _conversation_with_document(
        db_container, admin_user, assistant_id
    )

    response = await client.post(
        _url(session_id, base), json={"content": EDITED}, headers=_auth(token)
    )

    assert response.status_code == 201, response.text
    version = response.json()
    assert version["revises_file_id"] == str(base)
    assert version["name"] == "Plan.md"
    assert version["mimetype"] == "text/markdown"

    conversation = await client.get(
        f"/api/v1/conversations/{session_id}/", headers=_auth(token)
    )
    assert conversation.status_code == 200, conversation.text
    generated = conversation.json()["messages"][0]["generated_files"]
    assert {file["id"] for file in generated} == {str(base), version["id"]}
    saved = next(file for file in generated if file["id"] == version["id"])
    assert saved["revises_file_id"] == str(base)

    # The version is exportable like the document it revises: availability
    # answers for it instead of refusing the file (no provider in tests).
    availability = await client.get(
        f"/api/v1/conversations/{session_id}/documents/{version['id']}/export/",
        headers=_auth(token),
    )
    assert availability.status_code == 200, availability.text


async def test_a_second_save_is_a_version_of_the_readers_first(
    client, db_container, admin_user, patch_auth_service_jwt
):
    token = await _token(db_container, patch_auth_service_jwt, admin_user)
    assistant_id = await _assistant(client, token)
    session_id, base = await _conversation_with_document(
        db_container, admin_user, assistant_id
    )
    first = await client.post(
        _url(session_id, base), json={"content": EDITED}, headers=_auth(token)
    )
    assert first.status_code == 201, first.text
    files_after_first = await _file_count()

    second = await client.post(
        _url(session_id, UUID(first.json()["id"])),
        json={"content": EDITED + "\nEn rad till.\n"},
        headers=_auth(token),
    )

    assert second.status_code == 201, second.text
    # The versions stack: the second stands on the first, which stays.
    assert second.json()["revises_file_id"] == first.json()["id"]
    assert await _file_count() == files_after_first + 1
    conversation = await client.get(
        f"/api/v1/conversations/{session_id}/", headers=_auth(token)
    )
    generated = {f["id"] for f in conversation.json()["messages"][0]["generated_files"]}
    assert generated == {str(base), first.json()["id"], second.json()["id"]}


async def test_unchanged_text_makes_no_version(
    client, db_container, admin_user, patch_auth_service_jwt
):
    token = await _token(db_container, patch_auth_service_jwt, admin_user)
    assistant_id = await _assistant(client, token)
    session_id, base = await _conversation_with_document(
        db_container, admin_user, assistant_id
    )
    before = await _file_count()

    response = await client.post(
        _url(session_id, base), json={"content": MARKDOWN}, headers=_auth(token)
    )

    assert response.status_code == 200, response.text
    assert response.json()["id"] == str(base)
    assert await _file_count() == before


async def test_a_file_outside_the_conversation_takes_no_version(
    client, db_container, admin_user, patch_auth_service_jwt
):
    token = await _token(db_container, patch_auth_service_jwt, admin_user)
    assistant_id = await _assistant(client, token)
    session_id, _ = await _conversation_with_document(
        db_container, admin_user, assistant_id
    )

    unknown = await client.post(
        _url(session_id, uuid4()), json={"content": EDITED}, headers=_auth(token)
    )

    assert unknown.status_code == 404, unknown.text
