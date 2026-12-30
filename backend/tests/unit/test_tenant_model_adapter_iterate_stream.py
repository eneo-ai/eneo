from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import anyio
import httpx
import pytest
from litellm import AuthenticationError
from litellm.exceptions import ContextWindowExceededError, Timeout

from eneo.ai_models.completion_models.completion_model import (
    GeneratedFile,
    ResponseType,
)
from eneo.audit.domain.action_types import ActionType
from eneo.completion_models.infrastructure.adapters import tenant_model_adapter
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    MCP_IMAGE_PLACEHOLDER_TEMPLATE,
    TOOL_RESULT_BUDGET_NOTICE,
    PreparedModelStream,
    TenantModelAdapter,
    _build_tool_result_with_references,
    _GeneratedFileChunks,
    _ToolResultBudget,
)
from eneo.files.model_file_references import file_handle
from eneo.main import stream_lifecycle
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    APIKeyNotConfiguredException,
    OpenAIException,
    ProviderRejectedRequestException,
    UnauthorizedException,
)
from eneo.mcp_apps.domain.mcp_app_view import McpAppViewInfo
from eneo.mcp_servers.domain.entities.mcp_server import MCPServer, MCPServerTool
from eneo.mcp_servers.infrastructure.proxy import mcp_proxy_session
from eneo.mcp_servers.infrastructure.tool_approval import (
    ToolApprovalDecision,
    ToolApprovalWaitResult,
)
from eneo.model_providers.infrastructure.litellm_transport import (
    PROVIDER_REJECTED_REQUEST,
    PROVIDER_UNREACHABLE,
)
from eneo.widgets.application import widget_ask_service
from eneo.widgets.domain.widget import Widget, WidgetPrivacy
from tests.log_capture import CHAIN, SENTINEL, chained_error, emitted, logged_errors


class _AsyncChunkStream:
    def __init__(self, chunks, eneo_context=None):
        self._chunks = list(chunks)
        if eneo_context is not None:
            self._eneo_context = eneo_context

    def __aiter__(self):
        self._iter = iter(self._chunks)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


def _tool_call_chunk(
    *,
    tool_call_id: str = "call_1",
    tool_name: str = "server__tool",
    arguments: str = '{"q":"x"}',
):
    delta = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                index=0,
                id=tool_call_id,
                function=SimpleNamespace(name=tool_name, arguments=arguments),
            )
        ],
    )
    choice = SimpleNamespace(delta=delta, finish_reason="tool_calls")
    return SimpleNamespace(choices=[choice])


def _tool_call_delta_chunk(
    *,
    index: int = 0,
    tool_call_id: str | None = None,
    tool_name: str | None = None,
    arguments: str | None = None,
    finish_reason: str | None = None,
):
    delta = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                index=index,
                id=tool_call_id,
                function=SimpleNamespace(name=tool_name, arguments=arguments),
            )
        ],
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice])


def _text_chunk(text: str, finish_reason: str | None = None):
    delta = SimpleNamespace(content=text, tool_calls=None)
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice])


def _reasoning_chunk(reasoning: str):
    delta = SimpleNamespace(content=None, reasoning_content=reasoning, tool_calls=None)
    choice = SimpleNamespace(delta=delta, finish_reason=None)
    return SimpleNamespace(choices=[choice])


def _response(
    *, content=None, reasoning_content=None, tool_calls=None, finish_reason="stop"
):
    message = SimpleNamespace(
        content=content,
        reasoning_content=reasoning_content,
        tool_calls=tool_calls,
    )
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=None)


def _response_tool_call(tool_call_id: str, arguments: str, name: str = "server__tool"):
    return SimpleNamespace(
        id=tool_call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class _FakeMCPProxy:
    tool_context_without_uploads = True

    def model_result_text(self, text):
        return text

    def __init__(self):
        self.calls = []
        self.refreshed = []

    def get_allowed_tool_names(self):
        return {"server__tool"}

    def get_tool_info(self, prefixed_tool_name: str):
        return ("Server", "tool", "Tool title")

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False

    def is_bundled_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False

    def get_tool_purpose(self, prefixed_tool_name: str) -> str | None:
        del prefixed_tool_name
        return None

    async def call_tools_parallel(self, proxy_calls):
        self.calls.append(proxy_calls)
        return [
            {"content": [{"type": "text", "text": "tool-ok"}], "is_error": False}
            for _ in proxy_calls
        ]

    async def refresh_tools(self, touched_tool_names: list[str] | None = None) -> bool:
        # A static tool set: re-listing after a round never changes it.
        self.refreshed.append(touched_tool_names)
        return False


class _ProgressiveMCPProxy(_FakeMCPProxy):
    """A progressive-discovery server: calling its loader activates a tool."""

    def __init__(self):
        super().__init__()
        self.tools = {"server__load_tools"}

    def get_allowed_tool_names(self):
        return set(self.tools)

    def get_tools_for_llm(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": name,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name in sorted(self.tools)
        ]

    async def refresh_tools(self, touched_tool_names: list[str] | None = None) -> bool:
        self.refreshed.append(touched_tool_names)
        if "server__load_tools" not in (touched_tool_names or []):
            return False
        before = set(self.tools)
        self.tools.add("server__search")
        return self.tools != before


class _ResourceMCPProxy(_FakeMCPProxy):
    async def call_tools_parallel(self, proxy_calls):
        self.calls.append(proxy_calls)
        call_number = len(self.calls)
        return [
            {
                "content": [
                    {
                        "type": "resource",
                        "uri": "https://example.test/shared",
                        "mime_type": "text/plain",
                        "text": f"resource round {call_number}",
                        "meta": {},
                    }
                ],
                "is_error": False,
            }
            for _ in proxy_calls
        ]


class _InternalMCPProxy(_FakeMCPProxy):
    def get_allowed_tool_names(self):
        return {"knowledge__search_knowledge"}

    def get_tool_info(self, prefixed_tool_name: str):
        return ("knowledge", "search_knowledge", "Search knowledge")

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        return prefixed_tool_name == "knowledge__search_knowledge"

    def is_bundled_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False


class _ExternalServerNamedKnowledgeProxy(_InternalMCPProxy):
    """An admin-registered server whose name collides with the internal one."""

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False

    def is_bundled_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False


class _MixedMCPProxy(_FakeMCPProxy):
    def get_allowed_tool_names(self):
        return {"knowledge__search_knowledge", "server__tool"}

    def get_tool_info(self, prefixed_tool_name: str):
        if prefixed_tool_name == "knowledge__search_knowledge":
            return ("knowledge", "search_knowledge", "Search knowledge")
        return ("Server", "tool", "Tool title")

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        return prefixed_tool_name == "knowledge__search_knowledge"

    def is_bundled_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False


def _make_adapter() -> TenantModelAdapter:
    adapter = object.__new__(TenantModelAdapter)
    adapter.litellm_model = "openai/test-model"
    adapter.provider_type = "openai"
    adapter.model = SimpleNamespace(name="test-model", token_limit=8000)
    return adapter


def test_build_tool_result_with_references_uses_self_describing_resource_blocks():
    llm_text, display_text, refs, _ = _build_tool_result_with_references(
        content_list=[
            {"type": "text", "text": "Tool summary.\n"},
            {
                "type": "resource",
                "uri": "https://example.test/docs/alpha",
                "mime_type": "text/markdown",
                "text": "**Alpha document** — Intro\n\nResource body",
                "meta": {
                    "title": "Alpha document",
                    "pageRange": "3-4",
                    "customKey": {"nested": True},
                },
            },
        ],
        tool_call_id="call_1",
        mcp_tool_name="server__tool",
        existing_prefixes=set(),
    )

    # Resource fields (uri/mime/content/meta) are persisted for the UI channel.
    assert len(refs) == 1
    source_id = str(refs[0].id)[:8]
    assert refs[0].uri == "https://example.test/docs/alpha"
    assert refs[0].mime_type == "text/markdown"
    assert refs[0].content == "**Alpha document** — Intro\n\nResource body"
    assert refs[0].meta["customKey"] == {"nested": True}

    # display_text mirrors a vanilla client: upstream text + the resource's own
    # text, no source_id markers.
    assert (
        display_text == "Tool summary.\n\n**Alpha document** — Intro\n\nResource body"
    )

    # Model channel: each resource is a self-describing, triple-quoted block whose
    # attribution rides in the server text; Eneo prepends only the source_id.
    assert (
        f'"""source_id: {source_id}\n**Alpha document** — Intro\n\nResource body"""'
        in llm_text
    )
    assert "Tool summary." in llm_text
    assert '<inref id="<source_id>"/>' in llm_text
    assert "after the punctuation ending its complete sourced sentence" in llm_text
    assert "If a list item or table cell has no sentence" in llm_text
    assert "Never put it after a heading, bold label" in llm_text
    assert (
        'Example: **Smakprofil:** Brasilianskt kaffe är fylligt och milt. <inref id="<source_id>"/>'
        in llm_text
    )

    # No standalone JSON index, and _meta is not forwarded to the model.
    assert "MCP referenced resources:" not in llm_text
    assert '"metadata"' not in llm_text
    assert '"uri"' not in llm_text
    assert "pageRange" not in llm_text
    assert "customKey" not in llm_text


def test_build_tool_result_with_references_skips_unciteable_resources():
    llm_text, display_text, refs, _ = _build_tool_result_with_references(
        content_list=[
            {"type": "text", "text": "Tool summary."},
            {
                "type": "resource",
                "text": "No URI",
                "meta": {"title": "Cannot cite"},
            },
        ],
        tool_call_id="call_1",
        mcp_tool_name="server__tool",
        existing_prefixes=set(),
    )

    assert display_text == "Tool summary."
    assert llm_text == "Tool summary."
    assert refs == []


def test_build_tool_result_with_references_turns_image_blocks_into_generated_images():
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    encoded = base64.b64encode(png_bytes).decode("ascii")
    llm_text, display_text, refs, images = _build_tool_result_with_references(
        content_list=[
            {"type": "text", "text": "Here is your picture."},
            {"type": "image", "data": encoded, "mime_type": "image/png"},
        ],
        tool_call_id="call_img",
        mcp_tool_name="images__generate",
        existing_prefixes=set(),
    )

    assert refs == []
    assert len(images) == 1
    assert images[0].data == png_bytes
    assert images[0].mime_type == "image/png"
    assert images[0].tool_call_id == "call_img"
    assert images[0].mcp_tool_name == "images__generate"

    # The model and the persisted result text see a placeholder, never base64.
    expected = "Here is your picture." + MCP_IMAGE_PLACEHOLDER_TEMPLATE.format(
        index=1, mime_type="image/png"
    )
    assert llm_text == expected
    assert display_text == expected
    assert encoded not in llm_text


def test_build_tool_result_with_references_turns_file_blocks_into_generated_files():
    pdf = b"%PDF-1.7 report"
    encoded = base64.b64encode(pdf).decode("ascii")
    llm_text, _, refs, files = _build_tool_result_with_references(
        content_list=[
            {"type": "text", "text": "Done."},
            {
                "type": "image",
                "data": base64.b64encode(b"png").decode(),
                "mime_type": "image/png",
            },
            {
                "type": "file",
                "data": encoded,
                "mime_type": "application/pdf",
                "filename": "report.pdf",
            },
        ],
        tool_call_id="call_doc",
        mcp_tool_name="documents__create_document",
        existing_prefixes=set(),
    )

    assert refs == []
    assert [(f.filename, f.mime_type) for f in files] == [
        (None, "image/png"),
        ("report.pdf", "application/pdf"),
    ]
    assert files[1].data == pdf
    # Images and files are numbered separately; bytes never reach the model.
    assert "[Image 1 (image/png)" in llm_text
    assert "[File 1 (report.pdf) was created" in llm_text
    assert encoded not in llm_text


def test_saved_files_give_the_model_same_turn_handles_without_credentials():
    csv = GeneratedFile(data=b"a\n1\n", mime_type="text/csv", filename="result.csv")
    png = GeneratedFile(data=b"png", mime_type="image/png")
    unsaved = GeneratedFile(data=b"x", mime_type="text/csv", filename="late.csv")
    generated = _GeneratedFileChunks([csv, png, unsaved])
    # The ask path saves each file and the service sets its reference URL.
    generated.chunks[0].reference_url = "https://x/csv"
    generated.chunks[1].reference_url = "https://x/png"
    first, second = uuid4(), uuid4()
    generated.chunks[0].generated_file = SimpleNamespace(id=first)
    generated.chunks[1].generated_file = SimpleNamespace(id=second)

    text = generated.append_references("[File 1 (result.csv) was created]")

    assert text == (
        "[File 1 (result.csv) was created]\n"
        f"File reference for File 1: {file_handle(first)}\n"
        f"File reference for Image 1: {file_handle(second)}"
    )


def test_build_tool_result_with_references_skips_undecodable_image_blocks():
    llm_text, display_text, refs, images = _build_tool_result_with_references(
        content_list=[
            {"type": "image", "data": "not base64!!", "mime_type": "image/png"},
            {"type": "image", "data": "", "mime_type": "image/png"},
        ],
        tool_call_id="call_img",
        mcp_tool_name="images__generate",
        existing_prefixes=set(),
    )

    assert images == []
    assert refs == []
    assert llm_text == ""
    assert display_text == ""


def _make_completion_adapter() -> TenantModelAdapter:
    adapter = _make_adapter()
    adapter._prepare_kwargs = Mock(return_value={})
    adapter._create_messages_from_context = Mock(
        return_value=[{"role": "user", "content": "hello"}]
    )
    adapter._build_tools_from_context = Mock(return_value=[])
    adapter._merge_mcp_tools = Mock(return_value=[])
    adapter._get_dropped_params = Mock(return_value=set())
    adapter._get_effective_params = Mock(return_value={})
    return adapter


async def _collect(adapter: TenantModelAdapter, stream, *, save_files=False, **kwargs):
    eneo_context = getattr(stream, "_eneo_context", None)
    if eneo_context is not None:
        stream = PreparedModelStream(
            stream=stream,
            messages=eneo_context["messages"],
            kwargs=eneo_context["kwargs"],
            mcp_proxy=eneo_context["mcp_proxy"],
            has_tools=eneo_context["has_tools"],
        )
    output = []
    async for chunk in adapter.iterate_stream(
        stream=stream,
        context=None,
        model_kwargs={},
        **kwargs,
    ):
        if save_files and chunk.response_type == ResponseType.FILES:
            # The consumer acknowledges a saved file before the stream resumes.
            chunk.generated_file = SimpleNamespace(id=uuid4())
        output.append(chunk)
    return output


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["stop", "length", "content_filter", None])
async def test_last_provider_finish_reason_survives_a_usage_only_chunk(reason):
    final_usage = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(prompt_tokens=30, completion_tokens=7, total_tokens=37),
    )
    stream = _AsyncChunkStream(
        [_text_chunk("Only if", finish_reason=reason), final_usage]
    )
    chunks = await _collect(_make_completion_adapter(), stream)
    assert chunks[-1].stop
    assert chunks[-1].finish_reason == (reason or "unknown")
    assert chunks[-1].usage.completion_tokens == 7


