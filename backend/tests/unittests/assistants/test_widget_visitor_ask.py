"""What AssistantService.ask runs for a widget visitor.

A visitor is a synthetic principal without a users row. The assistant serves
it as configured, knowledge tool included under the visitor's own scoped
token, less what needs a users row (generated files and the built-in image
provider), within the organisation’s widget policy.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from eneo.ai_models.completion_models.completion_model import GeneratedFile
from eneo.assistants.api.assistant_models import KnowledgeMode
from eneo.assistants.assistant_service import (
    VISITOR_CAPABILITY_PURPOSES,
    allowed_capability_purposes,
)
from eneo.mcp_servers.application.capability_resolver import CapabilityResolution
from eneo.mcp_servers.domain.entities.mcp_server import (
    INTERNAL_AUTH_TYPE,
    MCPServer,
    MCPServerTool,
)
from eneo.widgets.application.visitor_user import build_visitor_user
from eneo.widgets.domain.widget import Widget
from tests.fixtures import TEST_MODEL_CHATGPT, TEST_TENANT, TEST_USER
from tests.unittests.assistants.test_governance_policy_runtime import (
    _empty_skill_service,
    _runtime_service,
)

TOOL_MODEL = TEST_MODEL_CHATGPT.model_copy(update={"supports_tool_calling": True})


def _visitor(*, widget_policy=None, preview=False):
    widget = Widget.create(
        tenant_id=TEST_TENANT.id, space_id=uuid4(), target_id=uuid4(), name="w"
    ).model_copy(update={"id": uuid4()})
    tenant = TEST_TENANT.model_copy(update={"widget_policy": widget_policy or {}})
    return build_visitor_user(widget, uuid4(), tenant, preview=preview)


def _server(name: str, *tools: str, **kwargs) -> MCPServer:
    server_id = uuid4()
    return MCPServer(
        id=server_id,
        tenant_id=TEST_TENANT.id,
        name=name,
        http_url=f"https://{name}.example.test/mcp",
        tools=[
            MCPServerTool(
                mcp_server_id=server_id,
                name=tool,
                description=tool,
                id=uuid4(),
                enabled_override=True,
            )
            for tool in tools
        ],
        **kwargs,
    )


def _service(user, *, mcp_servers=(), capabilities=()):
    service, assistant, _ = _runtime_service(
        personal_default=False, skill_service=_empty_skill_service()
    )
    service.user = user
    assistant.completion_model = TOOL_MODEL
    assistant.mcp_servers = list(mcp_servers)
    assistant.enabled_capabilities = list(capabilities)
    space = service.space_repo.get_space_by_assistant.return_value
    if user.active_widget is not None:
        service.space_repo.get_widget_package_space = AsyncMock(return_value=space)
        assistant.deferred_attachment_metadata = ()
        assistant.for_widget_visitor.return_value = assistant
        assistant.id = user.active_widget.target_id
        space.id = user.active_widget.space_id
    space.enabled_capabilities = list(capabilities)
    space.security_classification = None
    return service, assistant


async def test_visitor_gets_the_knowledge_tool_under_its_own_identity():
    visitor = _visitor()
    service, assistant = _service(visitor)
    assistant.knowledge_mode = KnowledgeMode.TOOL
    assistant.has_knowledge.return_value = True

    with patch(
        "eneo.assistants.assistant_service.build_knowledge_mcp_server",
        new=AsyncMock(return_value=MagicMock()),
    ) as build_server:
        await service.ask(question="hello", assistant_id=assistant.id)

    build_server.assert_awaited_once()
    service.auth_service.create_scoped_mcp_token.assert_called_once_with(
        visitor,
        assistant_id=assistant.id,
        table_tools=False,
        widget_orchestrator_id=None,
        derived_from=visitor.credential,
    )
    assert (
        assistant.ask.await_args.kwargs["knowledge_mcp_server"]
        is build_server.return_value
    )


@pytest.mark.parametrize(
    ("allowed", "server_enabled", "tool_enabled", "offered"),
    [
        (True, True, True, True),
        (False, True, True, False),
        (True, False, True, False),
        (True, True, False, False),
    ],
)
async def test_visitor_follows_assistant_tools_within_the_widget_policy(
    allowed, server_enabled, tool_enabled, offered
):
    server = _server("casefiles", "search_cases")
    server.is_enabled = server_enabled
    server.tools[0].enabled_override = tool_enabled
    visitor = _visitor(widget_policy={"allow_external_tools": allowed})
    service, assistant = _service(visitor, mcp_servers=[server])

    await service.ask(question="hello", assistant_id=assistant.id)

    assert assistant.ask.await_args.kwargs["mcp_servers_override"] == (
        [server] if offered else []
    )


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("allow_external", [False, True])
def test_visitor_policy_controls_only_loaded_external_tools(preview, allow_external):
    context = _visitor(
        widget_policy={"allow_external_tools": allow_external}, preview=preview
    ).active_widget
    assert context is not None
    internal = _server("knowledge", is_internal=True)
    external = _server("cases", "read")
    unloaded = _server("unloaded", tools_loaded=False)

    assert context.preview is preview
    assert context.reachable_servers(
        [internal, external, unloaded], assistant_id=context.target_id
    ) == ([internal, external] if allow_external else [internal])
    assert "allow_external_tools" not in context.model_dump()


@pytest.mark.parametrize("web_search", [False, True])
def test_visitors_get_only_the_model_visible_part_of_a_mixed_server(web_search):
    context = _visitor(widget_policy={"allow_external_tools": True}).active_widget
    assert context is not None
    server = _server("library", "find", "render", "pending", "removed", "previous")
    find, render, pending, removed, previous = server.tools
    render.meta = {"ui": {"visibility": ["app"]}}
    pending.requires_approval = True
    pending.description = None
    removed.removed_from_remote = True
    previous.requires_approval = True
    previous.meta = {"ui": {"visibility": ["model"]}}

    [selected] = context.reachable_servers(
        [server], assistant_id=context.target_id, web_search=web_search
    )

    assert selected.tools == [find, previous]
    assert server.tools == [find, render, pending, removed, previous]


async def test_visitor_capabilities_are_web_search_from_an_external_provider():
    web_search = _server("search", "search_web", purpose="web_search")
    builtin_search = _server(
        "builtin-search", purpose="web_search", http_auth_type=INTERNAL_AUTH_TYPE
    )
    resolve = AsyncMock(
        return_value=CapabilityResolution(
            general_servers=[], capability_servers=[web_search, builtin_search]
        )
    )
    service, assistant = _service(
        _visitor(), capabilities=["web_search", "image_generation"]
    )

    with patch("eneo.assistants.assistant_service.resolve_capability_servers", resolve):
        await service.ask(question="hello", assistant_id=assistant.id)

    assert VISITOR_CAPABILITY_PURPOSES == {"web_search"}
    assert resolve.await_args.kwargs["allowed_purposes"] == {"web_search"}
    # Eneo's only built-in provider makes images, which a visitor cannot own.
    assert assistant.ask.await_args.kwargs["capability_mcp_servers"] == [web_search]
    service.auth_service.create_scoped_mcp_token.assert_not_called()


async def test_staff_keep_image_generation_and_built_in_providers():
    web_search = _server("search", purpose="web_search")
    builtin_images = _server(
        "images", purpose="image_generation", http_auth_type=INTERNAL_AUTH_TYPE
    )
    resolve = AsyncMock(
        return_value=CapabilityResolution(
            general_servers=[], capability_servers=[web_search, builtin_images]
        )
    )
    service, assistant = _service(
        TEST_USER, capabilities=["web_search", "image_generation"]
    )

    with (
        patch("eneo.assistants.assistant_service.resolve_capability_servers", resolve),
        patch(
            "eneo.assistants.assistant_service.with_live_builtin_tools",
            new=AsyncMock(return_value=[]),
        ),
    ):
        await service.ask(question="hello", assistant_id=assistant.id)

    # Staff keep every purpose their permissions allow, image generation
    # included; only visitors are held to the allowlist.
    allowed = resolve.await_args.kwargs["allowed_purposes"]
    assert allowed == allowed_capability_purposes(TEST_USER.permissions)
    assert {"web_search", "image_generation"} <= allowed
    offered = assistant.ask.await_args.kwargs["capability_mcp_servers"]
    assert [server.id for server in offered] == [web_search.id, builtin_images.id]


async def test_a_generated_image_is_never_saved_for_a_visitor():
    service, _ = _service(_visitor())
    service.file_service.save_image_from_bytes = AsyncMock()
    image = GeneratedFile(data=b"png", mime_type="image/png", tool_call_id="c")

    assert await service._save_generated_image(image, question_id=uuid4()) is None
    service.file_service.save_image_from_bytes.assert_not_awaited()

    service.user = TEST_USER
    assert await service._save_generated_image(image, question_id=uuid4()) is not None
    service.file_service.save_image_from_bytes.assert_awaited_once()


async def test_widget_entrypoint_only_asks_its_target():
    from eneo.main.exceptions import UnauthorizedException

    visitor = _visitor()
    service, assistant = _service(visitor)
    for args in (
        {"assistant_id": uuid4()},
        {"assistant_id": assistant.id, "tool_assistant_id": uuid4()},
        {"assistant_id": assistant.id, "group_chat_id": uuid4()},
    ):
        with pytest.raises(UnauthorizedException):
            await service.ask(question="Hello", **args)
    assistant.ask.assert_not_awaited()
