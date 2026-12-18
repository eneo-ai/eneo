"""Capability markers attached to a space: one per purpose."""

from uuid import uuid4

import pytest

from eneo.main.exceptions import BadRequestException
from eneo.mcp_servers.domain.entities.mcp_server import (
    CAPABILITY_PURPOSES,
    MCPServer,
)
from eneo.spaces.space_service import SpaceService


def _server(purpose: str) -> MCPServer:
    return MCPServer(
        id=uuid4(),
        tenant_id=uuid4(),
        name=f"{purpose} {uuid4().hex[:4]}",
        http_url="http://server.example/mcp",
        purpose=purpose,
    )


def _service() -> SpaceService:
    return SpaceService.__new__(SpaceService)


async def test_one_marker_per_purpose_is_accepted():
    servers = [_server("general"), _server("general")] + [
        _server(purpose) for purpose in CAPABILITY_PURPOSES
    ]

    await _service()._validate_capability_markers(servers, None)


async def test_second_marker_for_same_purpose_is_rejected():
    purpose = CAPABILITY_PURPOSES[0]
    servers = [_server(purpose), _server(purpose)]

    with pytest.raises(BadRequestException, match=purpose):
        await _service()._validate_capability_markers(servers, None)


async def test_classification_dry_run_reports_unavailable_capability_without_removing_selection(
    monkeypatch,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from eneo.mcp_servers.domain.capabilities import CapabilityAvailability

    assistant = SimpleNamespace(
        id=uuid4(),
        enabled_capabilities=["image_generation"],
        completion_model=None,
        embedding_model_id=None,
    )
    space = SimpleNamespace(
        changes_security_level=lambda classification: True,
        enabled_capabilities=["image_generation"],
        available_capabilities=[
            CapabilityAvailability(purpose="image_generation", available=True)
        ],
        completion_models=[],
        embedding_models=[],
        transcription_models=[],
        mcp_servers=[],
        assistants=[assistant],
        default_assistant=None,
        group_chats=[],
        apps=[],
        services=[],
        update=Mock(),
    )
    service = _service()
    service.get_space = AsyncMock(return_value=space)
    service._get_actor = Mock(return_value=SimpleNamespace(can_edit_space=lambda: True))
    service.security_classification_service = SimpleNamespace(
        get_security_classification=AsyncMock(return_value=SimpleNamespace(id=uuid4()))
    )
    service.repo = SimpleNamespace(session=Mock())
    service.user = SimpleNamespace(tenant_id=uuid4())
    monkeypatch.setattr(
        "eneo.mcp_servers.application.capability_resolver.capability_availability",
        AsyncMock(
            return_value=[
                CapabilityAvailability(
                    purpose="image_generation", available=False, reason="classification"
                )
            ]
        ),
    )

    result = await service.security_classification_impact_analysis(uuid4(), uuid4())

    assert result.affected_capabilities == ["image_generation"]
    assert result.space.enabled_capabilities == ["image_generation"]
    assert result.space.assistants == [assistant]
    assert result.space.available_capabilities[0].available is True
    assert result.affected_assistant_ids == frozenset({assistant.id})
    space.update.assert_not_called()


async def test_impact_preview_keeps_every_resource_list_and_accounts_for_default_seats():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    unsafe = SimpleNamespace(id=uuid4(), security_classification="low")
    safe = SimpleNamespace(id=uuid4(), security_classification="high")
    default = SimpleNamespace(
        id=uuid4(),
        completion_model=unsafe,
        enabled_capabilities=[],
        embedding_model_id=None,
    )
    assistant = SimpleNamespace(
        id=uuid4(),
        completion_model=safe,
        enabled_capabilities=[],
        embedding_model_id=None,
    )
    chat = SimpleNamespace(id=uuid4(), get_assistants=lambda: [default])
    app = SimpleNamespace(id=uuid4(), completion_model=unsafe, transcription_model=None)
    service_item = SimpleNamespace(id=uuid4(), completion_model=safe, groups=[])
    space = SimpleNamespace(
        changes_security_level=lambda classification: True,
        default_assistant=default,
        assistants=[assistant],
        group_chats=[chat],
        apps=[app],
        services=[service_item],
        completion_models=[unsafe, safe],
        embedding_models=[],
        transcription_models=[],
        mcp_servers=[],
        enabled_capabilities=[],
        available_capabilities=[],
        security_classification=None,
    )
    original = {
        key: list(value)
        for key, value in vars(space).items()
        if isinstance(value, list)
    }
    service = _service()
    service.get_space = AsyncMock(return_value=space)
    service._get_actor = Mock(return_value=SimpleNamespace(can_edit_space=lambda: True))
    service.security_classification_service = SimpleNamespace(
        get_security_classification=AsyncMock(
            return_value=SimpleNamespace(
                is_greater_than=lambda classification: classification == "low"
            )
        )
    )
    result = await service.security_classification_impact_analysis(uuid4(), uuid4())
    assert result.affected_group_chat_ids == frozenset({chat.id})
    assert result.affected_app_ids == frozenset({app.id})
    assert result.affected_service_ids == frozenset()
    assert space.security_classification is None
    assert {
        key: value for key, value in vars(space).items() if isinstance(value, list)
    } == original


def _classified(purpose: str, level: int) -> MCPServer:
    from eneo.security_classifications.domain.entities.security_classification import (
        SecurityClassification,
    )

    server = _server(purpose)
    server.security_classification = SecurityClassification(
        id=uuid4(),
        tenant_id=uuid4(),
        name=f"klass {level}",
        security_level=level,
        security_enabled=True,
    )
    return server


def _marker_service(monkeypatch, providers):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from eneo.mcp_servers.application import capability_resolver

    # Every purpose's providers in one list, as the one load returns them.
    lookup = AsyncMock(return_value=providers)
    monkeypatch.setattr(capability_resolver, "active_capability_providers", lookup)
    service = _service()
    service.repo = SimpleNamespace(session=None)
    service.user = SimpleNamespace(tenant_id=uuid4())
    return service, lookup


async def test_marker_is_rejected_when_no_provider_of_its_purpose_meets_the_space(
    monkeypatch,
):
    # The image provider meets the space; it must not vouch for web search.
    service, lookup = _marker_service(
        monkeypatch,
        [_classified("web_search", 0), _classified("image_generation", 2)],
    )

    with pytest.raises(BadRequestException, match="Security classification"):
        await service._validate_capability_markers(
            [_server("web_search"), _server("image_generation")],
            _classified("general", 1).security_classification,
        )
    assert lookup.await_count == 1


async def test_markers_meeting_the_space_pass_with_one_provider_load(monkeypatch):
    service, lookup = _marker_service(
        monkeypatch,
        [
            _classified("web_search", 0),
            _classified("web_search", 1),
            _classified("image_generation", 2),
        ],
    )

    await service._validate_capability_markers(
        [_server("general"), _server("web_search"), _server("image_generation")],
        _classified("general", 1).security_classification,
    )

    assert lookup.await_count == 1


async def test_markers_without_capabilities_load_no_providers(monkeypatch):
    service, lookup = _marker_service(monkeypatch, [_classified("web_search", 0)])

    await service._validate_capability_markers(
        [_server("general")], _classified("general", 1).security_classification
    )

    lookup.assert_not_awaited()
