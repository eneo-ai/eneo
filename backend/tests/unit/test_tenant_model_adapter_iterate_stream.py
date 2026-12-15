from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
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

from eneo.ai_models.completion_models.completion_model import (
    GeneratedFile,
    ResponseType,
)
from eneo.audit.domain.action_types import ActionType
from eneo.completion_models.infrastructure.adapters import tenant_model_adapter
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    CONFIRMATION_DECLINED_MESSAGE,
    CONFIRMATION_TIMEOUT_MESSAGE,
    MCP_IMAGE_PLACEHOLDER_TEMPLATE,
    TOOL_CALL_LIMIT_MESSAGE,
    TOOL_RESULT_BUDGET_NOTICE,
    TOOL_TURN_LIMIT_MESSAGE,
    PreparedModelStream,
    TenantModelAdapter,
    _build_tool_result_with_references,
    _GeneratedFileChunks,
    _ToolCallBudget,
    _ToolResultBudget,
)
from eneo.files.model_file_references import file_handle
from eneo.flows.runtime.step_deadline import (
    StepDeadline,
    current_step_deadline_scope,
    step_deadline_scope,
)
from eneo.main import stream_lifecycle
from eneo.main.config import get_settings
from eneo.main.exceptions import OpenAIException, TypedIOValidationException
from eneo.mcp_apps.domain.mcp_app_view import McpAppViewInfo
from eneo.mcp_servers.domain.entities.mcp_server import MCPServer, MCPServerTool
from eneo.mcp_servers.infrastructure.proxy import mcp_proxy_session
from eneo.mcp_servers.infrastructure.tool_approval import (
    ToolApprovalDecision,
    ToolApprovalWaitResult,
)
from eneo.model_providers.infrastructure.litellm_transport import (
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


def _usage_chunk(
    *,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    reasoning_tokens: int | None,
):
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            completion_tokens_details=SimpleNamespace(
                reasoning_tokens=reasoning_tokens
            ),
        ),
    )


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

    def round_refusals(self, tool_names) -> dict[int, str]:
        return {}

    def requires_confirmation(self, prefixed_tool_name: str) -> bool:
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
        return ("Assistant knowledge", "search_knowledge", "Search knowledge")

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        return True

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
            return ("Assistant knowledge", "search_knowledge", "Search knowledge")
        return ("Server", "tool", "Tool title")

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        return prefixed_tool_name == "knowledge__search_knowledge"

    def is_bundled_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return False


class _ConfirmingMCPProxy(_FakeMCPProxy):
    """One of Eneo's own servers whose run_flow requires confirmation, beside
    its read_flow, which does not, and an external server's tool."""

    def get_allowed_tool_names(self):
        return {"flows__run_flow", "flows__read_flow", "server__tool"}

    def get_tool_info(self, prefixed_tool_name: str):
        server, tool = prefixed_tool_name.split("__", 1)
        return (server, tool, None)

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        return prefixed_tool_name.startswith("flows__")

    def requires_confirmation(self, prefixed_tool_name: str) -> bool:
        return prefixed_tool_name == "flows__run_flow"


def _make_adapter() -> TenantModelAdapter:
    adapter = object.__new__(TenantModelAdapter)
    adapter.litellm_model = "openai/test-model"
    adapter.provider_type = "openai"
    adapter.model = SimpleNamespace(
        name="test-model", token_limit=8000, max_output_tokens=4000
    )
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_reason", ["length", "stop"])
async def test_iterate_stream_records_raw_content_before_normalization(finish_reason):
    chunks = ["<think>hemligt å</think>  ", '{"fact":"svar"}', "\n        "]
    stream = _AsyncChunkStream(
        [
            *[_text_chunk(text) for text in chunks],
            _text_chunk("", finish_reason=finish_reason),
        ]
    )
    completions = [
        completion async for completion in _make_adapter().iterate_stream(stream)
    ]
    assert (
        "".join(completion.text or "" for completion in completions)
        == '{"fact":"svar"}\n        '
    )
    final = completions[-1]
    raw = "".join(chunks)
    assert final.raw_text_bytes == len(raw.encode())
    assert final.raw_text_sha256 == hashlib.sha256(raw.encode()).hexdigest()
    assert final.raw_text == (raw if finish_reason == "length" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [None, ""])
async def test_iterate_stream_distinguishes_missing_and_empty_raw_content(content):
    completions = [
        completion
        async for completion in _make_adapter().iterate_stream(
            _AsyncChunkStream([_text_chunk(content, finish_reason="length")])
        )
    ]
    final = completions[-1]
    assert final.raw_text == content
    assert final.raw_text_bytes == (0 if content is not None else None)
    assert final.raw_text_sha256 == (
        hashlib.sha256(b"").hexdigest() if content is not None else None
    )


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


async def _collect(adapter: TenantModelAdapter, stream, **kwargs):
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
        output.append(chunk)
    return output


@pytest.mark.asyncio
@pytest.mark.parametrize("method_name", ["get_response", "prepare_streaming"])
async def test_completion_preserves_typed_validation_error(method_name):
    adapter = _make_completion_adapter()
    error = TypedIOValidationException("Invalid input")
    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=error),
    ):
        with pytest.raises(TypedIOValidationException) as exc_info:
            await getattr(adapter, method_name)(
                context=SimpleNamespace(), model_kwargs={}
            )
    assert exc_info.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up", [False, True])
async def test_streaming_budget_refusal_does_not_send_or_become_an_error_event(
    follow_up,
):
    adapter = _make_completion_adapter()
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
            "eneo.model_providers.infrastructure.litellm_transport.litellm.acompletion",
            AsyncMock(),
        ) as request,
        step_deadline_scope(StepDeadline.start(0), step_order=1),
    ):
        with pytest.raises(TypedIOValidationException) as exc_info:
            if follow_up:
                await _collect(adapter, stream, require_tool_approval=False)
            else:
                await adapter.prepare_streaming(
                    context=SimpleNamespace(), model_kwargs={}
                )
    assert exc_info.value.code == "flow_step_timeout"
    request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "failed"])
async def test_stream_dispatch_and_settlement_publish_provider_facts(outcome):
    adapter = _make_completion_adapter()

    async def chunks():
        assert current_step_deadline_scope().provider_request_in_flight
        if outcome == "cancelled":
            raise asyncio.CancelledError()
        if outcome == "failed":
            raise httpx.ReadError("Connection lost after dispatch")
        yield _text_chunk("done", finish_reason="stop")

    with (
        patch(
            "eneo.model_providers.infrastructure.litellm_transport.litellm.acompletion",
            AsyncMock(return_value=chunks()),
        ),
        step_deadline_scope(StepDeadline.start(30), step_order=1) as scope,
    ):
        stream = await adapter.prepare_streaming(
            context=SimpleNamespace(), model_kwargs={}
        )
        assert scope.provider_request_in_flight is True
        if outcome == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await _collect(adapter, stream)
        else:
            completions = await _collect(adapter, stream)
            if outcome == "failed":
                assert completions[-1].response_type is ResponseType.ERROR
        assert scope.provider_request_in_flight is False
        assert scope.provider_outcome_unresolved is (outcome != "completed")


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
@pytest.mark.usefixtures("declared_capabilities")
async def test_non_streaming_runs_no_tool_once_the_result_budget_is_spent():
    adapter = _make_completion_adapter()
    adapter.get_token_limit_of_model = lambda: 2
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
    # The call asked for after the budget ran out is answered, not run, and
    # the model gets one last request without tools.
    assert [len(round_calls) for round_calls in mcp_proxy.calls] == [1]
    assert completion_call.await_args_list[1].kwargs["tool_choice"] == "none"
    assert completion_call.await_args.kwargs["tool_choice"] == "none"
    tool_messages = [
        message
        for message in completion_call.await_args.kwargs["messages"]
        if message["role"] == "tool"
    ]
    assert len(tool_messages) == 2
    assert "tool-ok" in tool_messages[0]["content"]
    assert tool_messages[1]["content"] == json.dumps({"error": TOOL_TURN_LIMIT_MESSAGE})