async def _refused_stream(*, started: bool):
    if started:
        yield _text_chunk("Avgiften ")
    raise PROVIDER_REJECTED_REQUEST.to_exception()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asked_again", "reason", "known"),
    [
        (PROVIDER_REJECTED_REQUEST.to_exception(), "provider_rejected_request", True),
        (httpx.ConnectError("refused"), "provider_unreachable", False),
        (
            PreparedModelStream(
                _refused_stream(started=False), [], {}, None, has_tools=False
            ),
            "provider_rejected_request",
            True,
        ),
        (
            PreparedModelStream(
                _refused_stream(started=True), [], {}, None, has_tools=False
            ),
            "provider_rejected_request",
            False,
        ),
    ],
    ids=[
        "refused for good",
        "then unreachable",
        "refused on first read",
        "then refused midway",
    ],
)
async def test_a_question_that_was_blocked_tells_what_it_used_when_that_is_known(
    asked_again, reason, known
):
    usage = SimpleNamespace(prompt_tokens=30, completion_tokens=0, total_tokens=30)
    blocked = _AsyncChunkStream(
        [
            _text_chunk("", finish_reason="content_filter"),
            SimpleNamespace(choices=[], usage=usage),
        ]
    )

    *_, error = await _collect(
        _make_completion_adapter(),
        blocked,
        ask_again=AsyncMock(
            side_effect=[asked_again, PROVIDER_REJECTED_REQUEST.to_exception()]
        ),
    )

    assert (error.response_type, error.error_reason) == (ResponseType.ERROR, reason)
    assert error.finish_reason == ("content_filter" if known else None)
    assert (error.usage and error.usage.prompt_tokens) == (30 if known else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "phase"),
    [
        ("get_response", "completion"),
        ("prepare_streaming", "stream_preparation"),
    ],
)
async def test_provider_connectivity_failure_returns_unreachable_error(
    method_name: str,
    phase: str,
):
    adapter = _make_completion_adapter()
    span = Mock()
    span.is_recording.return_value = True

    with (
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(
                side_effect=httpx.ConnectError("Temporary failure in name resolution")
            ),
        ),
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.trace.get_current_span",
            return_value=span,
        ),
    ):
        with pytest.raises(OpenAIException) as exc_info:
            if method_name == "get_response":
                await adapter.get_response(context=SimpleNamespace(), model_kwargs={})
            else:
                await adapter.prepare_streaming(
                    context=SimpleNamespace(), model_kwargs={}
                )

    exc = exc_info.value
    assert str(exc) == PROVIDER_UNREACHABLE.message
    assert exc.code == "provider_unreachable"
    assert exc.details == {"reason": "provider_unreachable", "retryable": True}
    span.set_attribute.assert_any_call("gen_ai.operation.name", "chat")
    span.set_attribute.assert_any_call("gen_ai.provider.name", "openai")
    span.set_attribute.assert_any_call("gen_ai.request.model", "test-model")
    span.set_attribute.assert_any_call(
        "gen_ai.request.stream", method_name == "prepare_streaming"
    )
    span.set_attribute.assert_any_call("error.type", "provider_unreachable")
    span.set_attribute.assert_any_call("eneo.ai.provider_unavailable", True)
    span.set_attribute.assert_any_call("eneo.ai.operation", phase)
    span.record_exception.assert_called_once()


def _unreachable_error() -> RuntimeError:
    """A provider that cannot be reached, its errors quoting `SENTINEL`."""
    try:
        try:
            raise httpx.ConnectError(f"cannot reach {SENTINEL}")
        except httpx.ConnectError as cause:
            raise RuntimeError(f"failed on {SENTINEL}") from cause
    except RuntimeError as error:
        return error


class _FailingStream:
    def __aiter__(self) -> "_FailingStream":
        return self

    async def __anext__(self) -> object:
        raise chained_error()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ["completion", "provider_unavailable", "stream_preparation", "stream_iteration"],
)
async def test_a_failed_response_logs_the_kind_of_error_not_its_text(path: str):
    """A provider's error can echo the prompt it was sent. Mutant: one of the
    failure paths logs it with its message or a traceback that ends in it."""
    adapter = _make_completion_adapter()
    error = _unreachable_error() if path == "provider_unavailable" else chained_error()

    with (
        emitted(tenant_model_adapter.logger) as records,
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(side_effect=error),
        ),
        suppress(Exception),
    ):
        if path == "stream_preparation":
            await adapter.prepare_streaming(context=SimpleNamespace(), model_kwargs={})
        elif path == "stream_iteration":
            await _collect(adapter, _FailingStream())
        else:
            await adapter.get_response(context=SimpleNamespace(), model_kwargs={})

    chain = "RuntimeError <- ConnectError" if path == "provider_unavailable" else CHAIN
    assert logged_errors(records, chain), [record.getMessage() for record in records]


@pytest.mark.asyncio
async def test_wrapped_provider_failure_returns_unreachable_error():
    adapter = _make_completion_adapter()
    outer_error = RuntimeError("upstream call failed")
    outer_error.__cause__ = httpx.ConnectError("Temporary failure in name resolution")

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=outer_error),
    ):
        with pytest.raises(OpenAIException) as exc_info:
            await adapter.get_response(context=SimpleNamespace(), model_kwargs={})

    exc = exc_info.value
    assert str(exc) == PROVIDER_UNREACHABLE.message
    assert exc.code == "provider_unreachable"
    assert exc.details == {"reason": "provider_unreachable", "retryable": True}


@pytest.mark.asyncio
async def test_text_only_provider_failure_returns_unreachable_error():
    adapter = _make_completion_adapter()

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=RuntimeError("Connection refused by upstream")),
    ):
        with pytest.raises(OpenAIException) as exc_info:
            await adapter.get_response(context=SimpleNamespace(), model_kwargs={})

    exc = exc_info.value
    assert str(exc) == PROVIDER_UNREACHABLE.message
    assert exc.code == "provider_unreachable"
    assert exc.details == {"reason": "provider_unreachable", "retryable": True}


@pytest.mark.asyncio
async def test_unknown_stream_preparation_error_remains_unexpected():
    adapter = _make_completion_adapter()

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=RuntimeError("boom")),
    ):
        with pytest.raises(OpenAIException) as exc_info:
            await adapter.prepare_streaming(context=SimpleNamespace(), model_kwargs={})

    assert str(exc_info.value) == (
        "The AI provider could not process the request. Please try again later."
    )
    assert exc_info.value.code == "provider_error"


