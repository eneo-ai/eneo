from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import anyio
import pytest

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModel,
    Context,
    GeneratedFile,
    ResponseType,
    ToolCallMetadata,
)
from eneo.completion_models.infrastructure.completion_service import (
    CompletionService,
    _name_app_views,
)
from eneo.completion_models.infrastructure.context_builder import ContextBuilder
from eneo.main import stream_lifecycle


class _DummyContextBuilder:
    def build_context(self, **kwargs):
        return Context(input=kwargs.get("input_str", ""), token_count=0)


class _DummyAdapter:
    def __init__(self, model: CompletionModel):
        self.model = model
        self.litellm_model = "dummy/model"

    def get_token_limit_of_model(self) -> int:
        return self.model.token_limit

    def get_model_route(self) -> str:
        return self.litellm_model

    async def prepare_streaming(self, **kwargs):
        return SimpleNamespace(_eneo_context={"has_tools": False})

    async def iterate_stream(self, **kwargs):
        pending_approval_ids = kwargs.get("pending_approval_ids")
        assert pending_approval_ids is not None
        pending_approval_ids.add("approval-123")
        yield Completion(response_type=ResponseType.TEXT, text="hello")


def _make_completion_model() -> CompletionModel:
    now = datetime.now(timezone.utc)
    return CompletionModel(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="dummy-model",
        nickname="dummy",
        family="openai",
        max_input_tokens=8000,
        max_output_tokens=4000,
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


@pytest.mark.asyncio
async def test_streaming_wrapper_cancels_pending_approval_ids():
    completion_model = _make_completion_model()
    adapter = _DummyAdapter(model=completion_model)

    service = CompletionService(
        context_builder=_DummyContextBuilder(),
        tenant=SimpleNamespace(id=uuid4()),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    service._get_adapter = AsyncMock(return_value=adapter)

    conversation_session = SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        assistant=SimpleNamespace(id=uuid4()),
        questions=[],
    )

    approval_manager = AsyncMock()
    approval_manager.cancel_approval = AsyncMock(return_value=True)

    with patch(
        "eneo.completion_models.infrastructure.completion_service.get_approval_manager",
        return_value=approval_manager,
    ):
        response = await service.get_response(
            model=completion_model,
            text_input="hi",
            session=conversation_session,
            stream=True,
            require_tool_approval=True,
        )
        chunks = [chunk async for chunk in response.completion]

    assert chunks
    assert chunks[0].response_type == ResponseType.TEXT
    assert chunks[0].text == "hello"
    approval_manager.cancel_approval.assert_awaited_once_with("approval-123")


@pytest.mark.asyncio
async def test_estimated_context_overflow_is_still_sent_to_provider():
    completion_model = _make_completion_model()
    completion_model.max_input_tokens = 1
    adapter = _DummyAdapter(model=completion_model)
    adapter.prepare_streaming = AsyncMock(
        return_value=SimpleNamespace(_eneo_context={"has_tools": False})
    )

    service = CompletionService(
        context_builder=ContextBuilder(),
        tenant=SimpleNamespace(id=uuid4()),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    service._get_adapter = AsyncMock(return_value=adapter)

    response = await service.get_response(
        model=completion_model,
        text_input="This request is intentionally longer than one token.",
        stream=True,
    )

    assert response.total_token_count > completion_model.token_limit
    adapter.prepare_streaming.assert_awaited_once()
    assert (
        adapter.prepare_streaming.await_args.kwargs["context"].token_count
        == response.total_token_count
    )


@pytest.mark.asyncio
async def test_non_streaming_uses_adapter_cumulative_input_estimate():
    completion_model = _make_completion_model()
    adapter = _DummyAdapter(model=completion_model)
    adapter.get_response = AsyncMock(
        return_value=Completion(
            text="ok",
            input_token_estimate=321,
        )
    )

    service = CompletionService(
        context_builder=_DummyContextBuilder(),
        tenant=SimpleNamespace(id=uuid4()),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    service._get_adapter = AsyncMock(return_value=adapter)

    response = await service.get_response(
        model=completion_model,
        text_input="hi",
    )

    assert response.total_token_count == 321


async def test_generated_image_chunks_pass_through_tool_call_handling():
    """MCP image blocks reach the ask path as FILES chunks, in stream order."""
    completion_model = _make_completion_model()
    image = GeneratedFile(data=b"\x89PNG", mime_type="image/png")

    class _ImageAdapter(_DummyAdapter):
        async def iterate_stream(self, **kwargs):
            yield Completion(response_type=ResponseType.FILES, image=image)
            yield Completion(
                response_type=ResponseType.TOOL_CALL, tool_calls_metadata=[]
            )
            yield Completion(response_type=ResponseType.TEXT, text="done")

    service = CompletionService(
        context_builder=_DummyContextBuilder(),
        tenant=SimpleNamespace(id=uuid4()),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    service._get_adapter = AsyncMock(return_value=_ImageAdapter(model=completion_model))

    response = await service.get_response(
        model=completion_model,
        text_input="draw a cat",
        session=SimpleNamespace(
            id=uuid4(),
            user_id=uuid4(),
            assistant=SimpleNamespace(id=uuid4()),
            questions=[],
        ),
        stream=True,
    )
    chunks = [chunk async for chunk in response.completion]

    assert [chunk.response_type for chunk in chunks] == [
        ResponseType.FILES,
        ResponseType.TOOL_CALL,
        ResponseType.TEXT,
    ]
    assert chunks[0].image is image


async def test_adapter_events_without_text_reach_the_caller():
    """Typed adapter events pass through whether or not they carry text; an
    approval timeout must reach the chat so the pending approval resolves."""
    completion_model = _make_completion_model()
    tools = [
        ToolCallMetadata(server_name="files", tool_name="read", tool_call_id="call-1")
    ]

    class _ApprovalAdapter(_DummyAdapter):
        async def iterate_stream(self, **kwargs):
            yield Completion(
                response_type=ResponseType.TOOL_APPROVAL_REQUIRED,
                approval_id="approval-1",
                tool_calls_metadata=tools,
            )
            yield Completion(
                response_type=ResponseType.TOOL_APPROVAL_TIMEOUT,
                approval_id="approval-1",
                tool_calls_metadata=tools,
            )
            yield Completion(
                response_type=ResponseType.TOOL_CALL, tool_calls_metadata=tools
            )
            yield Completion(text="Okej.")
            yield Completion()
            yield Completion(text="", stop=True)

    service = CompletionService(
        context_builder=_DummyContextBuilder(),
        tenant=SimpleNamespace(id=uuid4()),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    service._get_adapter = AsyncMock(
        return_value=_ApprovalAdapter(model=completion_model)
    )

    response = await service.get_response(
        model=completion_model,
        text_input="read a.txt",
        session=SimpleNamespace(
            id=uuid4(),
            user_id=uuid4(),
            assistant=SimpleNamespace(id=uuid4()),
            questions=[],
        ),
        stream=True,
    )
    chunks = [chunk async for chunk in response.completion]

    # The empty untyped chunk carries nothing and is the only one dropped.
    assert [(chunk.response_type, chunk.stop) for chunk in chunks] == [
        (ResponseType.TOOL_APPROVAL_REQUIRED, False),
        (ResponseType.TOOL_APPROVAL_TIMEOUT, False),
        (ResponseType.TOOL_CALL, False),
        (ResponseType.TEXT, False),
        (None, True),
    ]


class _ViewProxy:
    """Proxy whose ``weather__get_weather`` tool has an approved view."""

    def __init__(self, *, fails: bool = False):
        self.fails = fails
        self.view = SimpleNamespace(
            view_id=uuid4(), mcp_server_id=uuid4(), ui_meta={"prefersBorder": True}
        )

    async def approved_app_view(self, prefixed_tool_name: str):
        if self.fails:
            raise RuntimeError("database unavailable")
        return self.view if prefixed_tool_name == "weather__get_weather" else None


def _tool_call_chunk(**call) -> Completion:
    return Completion(
        response_type=ResponseType.TOOL_CALL,
        tool_calls_metadata=[
            ToolCallMetadata(server_name="weather", tool_name="get_weather", **call)
        ],
    )


async def test_view_is_named_on_a_call_from_the_moment_it_is_announced():
    proxy = _ViewProxy()
    pending = _tool_call_chunk(
        mcp_tool_name="weather__get_weather", result_status="pending"
    )

    await _name_app_views(pending, proxy)

    assert pending.tool_calls_metadata[0].app_view == {
        "view_id": str(proxy.view.view_id),
        "mcp_server_id": str(proxy.view.mcp_server_id),
        "ui": {"prefersBorder": True},
    }


async def test_call_of_a_tool_without_a_view_is_left_as_it_is():
    chunk = _tool_call_chunk(mcp_tool_name="weather__get_forecast")

    await _name_app_views(chunk, _ViewProxy())

    assert chunk.tool_calls_metadata[0].app_view is None


async def test_failed_view_lookup_never_breaks_the_answer():
    chunk = _tool_call_chunk(mcp_tool_name="weather__get_weather")

    await _name_app_views(chunk, _ViewProxy(fails=True))

    assert chunk.tool_calls_metadata[0].app_view is None


async def test_proxy_that_knows_no_views_is_harmless():
    chunk = _tool_call_chunk(mcp_tool_name="weather__get_weather")

    await _name_app_views(chunk, object())
    await _name_app_views(chunk, None)

    assert chunk.tool_calls_metadata[0].app_view is None


def _conversation_session() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        assistant=SimpleNamespace(id=uuid4()),
        questions=[],
    )


def _service(adapter: object) -> CompletionService:
    service = CompletionService(
        context_builder=_DummyContextBuilder(),
        tenant=SimpleNamespace(id=uuid4()),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    service._get_adapter = AsyncMock(return_value=adapter)
    return service


@pytest.mark.asyncio
async def test_closing_the_completion_runs_stream_cleanup_on_the_same_task():
    """A client abort closes the typed stream; the wrapper behind it must clean
    up right away, on the consumer's task."""
    completion_model = _make_completion_model()
    service = _service(_DummyAdapter(model=completion_model))

    cancelled_on: list[asyncio.Task[object] | None] = []
    approval_manager = AsyncMock()
    approval_manager.cancel_approval = AsyncMock(
        side_effect=lambda _id: cancelled_on.append(asyncio.current_task())
    )

    with patch(
        "eneo.completion_models.infrastructure.completion_service.get_approval_manager",
        return_value=approval_manager,
    ):
        response = await service.get_response(
            model=completion_model,
            text_input="hi",
            session=_conversation_session(),
            stream=True,
            require_tool_approval=True,
        )
        assert (await anext(response.completion)).text == "hello"
        await response.completion.aclose()

    assert cancelled_on == [asyncio.current_task()]


@pytest.mark.asyncio
async def test_closing_the_completion_closes_the_adapter_stream_at_once():
    """The adapter's generator holds the provider stream; closing the typed
    completion must close it right away, not leave it to the GC."""
    closed_on: list[asyncio.Task[object] | None] = []

    class TrackingAdapter(_DummyAdapter):
        async def iterate_stream(self, **kwargs):
            try:
                async for chunk in super().iterate_stream(**kwargs):
                    yield chunk
                    yield chunk
            finally:
                closed_on.append(asyncio.current_task())

    completion_model = _make_completion_model()
    service = _service(TrackingAdapter(model=completion_model))

    response = await service.get_response(
        model=completion_model, text_input="hi", stream=True
    )
    await anext(response.completion)
    await response.completion.aclose()

    assert closed_on == [asyncio.current_task()]


class _ClosableStream:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _FakeProxy:
    def __init__(self) -> None:
        self.closed = False

    def allow_file_references(self, *args, **kwargs) -> None:
        pass

    def set_document_template(self, reference) -> None:
        pass

    def keep_document_text(self) -> None:
        pass

    def note_conversation_documents(self, file_ids) -> None:
        pass

    def note_assistant_attachments(self, file_ids) -> None:
        pass

    async def prepare_tools_for_context(self) -> None:
        pass

    def get_tool_count(self) -> int:
        return 0

    def get_tools_for_llm(self) -> list[dict[str, object]]:
        return []

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_closing_an_unstarted_completion_releases_what_was_prepared():
    """The provider request and the MCP proxy exist before the response starts.
    A body that never iterates must still release them."""
    prepared = _ClosableStream()
    proxy = _FakeProxy()

    class PreparingAdapter(_DummyAdapter):
        async def prepare_streaming(self, **kwargs):
            return SimpleNamespace(stream=prepared, _eneo_context={"has_tools": False})

    completion_model = _make_completion_model()
    service = _service(PreparingAdapter(model=completion_model))
    service._mcp_proxy_factory = SimpleNamespace(create=lambda *a, **k: proxy)

    response = await service.get_response(
        model=completion_model,
        text_input="hi",
        stream=True,
        mcp_servers=[SimpleNamespace(id=uuid4(), name="server", is_enabled=True)],
    )
    await response.completion.aclose()

    assert prepared.closed
    assert proxy.closed


@pytest.mark.asyncio
async def test_unstarted_metered_widget_stream_closes_the_dispatched_provider(
    monkeypatch,
):
    from eneo.completion_models.domain.execution_budget import ExecutionBudget
    from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
        _acompletion_call,
    )
    from eneo.widgets.application.widget_question_tokens import WidgetQuestionTokens

    provider = _ClosableStream()
    monkeypatch.setattr(
        "eneo.model_providers.infrastructure.litellm_transport.acompletion",
        AsyncMock(return_value=provider),
    )

    class PreparingAdapter(_DummyAdapter):
        async def prepare_streaming(self, **kwargs):
            stream = await _acompletion_call(
                model="gpt-4",
                messages=[{"role": "user", "content": "Hello"}],
                stream=True,
            )
            return SimpleNamespace(stream=stream, _eneo_context={"has_tools": False})

    model = _make_completion_model()
    service = _service(PreparingAdapter(model=model))
    tokens = WidgetQuestionTokens(1000)
    with tokens.bind(), ExecutionBudget().bind():
        response = await service.get_response(model=model, text_input="hi", stream=True)
        await response.completion.aclose()
    assert provider.closed
    assert len(tokens.calls) == 1 and not tokens.calls[0].finished


@pytest.mark.asyncio
async def test_a_failing_prepared_stream_close_still_releases_the_proxy():
    proxy = _FakeProxy()

    class _BrokenStream:
        async def aclose(self) -> None:
            raise RuntimeError("provider close failed")

    class PreparingAdapter(_DummyAdapter):
        async def prepare_streaming(self, **kwargs):
            return SimpleNamespace(
                stream=_BrokenStream(), _eneo_context={"has_tools": False}
            )

    completion_model = _make_completion_model()
    service = _service(PreparingAdapter(model=completion_model))
    service._mcp_proxy_factory = SimpleNamespace(create=lambda *a, **k: proxy)

    response = await service.get_response(
        model=completion_model,
        text_input="hi",
        stream=True,
        mcp_servers=[SimpleNamespace(id=uuid4(), name="server", is_enabled=True)],
    )
    await response.completion.aclose()

    assert proxy.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_externally", [False, True])
async def test_a_shielded_prepared_stream_cannot_delay_the_proxy_cleanup(
    monkeypatch: pytest.MonkeyPatch, cancel_externally: bool
):
    monkeypatch.setattr(stream_lifecycle, "FINALIZATION_BUDGET_SECONDS", 0.02)
    proxy = _FakeProxy()
    cancelled = False
    started = asyncio.Event()

    class ShieldedStream:
        async def aclose(self) -> None:
            nonlocal cancelled
            started.set()
            with anyio.CancelScope(shield=True):
                try:
                    await asyncio.sleep(0.2)
                except asyncio.CancelledError:
                    cancelled = True

    class PreparingAdapter(_DummyAdapter):
        async def prepare_streaming(self, **kwargs):
            return SimpleNamespace(stream=ShieldedStream())

    completion_model = _make_completion_model()
    service = _service(PreparingAdapter(model=completion_model))
    service._mcp_proxy_factory = SimpleNamespace(create=lambda *a, **k: proxy)
    response = await service.get_response(
        model=completion_model,
        text_input="hi",
        stream=True,
        mcp_servers=[SimpleNamespace(id=uuid4(), name="server", is_enabled=True)],
    )
    if cancel_externally:
        closing = asyncio.create_task(response.completion.aclose())
        await started.wait()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
    else:
        await response.completion.aclose()

    assert cancelled
    assert proxy.closed
