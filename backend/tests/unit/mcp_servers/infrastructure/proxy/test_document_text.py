"""A Word or PDF document the assistant makes leaves its text as a Markdown
document, whatever becomes of the rendered file."""

import base64
from types import SimpleNamespace
from uuid import uuid4

from eneo.mcp_servers.domain.entities.mcp_server import (
    DOCX_MIME_TYPE,
    MARKDOWN_MIME_TYPE,
    MCPServer,
)
from eneo.mcp_servers.infrastructure.proxy import mcp_proxy_session as proxy_module
from eneo.mcp_servers.infrastructure.proxy.document_text import (
    document_text,
    document_text_filename,
    rendered_format,
)
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession

WORD_CALL = {"title": "Sammanställning", "content": "Text.", "format": "docx"}
WORD_FILE = {
    "type": "file",
    "data": "AAAA",
    "mime_type": DOCX_MIME_TYPE,
    "filename": "Sammanställning.docx",
}


OWN = uuid4()
ATTACHED = uuid4()


def _revised(file_id, filename: str) -> dict[str, str]:
    url = f"https://eneo.example/api/v1/files/{file_id}/original/download/?token=t"
    return {"url": url, "filename": filename}


REVISED_WORD = _revised(OWN, "Kvartalsrapport.docx")
REVISED_MARKDOWN = _revised(OWN, "Kvartalsrapport.md")


def _server(purpose: str = "file_creation") -> MCPServer:
    return MCPServer(
        id=uuid4(),
        tenant_id=uuid4(),
        name="files",
        http_url="http://runtime/mcp/file-creation",
        purpose=purpose,
    )


def _proxy(monkeypatch, server: MCPServer) -> MCPProxySession:
    monkeypatch.setattr(
        proxy_module, "get_settings", lambda: SimpleNamespace(mcp_apps_enabled=False)
    )
    proxy = MCPProxySession([server], identity_headers={})
    proxy.keep_document_text()
    return proxy


def _kept(result: dict) -> list[dict]:
    return [
        block
        for block in result["content"]
        if block.get("type") == "file" and block.get("mime_type") == MARKDOWN_MIME_TYPE
    ]


def test_a_word_or_pdf_document_is_rendered_from_its_text():
    untyped = {"title": "x", "content": "Text."}
    assert rendered_format(WORD_CALL) == "docx"
    assert rendered_format({**WORD_CALL, "format": "pdf"}) == "pdf"
    assert rendered_format({**WORD_CALL, "format": "md"}) is None
    assert rendered_format(untyped) is None
    assert rendered_format({**WORD_CALL, "content": " "}) is None
    # Without a format the provider renders Word into a template, and a
    # revision in the format of the document it changes.
    assert rendered_format({**untyped, "template": {"url": "u"}}) == "docx"
    assert rendered_format({**untyped, "revises": REVISED_WORD}) == "docx"
    assert rendered_format({**untyped, "revises": REVISED_MARKDOWN}) is None


def test_the_text_is_the_document_a_markdown_call_would_deliver():
    assert document_text(WORD_CALL) == "# Sammanställning\n\nText.\n"
    titled = {**WORD_CALL, "content": "# Egen rubrik\n\nText.\n"}
    assert document_text(titled) == "# Egen rubrik\n\nText.\n"


def test_a_placed_image_is_named_by_its_file_handle_or_left_as_its_alt_text():
    handle = "eneo-file:" + "a" * 32
    call = {
        **WORD_CALL,
        "content": "Före.\n![Diagram](image:fig1)\nEfter.\n\n![Saknas](image:fig2)",
        "images": [{"id": "fig1", "url": handle, "caption": 'Antal "per år"'}],
    }
    assert document_text(call) == (
        "# Sammanställning\n\nFöre.\n\n"
        f'![Diagram]({handle} "Antal \\"per år\\"")\n\nEfter.\n\nSaknas\n'
    )


