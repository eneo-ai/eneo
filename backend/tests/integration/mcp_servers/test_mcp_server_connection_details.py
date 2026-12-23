"""The MCP catalogue tells only administrators where a server is reached."""

from uuid import uuid4

import pytest

from eneo.database.tables.mcp_server_table import MCPServers
from eneo.main.models import ModelId
from eneo.roles.permissions import Permission
from eneo.roles.role import RoleCreate
from eneo.users.user import UserAdd, UserState

ADDRESS = "https://tools.example.test/mcp"


@pytest.fixture
async def admin_token(db_container, patch_auth_service_jwt, admin_user):
    async with db_container() as container:
        return container.auth_service().create_access_token_for_user(admin_user)


@pytest.fixture
async def colleague_token(db_container, patch_auth_service_jwt, admin_user):
    """A token of someone in the tenant who is no administrator."""
    async with db_container() as container:
        role = await container.role_repo().create_role(
            RoleCreate(
                name=f"colleague-{uuid4().hex[:8]}",
                permissions=[Permission.ASSISTANTS],
                tenant_id=admin_user.tenant_id,
            )
        )
        colleague = await container.user_repo().add(
            UserAdd(
                email=f"colleague-{uuid4().hex[:8]}@example.com",
                username=f"colleague_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=admin_user.tenant_id,
                roles=[ModelId(id=role.id)],
            )
        )
        return container.auth_service().create_access_token_for_user(colleague)


@pytest.mark.parametrize(
    "path", ["/api/v1/mcp-servers/", "/api/v1/mcp-servers/settings/", "{id}"]
)
async def test_address_and_credential_preview_are_for_administrators(
    client, db_container, admin_user, admin_token, colleague_token, path
):
    async with db_container() as container:
        session = container.session()
        server = MCPServers(
            tenant_id=admin_user.tenant_id,
            name="Connection details",
            http_url=ADDRESS,
            http_auth_type="bearer",
            http_auth_config_schema={"token": "xxxxxxxxxxxxxxxx-tail"},
            is_enabled=True,
        )
        session.add(server)
        await session.flush()
        server_id = str(server.id)
    if path == "{id}":
        path = f"/api/v1/mcp-servers/{server_id}/"

    async def entry(token: str) -> dict:
        response = await client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200, response.text
        body = response.json()
        items = body["items"] if "items" in body else [body]
        return next(item for item in items if item["id"] == server_id)

    for_admin = await entry(admin_token)
    assert for_admin["http_url"] == ADDRESS
    assert for_admin["credential_preview"] == "********tail"

    for_colleague = await entry(colleague_token)
    assert for_colleague["http_url"] == ""
    assert for_colleague["credential_preview"] is None
    assert for_colleague["name"] == "Connection details"
    assert for_colleague["has_credentials"] is True
