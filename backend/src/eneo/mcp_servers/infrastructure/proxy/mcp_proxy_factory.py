"""Factory for creating MCPProxySession instances with proper auth."""

import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_session import MCPProxySession

if TYPE_CHECKING:
    from eneo.mcp_apps.infrastructure.repo_impl.mcp_app_view_repo_impl import (
        McpAppViewRepo,
    )
    from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
    from eneo.mcp_servers.domain.repositories.mcp_server_tool_repo import (
        MCPServerToolRepository,
    )
    from eneo.settings.encryption_service import EncryptionService

logger = logging.getLogger(__name__)


class MCPProxySessionFactory:
    """
    Factory for creating MCPProxySession instances.

    Handles:
    - Resolving auth credentials from server http_auth_config_schema
    - Decrypting encrypted credentials
    - Creating properly configured proxy sessions
    """

    def __init__(
        self,
        encryption_service: "EncryptionService | None" = None,
    ):
        super().__init__()
        self.encryption_service = encryption_service

    # Keys in http_auth_config_schema that contain secrets
    _SECRET_KEYS = ("token",)

    def _decrypt_auth_config(
        self, config: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Decrypt sensitive values in auth config for use."""
        if not config:
            return config

        decrypted = dict(config)
        for key in self._SECRET_KEYS:
            if key in decrypted and decrypted[key]:
                if self.encryption_service and self.encryption_service.is_encrypted(
                    decrypted[key]
                ):
                    decrypted[key] = self.encryption_service.decrypt(decrypted[key])
        return decrypted

    def create(
        self,
        mcp_servers: list["MCPServer"],
        identity_headers: dict[str, str] | None = None,
        mcp_server_tool_repo: "MCPServerToolRepository | None" = None,
        app_view_repo: "McpAppViewRepo | None" = None,
        for_view: bool = False,
        tenant_id: UUID | None = None,
        *,
        tool_context_without_uploads: bool = False,
    ) -> MCPProxySession:
        """
        Create a new MCPProxySession for the given servers.

        Args:
            mcp_servers: List of MCP servers (already filtered by permissions)
            app_view_repo: Cache for MCP App view HTML. Without one the proxy
                never fetches views.
            for_view: The caller is one of a server's views, not the model; it
                is offered the tools the server makes visible to its views.
            tenant_id: The tenant whose signed original links a tool result may
                introduce into the conversation's reference map.

        Returns:
            Configured MCPProxySession instance
        """
        # Build auth credentials map from server http_auth_config_schema
        auth_map: dict[UUID, dict[str, str]] = {}

        for server in mcp_servers:
            if server.http_auth_config_schema:
                decrypted = self._decrypt_auth_config(server.http_auth_config_schema)
                if decrypted:
                    auth_map[server.id] = decrypted
                    logger.debug(
                        f"[MCPProxyFactory] Loaded credentials for server {server.name}"
                    )

        logger.info(
            f"[MCPProxyFactory] Creating proxy session with {len(mcp_servers)} servers"
        )

        return MCPProxySession(
            mcp_servers=mcp_servers,
            auth_credentials_map=auth_map,
            tenant_id=tenant_id,
            identity_headers=identity_headers,
            mcp_server_tool_repo=mcp_server_tool_repo,
            app_view_repo=app_view_repo,
            for_view=for_view,
            tool_context_without_uploads=tool_context_without_uploads,
        )
