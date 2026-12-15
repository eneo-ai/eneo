from typing import TYPE_CHECKING, Any, cast

from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
from eneo.mcp_servers.presentation.models import (
    MCPServerAudience,
    MCPServerAudienceGroupPublic,
    MCPServerBackingModelPublic,
    MCPServerList,
    MCPServerPublic,
    MCPServerPurpose,
    MCPServerSettingsList,
    MCPServerSettingsPublic,
    MCPServerToolPublic,
)
from eneo.roles.permissions import Permission
from eneo.security_classifications.presentation.security_classification_models import (
    SecurityClassificationPublic,
)

if TYPE_CHECKING:
    from eneo.settings.encryption_service import EncryptionService
    from eneo.users.user import UserInDB

# Keys in http_auth_config_schema that contain secrets
_SECRET_KEYS = ("token",)


def sees_connection_details(user: "UserInDB | None") -> bool:
    """Whether a response may say where a server is reached and what its
    credential ends with: only to the administrators who manage the server.
    Everyone else picks servers and tools by name."""
    return user is not None and Permission.ADMIN in user.permissions


def _compute_credential_preview(
    config: dict[str, Any] | None,
    encryption_service: "EncryptionService | None",
) -> str | None:
    """Compute a masked preview of stored credentials (e.g. '••••••••sk12')."""
    if not config:
        return None

    for key in _SECRET_KEYS:
        value = config.get(key)
        if not value:
            continue

        try:
            from eneo.settings.encryption_service import EncryptionService

            if encryption_service and encryption_service.is_encrypted(value):
                decrypted = encryption_service.decrypt(value)
                return EncryptionService.mask_secret(decrypted)
            elif value:
                return EncryptionService.mask_secret(value)
        except Exception:
            return "••••••••"

    return None


def _backing_model_public(
    mcp_server: MCPServer,
) -> MCPServerBackingModelPublic | None:
    model = mcp_server.image_model
    if model is None:
        return None
    return MCPServerBackingModelPublic(
        id=model.id,
        name=model.name,
        nickname=model.nickname,
        provider_name=model.provider_name,
        is_enabled=model.is_enabled and not model.is_deleted,
    )


class MCPServerAssembler:
    """Assembler for converting MCP domain entities to presentation DTOs."""

    def __init__(
        self,
        encryption_service: "EncryptionService | None" = None,
        user: "UserInDB | None" = None,
    ):
        super().__init__()
        self.encryption_service = encryption_service
        self.with_connection_details = sees_connection_details(user)

    @staticmethod
    def to_dict_with_tools(
        mcp_server: MCPServer, *, with_address: bool = False
    ) -> dict[str, Any]:
        """Convert MCPServer with tools to dict format (for assistant/space
        responses). The address is left out unless ``with_address``."""
        # Sort tools by name for consistent ordering
        sorted_tools = sorted(mcp_server.tools, key=lambda t: t.name)

        sc = mcp_server.effective_security_classification
        sc_dict = None
        if sc is not None:
            sc_public = SecurityClassificationPublic.from_domain(sc)
            if sc_public is not None:
                sc_dict = sc_public.model_dump(mode="json")

        return {
            "id": str(mcp_server.id),
            "name": mcp_server.name,
            "description": mcp_server.description,
            "http_url": mcp_server.http_url if with_address else None,
            "http_auth_type": mcp_server.http_auth_type,
            "purpose": mcp_server.purpose,
            # Org-level availability: a deactivated server stays attached to
            # assistants but is never called, so clients show it as unavailable.
            "is_enabled": mcp_server.is_enabled,
            "readiness_reason": mcp_server.readiness_reason,
            "tags": mcp_server.tags,
            "icon_url": mcp_server.icon_url,
            "security_classification": sc_dict,
            "tools": [
                {
                    "id": str(tool.id),
                    "name": tool.name,
                    "title": tool.title,
                    "display_name": tool.display_name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                    "is_enabled": tool.is_enabled,
                }
                for tool in sorted_tools
            ],
        }

    def from_domain_to_model(self, mcp_server: MCPServer) -> MCPServerPublic:
        """Convert MCPServer domain entity to DTO."""
        return MCPServerPublic(
            id=mcp_server.id,
            name=mcp_server.name,
            description=mcp_server.description,
            http_url=mcp_server.http_url if self.with_connection_details else "",
            http_auth_type=mcp_server.http_auth_type,
            purpose=cast(MCPServerPurpose, mcp_server.purpose),
            is_enabled=mcp_server.is_enabled,
            readiness_reason=mcp_server.readiness_reason,
            audience=cast(MCPServerAudience, mcp_server.audience),
            audience_priority=mcp_server.audience_priority,
            image_model_id=mcp_server.image_model_id,
            image_model=_backing_model_public(mcp_server),
            user_groups=[
                MCPServerAudienceGroupPublic(id=group.id, name=group.name)
                for group in mcp_server.user_groups
            ],
            has_credentials=bool(mcp_server.http_auth_config_schema),
            credential_preview=(
                _compute_credential_preview(
                    mcp_server.http_auth_config_schema, self.encryption_service
                )
                if self.with_connection_details
                else None
            ),
            forward_identity=mcp_server.forward_identity,
            tool_catalog_max_count=mcp_server.tool_catalog_max_count,
            tool_catalog_max_bytes=mcp_server.tool_catalog_max_bytes,
            tool_definition_max_bytes=mcp_server.tool_definition_max_bytes,
            tags=mcp_server.tags,
            icon_url=mcp_server.icon_url,
            documentation_url=mcp_server.documentation_url,
            security_classification=SecurityClassificationPublic.from_domain(
                mcp_server.effective_security_classification,
            ),
        )

    def to_paginated_response(self, mcp_servers: list[MCPServer]) -> MCPServerList:
        """Convert list of MCPServer entities to paginated response."""
        items = [self.from_domain_to_model(server) for server in mcp_servers]
        return MCPServerList(items=items)