@pytest.mark.asyncio
async def test_iterate_stream_runs_no_tool_once_the_result_budget_is_spent():
    adapter = _make_adapter()
    adapter.get_token_limit_of_model = lambda: 2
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
    ) as completion_call:
        output = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert [len(round_calls) for round_calls in mcp_proxy.calls] == [1]
    assert completion_call.await_args is not None
    assert completion_call.await_args_list[0].kwargs["tool_choice"] == "none"
    assert completion_call.await_args.kwargs["tool_choice"] == "none"
    tool_messages = [message for message in messages if message["role"] == "tool"]
    assert len(tool_messages) == 2
    assert "tool-ok" in tool_messages[0]["content"]
    assert tool_messages[1]["content"] == json.dumps({"error": TOOL_TURN_LIMIT_MESSAGE})
    assert "".join(chunk.text or "" for chunk in output) == "done"
    assert not any(chunk.response_type == ResponseType.ERROR for chunk in output)


def test_a_result_admitted_within_the_budget_is_unchanged_and_the_next_withheld():
    # Results of one round are admitted in order, so the calls that ran
    # alongside the one that used the budget up are still withheld.
    budget = _ToolResultBudget(token_limit=4, litellm_model="openai/test-model")

    assert not budget.exhausted
    budget.admit("one two three four five six seven eight nine ten")
    assert budget.exhausted
    assert budget.admit("more") == TOOL_RESULT_BUDGET_NOTICE


def test_tool_call_budget_grants_up_to_the_round_and_turn_limits():
    budget = _ToolCallBudget(per_round=3, per_turn=7)

    assert budget.take(5) == 3
    assert budget.take(2) == 2
    assert not budget.spent
    assert budget.take(3) == 2
    assert budget.spent
    assert budget.take(1) == 0


def _cap_tool_calls(
    monkeypatch: pytest.MonkeyPatch, *, per_round: int, per_turn: int
) -> None:
    settings = get_settings().model_copy(
        update={
            "max_tool_calls_per_round": per_round,
            "max_tool_calls_per_turn": per_turn,
        }
    )
    monkeypatch.setattr(tenant_model_adapter, "get_settings", lambda: settings)


