# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from eneo.mcp_apps.domain.mcp_app_view import is_model_visible
from eneo.mcp_servers.domain.entities.mcp_server import is_callable_tool
from eneo.widgets.domain.widget import Widget
from eneo.widgets.domain.widget_access import ResourceKind, WidgetAccessScope

if TYPE_CHECKING:
    from eneo.mcp_servers.domain.entities.mcp_server import MCPServer, MCPServerTool


def external_tools_for_widget(server: "MCPServer") -> list["MCPServerTool"]:
    """Enabled assistant tools on an external server, for display and visitor turns."""
    if server.is_internal or not server.is_enabled or not server.tools_loaded:
        return []
    return [
        tool
        for tool in server.tools
        if is_callable_tool(tool) and is_model_visible(tool.meta)
    ]


class WidgetVisitorContext(BaseModel):
    """Carried on the synthetic visitor ``UserInDB`` (``active_widget``).

    Mirrors ``active_api_key`` for service keys: the only access path into a
    space is the widget itself, and sessions are owned by widget + visitor.
    """

    model_config = ConfigDict(frozen=True)

    widget_id: UUID
    visitor_id: UUID
    tenant_id: UUID
    space_id: UUID
    target_id: UUID
    token_generation: int = Field(ge=0, strict=True)
    preview: bool = Field(default=False, strict=True)
    # Retention 0: conversation content must never be committed, so the
    # session service keeps placeholders inside the request transaction.
    never_persist: bool = False
    retention_days: int | None = Field(default=None, exclude=True)
    # Request-scoped policy supplied by build_visitor_user, also for previews.
    allow_specialists: bool = Field(default=False, exclude=True)
    allow_external_tools: bool = Field(default=False, exclude=True)

    allow_web_search: bool = Field(default=True, exclude=True)
    access: WidgetAccessScope = Field(default_factory=WidgetAccessScope, exclude=True)

    def reachable_servers(
        self,
        servers: Sequence["MCPServer"],
        *,
        assistant_id: UUID | None = None,
        web_search: bool = False,
    ) -> list["MCPServer"]:
        """Intersect the live selection with the organisation's policy and reviewed IDs."""
        result: list[MCPServer] = []
        for server in servers:
            if server.is_internal:
                if not web_search:
                    result.append(server)
                continue
            if not (self.allow_web_search if web_search else self.allow_external_tools):
                continue
            tools = external_tools_for_widget(server)
            if self.access.approved is not None:
                if assistant_id is None:
                    continue
                kind: ResourceKind = "web_search" if web_search else "tool"
                tools = [
                    tool
                    for tool in tools
                    if self.access.permits(assistant_id, kind, tool.id, server.id)
                ]
            if not tools:
                continue
            if len(tools) == len(server.tools):
                result.append(server)
            else:
                restricted = copy(server)
                restricted.tools = tools
                result.append(restricted)
        return result


@dataclass(frozen=True)
class VisitorClaims:
    widget_id: UUID
    tenant_id: UUID
    visitor_id: UUID
    generation: int
    issued_at: datetime
    expires_at: datetime
    jti: str
    # Minted for an editor's live preview: also admits a draft widget.
    preview: bool = False


@dataclass(frozen=True)
class WidgetPrincipal:
    """The authenticated party on the anonymous widget surface.

    Deliberately not a ``UserInDB``: nothing downstream may mistake a visitor
    for a user, and there is no users row to key ownership on.
    """

    widget: Widget
    visitor_id: UUID
    claims: VisitorClaims

    @property
    def tenant_id(self) -> UUID:
        return self.widget.tenant_id


# What a widget visitor can run. A visitor is a synthetic principal with no
# users row. Loopback servers accept its widget-scoped token, but a generated
# file is owned by a user, so a visitor gets no image generation, no file
# creation, no charts and no built-in provider, and files other MCP tools
# return are dropped; file analysis has nothing to read, since visitors
# cannot attach files. The assistant's knowledge, its own MCP servers and an
# external web search provider serve visitors as configured. An allowlist, so
# a new purpose is kept from anonymous visitors until it is admitted here.
VISITOR_CAPABILITY_PURPOSES: frozenset[Literal["web_search"]] = frozenset(
    {"web_search"}
)