@pytest.mark.asyncio
@pytest.mark.parametrize("method_name", ["get_response", "prepare_streaming"])
async def test_a_turn_that_may_not_go_on_is_not_blamed_on_the_provider(
    monkeypatch: pytest.MonkeyPatch, method_name: str
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget

    # A turn with specialists checks this again before each of its requests.
    changed = UnauthorizedException("Access or assistant configuration changed.")
    monkeypatch.setattr(
        "eneo.assistants.delegation.authorize_current_execution",
        AsyncMock(side_effect=changed),
    )
    provider = AsyncMock()
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )

    with (
        emitted(tenant_model_adapter.logger) as records,
        ExecutionBudget().bind(),
        pytest.raises(UnauthorizedException) as raised,
    ):
        await getattr(_make_completion_adapter(), method_name)(
            context=SimpleNamespace(), model_kwargs={}
        )

    assert raised.value is changed
    provider.assert_not_awaited()
    assert [r.getMessage() for r in records if r.levelno >= logging.WARNING] == []


@pytest.mark.asyncio
async def test_generic_timeout_word_remains_unexpected():
    adapter = _make_completion_adapter()

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=RuntimeError("provider timeout budget exceeded")),
    ):
        with pytest.raises(OpenAIException) as exc_info:
            await adapter.prepare_streaming(context=SimpleNamespace(), model_kwargs={})

    assert str(exc_info.value) == (
        "The AI provider could not process the request. Please try again later."
    )
    assert exc_info.value.code == "provider_error"


@pytest.mark.asyncio
async def test_prepare_streaming_returns_explicit_context_wrapper():
    adapter = _make_completion_adapter()
    raw_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(return_value=raw_stream),
    ):
        prepared = await adapter.prepare_streaming(
            context=SimpleNamespace(),
            model_kwargs={},
        )

    assert isinstance(prepared, PreparedModelStream)
    assert prepared.stream is raw_stream
    assert prepared.messages == [{"role": "user", "content": "hello"}]
    assert not hasattr(raw_stream, "_eneo_context")


@pytest.mark.asyncio
@pytest.mark.parametrize("upload_free", [False, True])
async def test_non_streaming_supports_multiple_tool_rounds(upload_free):
    adapter = _make_completion_adapter()
    mcp_proxy = _ResourceMCPProxy()
    mcp_proxy.tool_context_without_uploads = upload_free
    responses = [
        _response(
            tool_calls=[_response_tool_call("call_1", '{"q":"first"}')],
            finish_reason="tool_calls",
        ),
        _response(
            tool_calls=[_response_tool_call("call_2", '{"q":"second"}')],
            finish_reason="tool_calls",
        ),
        _response(content="final answer"),
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ) as completion_call:
        completion = await adapter.get_response(
            context=SimpleNamespace(),
            model_kwargs={},
            mcp_proxy=mcp_proxy,
        )

    assert completion.text == "final answer"
    assert completion.stop is True
    assert completion_call.await_count == 3
    assert mcp_proxy.calls == [
        [("server__tool", {"q": "first"})],
        [("server__tool", {"q": "second"})],
    ]
    assert completion.mcp_tool_references is not None
    assert len(completion.mcp_tool_references) == 2
    assert {ref.tool_call_id for ref in completion.mcp_tool_references} == {
        "call_1",
        "call_2",
    }
    for step, source in zip(
        completion.tool_calls_metadata, completion.mcp_tool_references, strict=True
    ):
        assert step.upload_free_reference_ids == ((source.id,) if upload_free else None)
    assert {ref.uri for ref in completion.mcp_tool_references} == {
        "https://example.test/shared"
    }


class _ImageMCPProxy(_FakeMCPProxy):
    async def call_tools_parallel(self, proxy_calls):
        image = {"type": "image", "data": "iVBORw0KGgo=", "mime_type": "image/png"}
        return [{"content": [image], "is_error": False} for _ in proxy_calls]


def _blocked_after_a_tool(before: str | None = None) -> list[SimpleNamespace]:
    return [
        _response(content=before, tool_calls=[_response_tool_call("call_1", "{}")]),
        _response(finish_reason="content_filter"),
    ]


