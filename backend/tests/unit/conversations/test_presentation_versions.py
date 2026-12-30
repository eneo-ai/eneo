import io
import json
import zipfile
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock
from uuid import uuid4
from xml.etree import ElementTree

import httpx
import pytest
from pptx import Presentation as PowerPoint

from eneo.conversations import presentation_versions
from eneo.conversations.document_versions import save_document_version
from eneo.conversations.presentation_versions import render_edit, validate_edit
from eneo.document_templates.runtime_client import RuntimeUnavailable
from eneo.document_templates.service import DocumentTemplateService
from eneo.files.generated_documents import (
    GeneratedDocumentRejected,
    has_chart_workbooks,
    validate_generated_document,
    validate_presentation,
)
from eneo.main.exceptions import BadRequestException, NotFoundException
from eneo.mcp_servers.domain.entities.mcp_server import PPTX_MIME_TYPE

MODEL = {
    "schema": 1,
    "template_version": "A",
    "slides": [
        {
            "id": "s1",
            "layout": "1.4",
            "fields": [
                {"slot": 0, "text": "Årsöversikt"},
                {"slot": 1, "table": [["A"], ["1"]]},
                {"slot": 2, "image": "abc", "alt": "Diagram"},
            ],
            "notes": "Viktigt",
        }
    ],
}


def pptx():
    output = io.BytesIO()
    PowerPoint().save(output)
    root = ElementTree.Element("{urn:eneo:presentation:1}presentation")
    root.text = json.dumps(MODEL)
    with zipfile.ZipFile(output, "a") as package:
        package.writestr("customXml/eneo.xml", ElementTree.tostring(root))
    return output.getvalue()


def test_presentation_content_type_must_match():
    data = pptx()
    validate_generated_document(data, PPTX_MIME_TYPE)
    validate_presentation(data, template=False)
    with pytest.raises(BadRequestException):
        validate_presentation(data, template=True)


def test_a_template_may_hold_the_workbooks_of_its_example_charts():
    """The example slides are discarded; a generated deck never embeds a file."""

    def with_part(name):
        output = io.BytesIO(pptx())
        with zipfile.ZipFile(output, "a") as package:
            package.writestr(name, b"embedded")
        return output.getvalue()

    chart = with_part("ppt/embeddings/Microsoft_Excel_Sheet1.xlsx")
    validate_presentation(chart, template=False)
    # Some tools write an entry for the folder too.
    folder = with_part("ppt/embeddings/")
    validate_presentation(folder, template=False)
    assert has_chart_workbooks(chart) and not has_chart_workbooks(folder)
    with pytest.raises(GeneratedDocumentRejected):
        validate_generated_document(chart, PPTX_MIME_TYPE)
    for name in ("ppt/embeddings/oleObject1.bin", "ppt/activeX/activeX1.xml"):
        with pytest.raises(BadRequestException):
            validate_presentation(with_part(name), template=False)


@pytest.mark.parametrize("answer", [RuntimeUnavailable(), None])
async def test_a_template_with_charts_waits_for_the_runtime_to_check_it(
    monkeypatch, answer
):
    """A chart on a layout makes every presentation fail, and only the runtime
    sees where a chart is."""
    monkeypatch.setattr(
        "eneo.document_templates.runtime_client.inspect_template",
        AsyncMock(side_effect=[answer, answer]),
    )
    repo = AsyncMock()
    repo.name_taken.return_value = False
    service = DocumentTemplateService(
        SimpleNamespace(id=uuid4(), tenant_id=uuid4()), repo
    )
    charts = io.BytesIO(pptx())
    with zipfile.ZipFile(charts, "a") as package:
        package.writestr("ppt/embeddings/Book1.xlsx", b"embedded")
    upload = dict(name="Mall", filename="mall.pptx", is_default=True)

    with pytest.raises(BadRequestException, match="could not be checked"):
        await service.upload(content=charts.getvalue(), **upload)
    repo.create.assert_not_awaited()
    # One without charts is kept and shown as not checked, as before.
    await service.upload(content=pptx(), **upload)
    assert repo.create.await_args.kwargs["status"] == "unchecked"