@pytest.mark.asyncio
@pytest.mark.usefixtures("declared_capabilities")
async def test_non_streaming_runs_only_the_calls_one_response_may_run(
    monkeypatch: pytest.MonkeyPatch,
):
    _cap_tool_calls(monkeypatch, per_round=2, per_turn=3)
    adapter = _make_completion_adapter()
    mcp_proxy = _FakeMCPProxy()
    responses = [
        _response(
            tool_calls=[
                _response_tool_call(f"call_{number}", json.dumps({"q": number}))
                for number in range(1, 5)
            ],
            finish_reason="tool_calls",
        ),
        _response(
            tool_calls=[_response_tool_call("retry_3", '{"q":3}')],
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
    assert [[args["q"] for _, args in calls] for calls in mcp_proxy.calls] == [
        [1, 2],
        [3],
    ]
    assert completion_call.await_args is not None
    sent = completion_call.await_args.kwargs["messages"]
    # Every call the model made is answered: a provider rejects a transcript
    # with an unanswered tool call.
    results = {
        message["tool_call_id"]: message["content"]
        for message in sent
        if message["role"] == "tool"
    }
    refused = json.dumps({"error": TOOL_CALL_LIMIT_MESSAGE})
    assert set(results) == {"call_1", "call_2", "call_3", "call_4", "retry_3"}
    assert "tool-ok" in results["retry_3"]
    assert "tool-ok" in results["call_1"]
    assert "tool-ok" in results["call_2"]
    assert results["call_3"] == refused
    assert results["call_4"] == refused
    # The round limit alone leaves tools on for the next response.
    assert completion_call.await_args_list[1].kwargs.get("tool_choice") != "none"
    assert completion_call.await_count == 3
    assert completion_call.await_args.kwargs["tool_choice"] == "none"
    statuses = {
        metadata.tool_call_id: metadata.result_status
        for metadata in completion.tool_calls_metadata or []
    }
    assert statuses == {
        "call_1": "succeeded",
        "call_2": "succeeded",
        "call_3": "failed",
        "call_4": "failed",
        "retry_3": "succeeded",
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("declared_capabilities")
async def test_non_streaming_turn_call_limit_refuses_further_calls_and_forces_an_answer(
    monkeypatch: pytest.MonkeyPatch,
):
    _cap_tool_calls(monkeypatch, per_round=10, per_turn=2)
    adapter = _make_completion_adapter()
    mcp_proxy = _FakeMCPProxy()
    responses = [
        _response(
            tool_calls=[
                _response_tool_call("call_1", '{"q":"x"}'),
                _response_tool_call("call_2", '{"q":"x"}'),
            ],
            finish_reason="tool_calls",
        ),
        _response(
            tool_calls=[_response_tool_call("call_3", '{"q":"x"}')],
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
    assert [len(round_calls) for round_calls in mcp_proxy.calls] == [2]
    assert completion_call.await_args is not None
    assert completion_call.await_args.kwargs["tool_choice"] == "none"
    results = {
        message["tool_call_id"]: message["content"]
        for message in completion_call.await_args.kwargs["messages"]
        if message["role"] == "tool"
    }
    assert results["call_3"] == json.dumps({"error": TOOL_TURN_LIMIT_MESSAGE})
    rejected = next(
        call
        for call in completion.tool_calls_metadata or []
        if call.tool_call_id == "call_3"
    )
    assert rejected.result_status == "failed"
    assert rejected.result == results["call_3"]


@pytest.mark.asyncio
async def test_iterate_stream_runs_only_the_calls_one_response_may_run(
    monkeypatch: pytest.MonkeyPatch,
):
    _cap_tool_calls(monkeypatch, per_round=2, per_turn=3)
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    messages: list[dict] = []
    stream = _AsyncChunkStream(
        [
            _tool_call_delta_chunk(
                index=index,
                tool_call_id=f"call_{index + 1}",
                tool_name="server__tool",
                arguments=json.dumps({"q": index + 1}),
                finish_reason="tool_calls" if index == 3 else None,
            )
            for index in range(4)
        ],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(
            side_effect=[
                _AsyncChunkStream(
                    [_tool_call_chunk(tool_call_id="retry_3", arguments='{"q":3}')]
                ),
                _AsyncChunkStream([_text_chunk("done", finish_reason="stop")]),
            ]
        ),
    ) as completion_call:
        output = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert [[args["q"] for _, args in calls] for calls in mcp_proxy.calls] == [
        [1, 2],
        [3],
    ]
    results = {
        message["tool_call_id"]: message["content"]
        for message in messages
        if message["role"] == "tool"
    }
    refused = json.dumps({"error": TOOL_CALL_LIMIT_MESSAGE})
    assert set(results) == {"call_1", "call_2", "call_3", "call_4", "retry_3"}
    assert "tool-ok" in results["retry_3"]
    assert "tool-ok" in results["call_1"]
    assert "tool-ok" in results["call_2"]
    assert results["call_3"] == refused
    assert results["call_4"] == refused
    assert completion_call.await_args is not None
    assert completion_call.await_args_list[0].kwargs.get("tool_choice") != "none"
    assert completion_call.await_count == 2
    assert completion_call.await_args.kwargs["tool_choice"] == "none"
    # The reader is shown that the two calls did not run.
    final_status: dict[str, str | None] = {}
    for chunk in output:
        for metadata in chunk.tool_calls_metadata or []:
            if metadata.result_status is not None and metadata.tool_call_id:
                final_status[metadata.tool_call_id] = metadata.result_status
    assert final_status["call_3"] == "failed"
    assert final_status["call_4"] == "failed"
    assert final_status["call_1"] == "succeeded"


@pytest.mark.asyncio
async def test_iterate_stream_turn_call_limit_refuses_further_calls_and_forces_an_answer(
    monkeypatch: pytest.MonkeyPatch,
):
    _cap_tool_calls(monkeypatch, per_round=10, per_turn=1)
    adapter = _make_adapter()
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
    ) as completion_call:
        output = await _collect(
            adapter,
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )

    assert [len(round_calls) for round_calls in mcp_proxy.calls] == [1]
    assert completion_call.await_args is not None
    assert completion_call.await_args.kwargs["tool_choice"] == "none"
    results = {
        message["tool_call_id"]: message["content"]
        for message in messages
        if message["role"] == "tool"
    }
    assert results["call_2"] == json.dumps({"error": TOOL_TURN_LIMIT_MESSAGE})
    assert not any(chunk.response_type == ResponseType.ERROR for chunk in output)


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
    span.set_attribute.assert_any_call("gen_ai.request.stream", True)
    span.set_attribute.assert_any_call("error.type", "provider_unreachable")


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
    span.record_exception.assert_not_called()


def _tool_call_events(completions):
    return [
        c
        for c in completions
        if c.response_type == ResponseType.TOOL_CALL and c.tool_calls_metadata
    ]


@pytest.mark.asyncio
async def test_iterate_stream_remembers_missing_usage_before_known_follow_up():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream(
        [
            _text_chunk("done", finish_reason="stop"),
            _usage_chunk(
                prompt_tokens=6,
                completion_tokens=2,
                reasoning_tokens=0,
            ),
        ]
    )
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

    final = next(completion for completion in completions if completion.stop)
    assert final.usage is not None
    assert final.usage.prompt_tokens is None
    assert final.usage.completion_tokens is None
    assert final.usage.reasoning_tokens is None


@pytest.mark.asyncio
async def test_iterate_stream_aggregates_each_usage_dimension_conservatively():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream(
        [
            _text_chunk("done", finish_reason="stop"),
            _usage_chunk(
                prompt_tokens=6,
                completion_tokens=2,
                reasoning_tokens=5,
            ),
        ]
    )
    stream = _AsyncChunkStream(
        [
            _tool_call_chunk(),
            _usage_chunk(
                prompt_tokens=10,
                completion_tokens=None,
                reasoning_tokens=0,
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

    final = next(completion for completion in completions if completion.stop)
    assert final.usage is not None
    assert final.usage.prompt_tokens == 16
    assert final.usage.completion_tokens is None
    assert final.usage.reasoning_tokens == 5


@pytest.mark.asyncio
async def test_iterate_stream_missing_follow_up_usage_makes_aggregate_unknown():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()
    follow_up_stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
    stream = _AsyncChunkStream(
        [
            _tool_call_chunk(),
            _usage_chunk(
                prompt_tokens=10,
                completion_tokens=4,
                reasoning_tokens=0,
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
        AsyncMock(return_value=follow_up_stream),
    ):
        completions = await _collect(adapter, stream)

    final = next(completion for completion in completions if completion.stop)
    assert final.usage is not None
    assert final.usage.prompt_tokens is None
    assert final.usage.completion_tokens is None
    assert final.usage.reasoning_tokens is None


@pytest.mark.asyncio
async def test_iterate_stream_preserves_missing_usage_for_single_stream():
    adapter = _make_adapter()
    stream = _AsyncChunkStream([_text_chunk("done", finish_reason="stop")])

    completions = await _collect(adapter, stream)

    final = next(completion for completion in completions if completion.stop)
    assert final.usage is None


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


@pytest.mark.parametrize("second_id", ["call_2", "call_1"], ids=["distinct", "reused"])
async def test_a_call_cut_by_the_budget_is_one_failed_widget_attempt(
    monkeypatch, second_id
):
    """Both calls of an unattended round show approved; the budget runs the
    first, and the second ends as a refused attempt for its own tool. When
    the provider gave both the same id, the second has an id of its own."""
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=3)
    widget = Widget.create(
        tenant_id=uuid4(), space_id=uuid4(), target_id=uuid4(), name="Test"
    )
    widget.id = uuid4()
    server_id = uuid4()
    server = MCPServer(
        id=server_id,
        tenant_id=widget.tenant_id,
        name="server",
        http_url="https://server.invalid/mcp",
        tools=[
            MCPServerTool(
                mcp_server_id=server_id,
                name=name,
                description="Test tool",
                input_schema={"type": "object", "properties": {}},
            )
            for name in ("lookup", "notify")
        ],
    )
    proxy = mcp_proxy_session.MCPProxySession([server])
    sent = AsyncMock(return_value=[{"content": [{"type": "text", "text": "ok"}]}])
    monkeypatch.setattr(proxy, "call_tools_parallel", sent)
    monkeypatch.setattr(
        tenant_model_adapter,
        "_acompletion_call",
        AsyncMock(
            return_value=_AsyncChunkStream([_text_chunk("done", finish_reason="stop")])
        ),
    )
    sink = AsyncMock()
    audit = widget_ask_service.ExternalToolCallAudit(
        sink,
        widget,
        visitor_id=uuid4(),
        session_id=uuid4(),
        question_id=None,
        preview=False,
    )
    stream = PreparedModelStream(
        stream=_AsyncChunkStream(
            [
                _tool_call_delta_chunk(
                    index=0,
                    tool_call_id="call_1",
                    tool_name="server__lookup",
                    arguments="{}",
                ),
                _tool_call_delta_chunk(
                    index=1,
                    tool_call_id=second_id,
                    tool_name="server__notify",
                    arguments="{}",
                    finish_reason="tool_calls",
                ),
            ]
        ),
        messages=[],
        kwargs={},
        mcp_proxy=proxy,
        has_tools=True,
    )
    completions = []
    async for event in _make_adapter().iterate_stream(stream):
        completions.append(event)
        await audit.observe(event)
    await audit.settle()

    (request,) = [message for message in stream.messages if message.get("tool_calls")]
    first, second = [call["id"] for call in request["tool_calls"]]
    assert first == "call_1"
    if second_id == first:
        assert second != first
    else:
        assert second == second_id
    assert [
        (metadata.tool_call_id, metadata.mcp_tool_name, metadata.result_status)
        for completion in _events(completions, ResponseType.TOOL_CALL)
        for metadata in completion.tool_calls_metadata or []
        if metadata.result_status != "pending"
    ] == [
        (first, "server__lookup", "approved"),
        (second, "server__notify", "approved"),
        (first, "server__lookup", "succeeded"),
        (second, "server__notify", "failed"),
    ]
    sent.assert_awaited_once_with([("server__lookup", {})])
    assert [
        (
            entry.kwargs["metadata"]["tool_call_id"],
            entry.kwargs["metadata"]["mcp_tool_name"],
            entry.kwargs["metadata"]["result_status"],
        )
        for entry in sink.log_async.await_args_list
    ] == [
        (first, "server__lookup", "succeeded"),
        (second, "server__notify", "failed"),
    ]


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
    assert any(c.response_type == ResponseType.ERROR for c in completions)


@pytest.mark.asyncio
async def test_iterate_stream_does_not_report_round_limit_without_tool_execution():
    adapter = _make_adapter()
    mcp_proxy = _FakeMCPProxy()

    stream = _AsyncChunkStream(
        [_tool_call_chunk()],
        eneo_context={
            "mcp_proxy": mcp_proxy,
            "messages": [],
            "kwargs": {},
            "has_tools": False,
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

    assert mcp_proxy.calls == []
    assert not any(c.response_type == ResponseType.ERROR for c in completions)
    assert completions[-1].stop is True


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
@pytest.mark.usefixtures("declared_capabilities")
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


@pytest.mark.usefixtures("declared_capabilities")
async def test_non_streaming_round_cap_refuses_calls_and_forces_final_answer(
    monkeypatch: pytest.MonkeyPatch,
):
    adapter = _make_completion_adapter()
    adapter.model.max_output_tokens = 8000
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

    reserves = [100 + 10 * index for index in range(max_rounds + 2)]
    reserves[-1] = 50
    with (
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.measure_provider_input_reserve",
            side_effect=[SimpleNamespace(tokens=value) for value in reserves],
        ),
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(side_effect=responses),
        ) as completion_call,
    ):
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
    assert [call.kwargs["max_tokens"] for call in completion_call.await_args_list] == [
        8000 - value for value in reserves
    ]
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


@pytest.mark.usefixtures("declared_capabilities")
async def test_non_streaming_round_cap_fails_when_forced_final_requests_tools():
    adapter = _make_completion_adapter()
    mcp_proxy = _FakeMCPProxy()
    max_rounds = get_settings().max_tool_rounds
    responses = [
        _response(
            tool_calls=[_response_tool_call(f"call_{i}", '{"q":"x"}')],
            finish_reason="tool_calls",
        )
        for i in range(max_rounds + 2)
    ]

    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=responses),
    ):
        with pytest.raises(OpenAIException) as exc_info:
            await adapter.get_response(
                context=SimpleNamespace(),
                model_kwargs={},
                mcp_proxy=mcp_proxy,
            )

    assert exc_info.value.code == "tool_round_limit"


@pytest.mark.usefixtures("declared_capabilities")
@pytest.mark.parametrize("last_tool", ["server__tool", "unregistered"])
async def test_iterate_stream_round_cap_refuses_calls_and_forces_final_answer(
    monkeypatch: pytest.MonkeyPatch,
    last_tool: str,
):
    adapter = _make_adapter()
    adapter.model.max_output_tokens = 8000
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

    reserves = [100 + 10 * index for index in range(max_rounds + 1)]
    reserves[-1] = 50
    with (
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.measure_provider_input_reserve",
            side_effect=[SimpleNamespace(tokens=value) for value in reserves],
        ),
        patch(
            "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
            AsyncMock(side_effect=follow_ups),
        ) as completion_call,
    ):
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
    assert [call.kwargs["max_tokens"] for call in completion_call.await_args_list] == [
        8000 - value for value in reserves
    ]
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


async def test_forced_final_surfaces_ignored_tool_calls_as_terminal_error(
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
    # Text streamed before the protocol violation is preserved, then the turn
    # ends with an explicit error instead of a silent partial success.
    assert "partial answer" in "".join(c.text for c in completions if c.text)
    errors = [c for c in completions if c.response_type == ResponseType.ERROR]
    assert len(errors) == 1
    assert errors[0].stop is True
    assert "tool round limit" in (errors[0].error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_output", [False, True])
@pytest.mark.usefixtures("declared_capabilities")
async def test_stream_follow_up_capacity_refusal_is_terminal_before_io(missing_output):
    adapter = _make_adapter()
    adapter.model.token_limit = 1
    if missing_output:
        adapter.model.max_output_tokens = None
    proxy = _FakeMCPProxy()
    stream = PreparedModelStream(
        stream=_AsyncChunkStream([_tool_call_chunk()]),
        messages=[],
        kwargs={},
        mcp_proxy=proxy,
        has_tools=True,
        eneo_tools=[],
    )
    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(),
    ) as dispatch:
        completions = [chunk async for chunk in adapter.iterate_stream(stream)]
    dispatch.assert_not_awaited()
    assert completions[-1].response_type == ResponseType.ERROR
    assert completions[-1].stop is True
    assert completions[-1].error_code == (422 if missing_output else 413)
    assert (
        "max_output_tokens" if missing_output else "context exceeds"
    ) in completions[-1].error


@pytest.fixture
def declared_capabilities(monkeypatch):
    monkeypatch.setattr(
        "litellm.get_supported_openai_params",
        lambda **kwargs: ["max_tokens", "max_completion_tokens"],
    )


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
    # The last permitted round produced results; its follow-up asks for the answer.
    assert completion_call.await_args_list[-1].kwargs["tool_choice"] == "none"
    assert completion_call.await_count == max_rounds + 1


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


async def _stream_rounds(rounds: list[list[SimpleNamespace]]):
    """Stream scripted provider rounds; every round but the last calls a tool."""
    first_round, *follow_up_rounds = rounds
    stream = _AsyncChunkStream(
        first_round,
        eneo_context={
            "mcp_proxy": _FakeMCPProxy(),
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


class _StructuredInternalProxy(_StructuredResultMixin, _FakeMCPProxy):
    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        del prefixed_tool_name
        return True


async def test_structured_content_is_kept_for_a_call_on_an_own_server():
    # A flow run started from the flow chat: its id is what the run card reads.
    call = await _executed_tool_call(_StructuredInternalProxy())

    assert call.is_internal is True
    assert call.structured_content == {"temperature": 12}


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


# --- Tools that require confirmation -----------------------------------------


def _approval_context() -> dict[str, object]:
    return {
        "tenant_id": uuid4(),
        "user_id": uuid4(),
        "session_id": uuid4(),
        "assistant_id": uuid4(),
    }


def _decided(*decisions: ToolApprovalDecision, timed_out: bool = False):
    manager = AsyncMock()
    manager.wait_for_approval.return_value = ToolApprovalWaitResult(
        decisions=list(decisions), timed_out=timed_out
    )
    return manager


def _deciding(*, approved: bool):
    """A manager whose person gives every call they are asked about the same
    answer, whatever ids the calls were asked about under."""
    manager = AsyncMock()

    async def decide(approval_id):
        del approval_id
        return ToolApprovalWaitResult(
            decisions=[
                ToolApprovalDecision(tool_call_id=call_id, approved=approved)
                for call_id in manager.request_approval.await_args.kwargs[
                    "tool_call_ids"
                ]
            ],
            timed_out=False,
        )

    manager.wait_for_approval.side_effect = decide
    return manager


async def _confirming_round(
    chunks, messages, *, next_round=None, sent=None, proxy=None, **approval
):
    """Run the tool requests, then return a final answer.

    ``sent`` collects a copy of the messages of each follow-up request.
    """
    if proxy is None:
        proxy = _ConfirmingMCPProxy()
    follow_ups = []
    if next_round is not None:
        follow_ups.append(_AsyncChunkStream(next_round))
    follow_ups.append(_AsyncChunkStream([_text_chunk("done", finish_reason="stop")]))

    def follow_up(**kwargs):
        if sent is not None:
            sent.append(copy.deepcopy(kwargs["messages"]))
        return follow_ups.pop(0)

    stream = _AsyncChunkStream(
        chunks,
        eneo_context={
            "mcp_proxy": proxy,
            "messages": messages,
            "kwargs": {},
            "has_tools": True,
        },
    )
    with patch(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter._acompletion_call",
        AsyncMock(side_effect=follow_up),
    ):
        completions = await _collect(
            _make_adapter(), stream, pending_approval_ids=set(), **approval
        )
    return proxy, completions


def _events(completions, response_type):
    return [c for c in completions if c.response_type == response_type]


def _tool_result(messages, call_id: str) -> dict:
    (content,) = [
        message["content"]
        for message in messages
        if message.get("role") == "tool" and message["tool_call_id"] == call_id
    ]
    return json.loads(content)


def _statuses_of(completions, call_id: str) -> list[str | None]:
    """One call's statuses in the TOOL_CALL events once it was decided."""
    return [
        metadata.result_status
        for completion in _events(completions, ResponseType.TOOL_CALL)
        for metadata in completion.tool_calls_metadata or []
        if metadata.tool_call_id == call_id and metadata.result_status != "pending"
    ]


def _decided_statuses(completions) -> set[tuple[object, ...]]:
    """Each call's approval, status and internal flag once it was decided
    (its announcement while the model writes it is pending)."""
    return {
        (metadata.approved, metadata.result_status, metadata.is_internal)
        for completion in _events(completions, ResponseType.TOOL_CALL)
        for metadata in completion.tool_calls_metadata or []
        if metadata.result_status != "pending"
    }


async def test_a_tool_that_requires_confirmation_asks_without_required_approval():
    manager = _decided(ToolApprovalDecision(tool_call_id="call_1", approved=True))

    proxy, completions = await _confirming_round(
        [_tool_call_chunk(tool_name="flows__run_flow")],
        [],
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    (asked,) = _events(completions, ResponseType.TOOL_APPROVAL_REQUIRED)
    (call,) = asked.tool_calls_metadata or []
    assert (call.tool_name, call.is_internal) == ("run_flow", True)
    assert manager.request_approval.await_args.kwargs["tool_call_ids"] == ["call_1"]
    assert proxy.calls == [[("flows__run_flow", {"q": "x"})]]


async def test_a_declined_confirmation_runs_nothing_and_tells_the_model_why():
    messages: list[dict] = []
    manager = _decided(
        ToolApprovalDecision(tool_call_id="call_1", approved=False, reason="Inte nu")
    )

    proxy, completions = await _confirming_round(
        [_tool_call_chunk(tool_name="flows__run_flow")],
        messages,
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    assert proxy.calls == []
    assert _tool_result(messages, "call_1") == {
        "denied": True,
        "message": CONFIRMATION_DECLINED_MESSAGE,
        "user_reason": "Inte nu",
    }
    assert _decided_statuses(completions) == {(False, "denied", True)}


async def test_an_unanswered_confirmation_times_out_as_denied():
    messages: list[dict] = []
    manager = _decided(
        ToolApprovalDecision(tool_call_id="call_1", approved=False), timed_out=True
    )

    proxy, completions = await _confirming_round(
        [_tool_call_chunk(tool_name="flows__run_flow")],
        messages,
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    assert proxy.calls == []
    (timeout,) = _events(completions, ResponseType.TOOL_APPROVAL_TIMEOUT)
    (call,) = timeout.tool_calls_metadata or []
    assert (call.result_status, call.is_internal) == ("timeout_denied", True)
    result = _tool_result(messages, "call_1")
    assert result["denied"] is True
    assert result["message"] == CONFIRMATION_TIMEOUT_MESSAGE


@pytest.mark.parametrize(
    "approval",
    [
        # A turn outside the person's own streamed conversation.
        {"approval_manager": None, "approval_context": None},
        {"approval_manager": AsyncMock(), "approval_context": None},
        # Required approval without a manager to ask through.
        {
            "require_tool_approval": True,
            "approval_manager": None,
            "approval_context": None,
        },
    ],
)
async def test_a_turn_that_cannot_ask_refuses_a_call_that_requires_confirmation(
    approval,
):
    messages: list[dict] = []

    proxy, completions = await _confirming_round(
        [_tool_call_chunk(tool_name="flows__run_flow")],
        messages,
        **{"require_tool_approval": False, **approval},
    )

    assert proxy.calls == []
    assert not _events(completions, ResponseType.TOOL_APPROVAL_REQUIRED)
    refusal = _tool_result(messages, "call_1")
    assert refusal == tenant_model_adapter.CONFIRMATION_UNAVAILABLE_RESULT
    assert "cannot ask" in refusal["message"]
    assert _decided_statuses(completions) == {(False, "denied", True)}


async def test_a_turn_that_cannot_ask_still_runs_an_external_call_beside_a_refused_one():
    """Only a destructive tool of Eneo's own servers needs confirmation. In a
    turn where nobody can be asked it is refused, and an external tool in the
    same round still runs."""
    messages: list[dict] = []

    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="call_run", tool_name="flows__run_flow"
            ),
            _tool_call_delta_chunk(index=0, arguments="{}"),
            _tool_call_delta_chunk(
                index=1, tool_call_id="call_ext", tool_name="server__tool"
            ),
            _tool_call_delta_chunk(index=1, arguments="{}", finish_reason="tool_calls"),
        ],
        messages,
        require_tool_approval=False,
        approval_manager=None,
        approval_context=None,
    )

    assert proxy.calls == [[("server__tool", {})]]
    assert (
        _tool_result(messages, "call_run")
        == tenant_model_adapter.CONFIRMATION_UNAVAILABLE_RESULT
    )
    assert _statuses_of(completions, "call_run") == ["denied", "denied"]
    assert _statuses_of(completions, "call_ext") == ["approved", "succeeded"]


def _tool_replies(messages) -> list[tuple[str, str]]:
    """The tool replies among ``messages``, in order, as (call id, content)."""
    return [
        (message["tool_call_id"], message["content"])
        for message in messages
        if message.get("role") == "tool"
    ]


def _decided_calls(completions) -> list[tuple[str | None, str | None, str | None]]:
    """Each call's id, tool and status in the TOOL_CALL events once decided."""
    return [
        (metadata.tool_call_id, metadata.mcp_tool_name, metadata.result_status)
        for completion in _events(completions, ResponseType.TOOL_CALL)
        for metadata in completion.tool_calls_metadata or []
        if metadata.result_status != "pending"
    ]


def _requested_ids(messages) -> list[str]:
    """The ids of the calls in the one tool request among ``messages``."""
    (request,) = [message for message in messages if message.get("tool_calls")]
    return [call["id"] for call in request["tool_calls"]]


@pytest.mark.parametrize("approved", [True, False], ids=["approved", "declined"])
async def test_a_call_under_a_reused_id_is_asked_about_under_an_id_of_its_own(
    approved,
):
    """A person's decision names a call by its id. Two calls the provider
    gave one id each get an id of their own, the first keeping the provider's:
    the call that runs unasked runs, and the person is asked about the other
    alone, which runs only when they approve."""
    messages: list[dict] = []
    manager = _deciding(approved=approved)

    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="shared", tool_name="flows__read_flow"
            ),
            _tool_call_delta_chunk(index=0, arguments="{}"),
            _tool_call_delta_chunk(
                index=1, tool_call_id="shared", tool_name="server__tool"
            ),
            _tool_call_delta_chunk(index=1, arguments="{}", finish_reason="tool_calls"),
        ],
        messages,
        require_tool_approval=True,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    read_id, asked_id = _requested_ids(messages)
    assert read_id == "shared"
    assert asked_id != read_id
    manager.request_approval.assert_awaited_once()
    assert manager.request_approval.await_args.kwargs["tool_call_ids"] == [asked_id]
    ran = [("flows__read_flow", {})]
    if approved:
        ran.append(("server__tool", {}))
    assert proxy.calls == [ran]
    assert [call_id for call_id, _ in _tool_replies(messages)] == [read_id, asked_id]
    assert dict(_tool_replies(messages))[asked_id] == (
        "tool-ok" if approved else json.dumps({"denied": True})
    )
    assert _statuses_of(completions, read_id) == ["approved", "succeeded"]
    assert _statuses_of(completions, asked_id) == (
        ["approved", "succeeded"] if approved else ["denied", "denied"]
    )


async def test_a_turn_that_cannot_ask_refuses_only_the_confirmation_under_a_reused_id():
    """Where nobody can be asked, a call that needs confirmation is refused
    and told so. A call the provider gave the same id has an id of its own,
    and runs."""
    messages: list[dict] = []

    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0,
                tool_call_id="shared",
                tool_name="flows__run_flow",
                arguments="{}",
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="shared",
                tool_name="server__tool",
                arguments="{}",
                finish_reason="tool_calls",
            ),
        ],
        messages,
        require_tool_approval=False,
        approval_manager=None,
        approval_context=None,
    )

    refused_id, ran_id = _requested_ids(messages)
    assert refused_id == "shared"
    assert ran_id != refused_id
    assert proxy.calls == [[("server__tool", {})]]
    assert _tool_replies(messages) == [
        (refused_id, json.dumps(tenant_model_adapter.CONFIRMATION_UNAVAILABLE_RESULT)),
        (ran_id, "tool-ok"),
    ]
    assert _statuses_of(completions, refused_id) == ["denied", "denied"]
    assert _statuses_of(completions, ran_id) == ["approved", "succeeded"]


async def test_without_anyone_to_ask_external_calls_under_a_reused_id_both_run():
    """Where nobody can be asked, a required approval is not a decision this
    turn: external calls the provider gave one id run as they would under
    ids of their own."""
    proxy, _ = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0,
                tool_call_id="shared",
                tool_name="server__tool",
                arguments='{"q":"a"}',
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="shared",
                tool_name="server__tool",
                arguments='{"q":"b"}',
                finish_reason="tool_calls",
            ),
        ],
        [],
        require_tool_approval=True,
        approval_manager=None,
        approval_context=None,
    )

    assert proxy.calls == [[("server__tool", {"q": "a"}), ("server__tool", {"q": "b"})]]


