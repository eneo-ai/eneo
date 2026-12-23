"""The proxy hands the document template from the organisation's library to the
file-creation provider's create_document wherever a Word or PDF file is
rendered. A Word file attached in the conversation does not take its place."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from eneo.document_templates.domain import BUILTIN_REFERENCE, DocumentTemplateReference
from eneo.mcp_servers.domain.entities.mcp_server import (
    PPTX_MIME_TYPE,
    MCPServer,
    MCPServerTool,
)
from eneo.mcp_servers.infrastructure.proxy import mcp_proxy_session as proxy_module
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession

REFERENCE = DocumentTemplateReference(
    name="Rapportmall",
    source="tenant",
    template_id=uuid4(),
    url="https://eneo.example/api/v1/document-templates/x/original/download/?token=t",
    filename="rapportmall.docx",
)
WITH_TEMPLATE = {
    "type": "object",
    "properties": {"content": {"type": "string"}, "template": {"type": "object"}},
}


def _server(
    purpose: str = "file_creation", schema: dict | None = WITH_TEMPLATE
) -> MCPServer:
    server = MCPServer(
        id=uuid4(),
        tenant_id=uuid4(),
        name="files",
        http_url="http://runtime/mcp/file-creation",
        purpose=purpose,
    )
    server.tools = [
        MCPServerTool(
            id=uuid4(),
            mcp_server_id=server.id,
            name="create_document",
            description="Create a document",
            input_schema=schema,
        )
    ]
    return server


def _proxy(monkeypatch, server: MCPServer) -> MCPProxySession:
    monkeypatch.setattr(
        proxy_module, "get_settings", lambda: SimpleNamespace(mcp_apps_enabled=False)
    )
    return MCPProxySession([server], identity_headers={})


ATTACHED = uuid4()
OWN = uuid4()


def _link(file_id) -> str:
    return f"https://eneo.example/api/v1/files/{file_id}/original/download/?token=t"


def _file(file_id, filename: str) -> dict[str, str]:
    return {"url": _link(file_id), "filename": filename}


@pytest.mark.parametrize(
    "arguments,rendered_as",
    [
        ({"content": "x", "format": "docx"}, "docx"),
        ({"content": "x", "format": "pdf"}, "pdf"),
        ({"content": "x"}, None),
        ({"content": "x", "format": "md"}, None),
        # A Markdown document made into a Word file takes the template too.
        (
            {"content": "x", "format": "docx", "revises": _file(OWN, "a.md")},
            "docx",
        ),
        # A revised PDF stays a PDF, in the template.
        ({"content": "x", "revises": _file(OWN, "a.pdf")}, "pdf"),
        ({"content": "x", "revises": _file(OWN, "a.md")}, None),
        # A Word file the assistant made keeps the layout it was made with.
        ({"content": "x", "revises": _file(OWN, "a.docx")}, None),
    ],
)
def test_word_and_pdf_renders_take_the_template_from_the_library(
    monkeypatch, arguments, rendered_as
):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    proxy.set_document_template(REFERENCE)
    proxy.note_conversation_documents([OWN])
    result, notice = proxy._with_document_template(
        server, "create_document", dict(arguments)
    )
    assert notice is None
    if rendered_as:
        assert result == {
            **arguments,
            "template": REFERENCE.argument,
            "format": rendered_as,
        }
    else:
        assert result == arguments


@pytest.mark.parametrize(
    "arguments,says",
    [
        (
            {"content": "x", "template": _file(ATTACHED, "Mall.docx")},
            "not in the attached Word file",
        ),
        (
            {
                "content": "x",
                "format": "pdf",
                "template": _file(ATTACHED, "Mall.docx"),
            },
            "not in the attached Word file",
        ),
        (
            {"content": "x", "revises": _file(ATTACHED, "Underlag.docx")},
            "layout of an attached Word file is not carried over",
        ),
    ],
)
def test_a_word_file_attached_in_the_conversation_does_not_replace_the_template(
    monkeypatch, arguments, says
):
    server = _server()
    proxy = _proxy(monkeypatch, server)
    proxy.set_document_template(REFERENCE)
    proxy.note_conversation_documents([OWN])
    result, notice = proxy._with_document_template(
        server, "create_document", dict(arguments)
    )
    assert result == {
        **arguments,
        "template": REFERENCE.argument,
        "format": arguments.get("format", "docx"),
    }
    assert notice is not None and says in notice


def test_a_template_attached_to_the_assistant_itself_is_used(monkeypatch):
    arguments = {
        "content": "x",
        "format": "docx",
        "template": _file(ATTACHED, "Mall.docx"),
    }
    server = _server()
    proxy = _proxy(monkeypatch, server)
    proxy.set_document_template(REFERENCE)
    proxy.note_assistant_attachments([ATTACHED])
    assert proxy._with_document_template(server, "create_document", arguments) == (
        arguments,
        None,
    )


def test_an_attached_template_is_used_where_the_library_has_none(monkeypatch):
    arguments = {"content": "x", "template": _file(ATTACHED, "Mall.docx")}
    server = _server()
    proxy = _proxy(monkeypatch, server)
    proxy.set_document_template(BUILTIN_REFERENCE)
    assert proxy._with_document_template(server, "create_document", arguments) == (
        arguments,
        None,
    )


def test_other_tools_servers_schemas_and_the_builtin_template_change_nothing(
    monkeypatch,
):
    arguments = {"content": "x", "format": "docx"}
    unchanged = (arguments, None)
    server = _server()
    proxy = _proxy(monkeypatch, server)
    assert (
        proxy._with_document_template(server, "create_document", arguments) == unchanged
    )
    proxy.set_document_template(BUILTIN_REFERENCE)
    assert (
        proxy._with_document_template(server, "create_document", arguments) == unchanged
    )
    proxy.set_document_template(REFERENCE)
    assert (
        proxy._with_document_template(server, "fill_template", arguments) == unchanged
    )
    general = _server(purpose="general")
    assert (
        proxy._with_document_template(general, "create_document", arguments)
        == unchanged
    )
    without = _server(schema={"type": "object", "properties": {"content": {}}})
    assert (
        proxy._with_document_template(without, "create_document", arguments)
        == unchanged
    )


@pytest.mark.parametrize(
    "tool", ["inspect_presentation_template", "create_presentation"]
)
def test_powerpoint_uses_its_own_template_with_word_precedence(monkeypatch, tool):
    from dataclasses import replace

    server = _server()
    server.tools[0].name = tool
    proxy = _proxy(monkeypatch, server)
    presentation = replace(REFERENCE, filename="brand.potx", template_id=uuid4())
    proxy.set_document_template(replace(REFERENCE, presentation=presentation))
    assert proxy._with_document_template(server, tool, {}) == (
        {"template": presentation.argument},
        None,
    )
    named = {"template": _file(ATTACHED, "local.pptx")}
    assert (
        proxy._with_document_template(server, tool, named)[0]["template"]
        == presentation.argument
    )
    proxy.note_assistant_attachments([ATTACHED])
    assert proxy._with_document_template(server, tool, named) == (named, None)
    revision = {"revises": _file(OWN, "old.pptx")}
    assert proxy._with_document_template(server, tool, revision) == (revision, None)


async def test_only_eneos_own_presentation_tool_is_held_to_eneos_presentations(
    monkeypatch,
):
    """Another server may have a tool of the same name, whose ``revises`` is an
    id of its own and whose files revise nothing in this conversation."""

    async def call(purpose: str, revises: object):
        server = _server(purpose)
        server.tools[0].name = "create_presentation"
        proxy = _proxy(monkeypatch, server)
        proxy.note_conversation_documents([OWN])
        proxy.allow_file_references({OWN: _link(OWN)})
        deck = {"type": "file", "mime_type": PPTX_MIME_TYPE, "data": "UEs="}
        client = SimpleNamespace(
            call_tool=AsyncMock(return_value={"content": [deck], "is_error": False})
        )
        proxy._clients[server.id] = client
        result = await proxy.call_tool(
            "files__create_presentation", {"revises": revises}
        )
        return client.call_tool, result

    sent, result = await call("general", "deck-17")
    sent.assert_awaited_once_with("create_presentation", {"revises": "deck-17"})
    assert "revises_file_id" not in result["content"][0]

    sent, result = await call("file_creation", "deck-17")
    sent.assert_not_awaited()
    assert result["is_error"] is True

    sent, result = await call("file_creation", _file(OWN, "Plan.pptx"))
    sent.assert_awaited_once()
    assert result["content"][0]["revises_file_id"] == OWN