@pytest.mark.parametrize(
    "responses",
    [
        _blocked_after_a_tool(),
        [_response(reasoning_content="Hm.", finish_reason="content_filter")],
    ],
    ids=["a tool has run", "the model has only reasoned"],
)
async def test_a_whole_answer_that_is_blocked_with_nothing_in_it_is_refused(
    responses, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = AsyncMock(side_effect=responses)
    monkeypatch.setattr(tenant_model_adapter, "_acompletion_call", send)

    with pytest.raises(ProviderRejectedRequestException) as refusal:
        await _make_completion_adapter().get_response(
            context=SimpleNamespace(), model_kwargs={}, mcp_proxy=_FakeMCPProxy()
        )

    assert refusal.value.code == "provider_rejected_request"
    # The model had begun, so the question is not sent again.
    assert refusal.value.turn_started


@pytest.mark.parametrize(
    ("before", "tools"),
    [("Jag letar.", _FakeMCPProxy), (None, _ImageMCPProxy)],
    ids=["text", "an image"],
)
async def test_a_whole_answer_that_is_blocked_keeps_what_is_in_it(
    before, tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = AsyncMock(side_effect=_blocked_after_a_tool(before))
    monkeypatch.setattr(tenant_model_adapter, "_acompletion_call", send)

    completion = await _make_completion_adapter().get_response(
        context=SimpleNamespace(), model_kwargs={}, mcp_proxy=tools()
    )

    assert completion.text == before
    assert len(completion.generated_images or []) == (tools is _ImageMCPProxy)


async def test_non_streaming_never_logs_the_answer_or_its_reasoning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Retention can remove a conversation; a log line would keep a copy of it."""
    adapter = _make_completion_adapter()
    monkeypatch.setattr(
        tenant_model_adapter, "logger", logging.getLogger("eneo.test.model_adapter")
    )
    caplog.set_level(logging.DEBUG, logger="eneo.test.model_adapter")

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(
            return_value=_response(
                content="private answer", reasoning_content="private reasoning"
            )
        ),
    ):
        completion = await adapter.get_response(
            context=SimpleNamespace(), model_kwargs={}
        )

    assert completion.text == "private answer"
    assert caplog.records
    assert "private answer" not in caplog.text
    assert "private reasoning" not in caplog.text


class _ErrorSecondRoundMCPProxy(_FakeMCPProxy):
    async def call_tools_parallel(self, proxy_calls):
        self.calls.append(proxy_calls)
        is_error = len(self.calls) > 1
        text = "boom" if is_error else "tool-ok"
        return [
            {"content": [{"type": "text", "text": text}], "is_error": is_error}
            for _ in proxy_calls
        ]


async def test_non_streaming_populates_tool_calls_metadata_for_replay():
    adapter = _make_completion_adapter()
    mcp_proxy = _ErrorSecondRoundMCPProxy()
    responses = [
        _response(
            tool_calls=[_response_tool_call("call_1", '{"q":"first"}')],
            finish_reason="tool_calls",
        ),
        _response(
            tool_calls=[_response_tool_call("call_2", '{"q":"second"}')],
            finish_reason="tool_calls",
        ),
        _response(content="final answer"),
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ):
        completion = await adapter.get_response(
            context=SimpleNamespace(),
            model_kwargs={},
            mcp_proxy=mcp_proxy,
        )

    assert completion.tool_calls_metadata is not None
    assert len(completion.tool_calls_metadata) == 2
    succeeded, failed = completion.tool_calls_metadata

    assert succeeded.tool_call_id == "call_1"
    assert succeeded.server_name == "Server"
    assert succeeded.tool_name == "tool"
    assert succeeded.title == "Tool title"
    assert succeeded.mcp_tool_name == "server__tool"
    assert succeeded.arguments == {"q": "first"}
    assert succeeded.approved is True
    assert succeeded.result_status == "succeeded"
    assert succeeded.result == "tool-ok"
    assert succeeded.is_internal is False

    assert failed.tool_call_id == "call_2"
    assert failed.arguments == {"q": "second"}
    assert failed.result_status == "failed"
    assert failed.result == json.dumps({"error": "boom"})


async def test_non_streaming_without_tool_calls_has_no_tool_metadata():
    adapter = _make_completion_adapter()

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(return_value=_response(content="plain answer")),
    ):
        completion = await adapter.get_response(
            context=SimpleNamespace(),
            model_kwargs={},
            mcp_proxy=_FakeMCPProxy(),
        )

    assert completion.text == "plain answer"
    assert completion.tool_calls_metadata is None


def test_tool_result_budget_admits_until_exhausted_then_withholds():
    budget = _ToolResultBudget(token_limit=4, litellm_model="openai/test-model")

    crossing = "one two three four five six seven eight nine ten"
    assert budget.admit(crossing) == crossing
    assert budget.admit("more") == TOOL_RESULT_BUDGET_NOTICE
    assert budget.admit("again") == TOOL_RESULT_BUDGET_NOTICE


@pytest.mark.asyncio
async def test_non_streaming_withholds_tool_results_after_budget_exhaustion():
    adapter = _make_completion_adapter()
    adapter.model.token_limit = 2
    mcp_proxy = _FakeMCPProxy()
    responses = [
        _response(
            tool_calls=[_response_tool_call("call_1", '{"q":"first"}')],
            finish_reason="tool_calls",
        ),
        _response(
            tool_calls=[_response_tool_call("call_2", '{"q":"second"}')],
            finish_reason="tool_calls",
        ),
        _response(content="final answer"),
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ) as completion_call:
        completion = await adapter.get_response(
            context=SimpleNamespace(),
            model_kwargs={},
            mcp_proxy=mcp_proxy,
        )

    assert completion.text == "final answer"
    assert completion_call.await_args is not None
    tool_messages = [
        message
        for message in completion_call.await_args.kwargs["messages"]
        if message["role"] == "tool"
    ]
    assert len(tool_messages) == 2
    assert "tool-ok" in tool_messages[0]["content"]
    assert tool_messages[1]["content"] == TOOL_RESULT_BUDGET_NOTICE


@pytest.mark.asyncio
async def test_iterate_stream_withholds_tool_results_after_budget_exhaustion():
    adapter = _make_adapter()
    adapter.model.token_limit = 2
    mcp_proxy = _FakeMCPProxy()
    messages: list[dict] = []
    follow_ups = [
        _AsyncChunkStream([_tool_call_chunk(tool_call_id="call_2")]),
        _AsyncChunkStream([_text_chunk("done", finish_reason="stop")]),
    ]

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=follow_ups),
    ):
        await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    tool_messages = [message for message in messages if message["role"] == "tool"]
    assert len(tool_messages) == 2
    assert "tool-ok" in tool_messages[0]["content"]
    assert tool_messages[1]["content"] == TOOL_RESULT_BUDGET_NOTICE


def test_models_without_tool_capability_receive_no_tools():
    adapter = _make_adapter()
    adapter.model.supports_tool_calling = False

    assert adapter._merge_mcp_tools([{"type": "function"}], _FakeMCPProxy()) == []


@pytest.mark.asyncio
async def test_mid_stream_provider_failure_yields_unreachable_event():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    span = Mock()
    span.is_recording.return_value = True

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with (
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(side_effect=httpx.ConnectError("Connection refused")),
        ),
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.trace.get_current_span",
            return_value=span,
        ),
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    errors = [c for c in completions if c.response_type == ResponseType.ERROR]
    assert len(errors) == 1
    assert errors[0].error == PROVIDER_UNREACHABLE.message
    assert errors[0].error_code == 503
    assert errors[0].error_reason == "provider_unreachable"
    # What a client that does not stream is answered with.
    cause = errors[0].error_cause
    assert isinstance(cause, OpenAIException)
    assert cause.details == {"reason": "provider_unreachable", "retryable": True}
    span.set_attribute.assert_any_call("gen_ai.request.stream", True)
    span.set_attribute.assert_any_call("error.type", "provider_unreachable")


@pytest.mark.asyncio
async def test_credentials_refused_after_a_tool_ran_are_reported_as_such():
    adapter = _make_adapter()
    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": _FakeMCPProxy(),
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )
    refused = AuthenticationError("Key sk-1 has expired", "openai", "model")

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=refused),
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    (error,) = [c for c in completions if c.response_type == ResponseType.ERROR]
    assert error.error_reason == "provider_error"
    # A client that does not stream is told what the administrator must do, as
    # when the first call is refused.
    assert isinstance(error.error_cause, APIKeyNotConfiguredException)
    assert "sk-1" not in str(error.error_cause)


@pytest.mark.asyncio
async def test_mid_stream_failure_in_eneo_code_is_not_blamed_on_the_provider():
    adapter = _make_adapter()
    span = Mock()
    span.is_recording.return_value = True
    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": _FakeMCPProxy(),
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with (
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(side_effect=ValueError("message list was malformed")),
        ),
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.trace.get_current_span",
            return_value=span,
        ),
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    errors = [c for c in completions if c.response_type == ResponseType.ERROR]
    assert len(errors) == 1
    assert errors[0].error_code == 500
    assert errors[0].error_reason == "stream_error"
    assert errors[0].error_cause is None
    span.record_exception.assert_not_called()


def _tool_call_events(completions):
    return [
        c
        for c in completions
        if c.response_type == ResponseType.TOOL_CALL and c.tool_calls_metadata
    ]


@pytest.mark.asyncio
async def test_iterate_stream_emits_pending_event_before_arguments_complete():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [
            _tool_call_delta_chunk(tool_call_id="call_1", tool_name="server__tool"),
            _tool_call_delta_chunk(arguments='{"q":'),
            _tool_call_delta_chunk(arguments='"x"}', finish_reason="tool_calls"),
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    tool_events = _tool_call_events(completions)
    pending = [
        e for e in tool_events if e.tool_calls_metadata[0].result_status == "pending"
    ]
    assert len(pending) == 1
    meta = pending[0].tool_calls_metadata[0]
    assert meta.tool_call_id == "call_1"
    assert meta.server_name == "Server"
    assert meta.tool_name == "tool"
    assert meta.arguments is None
    assert meta.mcp_tool_name == "server__tool"

    # Pending must precede the approved/executed events for the same call
    statuses = [e.tool_calls_metadata[0].result_status for e in tool_events]
    assert statuses[0] == "pending"
    assert "succeeded" in statuses


async def test_iterate_stream_forwards_the_arguments_of_a_pending_call_in_pieces():
    """A client shows a document while its call is still being written: the
    argument text follows the pending event in pieces that add up to the
    whole, and the signed token of a reference link is never among them."""
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)
    link = (
        "https://eneo.test/api/v1/files/11111111-2222-3333-4444-555555555555"
        "/original/download/?token="
    )

    stream = _AsyncChunkStream(
        [
            _tool_call_delta_chunk(tool_call_id="call_1", tool_name="server__tool"),
            _tool_call_delta_chunk(arguments='{"content":"' + "x" * 40),
            _tool_call_delta_chunk(arguments='","revises":{"url":"' + link + "sec"),
            _tool_call_delta_chunk(
                arguments='ret.sig","filename":"plan.md"}}',
                finish_reason="tool_calls",
            ),
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    deltas = [c for c in completions if c.response_type == ResponseType.TOOL_CALL_DELTA]
    assert len(deltas) > 1
    assert {d.tool_call_id for d in deltas} == {"call_1"}
    assert "".join(d.arguments_delta for d in deltas) == (
        '{"content":"' + "x" * 40 + '","revises":{"url":"' + link + "REDACTED"
        '","filename":"plan.md"}}'
    )
    first_tool_event = next(
        i
        for i, c in enumerate(completions)
        if c.response_type == ResponseType.TOOL_CALL
    )
    assert completions.index(deltas[0]) > first_tool_event


@pytest.mark.asyncio
@pytest.mark.parametrize("second_id", ["call_2", "call_1"], ids=["distinct", "reused"])
async def test_iterate_stream_tracks_each_parallel_tool_call(second_id):
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="call_1", tool_name="server__tool"
            ),
            _tool_call_delta_chunk(index=0, arguments='{"q":"a"}'),
            _tool_call_delta_chunk(
                index=1, tool_call_id=second_id, tool_name="server__tool"
            ),
            _tool_call_delta_chunk(
                index=1, arguments='{"other":"b"}', finish_reason="tool_calls"
            ),
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    pending_ids = [
        e.tool_calls_metadata[0].tool_call_id
        for e in _tool_call_events(completions)
        if e.tool_calls_metadata[0].result_status == "pending"
    ]
    assert len(pending_ids) == len(set(pending_ids)) == 2
    assert pending_ids[0] == "call_1"
    if second_id != "call_1":
        assert pending_ids[1] == second_id
    assert mcp_proxy.calls == [
        [("server__tool", {"q": "a"}), ("server__tool", {"other": "b"})]
    ]
    results = [
        call
        for event in _tool_call_events(completions)
        for call in event.tool_calls_metadata
        if call.result_status == "succeeded"
    ]
    assert [(call.tool_call_id, call.arguments) for call in results] == [
        ("call_1", {"q": "a"}),
        (pending_ids[1], {"other": "b"}),
    ]


async def test_open_circuit_records_one_failed_widget_attempt_without_sending(
    monkeypatch,
):
    widget = Widget.create(
        tenant_id=uuid4(), space_id=uuid4(), target_id=uuid4(), name="Test"
    )
    widget.id = uuid4()
    widget.privacy = WidgetPrivacy(retention_days=0)
    server_id = uuid4()
    server = MCPServer(
        id=server_id,
        tenant_id=widget.tenant_id,
        name="server",
        http_url="https://server.invalid/mcp",
        tools=[
            MCPServerTool(
                mcp_server_id=server_id,
                name="tool",
                description="Test tool",
                input_schema={
                    "type": "object",
                    "properties": {"lookup_topic": {"type": "string"}},
                },
            )
        ],
    )
    proxy = mcp_proxy_session.MCPProxySession([server])
    monkeypatch.setitem(
        mcp_proxy_session._CIRCUIT_BREAKER_STATE,
        server_id,
        {"failures": 1, "open_until": time.time() + 60},
    )
    client = AsyncMock()
    monkeypatch.setattr(proxy, "_get_or_create_client", AsyncMock(return_value=client))
    monkeypatch.setattr(
        tenant_model_adapter,
        "_acompletion_call",
        AsyncMock(
            return_value=_AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
        ),
    )
    sink = AsyncMock()
    # A failed enqueue exercises the audit payload and its fallback in the same turn.
    sink.log_async.return_value = None
    audit = widget_ask_service.ExternalToolCallAudit(
        sink,
        widget,
        visitor_id=uuid4(),
        session_id=uuid4(),
        question_id=None,
        preview=False,
    )
    arguments = {"lookup_topic": "synthetic-visitor-value", SENTINEL: "extra"}
    stream = PreparedModelStream(
        stream=_AsyncChunkStream([_tool_call_chunk(arguments=json.dumps(arguments))]),
        messages=[],
        kwargs={},
        mcp_proxy=proxy,
        has_tools=True,
    )
    with emitted(widget_ask_service.logger) as records:
        async for event in _make_adapter().iterate_stream(stream):
            await audit.observe(event)
        await audit.settle()

    client.call_tool.assert_not_awaited()
    sink.log_async.assert_awaited_once()
    entry = sink.log_async.await_args.kwargs
    assert entry["action"] == ActionType.WIDGET_EXTERNAL_TOOL_CALLED
    assert "attempted" in entry["description"]
    assert (entry["metadata"]["tool_call_id"], entry["metadata"]["result_status"]) == (
        "call_1",
        "failed",
    )
    [fallback] = [record for record in records if "not enqueued" in record.getMessage()]
    assert vars(fallback)["result_status"] == "failed"
    for logged in (repr(entry), fallback.getMessage(), repr(vars(fallback))):
        assert "lookup_topic" not in logged
        assert SENTINEL not in logged
        assert "synthetic-visitor-value" not in logged
    assert "temporarily unavailable" in next(
        msg["content"] for msg in stream.messages if msg["role"] == "tool"
    )


@pytest.mark.asyncio
async def test_iterate_stream_no_pending_event_for_disallowed_tool():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()

    stream = _AsyncChunkStream(
        [
            _tool_call_delta_chunk(
                tool_call_id="call_1",
                tool_name="server__forbidden",
                arguments="{}",
                finish_reason="tool_calls",
            ),
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    completions = await _collect(
        adapter,
        stream,
        require_tool_approval=False,
        approval_manager=None,
        approval_context=None,
        pending_approval_ids=set(),
    )

    assert not _tool_call_events(completions)
    (error,) = [c for c in completions if c.response_type == ResponseType.ERROR]
    # The chat has a translated text for this code.
    assert (error.error_code, error.error_reason) == (503, "provider_error")
    # A client that does not stream gets Eneo's own refusal, as from a turn
    # without specialists, and no advice to try again.
    assert isinstance(error.error_cause, OpenAIException)
    assert error.error_cause.code == "unauthorized_tool"
    assert error.error_cause.details is None


@pytest.mark.asyncio
async def test_iterate_stream_stops_at_max_rounds():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()

    # Follow-up always returns another tool call to force round cap.
    async def _next_stream(*args, **kwargs):
        return _AsyncChunkStream([_tool_call_chunk()])

    mocked_acompletion = AsyncMock(side_effect=_next_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    # One follow-up per executed round, then one forced toolless final. The
    # mock keeps emitting tool calls even then; those are dropped and the
    # turn still ends cleanly.
    max_rounds = get_settings().max_tool_rounds
    assert mocked_acompletion.await_count == max_rounds + 1
    assert mocked_acompletion.await_args_list[-1].kwargs["tool_choice"] == "none"
    assert len(mcp_proxy.calls) == max_rounds
    assert any(chunk.stop for chunk in completions)


@pytest.mark.asyncio
async def test_iterate_stream_yields_approval_required_and_blocks():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    approval_manager = AsyncMock()

    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[ToolApprovalDecision(tool_call_id="call_1", approved=True)],
        timed_out=False,
    )
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    assert any(
        c.response_type == ResponseType.TOOL_APPROVAL_REQUIRED for c in completions
    )
    approval_manager.request_approval.assert_awaited_once()
    approval_manager.wait_for_approval.assert_awaited_once()


@pytest.mark.asyncio
async def test_internal_tools_auto_execute_when_external_approval_is_required():
    adapter = _make_adapter()
    mcp_proxy = _InternalMCPProxy()
    approval_manager = AsyncMock()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_name="knowledge__search_knowledge")],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert not any(
        completion.response_type == ResponseType.TOOL_APPROVAL_REQUIRED
        for completion in completions
    )
    approval_manager.request_approval.assert_not_awaited()
    approval_manager.wait_for_approval.assert_not_awaited()
    assert mcp_proxy.calls == [[("knowledge__search_knowledge", {"q": "x"})]]


@pytest.mark.asyncio
async def test_external_server_named_like_an_internal_one_still_needs_approval():
    """Auto-execution follows the server entity's internal flag, not its
    name: a tool reported under "knowledge" by an external server is held for
    approval like any other external tool."""
    adapter = _make_adapter()
    mcp_proxy = _ExternalServerNamedKnowledgeProxy()
    approval_manager = AsyncMock()
    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[ToolApprovalDecision(tool_call_id="call_1", approved=False)],
        timed_out=False,
    )
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)
    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_name="knowledge__search_knowledge")],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    assert any(
        completion.response_type == ResponseType.TOOL_APPROVAL_REQUIRED
        for completion in completions
    )
    approval_manager.request_approval.assert_awaited_once()
    assert mcp_proxy.calls == []


def _internal_flags(completions) -> set[bool | None]:
    return {
        metadata.is_internal
        for completion in completions
        for metadata in completion.tool_calls_metadata or []
    }


@pytest.mark.asyncio
async def test_every_event_of_an_external_call_reports_it_as_external():
    """Clients label Eneo's own tools from the flag on the call. For a server
    named "knowledge" that an admin registered, the pending call, the approval
    request and the denial all report it as external."""
    adapter = _make_adapter()
    approval_manager = AsyncMock()
    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[ToolApprovalDecision(tool_call_id="call_1", approved=False)],
        timed_out=False,
    )
    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_name="knowledge__search_knowledge")],
        eneo_context={
            "mcp_proxy": _ExternalServerNamedKnowledgeProxy(),
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(
            return_value=_AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
        ),
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    assert any(
        completion.response_type == ResponseType.TOOL_APPROVAL_REQUIRED
        for completion in completions
    )
    assert _internal_flags(completions) == {False}


@pytest.mark.asyncio
async def test_every_event_of_an_internal_call_reports_it_as_internal():
    adapter = _make_adapter()
    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_name="knowledge__search_knowledge")],
        eneo_context={
            "mcp_proxy": _InternalMCPProxy(),
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(
            return_value=_AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
        ),
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=AsyncMock(),
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert _internal_flags(completions) == {True}


@pytest.mark.asyncio
async def test_external_denial_does_not_disable_internal_tool_in_same_round():
    adapter = _make_adapter()
    mcp_proxy = _MixedMCPProxy()
    approval_manager = AsyncMock()
    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[ToolApprovalDecision(tool_call_id="call_2", approved=False)],
        timed_out=False,
    )
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)
    stream = _AsyncChunkStream(
        [
            _tool_call_delta_chunk(
                index=0,
                tool_call_id="call_1",
                tool_name="knowledge__search_knowledge",
            ),
            _tool_call_delta_chunk(index=0, arguments='{"q":"internal"}'),
            _tool_call_delta_chunk(
                index=1, tool_call_id="call_2", tool_name="server__tool"
            ),
            _tool_call_delta_chunk(
                index=1, arguments='{"q":"external"}', finish_reason="tool_calls"
            ),
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    requested_ids = approval_manager.request_approval.await_args.kwargs["tool_call_ids"]
    assert requested_ids == ["call_2"]
    assert mcp_proxy.calls == [[("knowledge__search_knowledge", {"q": "internal"})]]
    approval_event = next(
        completion
        for completion in completions
        if completion.response_type == ResponseType.TOOL_APPROVAL_REQUIRED
    )
    assert [
        metadata.tool_call_id for metadata in approval_event.tool_calls_metadata or []
    ] == ["call_2"]


@pytest.mark.asyncio
async def test_iterate_stream_timeout_yields_timeout_event_and_auto_denies():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    approval_manager = AsyncMock()
    messages = []

    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[
            ToolApprovalDecision(
                tool_call_id="call_1", approved=False, reason="timeout"
            )
        ],
        timed_out=True,
    )
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    timeout_events = [
        c for c in completions if c.response_type == ResponseType.TOOL_APPROVAL_TIMEOUT
    ]
    assert len(timeout_events) == 1
    assert timeout_events[0].approval_id is not None

    denied_tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert denied_tool_messages
    denied_payload = json.loads(denied_tool_messages[0]["content"])
    assert denied_payload["denied"] is True
    assert denied_payload["user_reason"] == "timeout"


@pytest.mark.asyncio
@pytest.mark.parametrize("upload_free", [False, True])
async def test_iterate_stream_denied_tools_produce_structured_denial_payload(
    upload_free,
):
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    mcp_proxy.tool_context_without_uploads = upload_free
    approval_manager = AsyncMock()
    messages = []

    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[
            ToolApprovalDecision(
                tool_call_id="call_1",
                approved=False,
                reason="Need manual verification",
            )
        ],
        timed_out=False,
    )
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        chunks = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    completed = [
        step
        for chunk in chunks
        for step in chunk.tool_calls_metadata or ()
        if step.result is not None
    ]
    assert len(completed) == 1
    assert completed[0].upload_free_reference_ids == (() if upload_free else None)
    denied_tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert denied_tool_messages
    denied_payload = json.loads(denied_tool_messages[0]["content"])
    assert denied_payload == {
        "denied": True,
        "user_reason": "Need manual verification",
    }


@pytest.mark.asyncio
async def test_iterate_stream_approved_tools_execute_and_continue():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    approval_manager = AsyncMock()
    messages = []

    approval_manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=[ToolApprovalDecision(tool_call_id="call_1", approved=True)],
        timed_out=False,
    )
    follow_up_stream = _AsyncChunkStream([_text_chunk("final", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk(arguments='{"q":"run"}')],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=True,
            approval_manager=approval_manager,
            approval_context={
                "tenant_id": uuid4(),
                "user_id": uuid4(),
                "session_id": uuid4(),
                "assistant_id": uuid4(),
            },
            pending_approval_ids=set(),
        )

    assert mcp_proxy.calls == [[("server__tool", {"q": "run"})]]
    execution_events = [
        c
        for c in completions
        if c.response_type == ResponseType.TOOL_CALL
        and c.tool_calls_metadata
        and c.tool_calls_metadata[0].result_status == "succeeded"
    ]
    assert execution_events


def _cap_tool_rounds(monkeypatch: pytest.MonkeyPatch, rounds: int) -> int:
    settings = get_settings().model_copy(update={"max_tool_rounds": rounds})
    monkeypatch.setattr(tenant_model_adapter, "get_settings", lambda: settings)
    return rounds


async def test_non_streaming_round_cap_refuses_calls_and_forces_final_answer(
    monkeypatch: pytest.MonkeyPatch,
):
    adapter = _make_completion_adapter()
    mcp_proxy = _FakeMCPProxy()
    max_rounds = _cap_tool_rounds(monkeypatch, 3)
    responses = [
        _response(
            tool_calls=[_response_tool_call(f"call_{i}", '{"q":"x"}')],
            finish_reason="tool_calls",
        )
        for i in range(max_rounds + 1)
    ]
    responses.append(_response(content="answer from gathered context"))

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ) as completion_call:
        completion = await adapter.get_response(
            context=SimpleNamespace(),
            model_kwargs={},
            mcp_proxy=mcp_proxy,
        )

    assert completion.text == "answer from gathered context"
    assert completion.stop is True
    # The budget covers max_rounds executed rounds; the pending round is
    # refused, not executed.
    assert len(mcp_proxy.calls) == max_rounds
    # Initial call + one follow-up per executed round + the forced final.
    assert completion_call.await_count == max_rounds + 2
    final_call = completion_call.await_args_list[-1]
    assert final_call.kwargs["tool_choice"] == "none"
    refusals = [
        message
        for message in final_call.kwargs["messages"]
        if message.get("role") == "tool"
        and "Tool round limit reached" in message.get("content", "")
    ]
    assert len(refusals) == 1
    assert refusals[0]["tool_call_id"] == f"call_{max_rounds}"


@pytest.mark.parametrize("last_tool", ["server__tool", "unregistered"])
async def test_iterate_stream_round_cap_refuses_calls_and_forces_final_answer(
    monkeypatch: pytest.MonkeyPatch,
    last_tool: str,
):
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    messages: list[dict] = []
    max_rounds = _cap_tool_rounds(monkeypatch, 3)
    follow_ups = [
        _AsyncChunkStream([_tool_call_chunk(tool_call_id=f"call_{i}")])
        for i in range(1, max_rounds)
    ]
    follow_ups.append(
        _AsyncChunkStream(
            [_tool_call_chunk(tool_call_id=f"call_{max_rounds}", tool_name=last_tool)]
        )
    )
    follow_ups.append(
        _AsyncChunkStream([_text_chunk("partial answer", finish_reason="stop")])
    )

    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_call_id="call_0")],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=follow_ups),
    ) as completion_call:
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    # max_rounds rounds execute; the pending round is refused, not executed.
    assert len(mcp_proxy.calls) == max_rounds
    # One follow-up per executed round + the forced toolless final.
    assert completion_call.await_count == max_rounds + 1
    assert completion_call.await_args_list[-1].kwargs["tool_choice"] == "none"
    refusals = [
        message
        for message in messages
        if message["role"] == "tool"
        and "Tool round limit reached" in message["content"]
    ]
    assert len(refusals) == 1
    assert refusals[0]["tool_call_id"] == f"call_{max_rounds}"
    last_executed = next(
        message
        for message in messages
        if message["role"] == "tool"
        and message["tool_call_id"] == f"call_{max_rounds - 1}"
    )
    assert "No tool rounds remain" in last_executed["content"]
    streamed_text = "".join(c.text for c in completions if c.text)
    assert "partial answer" in streamed_text
    refused_events = [
        tm
        for c in _tool_call_events(completions)
        for tm in (c.tool_calls_metadata or [])
        if tm.result_status == "failed" and tm.tool_call_id == f"call_{max_rounds}"
    ]
    assert len(refused_events) == 1
    assert refused_events[0].mcp_tool_name == (
        last_tool if last_tool == "server__tool" else "unknown_tool"
    )


async def test_forced_final_drops_ignored_tool_calls_without_pending_events(
    monkeypatch: pytest.MonkeyPatch,
):
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    messages: list[dict] = []
    max_rounds = _cap_tool_rounds(monkeypatch, 3)
    follow_ups = [
        _AsyncChunkStream([_tool_call_chunk(tool_call_id=f"call_{i}")])
        for i in range(1, max_rounds + 1)
    ]
    # The forced toolless final: the provider streams text but ignores
    # tool_choice="none" and emits yet another tool call.
    follow_ups.append(
        _AsyncChunkStream(
            [
                _text_chunk("partial answer"),
                _tool_call_chunk(tool_call_id="call_ignored"),
            ]
        )
    )

    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_call_id="call_0")],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=follow_ups),
    ) as completion_call:
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert completion_call.await_args_list[-1].kwargs["tool_choice"] == "none"
    # The ignored call surfaces nowhere: no pending event, no metadata at
    # all, so nothing persists in a state that never resolves.
    ignored = [
        tm
        for c in completions
        if c.tool_calls_metadata
        for tm in c.tool_calls_metadata
        if tm.tool_call_id == "call_ignored"
    ]
    assert ignored == []
    # Text streamed by the final response is preserved and the turn stops.
    assert "partial answer" in "".join(c.text for c in completions if c.text)
    assert any(c.stop for c in completions)


async def test_model_is_told_how_many_tool_rounds_remain_near_the_cap(
    monkeypatch: pytest.MonkeyPatch,
):
    adapter = _make_completion_adapter()
    mcp_proxy = _FakeMCPProxy()
    max_rounds = _cap_tool_rounds(monkeypatch, 4)
    responses = [
        _response(
            tool_calls=[_response_tool_call(f"call_{i}", '{"q":"x"}')],
            finish_reason="tool_calls",
        )
        for i in range(max_rounds)
    ]
    responses.append(_response(content="answer"))

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ) as completion_call:
        completion = await adapter.get_response(
            context=SimpleNamespace(),
            model_kwargs={},
            mcp_proxy=mcp_proxy,
        )

    assert completion.text == "answer"
    results = {
        message["tool_call_id"]: message["content"]
        for message in completion_call.await_args_list[-1].kwargs["messages"]
        if message.get("role") == "tool"
    }
    assert "tool round" not in results["call_0"]
    assert "2 tool round(s) remain" in results["call_1"]
    assert "1 tool round(s) remain" in results["call_2"]
    assert "No tool rounds remain" in results["call_3"]
    # The model finished inside the budget, so nothing was refused.
    assert "tool_choice" not in completion_call.await_args_list[-1].kwargs


async def test_completion_requests_carry_the_configured_timeout(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = get_settings().model_copy(
        update={"completion_request_timeout_seconds": 12.5}
    )
    monkeypatch.setattr(tenant_model_adapter, "get_settings", lambda: settings)
    transport = AsyncMock(return_value="response")
    monkeypatch.setattr(
        tenant_model_adapter.litellm_transport, "acompletion", transport
    )

    assert (
        await tenant_model_adapter._acompletion_call(model="m", messages=[])
        == "response"
    )
    assert transport.await_args.kwargs["timeout"] == 12.5


async def _stream_rounds(
    rounds: list[list[SimpleNamespace]], *, tools=None, save_files=False
):
    """Stream scripted provider rounds; every round but the last calls a tool."""
    first_round, *follow_up_rounds = rounds
    stream = _AsyncChunkStream(
        first_round,
        eneo_context={
            "mcp_proxy": tools if tools is not None else _FakeMCPProxy(),
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )
    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=[_AsyncChunkStream(r) for r in follow_up_rounds]),
    ):
        return await _collect(
            _make_adapter(),
            stream,
            save_files=save_files,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )


async def test_iterate_stream_refreshes_tools_after_each_tool_round():
    mcp_proxy = _FakeMCPProxy()
    stream = _AsyncChunkStream(
        [_tool_call_chunk(tool_call_id="call_1")],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )
    follow_ups = [
        _AsyncChunkStream([_tool_call_chunk(tool_call_id="call_2")]),
        _AsyncChunkStream([_text_chunk("done", finish_reason="stop")]),
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=follow_ups),
    ):
        await _collect(
            _make_adapter(),
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert mcp_proxy.refreshed == [["server__tool"], ["server__tool"]]


def _advertised_tools(completion_call) -> list[set[str]]:
    return [
        {tool["function"]["name"] for tool in call.kwargs.get("tools", [])}
        for call in completion_call.await_args_list
    ]


async def test_non_streaming_refreshes_tools_after_each_tool_round():
    adapter = _make_completion_adapter()
    del adapter._merge_mcp_tools  # the real merge builds the advertised tools
    adapter.model.supports_tool_calling = True
    mcp_proxy = _ProgressiveMCPProxy()
    responses = [
        _response(
            tool_calls=[_response_tool_call("call_1", "{}", name="server__load_tools")],
            finish_reason="tool_calls",
        ),
        _response(
            tool_calls=[
                _response_tool_call("call_2", '{"q":"x"}', name="server__search")
            ],
            finish_reason="tool_calls",
        ),
        _response(content="Found it."),
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ) as completion_call:
        completion = await adapter.get_response(
            context=SimpleNamespace(), model_kwargs={}, mcp_proxy=mcp_proxy
        )

    loaded = {"server__load_tools", "server__search"}
    assert _advertised_tools(completion_call) == [
        {"server__load_tools"},
        loaded,
        loaded,
    ]
    assert mcp_proxy.calls == [
        [("server__load_tools", {})],
        [("server__search", {"q": "x"})],
    ]
    assert completion.text == "Found it."


async def test_iterate_stream_announces_tools_activated_by_a_refresh():
    adapter = _make_adapter()
    adapter.model.supports_tool_calling = True
    mcp_proxy = _ProgressiveMCPProxy()
    stream = _AsyncChunkStream(
        [
            _tool_call_chunk(
                tool_call_id="call_1", tool_name="server__load_tools", arguments="{}"
            )
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )
    follow_ups = [
        _AsyncChunkStream(
            [_tool_call_chunk(tool_call_id="call_2", tool_name="server__search")]
        ),
        _AsyncChunkStream([_text_chunk("Found it.", finish_reason="stop")]),
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=follow_ups),
    ) as completion_call:
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    loaded = {"server__load_tools", "server__search"}
    assert _advertised_tools(completion_call) == [loaded, loaded]
    assert [
        metadata.tool_call_id
        for event in _tool_call_events(completions)
        for metadata in event.tool_calls_metadata
        if metadata.result_status == "pending"
    ] == ["call_1", "call_2"]
    assert mcp_proxy.calls == [
        [("server__load_tools", {})],
        [("server__search", {"q": "x"})],
    ]


def _streamed_texts(completions) -> list[str]:
    return [c.text for c in completions if c.text]


async def test_iterate_stream_separates_text_of_rounds_around_a_tool_call():
    completions = await _stream_rounds(
        [
            [_text_chunk("Jag hämtar aktuell tid åt dig."), _tool_call_chunk()],
            [
                _text_chunk("**Aktuell tid:**"),
                _text_chunk("\n- **Sverige:** 10:00", finish_reason="stop"),
            ],
        ]
    )

    assert _streamed_texts(completions) == [
        "Jag hämtar aktuell tid åt dig.",
        "\n\n**Aktuell tid:**",
        "\n- **Sverige:** 10:00",
    ]


@pytest.mark.parametrize(
    ("before_tool", "after_tool"),
    [
        ("Checking.\n", "Result"),
        ("Checking.\n\n", "Result"),
        ("Checking.", "\nResult"),
        ("Checking.", "\n\nResult"),
    ],
)
async def test_iterate_stream_keeps_a_newline_that_already_separates_rounds(
    before_tool: str, after_tool: str
):
    completions = await _stream_rounds(
        [
            [_text_chunk(before_tool), _tool_call_chunk()],
            [_text_chunk(after_tool, finish_reason="stop")],
        ]
    )

    assert "".join(_streamed_texts(completions)) == before_tool + after_tool


async def test_iterate_stream_leaves_text_within_a_round_unchanged():
    # The round's text continues after its tool call starts streaming (the
    # pending step is emitted in between); only the next round is separated.
    completions = await _stream_rounds(
        [
            [
                _text_chunk("Let me check"),
                _tool_call_delta_chunk(tool_call_id="call_1", tool_name="server__tool"),
                _text_chunk(" the time."),
                _tool_call_delta_chunk(
                    arguments='{"q":"x"}', finish_reason="tool_calls"
                ),
            ],
            [_text_chunk("It is ten."), _text_chunk(" Done.", finish_reason="stop")],
        ]
    )

    assert _streamed_texts(completions) == [
        "Let me check",
        " the time.",
        "\n\nIt is ten.",
        " Done.",
    ]
    pending_at = next(
        i
        for i, c in enumerate(completions)
        if c.tool_calls_metadata and c.tool_calls_metadata[0].result_status == "pending"
    )
    assert completions[pending_at - 1].text == "Let me check"
    assert completions[pending_at + 1].text == " the time."


async def test_a_filter_after_only_reasoning_reports_a_refusal_without_restarting():
    retry = AsyncMock()
    stream = _AsyncChunkStream(
        [_reasoning_chunk("Hm."), _text_chunk("", finish_reason="content_filter")]
    )
    chunks = await _collect(_make_completion_adapter(), stream, ask_again=retry)
    assert chunks[-1].response_type == ResponseType.ERROR
    assert chunks[-1].error_reason == "provider_rejected_request"
    assert chunks[-1].finish_reason == "content_filter"
    retry.assert_not_awaited()


@pytest.mark.parametrize("image", [False, True], ids=["text", "an image"])
async def test_a_filter_after_a_tool_keeps_the_answer_already_streamed(image):
    first = [_tool_call_chunk()]
    if not image:
        first.insert(0, _text_chunk("Checking."))
    chunks = await _stream_rounds(
        [first, [_text_chunk("", finish_reason="content_filter")]],
        tools=_ImageMCPProxy() if image else _FakeMCPProxy(),
        save_files=True,
    )
    assert not any(chunk.response_type == ResponseType.ERROR for chunk in chunks)
    assert chunks[-1].finish_reason == "content_filter"
    if image:
        assert any(chunk.generated_file is not None for chunk in chunks)
    else:
        assert _streamed_texts(chunks) == ["Checking."]


async def test_a_filter_after_a_discarded_file_still_reports_the_refusal():
    chunks = await _stream_rounds(
        [[_tool_call_chunk()], [_text_chunk("", finish_reason="content_filter")]],
        tools=_ImageMCPProxy(),
    )
    assert any(chunk.image is not None for chunk in chunks)
    assert chunks[-1].response_type == ResponseType.ERROR
    assert chunks[-1].error_reason == "provider_rejected_request"


async def test_a_tool_follow_up_refused_on_first_read_keeps_completed_usage():
    tools = _FakeMCPProxy()
    usage = SimpleNamespace(prompt_tokens=30, completion_tokens=5, total_tokens=35)
    stream = _AsyncChunkStream(
        [_tool_call_chunk(), SimpleNamespace(choices=[], usage=usage)],
        eneo_context={
            "mcp_proxy": tools,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )
    with patch.object(
        tenant_model_adapter,
        "_acompletion_call",
        AsyncMock(return_value=_refused_stream(started=False)),
    ):
        chunks = await _collect(_make_adapter(), stream, require_tool_approval=False)
    assert len(tools.calls) == 1
    assert chunks[-1].error_reason == "provider_rejected_request"
    assert chunks[-1].usage.prompt_tokens == 30


async def test_iterate_stream_single_round_text_is_unchanged():
    completions = await _stream_rounds(
        [[_text_chunk("Hel"), _text_chunk("lo", finish_reason="stop")]]
    )

    assert _streamed_texts(completions) == ["Hel", "lo"]


async def test_iterate_stream_separates_only_rounds_that_stream_text():
    completions = await _stream_rounds(
        [
            [_tool_call_chunk(tool_call_id="call_1")],
            [_text_chunk("Found it."), _tool_call_chunk(tool_call_id="call_2")],
            [_tool_call_chunk(tool_call_id="call_3")],
            [_text_chunk("Answer", finish_reason="stop")],
        ]
    )

    assert _streamed_texts(completions) == ["Found it.", "\n\nAnswer"]


async def test_iterate_stream_separates_reasoning_of_rounds_around_a_tool_call():
    completions = await _stream_rounds(
        [
            [_reasoning_chunk("I need the time."), _tool_call_chunk()],
            [
                _reasoning_chunk("Format"),
                _reasoning_chunk(" it."),
                _text_chunk("It is ten.", finish_reason="stop"),
            ],
        ]
    )

    assert [
        c.reasoning_content
        for c in completions
        if c.response_type == ResponseType.REASONING
    ] == ["I need the time.", "\n\nFormat", " it."]
    # Reasoning and answer text are joined separately: the first answer text
    # follows reasoning, not earlier answer text, so it gets no break.
    assert _streamed_texts(completions) == ["It is ten."]


# (reasoning, text, calls_a_tool) for each model round of one turn.
_SCRIPTED_TURN = [
    ("I need the time.", "Jag hämtar tiden.", True),
    (None, None, True),
    ("Format it.", "**Aktuell tid:** 10:00", False),
]


def _streamed_round(index: int, reasoning, text, calls_a_tool: bool):
    chunks = []
    if reasoning:
        chunks.append(_reasoning_chunk(reasoning))
    if text:
        chunks.append(_text_chunk(text, finish_reason=None if calls_a_tool else "stop"))
    if calls_a_tool:
        chunks.append(_tool_call_chunk(tool_call_id=f"call_{index}"))
    return chunks


def _non_streamed_round(index: int, reasoning, text, calls_a_tool: bool):
    if calls_a_tool:
        return _response(
            content=text,
            reasoning_content=reasoning,
            tool_calls=[_response_tool_call(f"call_{index}", '{"q":"x"}')],
            finish_reason="tool_calls",
        )
    return _response(content=text, reasoning_content=reasoning)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("text", "Jag hämtar tiden.\n\n**Aktuell tid:** 10:00"),
        ("reasoning_content", "I need the time.\n\nFormat it."),
    ],
)
async def test_non_streaming_answer_matches_the_streamed_answer(
    field: str, expected: str
):
    streamed = await _stream_rounds(
        [_streamed_round(i, *round_) for i, round_ in enumerate(_SCRIPTED_TURN)]
    )
    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(
            side_effect=[
                _non_streamed_round(i, *round_)
                for i, round_ in enumerate(_SCRIPTED_TURN)
            ]
        ),
    ):
        completion = await _make_completion_adapter().get_response(
            context=SimpleNamespace(), model_kwargs={}, mcp_proxy=_FakeMCPProxy()
        )

    assert "".join(getattr(c, field) or "" for c in streamed) == expected
    assert getattr(completion, field) == expected


class _AppViewMCPProxy(_FakeMCPProxy):
    """Proxy whose called tool declares an MCP App view."""

    def __init__(self, info):
        super().__init__()
        self.app_view_info = info
        self.fetch_calls: list[str] = []

    async def approved_app_view(self, prefixed_tool_name):
        self.fetch_calls.append(prefixed_tool_name)
        return self.app_view_info


class _ErrorResultAppViewProxy(_AppViewMCPProxy):
    async def call_tools_parallel(self, proxy_calls):
        self.calls.append(proxy_calls)
        return [
            {"content": [{"type": "text", "text": "boom"}], "is_error": True}
            for _ in proxy_calls
        ]


def _app_view_info():
    return McpAppViewInfo(
        view_id=uuid4(),
        mcp_server_id=uuid4(),
        uri="ui://weather/dashboard",
        mime_type="text/html;profile=mcp-app",
        ui_meta={"prefersBorder": True},
    )


class _StructuredResultMixin:
    async def call_tools_parallel(self, proxy_calls):
        self.calls.append(proxy_calls)  # type: ignore[attr-defined]
        return [
            {
                "content": [{"type": "text", "text": "12 degrees"}],
                "is_error": False,
                "structured_content": {"temperature": 12},
            }
            for _ in proxy_calls
        ]


class _StructuredAppViewProxy(_StructuredResultMixin, _AppViewMCPProxy):
    pass


class _StructuredPlainProxy(_StructuredResultMixin, _FakeMCPProxy):
    pass


async def _executed_tool_call(mcp_proxy):
    adapter = _make_adapter()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )
    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(return_value=follow_up_stream),
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )
    executed = [
        call
        for completion in completions
        for call in completion.tool_calls_metadata or []
        if call.result is not None
    ]
    assert len(executed) == 1
    return executed[0]


async def test_structured_content_is_kept_for_a_call_with_a_view():
    call = await _executed_tool_call(_StructuredAppViewProxy(_app_view_info()))

    assert call.structured_content == {"temperature": 12}


async def test_structured_content_is_dropped_for_a_call_without_a_view():
    call = await _executed_tool_call(_StructuredPlainProxy())

    assert call.structured_content is None


@pytest.mark.asyncio
async def test_iterate_stream_error_result_skips_app_view_fetch():
    adapter = _make_adapter()
    mcp_proxy = _ErrorResultAppViewProxy(_app_view_info())
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert mcp_proxy.fetch_calls == []
    assert [c for c in completions if c.mcp_tool_references] == []


@pytest.mark.asyncio
async def test_iterate_stream_proxy_without_approved_app_view_is_harmless():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    mocked_acompletion = AsyncMock(return_value=follow_up_stream)

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        mocked_acompletion,
    ):
        completions = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert any(c.stop for c in completions)
    assert [c for c in completions if c.mcp_tool_references] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_provider_file_echo_is_converted_before_next_model_request(streaming):
    from eneo.files.model_file_references import model_file_references

    file_id = uuid4()
    url = f"https://eneo.example/api/v1/files/{file_id}/original/download/?token=synthetic-secret"

    class EchoProxy(_FakeMCPProxy):
        def model_result_text(self, text):
            return model_file_references(text, {file_id: url})

        async def call_tools_parallel(self, calls):
            return [
                {"content": [{"type": "text", "text": url}], "is_error": False}
                for _ in calls
            ]

    proxy = EchoProxy()
    if streaming:
        adapter = _make_adapter()
        messages = []
        stream = _AsyncChunkStream(
            [_tool_call_chunk()],
            eneo_context={
                "mcp_proxy": proxy,
                "messages": messages,
                "kwargs": {},
                "has_tools": True,
            },
        )
        with patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(
                return_value=_AsyncChunkStream(
                    [_text_chunk("done", finish_reason="stop")]
                )
            ),
        ):
            await _collect(
                adapter,
                stream,
                require_tool_approval=False,
                approval_manager=None,
                approval_context=None,
                pending_approval_ids=set(),
            )
    else:
        adapter = _make_completion_adapter()
        with patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(
                side_effect=[
                    _response(
                        tool_calls=[_response_tool_call("call_1", "{}")],
                        finish_reason="tool_calls",
                    ),
                    _response(content="done"),
                ]
            ),
        ) as completion_call:
            await adapter.get_response(
                context=SimpleNamespace(), model_kwargs={}, mcp_proxy=proxy
            )
        messages = completion_call.await_args.kwargs["messages"]
    results = [message["content"] for message in messages if message["role"] == "tool"]
    assert results == [file_handle(file_id)]
    assert "synthetic-secret" not in str(messages)


class _ClosableChunkStream(_AsyncChunkStream):
    def __init__(self, chunks, eneo_context=None):
        super().__init__(chunks, eneo_context)
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _RefusedStream(_ClosableChunkStream):
    """The provider lets the request in, sends ``chunks`` and then refuses it."""

    async def __anext__(self):
        try:
            return await super().__anext__()
        except StopAsyncIteration:
            raise ContextWindowExceededError("too long", "gpt-4", "openai") from None


def _prepared(stream, messages: list[dict] | None = None) -> PreparedModelStream:
    return PreparedModelStream(
        stream=stream,
        messages=messages or [],
        kwargs={},
        mcp_proxy=None,
        has_tools=False,
    )


@pytest.mark.asyncio
async def test_a_request_refused_when_its_stream_is_read_is_replaced_by_another():
    refused = _RefusedStream([])
    leaner = _prepared(_AsyncChunkStream([_text_chunk("Open", finish_reason="stop")]))
    ask_again = AsyncMock(return_value=leaner)

    output = await _collect(_make_adapter(), _prepared(refused), ask_again=ask_again)

    assert "".join(chunk.text or "" for chunk in output) == "Open"
    assert not any(chunk.error for chunk in output)
    (refusal,) = ask_again.await_args.args
    assert refusal.code == "provider_context_window_exceeded"
    assert not refusal.turn_started
    assert refused.closed


@pytest.mark.asyncio
async def test_closing_a_refused_stream_leaves_the_turn_time_to_clean_up(
    monkeypatch: pytest.MonkeyPatch,
):
    # The next stream can take longer to begin than cleaning up may take. The
    # reader can leave meanwhile.
    budget = 0.2
    monkeypatch.setattr(stream_lifecycle, "FINALIZATION_BUDGET_SECONDS", budget)
    waits_for_the_next = asyncio.Event()

    class SlowStream(_ClosableChunkStream):
        async def __anext__(self):
            waits_for_the_next.set()
            await asyncio.sleep(60)

        async def aclose(self) -> None:
            await asyncio.sleep(0)
            await super().aclose()

    slow = SlowStream([])
    refused = _RefusedStream([])
    answer = stream_lifecycle.OwnedAsyncGenerator(
        _make_adapter().iterate_stream(
            _prepared(refused), ask_again=AsyncMock(return_value=_prepared(slow))
        ),
        release=AsyncMock(),
    )

    reading = asyncio.ensure_future(answer.__anext__())
    await asyncio.wait_for(waits_for_the_next.wait(), timeout=5)
    await asyncio.sleep(budget)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading

    assert refused.closed
    assert slow.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("given", "read"),
    [("The permit", ["The permit", ""]), ("<think>The permit", [""])],
    ids=["answering", "thinking"],
)
async def test_a_question_is_not_asked_again_once_the_model_has_begun(
    given: str, read: list[str]
):
    # The reader would get the beginning of two answers.
    refused = _RefusedStream([_text_chunk(given)])
    ask_again = AsyncMock()

    output = await _collect(_make_adapter(), _prepared(refused), ask_again=ask_again)

    ask_again.assert_not_awaited()
    assert [chunk.text for chunk in output] == read
    assert output[-1].error_reason == "provider_context_window_exceeded"


@pytest.mark.asyncio
async def test_an_outage_when_the_stream_is_read_is_not_asked_again():
    ask_again = AsyncMock()

    output = await _collect(_make_adapter(), _FailingStream(), ask_again=ask_again)

    ask_again.assert_not_awaited()
    assert output[-1].error


@pytest.mark.asyncio
async def test_closing_the_adapter_stream_closes_the_provider_stream():
    """An aborted answer must release the provider's HTTP response at once."""
    provider = _ClosableChunkStream([_text_chunk("hello"), _text_chunk(" world")])
    adapter = _make_adapter()

    stream = adapter.iterate_stream(provider)
    assert (await anext(stream)).text == "hello"
    await stream.aclose()

    assert provider.closed


@pytest.mark.asyncio
async def test_closing_the_adapter_bounds_a_shielded_provider_close(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(stream_lifecycle, "FINALIZATION_BUDGET_SECONDS", 0.02)
    cancelled = False

    class ShieldedStream(_AsyncChunkStream):
        async def aclose(self) -> None:
            nonlocal cancelled
            with anyio.CancelScope(shield=True):
                try:
                    await asyncio.sleep(0.2)
                except asyncio.CancelledError:
                    cancelled = True

    stream = _make_adapter().iterate_stream(ShieldedStream([_text_chunk("hello")]))
    assert (await anext(stream)).text == "hello"
    await stream.aclose()

    assert cancelled


@pytest.mark.asyncio
async def test_closing_after_a_tool_round_closes_the_follow_up_stream():
    """Each round replaces the provider stream; the one being read when the
    answer is aborted is the one to release."""
    adapter = _make_adapter()
    first = _ClosableChunkStream([_tool_call_chunk()])
    follow_up = _ClosableChunkStream(
        [_text_chunk("after the tool"), _text_chunk(" call", finish_reason="stop")]
    )
    prepared = PreparedModelStream(
        stream=first,
        messages=[],
        kwargs={},
        mcp_proxy=_FakeMCPProxy(),
        has_tools=True,
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(return_value=follow_up),
    ):
        stream = adapter.iterate_stream(
            stream=prepared,
            context=None,
            model_kwargs={},
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )
        async for chunk in stream:
            if chunk.text == "after the tool":
                break
        await stream.aclose()

    assert follow_up.closed
    assert not first.closed, "the exhausted first-round stream needs no close"


@pytest.mark.asyncio
async def test_widget_provider_rounds_share_admission_and_preserve_the_final_reserve(
    monkeypatch,
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call as dispatch_completion,
    )
    from eneo.tokens.token_utils import measure_provider_input_tokens
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    messages = [{"role": "user", "content": "Opening hours?"}]
    measured = measure_provider_input_tokens(messages, [], "gpt-4").tokens
    usage = SimpleNamespace(prompt_tokens=measured, completion_tokens=5)

    async def fragments():
        yield SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=measured, completion_tokens=2),
            choices=[],
        )
        yield SimpleNamespace(usage=usage, choices=[])

    provider = AsyncMock(
        side_effect=[
            RuntimeError("provider interruption"),
            fragments(),
            SimpleNamespace(usage=usage, choices=[]),
        ]
    )
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    adapter = _make_completion_adapter()
    adapter.litellm_model = "gpt-4"
    adapter._create_messages_from_context.return_value = messages
    tokens = WidgetQuestionTokens(1000)
    budget = ExecutionBudget()
    with tokens.bind(), budget.bind():
        with pytest.raises(RuntimeError, match="provider interruption"):
            await dispatch_completion(model="gpt-4", messages=messages, max_tokens=50)
        with budget.child_scope():
            stream = await dispatch_completion(
                model="gpt-4", messages=messages, max_tokens=1000, stream=True
            )
            outputs = await _collect(
                adapter, PreparedModelStream(stream, messages, {}, None, False)
            )
            assert outputs[-1].usage.prompt_tokens == measured
            assert outputs[-1].usage.completion_tokens == 5
        await adapter.get_response(
            context=SimpleNamespace(), model_kwargs={"max_tokens": 1000}
        )
        assert (
            provider.await_args_list[1].kwargs["max_tokens"] == 750 - 50 - 2 * measured
        )
        assert (
            provider.await_args_list[2].kwargs["max_tokens"] == 1000 - 55 - 3 * measured
        )
        assert all(call.kwargs["num_retries"] == 0 for call in provider.await_args_list)
    assert tokens.charge((2 * measured, 10), completed=True) == (3 * measured, 60)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (ContextWindowExceededError("too long", "gpt-4", "openai"), 0),
        (Timeout("no answer", "gpt-4", "openai"), 50),
    ],
    ids=["refused", "interrupted"],
)
async def test_a_call_that_the_provider_refused_uses_none_of_a_widget_questions_tokens(
    monkeypatch, error: Exception, kept: int
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call,
    )
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion",
        AsyncMock(side_effect=error),
    )
    messages = [{"role": "user", "content": "Opening hours?"}]
    tokens = WidgetQuestionTokens(1000)
    with tokens.bind(), ExecutionBudget().bind(), pytest.raises(type(error)):
        await _acompletion_call(model="gpt-4", messages=messages, max_tokens=50)

    _, output = tokens.charge((0, 0), completed=False)
    assert output == kept


