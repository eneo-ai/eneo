"""``get_response`` tells the context builder what the present is.

Every caller gets the date unless it opts out, a chat turn can also ask for
the time each message was sent, and what is stated never depends on who is
asking.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModel,
    Context,
    ResponseType,
)
from eneo.completion_models.domain.ambient_context import AmbientContext
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.main.config import get_settings


class _RecordingContextBuilder:
    def __init__(self):
        self.kwargs: dict = {}

    def build_context(self, **kwargs):
        self.kwargs = kwargs
        return Context(input=kwargs.get("input_str", ""), token_count=0)


class _DummyAdapter:
    def __init__(self, model: CompletionModel):
        self.model = model

    def get_token_limit_of_model(self) -> int:
        return 8000

    def get_model_route(self) -> str:
        return "dummy/model"

    async def prepare_streaming(self, **kwargs):
        return SimpleNamespace(_eneo_context={"has_tools": False})

    async def iterate_stream(self, **kwargs):
        yield Completion(response_type=ResponseType.TEXT, text="hello")


def _model() -> CompletionModel:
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


async def _given_to_builder(
    *, zone: str = "Europe/Stockholm", user=None, tenant=None, **kwargs
) -> dict:
    builder = _RecordingContextBuilder()
    service = CompletionService(
        context_builder=builder,
        tenant=tenant or SimpleNamespace(id=uuid4()),
        user=user,
        config=get_settings().model_copy(update={"default_timezone": zone}),
        session=AsyncMock(),
        redis_client=AsyncMock(),
    )
    model = _model()
    service._get_adapter = AsyncMock(return_value=_DummyAdapter(model))  # type: ignore[method-assign]
    response = await service.get_response(
        model=model, text_input="hi", stream=True, **kwargs
    )
    _ = [chunk async for chunk in response.completion]
    return builder.kwargs


async def _ambient_given_to_builder(**kwargs) -> AmbientContext | None:
    return (await _given_to_builder(**kwargs))["ambient"]


async def test_a_completion_states_the_present_in_the_configured_zone():
    ambient = await _ambient_given_to_builder(zone="Asia/Kolkata")

    assert ambient is not None
    assert ambient.now.utcoffset() == timedelta(hours=5, minutes=30)
    assert abs(datetime.now(timezone.utc) - ambient.now) < timedelta(minutes=1)
    assert "Local time zone: Asia/Kolkata (UTC+05:30)." in ambient.date_line()


async def test_a_caller_can_leave_the_date_out():
    assert await _ambient_given_to_builder(state_date=False) is None


async def test_message_times_are_stated_only_when_the_caller_asks_for_them():
    assert (await _given_to_builder())["turn_times"] is False
    assert (await _given_to_builder(state_turn_times=True))["turn_times"] is True


async def test_a_context_the_caller_shows_the_reader_is_the_one_stated():
    shown = AmbientContext.at(
        timezone="Europe/Stockholm",
        instant=datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc),
    )

    assert await _ambient_given_to_builder(ambient=shown) is shown
    assert await _ambient_given_to_builder(ambient=shown, state_date=False) is None


async def test_nothing_about_the_asker_or_the_organisation_is_stated():
    # A widget visitor acts through a synthetic user whose name and role are
    # internal labels; none of it, nor the tenant, may reach the prompt.
    visitor = SimpleNamespace(
        id=uuid4(),
        username="Widget visitor (kontaktcenter-intern)",
        email="visitor-1a2b3c4d5e6f@widget-visitor.eneo",
        roles=[SimpleNamespace(name="Widget Visitor Role (Testwidget HR)")],
    )
    tenant = SimpleNamespace(
        id=uuid4(), name="exempelkommun-prod", display_name="Exempelkommun"
    )

    ambient = await _ambient_given_to_builder(user=visitor, tenant=tenant)

    assert ambient is not None
    line = ambient.date_line().lower()
    for label in ("visitor", "kontaktcenter", "testwidget", "exempelkommun", "@"):
        assert label not in line