class MCPServerSettingsAssembler:
    """Assembler for converting MCP servers to settings DTOs (simplified - no separate settings entity)."""

    def __init__(
        self,
        encryption_service: "EncryptionService | None" = None,
        user: "UserInDB | None" = None,
    ):
        super().__init__()
        self.encryption_service = encryption_service
        self.with_connection_details = sees_connection_details(user)

    def from_domain_to_model(self, mcp_server: MCPServer) -> MCPServerSettingsPublic:
        """Convert MCPServer domain entity to settings DTO."""
        # Sort tools by name for consistent ordering
        sorted_tools = sorted(mcp_server.tools, key=lambda t: t.name)
        tools = [
            MCPServerToolPublic(
                id=tool.id,
                mcp_server_id=tool.mcp_server_id,
                name=tool.name,
                title=tool.title,
                display_name=tool.display_name,
                description=tool.description,
                input_schema=tool.input_schema,
                meta=tool.meta,
                ui_resource_sha256=tool.ui_resource_sha256,
                is_enabled_by_default=tool.is_enabled,
                pending_description=tool.pending_description,
                pending_input_schema=tool.pending_input_schema,
                pending_meta=tool.pending_meta,
                pending_ui_resource_sha256=tool.pending_ui_resource_sha256,
                requires_approval=tool.requires_approval,
                removed_from_remote=tool.removed_from_remote,
            )
            for tool in sorted_tools
        ]

        has_creds = bool(mcp_server.http_auth_config_schema)
        credential_status = "ok" if has_creds else "missing"

        return MCPServerSettingsPublic(
            id=mcp_server.id,
            mcp_server_id=mcp_server.id,
            name=mcp_server.name,
            description=mcp_server.description,
            http_url=mcp_server.http_url if self.with_connection_details else "",
            http_auth_type=mcp_server.http_auth_type,
            purpose=cast(MCPServerPurpose, mcp_server.purpose),
            is_enabled=mcp_server.is_enabled,
            readiness_reason=mcp_server.readiness_reason,
            audience=cast(MCPServerAudience, mcp_server.audience),
            audience_priority=mcp_server.audience_priority,
            image_model_id=mcp_server.image_model_id,
            image_model=_backing_model_public(mcp_server),
            user_groups=[
                MCPServerAudienceGroupPublic(id=group.id, name=group.name)
                for group in mcp_server.user_groups
            ],
            has_credentials=bool(mcp_server.http_auth_config_schema),
            credential_preview=(
                _compute_credential_preview(
                    mcp_server.http_auth_config_schema, self.encryption_service
                )
                if self.with_connection_details
                else None
            ),
            forward_identity=mcp_server.forward_identity,
            tool_catalog_max_count=mcp_server.tool_catalog_max_count,
            tool_catalog_max_bytes=mcp_server.tool_catalog_max_bytes,
            tool_definition_max_bytes=mcp_server.tool_definition_max_bytes,
            tags=mcp_server.tags,
            icon_url=mcp_server.icon_url,
            documentation_url=mcp_server.documentation_url,
            is_org_enabled=mcp_server.is_enabled,
            credential_status=credential_status,
            tools=tools,
            security_classification=SecurityClassificationPublic.from_domain(
                mcp_server.effective_security_classification,
            ),
        )

    def to_paginated_response(
        self,
        mcp_servers: list[MCPServer],
    ) -> MCPServerSettingsList:
        """Convert list of MCPServer entities to paginated settings response."""
        items = [self.from_domain_to_model(server) for server in mcp_servers]
        return MCPServerSettingsList(items=items)