def test_the_markdown_file_takes_the_rendered_file_name_else_the_call_name():
    assert document_text_filename(WORD_CALL, "Rapport v1.2.docx") == "Rapport v1.2.md"
    assert document_text_filename(WORD_CALL, None) == "Sammanställning.md"
    named = {**WORD_CALL, "filename": "a/b"}
    assert document_text_filename(named, None) == "a_b.md"


def test_a_rendered_file_is_joined_by_its_text_ahead_of_it(monkeypatch):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    result = {
        "content": [{"type": "text", "text": "ok"}, WORD_FILE],
        "is_error": False,
    }

    kept = proxy._keeping_document_text(server, "create_document", WORD_CALL, result)

    text, document, rendered, note = kept["content"]
    assert text == {"type": "text", "text": "ok"}
    assert document["filename"] == "Sammanställning.md"
    assert base64.b64decode(document["data"]).decode() == "# Sammanställning\n\nText.\n"
    assert rendered == WORD_FILE
    assert "also kept as Sammanställning.md" in note["text"]


def test_the_text_is_kept_when_no_file_came_and_the_model_is_told(monkeypatch):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    failed = {"content": [{"type": "text", "text": "RENDER_FAILED"}], "is_error": True}

    kept = proxy._keeping_document_text(server, "create_document", WORD_CALL, failed)

    assert kept["is_error"] is True
    assert [block["filename"] for block in _kept(kept)] == ["Sammanställning.md"]
    assert "No Word file is attached" in kept["content"][-1]["text"]


def test_a_revision_of_the_assistants_own_document_adds_its_text_only_on_failure(
    monkeypatch,
):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    proxy.note_conversation_documents([OWN])
    revision = {"title": "Kvartal", "content": "Ny text.", "revises": REVISED_WORD}
    made = {"content": [WORD_FILE], "is_error": False}
    failed = {"content": [{"type": "text", "text": "RENDER_FAILED"}], "is_error": True}

    assert (
        proxy._keeping_document_text(server, "create_document", revision, made) == made
    )
    kept = proxy._keeping_document_text(server, "create_document", revision, failed)

    assert [block["filename"] for block in _kept(kept)] == ["Kvartalsrapport.md"]
    assert "No Word file is attached" in kept["content"][-1]["text"]


def test_a_document_written_over_an_attached_file_keeps_its_text(monkeypatch):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    proxy.note_conversation_documents([OWN])
    call = {**WORD_CALL, "revises": _revised(ATTACHED, "Underlag.docx")}
    made = {"content": [WORD_FILE], "is_error": False}

    kept = proxy._keeping_document_text(server, "create_document", call, made)

    assert [block["filename"] for block in _kept(kept)] == ["Sammanställning.md"]


def test_a_repeated_call_keeps_the_same_text_once(monkeypatch):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    failed = {"content": [{"type": "text", "text": "RENDER_FAILED"}], "is_error": True}
    proxy._keeping_document_text(server, "create_document", WORD_CALL, failed)

    again = proxy._keeping_document_text(server, "create_document", WORD_CALL, failed)

    assert _kept(again) == []
    assert "kept as Sammanställning.md" in again["content"][-1]["text"]


def test_other_calls_and_sessions_that_do_not_keep_text_change_nothing(monkeypatch):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    result = {"content": [WORD_FILE], "is_error": False}
    markdown = {**WORD_CALL, "format": "md"}
    assert (
        proxy._keeping_document_text(server, "create_document", markdown, result)
        == result
    )
    assert (
        proxy._keeping_document_text(server, "fill_template", WORD_CALL, result)
        == result
    )
    general = _server(purpose="general")
    assert (
        proxy._keeping_document_text(general, "create_document", WORD_CALL, result)
        == result
    )
    exporting = MCPProxySession([server], identity_headers={})
    assert (
        exporting._keeping_document_text(server, "create_document", WORD_CALL, result)
        == result
    )