async def test_calls_under_a_reused_id_take_their_places_in_the_window(monkeypatch):
    """Calls the provider gave one id count in the window like any others:
    with room for one call, the first runs and those after it are refused
    over the limit, each under its own id, before anyone is asked."""
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=3)
    messages: list[dict] = []
    manager = _deciding(approved=True)

    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0,
                tool_call_id="x",
                tool_name="flows__read_flow",
                arguments='{"q":"x"}',
            ),
            _tool_call_delta_chunk(
                index=1, tool_call_id="x", tool_name="flows__run_flow", arguments="{}"
            ),
            _tool_call_delta_chunk(
                index=2,
                tool_call_id="y",
                tool_name="flows__read_flow",
                arguments='{"q":"y"}',
                finish_reason="tool_calls",
            ),
        ],
        messages,
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    first, second, third = _requested_ids(messages)
    assert (first, third) == ("x", "y")
    assert second not in {first, third}
    manager.request_approval.assert_not_awaited()
    assert proxy.calls == [[("flows__read_flow", {"q": "x"})]]
    assert _decided_calls(completions) == [
        (first, "flows__read_flow", "approved"),
        (first, "flows__read_flow", "succeeded"),
        (second, "flows__run_flow", "failed"),
        (third, "flows__read_flow", "failed"),
    ]
    over_limit = {"error": TOOL_CALL_LIMIT_MESSAGE}
    assert _tool_result(messages, second) == over_limit
    assert _tool_result(messages, third) == over_limit