_ENTITY = '<!DOCTYPE t [<!ENTITY a "aaaa">]>'


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "cp037"])
def test_a_deck_that_declares_entities_is_refused(encoding):
    """Neither an uploaded template nor a stored deck expands entities."""

    def declares_entities(part):
        output = io.BytesIO()
        with (
            zipfile.ZipFile(io.BytesIO(pptx())) as deck,
            zipfile.ZipFile(output, "w") as changed,
        ):
            for name in deck.namelist():
                body = deck.read(name)
                if name == part:
                    root = body.decode().split("?>", 1)[-1]
                    head = f'<?xml version="1.0" encoding="{encoding}"?>'
                    # An encoding named in the declaration applies after it.
                    body = (
                        (head + _ENTITY + root).encode(encoding)
                        if encoding == "utf-16"
                        else head.encode() + (_ENTITY + root).encode(encoding)
                    )
                changed.writestr(name, body)
        return output.getvalue()

    with pytest.raises(BadRequestException):
        validate_presentation(declares_entities("[Content_Types].xml"), template=False)
    with pytest.raises(GeneratedDocumentRejected):
        validate_edit(declares_entities("customXml/eneo.xml"), json.dumps(MODEL))


def test_editor_retains_template_fields_and_notes():
    data = pptx()
    assert validate_edit(data, json.dumps(MODEL)) is None
    changed = deepcopy(MODEL)
    changed["slides"][0]["fields"][1]["table"][1][0] = "55"
    assert validate_edit(data, json.dumps(changed)).slides[0].notes == "Viktigt"


@pytest.mark.parametrize(
    "change", ["template", "layout", "image", "alt", "id", "columns", "slot", "extra"]
)
def test_editor_rejects_structural_edits(change):
    changed = deepcopy(MODEL)
    slide = changed["slides"][0]
    if change == "template":
        changed["template_version"] = "B"
    elif change in ("image", "alt"):
        slide["fields"][2][change] = "other"
    elif change == "columns":
        slide["fields"][1]["table"][1].append("hidden")
    elif change == "slot":
        slide["fields"][0]["slot"] = 1
    else:
        slide[change] = "other"
    with pytest.raises(GeneratedDocumentRejected):
        validate_edit(pptx(), json.dumps(changed))


_DOES_NOT_FIT = [
    {"slide": 1, "slot": 0, "kind": "text_too_long"},
    {"slide": 2, "slot": "notes", "kind": "text_too_long"},
]


@pytest.mark.parametrize(
    ("answer", "reason", "context"),
    [
        # Slots that do not fit are kept as data for the reader's editor.
        (
            httpx.Response(
                422,
                json={
                    "code": "INVALID_PRESENTATION",
                    "message": "Slide 1, slot 0: Text too long",
                    "details": _DOES_NOT_FIT,
                },
            ),
            "presentation_content_too_long",
            {"problems": _DOES_NOT_FIT},
        ),
        # Any other refusal, or one whose details are not slots, is its message alone.
        (
            httpx.Response(422, json={"code": "INVALID_INPUT", "message": "Invalid"}),
            None,
            {},
        ),
        (
            httpx.Response(
                422,
                json={"message": "Invalid", "details": [{"slide": 0, "kind": "other"}]},
            ),
            None,
            {},
        ),
        (httpx.Response(422, text="not json"), None, {}),
        # A runtime that is busy or failing is no fault of the content.
        (httpx.Response(429, text="Busy"), "presentation_rendering_unavailable", {}),
        (
            httpx.Response(503, json={"code": "TIMEOUT", "message": "Deadline"}),
            "presentation_rendering_unavailable",
            {},
        ),
    ],
)
async def test_runtime_refusals_keep_their_reason(monkeypatch, answer, reason, context):
    monkeypatch.setattr(
        presentation_versions, "runtime_connection", lambda: ("http://runtime", "token")
    )
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **_: client(transport=httpx.MockTransport(lambda _: answer)),
    )
    changed = deepcopy(MODEL)
    changed["slides"][0]["notes"] = "Nytt"

    with pytest.raises(GeneratedDocumentRejected) as refusal:
        await render_edit(pptx(), json.dumps(changed))

    assert (refusal.value.reason, refusal.value.context) == (reason, context)