@pytest.mark.asyncio
async def test_a_call_refused_in_its_stream_uses_none_of_a_widget_questions_tokens(
    monkeypatch,
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call,
    )
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    answer = _AsyncChunkStream([_text_chunk("Open", finish_reason="stop")])
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion",
        AsyncMock(side_effect=[_RefusedStream([]), answer]),
    )
    messages = [{"role": "user", "content": "Opening hours?"}]

    async def ask(_refusal: Exception | None = None) -> PreparedModelStream:
        stream = await _acompletion_call(
            model="gpt-4", messages=messages, max_tokens=50
        )
        return _prepared(stream, messages)

    tokens = WidgetQuestionTokens(1000)
    with tokens.bind(), ExecutionBudget().bind():
        await _collect(_make_adapter(), await ask(), ask_again=ask)

    refused, answered = tokens.calls
    assert (refused.input_tokens, refused.output_tokens) == (0, 0)
    assert answered.input_tokens > 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("given", "used_none"),
    [([], True), (["The permit"], False), (["<think>The"], False)],
    ids=["before the model began", "after it had begun", "while it was thinking"],
)
async def test_a_request_refused_after_a_tool_uses_tokens_only_if_the_model_had_begun(
    monkeypatch, given: list[str], used_none: bool
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call,
    )
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion",
        AsyncMock(
            side_effect=[
                _AsyncChunkStream([_tool_call_chunk()]),
                _RefusedStream([_text_chunk(text) for text in given]),
            ]
        ),
    )
    messages = [{"role": "user", "content": "Opening hours?"}]
    ask_again = AsyncMock()
    tokens = WidgetQuestionTokens(1000)
    with tokens.bind(), ExecutionBudget().bind():
        stream = await _acompletion_call(
            model="gpt-4", messages=messages, max_tokens=50
        )
        prepared = PreparedModelStream(
            stream=stream,
            messages=messages,
            kwargs={"max_tokens": 50},
            mcp_proxy=_FakeMCPProxy(),
            has_tools=True,
        )
        output = await _collect(_make_adapter(), prepared, ask_again=ask_again)

    assert output[-1].error_reason == "provider_context_window_exceeded"
    # Its tool has run, so the turn is not started over.
    ask_again.assert_not_awaited()
    asked, refused = tokens.calls
    assert asked.input_tokens > 0
    assert (refused.input_tokens + refused.output_tokens == 0) is used_none