async def test_a_call_refused_unasked_is_denied_before_a_later_call_can_fail():
    """A call refused without asking is decided as soon as the round is
    read. Its denial reaches the chat before a later call of the round can
    end the turn with an error, so the chat does not show it as cut off."""
    proxy = _ConfirmingMCPProxy()
    stream = PreparedModelStream(
        stream=_AsyncChunkStream(
            [
                _tool_call_delta_chunk(
                    index=0,
                    tool_call_id="x",
                    tool_name="flows__run_flow",
                    arguments="{}",
                ),
                _tool_call_delta_chunk(
                    index=1, tool_call_id="x", tool_name="server__tool", arguments="{}"
                ),
                _tool_call_delta_chunk(
                    index=2,
                    tool_call_id="y",
                    tool_name="server__tool",
                    arguments="not json",
                    finish_reason="tool_calls",
                ),
            ]
        ),
        messages=[],
        kwargs={},
        mcp_proxy=proxy,
        has_tools=True,
    )
    completions = [
        event
        async for event in _make_adapter().iterate_stream(
            stream,
            require_tool_approval=False,
            approval_manager=None,
            approval_context=None,
            pending_approval_ids=set(),
        )
    ]

    # y's arguments end the turn with an error, after the denial.
    assert completions[-1].response_type is ResponseType.ERROR
    assert proxy.calls == []
    refused, beside, failing = _decided_calls(completions)
    assert refused == ("x", "flows__run_flow", "denied")
    assert beside[1:] == ("server__tool", "approved")
    assert beside[0] not in {"x", "y"}
    assert failing == ("y", "server__tool", "approved")