@pytest.mark.asyncio
async def test_manual_versions_only_from_generated_files(monkeypatch):
    deck = SimpleNamespace(
        id=uuid4(),
        mimetype=PPTX_MIME_TYPE,
        name="report.pptx",
        revises_file_id=None,
        created_at=None,
    )
    turn = SimpleNamespace(id=uuid4(), generated_files=[], files=[deck])
    service, repo = AsyncMock(), AsyncMock()
    args = dict(
        conversation=SimpleNamespace(id=uuid4(), questions=[turn]),
        file_id=deck.id,
        content=json.dumps(MODEL),
        user_id=uuid4(),
        file_service=service,
        question_repo=repo,
    )
    with pytest.raises(NotFoundException):
        await save_document_version(**args)
    service.presentation_original.assert_not_called()
    turn.generated_files = [deck]
    service.presentation_original.return_value = pptx()
    assert not (await save_document_version(**args)).created
    service.save_generated_document.assert_not_called()
    monkeypatch.setattr(
        "eneo.conversations.presentation_versions.render_edit",
        AsyncMock(return_value=b"v2"),
    )
    result = await save_document_version(**args)
    assert result.created
    service.save_generated_document.assert_awaited_once_with(
        b"v2", name=deck.name, mimetype=PPTX_MIME_TYPE, revises_file_id=deck.id
    )
    repo.add_generated_file.assert_awaited_once_with(
        question_id=turn.id, file=result.file
    )


def _saved_deck(**facts):
    return SimpleNamespace(
        **{
            "id": uuid4(),
            "mimetype": PPTX_MIME_TYPE,
            "name": "Plan.pptx",
            "revises_file_id": ORIGINAL,
            "user_id": READER,
            "created_at": datetime.now(timezone.utc) - timedelta(minutes=1),
            **facts,
        }
    )


ORIGINAL, READER = uuid4(), uuid4()
_AN_HOUR_AGO = datetime.now(timezone.utc) - timedelta(hours=1)


@pytest.mark.parametrize(
    ("facts", "readers_save", "asked_since", "replaced"),
    [
        ({}, True, False, True),
        # The reader's own edit of this very version is the first of a session.
        ({"revises_file_id": None}, True, False, False),
        ({"user_id": uuid4()}, True, False, False),
        ({"created_at": _AN_HOUR_AGO}, True, False, False),
        # A question may be about the version, or name it.
        ({}, True, True, False),
        # The assistant's revision points at an earlier version too.
        ({}, False, False, False),
    ],
)
async def test_a_save_takes_the_place_of_the_readers_last_one_only(
    monkeypatch, facts, readers_save, asked_since, replaced
):
    deck = _saved_deck(**facts)
    turn = SimpleNamespace(id=uuid4(), generated_files=[deck])
    service, repo = AsyncMock(), AsyncMock()
    repo.session.begin_nested = nullcontext
    order = []
    repo.lock_conversation.side_effect = lambda _: order.append("lock")
    service.save_generated_document.side_effect = lambda *_, **__: (
        order.append("save") or DEFAULT
    )
    repo.is_readers_save.return_value = readers_save
    repo.asked_after.return_value = asked_since
    monkeypatch.setattr(
        "eneo.conversations.presentation_versions.render_edit",
        AsyncMock(return_value=b"next"),
    )

    saved = await save_document_version(
        conversation=SimpleNamespace(id=uuid4(), questions=[turn]),
        file_id=deck.id,
        content=json.dumps(MODEL),
        user_id=READER,
        file_service=service,
        question_repo=repo,
    )

    # A question that comes in meanwhile waits, or has been seen.
    assert order == ["lock", "save"]
    # The save itself is always made from the version on show, which is what
    # refuses it when somebody else has saved meanwhile.
    made = service.save_generated_document
    assert made.await_args.kwargs["revises_file_id"] == deck.id
    if replaced:
        service.link_version.assert_awaited_once_with(
            made.return_value, revises_file_id=ORIGINAL
        )
        assert saved.file is service.link_version.return_value
        repo.remove_generated_file.assert_awaited_once_with(
            question_id=turn.id, file_id=deck.id
        )
        service.delete_file.assert_awaited_once_with(deck.id)
    else:
        assert saved.file is made.return_value
        service.link_version.assert_not_awaited()
        repo.remove_generated_file.assert_not_awaited()
        service.delete_file.assert_not_awaited()