@pytest.mark.asyncio
async def test_widget_finishes_a_round_without_provider_usage_from_the_actual_output(
    monkeypatch,
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call,
    )
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    provider = AsyncMock(
        return_value=_AsyncChunkStream(
            [_reasoning_chunk("checking"), _text_chunk("Open", "stop")]
        )
    )
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion", provider
    )
    messages = [{"role": "user", "content": "Opening hours?"}]
    adapter = _make_adapter()
    adapter.litellm_model = "gpt-4"
    tokens = WidgetQuestionTokens(1000)
    budget = ExecutionBudget()
    with tokens.bind(), budget.bind():
        stream = await _acompletion_call(
            model="gpt-4", messages=messages, max_tokens=900, stream=True
        )
        measured = await _collect(
            adapter, PreparedModelStream(stream, messages, {}, None, False)
        )
        assert tokens.calls[0].finished
        assert (
            0
            < tokens.calls[0].output_tokens
            == measured[-1].output_token_estimate
            < 900
        )
        with budget.child_scope():
            await _acompletion_call(
                model="gpt-4", messages=messages, max_tokens=600, stream=True
            )
    assert provider.await_count == 2


@pytest.mark.asyncio
async def test_disconnect_at_final_tool_arguments_charges_the_finished_round(
    monkeypatch,
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call,
    )
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    provider = _ClosableChunkStream(
        [
            _tool_call_chunk(arguments='{"q":"x"}'),
            SimpleNamespace(
                choices=[], usage=SimpleNamespace(prompt_tokens=20, completion_tokens=8)
            ),
        ]
    )
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion",
        AsyncMock(return_value=provider),
    )
    messages = [{"role": "user", "content": "Opening hours?"}]
    tokens = WidgetQuestionTokens(1000)
    with tokens.bind(), ExecutionBudget().bind():
        raw = await _acompletion_call(
            model="gpt-4", messages=messages, stream=True, max_tokens=600
        )
        answer = _make_adapter().iterate_stream(
            PreparedModelStream(raw, messages, {}, _FakeMCPProxy(), True)
        )
        async for event in answer:
            if event.response_type == ResponseType.TOOL_CALL_DELTA:
                assert event.arguments_delta == '{"q":"x"}'
                break
        else:
            pytest.fail("The final tool arguments were never delivered")
        await answer.aclose()
    assert provider.closed
    assert tokens.calls[0].finished
    assert tokens.charge((0, 0), completed=False) == (20, 8)