async def test_the_model_reads_the_replies_in_the_order_of_its_calls():
    """The replies to one response follow its calls, whatever became of each,
    also when the provider gave two of them one id: each reply answers its
    call under the id that call was requested with."""
    messages: list[dict] = []
    sent: list[list[dict]] = []
    manager = _deciding(approved=False)

    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="x", tool_name="flows__run_flow", arguments="{}"
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="y",
                tool_name="flows__read_flow",
                arguments='{"q":"y"}',
            ),
            _tool_call_delta_chunk(
                index=2,
                tool_call_id="x",
                tool_name="flows__read_flow",
                arguments='{"q":"x"}',
                finish_reason="tool_calls",
            ),
        ],
        messages,
        sent=sent,
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    (request,) = sent
    declined, second, third = _requested_ids(request)
    assert (declined, second) == ("x", "y")
    assert third not in {declined, second}
    assert manager.request_approval.await_args.kwargs["tool_call_ids"] == [declined]
    assert proxy.calls == [
        [("flows__read_flow", {"q": "y"}), ("flows__read_flow", {"q": "x"})]
    ]
    assert [call_id for call_id, _ in _tool_replies(request)] == [
        declined,
        second,
        third,
    ]
    assert _tool_result(request, declined)["denied"] is True
    assert _tool_replies(request)[1:] == [(second, "tool-ok"), (third, "tool-ok")]
    assert _statuses_of(completions, third) == ["approved", "succeeded"]


async def test_only_the_call_that_requires_confirmation_waits_for_the_person():
    """An internal tool without the hint and an external tool, in a request
    that does not require approval, run as before, whatever the person
    decides about the one that needs confirmation."""
    messages: list[dict] = []
    manager = _decided(ToolApprovalDecision(tool_call_id="call_run", approved=False))

    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="call_read", tool_name="flows__read_flow"
            ),
            _tool_call_delta_chunk(index=0, arguments="{}"),
            _tool_call_delta_chunk(
                index=1, tool_call_id="call_ext", tool_name="server__tool"
            ),
            _tool_call_delta_chunk(index=1, arguments="{}"),
            _tool_call_delta_chunk(
                index=2, tool_call_id="call_run", tool_name="flows__run_flow"
            ),
            _tool_call_delta_chunk(index=2, arguments="{}", finish_reason="tool_calls"),
        ],
        messages,
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    assert manager.request_approval.await_args.kwargs["tool_call_ids"] == ["call_run"]
    assert proxy.calls == [[("flows__read_flow", {}), ("server__tool", {})]]
    assert _tool_result(messages, "call_run") == {
        "denied": True,
        "message": CONFIRMATION_DECLINED_MESSAGE,
    }


async def test_without_required_approval_an_external_tool_runs_unasked():
    """A person who could be asked is asked only about tools that require
    confirmation; an external tool waits only when the request requires
    approval."""
    manager = AsyncMock()

    proxy, completions = await _confirming_round(
        [_tool_call_chunk(tool_name="server__tool")],
        [],
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    assert not _events(completions, ResponseType.TOOL_APPROVAL_REQUIRED)
    manager.request_approval.assert_not_awaited()
    assert proxy.calls == [[("server__tool", {"q": "x"})]]


async def _flow_proxy(monkeypatch):
    from eneo.flows.application.flow_authoring_chat import AuthoringChatBinding
    from eneo.internal_mcp.flows import build_flows_mcp_server

    server = await build_flows_mcp_server(
        token="test",
        tenant_id=uuid4(),
        binding=AuthoringChatBinding(
            flow_id=uuid4(), editing=True, published_version=None
        ),
        sketch_enabled=True,
    )
    proxy = mcp_proxy_session.MCPProxySession([server])
    client = AsyncMock()
    client.call_tool.return_value = {"content": [{"type": "text", "text": "ok"}]}
    monkeypatch.setattr(proxy, "_get_or_create_client", AsyncMock(return_value=client))
    return proxy, client.call_tool


@pytest.mark.usefixtures("declared_capabilities")
@pytest.mark.parametrize("second", ["sketch_flow", "read_run"])
async def test_non_streaming_flow_conflicts_are_checked_before_the_call_limit(
    monkeypatch, second
):
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=1)
    proxy, call = await _flow_proxy(monkeypatch)
    response = _response(
        tool_calls=[
            _response_tool_call("edit", "{}", "flows__update_step"),
            _response_tool_call("other", "{}", f"flows__{second}"),
        ],
        finish_reason="tool_calls",
    )
    with patch.object(
        tenant_model_adapter,
        "_acompletion_call",
        AsyncMock(side_effect=[response, _response(content="done")]),
    ) as complete:
        await _make_completion_adapter().get_response(
            context=SimpleNamespace(), model_kwargs={}, mcp_proxy=proxy
        )
    call.assert_awaited_once_with(second, {})
    assert _tool_result(complete.await_args.kwargs["messages"], "edit")["error"]


@pytest.mark.parametrize("can_ask", [False, True])
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("update_step", "sketch_flow"),
        ("update_step", "read_run"),
        ("run_flow", "sketch_flow"),
    ],
)
async def test_streamed_flow_conflicts_are_checked_before_approval_and_call_limit(
    monkeypatch, first, second, can_ask
):
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=1)
    proxy, call = await _flow_proxy(monkeypatch)
    manager = _deciding(approved=True)
    messages = []
    await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="act", tool_name=f"flows__{first}", arguments="{}"
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="other",
                tool_name=f"flows__{second}",
                arguments="{}",
                finish_reason="tool_calls",
            ),
        ],
        messages,
        proxy=proxy,
        require_tool_approval=False,
        approval_manager=manager if can_ask else None,
        approval_context=_approval_context() if can_ask else None,
    )
    manager.request_approval.assert_not_awaited()
    call.assert_awaited_once_with(second, {})
    assert _tool_result(messages, "act")["error"]


def _run_summary(run, *, missing=False, next_offset=None):
    return {
        "content": [{"type": "text", "text": "summary"}],
        "structured_content": {
            "run_id": run,
            "missing_step_ids": [str(uuid4())] if missing else [],
            "offset": 0,
            "next_offset": next_offset,
            "draft_revision": 5,
        },
    }


@pytest.mark.parametrize(
    ("missing", "next_offset", "revision", "refusal"),
    [
        (True, None, 5, "no longer exists"),
        (False, 4000, 5, "Read all pages"),
        (False, None, 6, "current revision"),
        (False, None, 5, None),
    ],
)
async def test_publish_after_a_run_read_asks_only_if_it_can_proceed(
    monkeypatch, missing, next_offset, revision, refusal
):
    proxy, call = await _flow_proxy(monkeypatch)
    run = str(uuid4())
    call.side_effect = [
        _run_summary(run, missing=missing, next_offset=next_offset),
        call.return_value,
    ]
    manager = _deciding(approved=True)
    messages = []
    _, completions = await _confirming_round(
        [
            _tool_call_chunk(
                tool_name="flows__read_run", arguments=json.dumps({"run_id": run})
            )
        ],
        messages,
        next_round=[
            _tool_call_chunk(
                tool_call_id="publish",
                tool_name="flows__publish_flow",
                arguments=json.dumps({"expected_revision": revision}),
            )
        ],
        proxy=proxy,
        approval_manager=manager,
        approval_context=_approval_context(),
    )
    if refusal:
        manager.request_approval.assert_not_awaited()
        assert not _events(completions, ResponseType.TOOL_APPROVAL_REQUIRED)
        assert _statuses_of(completions, "publish") == ["denied"]
        assert refusal in _tool_result(messages, "publish")["error"]
        call.assert_awaited_once_with("read_run", {"run_id": run})
    else:
        manager.request_approval.assert_awaited_once()
        (asked,) = _events(completions, ResponseType.TOOL_APPROVAL_REQUIRED)
        (publication,) = asked.tool_calls_metadata or []
        assert publication.tool_call_id == "publish"
        call.assert_awaited_with("publish_flow", {"expected_revision": revision})


@pytest.mark.usefixtures("declared_capabilities")
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("malformed", [False, True])
async def test_run_read_over_the_call_limit_still_blocks_a_later_edit(
    monkeypatch, streaming, malformed
):
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=3)
    proxy, call = await _flow_proxy(monkeypatch)
    edit = json.dumps(
        {
            "expected_revision": 5,
            "step_id": str(uuid4()),
            "changes": {"user_description": "Summary"},
        }
    )
    run = str(uuid4())
    call.return_value = _run_summary(run)
    admitted = json.dumps({"run_id": run})
    withheld = "{bad" if malformed else json.dumps({"run_id": str(uuid4())})
    calls = [
        ("start", "flows__read_run", admitted),
        ("run", "flows__read_run", withheld),
        ("edit", "flows__update_step", edit),
    ]
    retry = ("retry", "flows__update_step", edit)
    if streaming:
        messages = []
        await _confirming_round(
            [
                _tool_call_delta_chunk(
                    index=index,
                    tool_call_id=call_id,
                    tool_name=tool,
                    arguments=args,
                    finish_reason="tool_calls" if call_id == "edit" else None,
                )
                for index, (call_id, tool, args) in enumerate(calls)
            ],
            messages,
            next_round=[
                _tool_call_chunk(
                    tool_call_id=retry[0], tool_name=retry[1], arguments=retry[2]
                )
            ],
            proxy=proxy,
        )
    else:
        responses = [
            _response(
                tool_calls=[
                    _response_tool_call(call_id, args, tool)
                    for call_id, tool, args in batch
                ],
                finish_reason="tool_calls",
            )
            for batch in (calls, [retry])
        ]
        with patch.object(
            tenant_model_adapter,
            "_acompletion_call",
            AsyncMock(side_effect=[*responses, _response(content="done")]),
        ) as complete:
            await _make_completion_adapter().get_response(
                context=SimpleNamespace(), model_kwargs={}, mcp_proxy=proxy
            )
        messages = complete.await_args.kwargs["messages"]

    call.assert_awaited_once_with("read_run", {"run_id": run})
    assert _tool_result(messages, "run") == {"error": TOOL_CALL_LIMIT_MESSAGE}
    assert "separate round" in _tool_result(messages, "edit")["error"]
    assert "Draft edit refused" in _tool_result(messages, "retry")["error"]


@pytest.mark.usefixtures("declared_capabilities")
@pytest.mark.parametrize("streaming", [False, True])
async def test_duplicate_sketch_leaves_room_for_a_read(monkeypatch, streaming):
    _cap_tool_calls(monkeypatch, per_round=2, per_turn=2)
    proxy, call = await _flow_proxy(monkeypatch)
    calls = [
        ("first", "flows__sketch_flow"),
        ("duplicate", "flows__sketch_flow"),
        ("read", "flows__read_flow"),
    ]
    if streaming:
        messages = []
        await _confirming_round(
            [
                _tool_call_delta_chunk(
                    index=index,
                    tool_call_id=call_id,
                    tool_name=tool,
                    arguments="{}",
                    finish_reason="tool_calls" if call_id == "read" else None,
                )
                for index, (call_id, tool) in enumerate(calls)
            ],
            messages,
            proxy=proxy,
            approval_manager=_deciding(approved=True),
            approval_context=_approval_context(),
        )
    else:
        response = _response(
            tool_calls=[_response_tool_call(i, "{}", tool) for i, tool in calls],
            finish_reason="tool_calls",
        )
        with patch.object(
            tenant_model_adapter,
            "_acompletion_call",
            AsyncMock(side_effect=[response, _response(content="done")]),
        ) as complete:
            await _make_completion_adapter().get_response(
                context=SimpleNamespace(), model_kwargs={}, mcp_proxy=proxy
            )
        messages = complete.await_args.kwargs["messages"]
    assert [entry.args for entry in call.await_args_list] == [
        ("sketch_flow", {}),
        ("read_flow", {}),
    ]
    assert "Only one proposal" in _tool_result(messages, "duplicate")["error"]


async def test_duplicate_sketch_after_an_error_can_retry_only_next_round(monkeypatch):
    proxy, call = await _flow_proxy(monkeypatch)
    call.return_value = {"is_error": True, "content": []}
    first, duplicate = await proxy.call_tools_parallel(
        [("flows__sketch_flow", {}), ("flows__sketch_flow", {})]
    )
    assert first["is_error"]
    assert duplicate["is_error"]
    call.assert_awaited_once_with("sketch_flow", {})
    call.return_value = {"content": [{"type": "text", "text": "ok"}]}
    assert (await proxy.call_tool("flows__update_step", {}))["is_error"]
    (retry,) = await proxy.call_tools_parallel([("flows__sketch_flow", {})])
    assert not retry.get("is_error")
    assert call.await_count == 2


async def test_an_edit_leaves_the_last_call_for_another_edit_not_a_sketch(monkeypatch):
    _cap_tool_calls(monkeypatch, per_round=2, per_turn=2)
    proxy, call = await _flow_proxy(monkeypatch)
    messages = []
    await _confirming_round(
        [
            _tool_call_chunk(
                tool_name="flows__update_step", arguments='{"expected_revision":1}'
            )
        ],
        messages,
        next_round=[
            _tool_call_delta_chunk(
                index=0,
                tool_call_id="sketch",
                tool_name="flows__sketch_flow",
                arguments="{}",
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="edit",
                tool_name="flows__update_step",
                arguments='{"expected_revision":2}',
                finish_reason="tool_calls",
            ),
        ],
        proxy=proxy,
        approval_manager=_deciding(approved=True),
        approval_context=_approval_context(),
    )
    assert [entry.args for entry in call.await_args_list] == [
        ("update_step", {"expected_revision": 1}),
        ("update_step", {"expected_revision": 2}),
    ]
    assert "already attempted" in _tool_result(messages, "sketch")["error"]


async def test_a_call_outside_the_budget_never_asks_for_approval(monkeypatch):
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=3)
    manager = _decided()
    messages = []
    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0,
                tool_call_id="read",
                tool_name="flows__read_flow",
                arguments="{}",
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="run",
                tool_name="flows__run_flow",
                arguments="{}",
                finish_reason="tool_calls",
            ),
        ],
        messages,
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )
    manager.request_approval.assert_not_awaited()
    assert not _events(completions, ResponseType.TOOL_APPROVAL_REQUIRED)
    assert proxy.calls == [[("flows__read_flow", {})]]
    assert _tool_result(messages, "run") == {"error": TOOL_CALL_LIMIT_MESSAGE}
    # Absent from the decisions event; its only record is the refusal.
    assert _statuses_of(completions, "run") == ["failed"]


async def test_an_unavailable_confirmation_leaves_room_for_an_unattended_read(
    monkeypatch,
):
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=3)
    messages = []
    proxy, _ = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="run", tool_name="flows__run_flow", arguments="{}"
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="read",
                tool_name="flows__read_flow",
                arguments="{}",
                finish_reason="tool_calls",
            ),
        ],
        messages,
        require_tool_approval=False,
        approval_manager=None,
        approval_context=None,
    )
    assert (
        _tool_result(messages, "run")
        == tenant_model_adapter.CONFIRMATION_UNAVAILABLE_RESULT
    )
    assert proxy.calls == [[("flows__read_flow", {})]]


async def test_declining_an_approval_preserves_the_turn_budget_for_a_later_request(
    monkeypatch,
):
    _cap_tool_calls(monkeypatch, per_round=1, per_turn=1)
    manager = _decided(ToolApprovalDecision(tool_call_id="run", approved=False))
    messages = []
    proxy, completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="run", tool_name="flows__run_flow", arguments="{}"
            ),
            _tool_call_delta_chunk(
                index=1,
                tool_call_id="read",
                tool_name="flows__read_flow",
                arguments="{}",
                finish_reason="tool_calls",
            ),
        ],
        messages,
        next_round=[
            _tool_call_chunk(
                tool_call_id="retry", tool_name="flows__read_flow", arguments="{}"
            )
        ],
        require_tool_approval=False,
        approval_manager=manager,
        approval_context=_approval_context(),
    )
    assert manager.request_approval.await_args.kwargs["tool_call_ids"] == ["run"]
    assert _tool_result(messages, "run")["denied"]
    assert _tool_result(messages, "read") == {"error": TOOL_CALL_LIMIT_MESSAGE}
    assert proxy.calls == [[("flows__read_flow", {})]]
    # The window cut "read" before the person decided: it is not listed as
    # decided, only refused over the limit.
    assert _statuses_of(completions, "read") == ["failed"]


async def test_required_approval_asks_about_external_and_confirmation_calls_at_once():
    manager = _decided(
        ToolApprovalDecision(tool_call_id="call_ext", approved=True),
        ToolApprovalDecision(tool_call_id="call_run", approved=True),
    )

    proxy, _completions = await _confirming_round(
        [
            _tool_call_delta_chunk(
                index=0, tool_call_id="call_ext", tool_name="server__tool"
            ),
            _tool_call_delta_chunk(index=0, arguments="{}"),
            _tool_call_delta_chunk(
                index=1, tool_call_id="call_run", tool_name="flows__run_flow"
            ),
            _tool_call_delta_chunk(index=1, arguments="{}", finish_reason="tool_calls"),
        ],
        [],
        require_tool_approval=True,
        approval_manager=manager,
        approval_context=_approval_context(),
    )

    manager.request_approval.assert_awaited_once()
    assert manager.request_approval.await_args.kwargs["tool_call_ids"] == [
        "call_ext",
        "call_run",
    ]
    assert proxy.calls == [[("server__tool", {}), ("flows__run_flow", {})]]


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
