"""Integration tests for service API key ownership.

Validates:
- Service keys survive owner deactivation/deletion/member removal
- Service keys still enforce scope
- Service key creation rejected for non-admins

Run with:
    uv run pytest tests/integration/test_api_key_service_keys.py -v -s
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.tables.roles_table import Roles
from eneo.database.tables.spaces_table import SpacesUsers
from eneo.database.tables.users_table import users_roles_table
from eneo.main.config import get_settings
from eneo.roles.permissions import Permission
from eneo.users.user import UserAdd, UserState

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def default_user(db_container):
    async with db_container() as container:
        user_repo = container.user_repo()
        user = await user_repo.get_user_by_email("test@example.com")
    return user


@pytest.fixture
async def default_user_token(db_container, patch_auth_service_jwt, default_user):
    async with db_container() as container:
        auth_service = container.auth_service()
        token = auth_service.create_access_token_for_user(default_user)
    return token


@pytest.fixture
async def flow_admin_token(db_container, patch_auth_service_jwt, default_user):
    _ = patch_auth_service_jwt
    async with db_container() as container:
        session = container.session()
        user_repo = container.user_repo()
        auth_service = container.auth_service()

        role = Roles(
            name=f"Flow Service Key Test {uuid4().hex[:8]}",
            permissions=[
                Permission.FLOWS_MANAGE.value,
                Permission.FLOWS_RUN.value,
                Permission.FLOWS_TRACE.value,
            ],
            tenant_id=default_user.tenant_id,
        )
        session.add(role)
        await session.flush()
        await session.execute(
            sa.insert(users_roles_table).values(
                user_id=default_user.id,
                role_id=role.id,
            )
        )
        await session.flush()

        refreshed_user = await user_repo.get_user_by_email(default_user.email)
        return auth_service.create_access_token_for_user(refreshed_user)


@pytest.fixture
async def regular_user(db_container, default_user):
    async with db_container() as container:
        user_repo = container.user_repo()
        user = await user_repo.add(
            UserAdd(
                email=f"regular-svc-{uuid4().hex[:8]}@example.com",
                username=f"regular_svc_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=default_user.tenant_id,
            )
        )
    return user


@pytest.fixture
async def regular_user_token(db_container, patch_auth_service_jwt, regular_user):
    async with db_container() as container:
        auth_service = container.auth_service()
        token = auth_service.create_access_token_for_user(regular_user)
    return token


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_AUTH_ENDPOINT = "/api/v1/assistants/"


async def _create_space(client, *, token):
    resp = await client.post(
        "/api/v1/spaces/",
        json={"name": f"svc-space-{uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _create_flow(
    client, *, token: str, space_id: str, name: str, question: str | None = None
) -> str:
    resp = await client.post(
        "/api/v1/flows/",
        json={
            "space_id": space_id,
            "name": name,
            "description": "service key integration test flow",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201, resp.text
    flow_id = resp.json()["id"]

    flow_assistant_resp = await client.post(
        f"/api/v1/flows/{flow_id}/assistants/",
        json={"name": f"flow-asst-{uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert flow_assistant_resp.status_code == 201, flow_assistant_resp.text
    flow_assistant_id = flow_assistant_resp.json()["id"]

    patch_resp = await client.patch(
        f"/api/v1/flows/{flow_id}/",
        json={
            "name": name,
            "description": "service key integration test flow",
            "steps": [
                {
                    "assistant_id": flow_assistant_id,
                    **({"input_bindings": {"question": question}} if question else {}),
                    "step_order": 1,
                    "input_source": "flow_input",
                    "input_type": "text",
                    "output_mode": "pass_through",
                    "output_type": "text",
                }
            ],
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    return flow_id


async def _publish_flow(client, *, token: str, flow_id: str) -> None:
    resp = await client.post(
        f"/api/v1/flows/{flow_id}/publish/",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text


async def _flow_runner_token(db_container, regular_user, *, space_id: str) -> str:
    async with db_container() as container:
        session = container.session()
        role = Roles(
            name=f"Flow runner {uuid4().hex[:8]}",
            permissions=[Permission.FLOWS_RUN.value],
            tenant_id=regular_user.tenant_id,
        )
        session.add(role)
        session.add(
            SpacesUsers(space_id=UUID(space_id), user_id=regular_user.id, role="viewer")
        )
        await session.flush()
        await session.execute(
            sa.insert(users_roles_table).values(
                user_id=regular_user.id, role_id=role.id
            )
        )
        runner = await container.user_repo().get_user_by_id(regular_user.id)
        return container.auth_service().create_access_token_for_user(runner)


async def _create_service_key(
    client,
    *,
    token: str,
    scope_type: str = "tenant",
    scope_id: str | None = None,
    permission: str = "read",
    allowed_ips: list[str] | None = None,
    expires_at: str | None = None,
) -> dict:
    body: dict = {
        "name": f"svc-key-{uuid4().hex[:8]}",
        "key_type": "sk_",
        "permission": permission,
        "scope_type": scope_type,
        "ownership": "service",
    }
    if scope_id is not None:
        body["scope_id"] = scope_id
    if allowed_ips is not None:
        body["allowed_ips"] = allowed_ips
    if expires_at is not None:
        body["expires_at"] = expires_at
    resp = await client.post(
        "/api/v1/api-keys",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )
    return resp


async def _deactivate_user(db_container, user_id: UUID):
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.text("UPDATE users SET state = 'inactive' WHERE id = :uid"),
            {"uid": str(user_id)},
        )
        await session.commit()


async def _delete_user(db_container, user_id: UUID):
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.text("DELETE FROM users WHERE id = :uid"),
            {"uid": str(user_id)},
        )
        await session.commit()


async def _remove_space_member(db_container, space_id: str, user_id: UUID):
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.text(
                "DELETE FROM spaces_users WHERE space_id = :sid AND user_id = :uid"
            ),
            {"sid": space_id, "uid": str(user_id)},
        )
        await session.commit()


def _assert_service_key_admin_required(response) -> None:
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["code"] == "flow_service_key_admin_required"
    context = body["context"]
    assert context["auth_layer"] == "service_key_principal"
    assert context["capability"] == "view_current_definition"
    assert context["required_role"] == "admin"
    assert context["runtime_endpoint_hint"] == {
        "key": "published_flow_runtime",
        "description": "Use the published runtime projection for service-key Flow clients.",
        "endpoint_template": "/api/v1/flows/{id}/published/",
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_creation_rejected_for_non_admin(client, regular_user_token):
    """A user without Permission.API_KEYS cannot create service-owned keys.

    The role-level gate (the endpoint Permission.API_KEYS policy) fires before
    the policy-level "service keys require admin" check, so the underlying
    rejection layer differs from earlier versions — but the security
    invariant (unprivileged user → 403) is unchanged.
    """
    resp = await _create_service_key(
        client,
        token=regular_user_token,
        scope_type="tenant",
        permission="read",
    )
    assert resp.status_code == 403, resp.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_tenant_write_requires_guardrails(client, default_user_token):
    """Service tenant write/admin key without IP or expiry is rejected."""
    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="tenant",
        permission="write",
    )
    assert resp.status_code == 400, resp.text
    assert "IP allowlist or expiration" in resp.json()["message"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_tenant_write_accepted_with_expiry(
    client, default_user_token
):
    """Service tenant write key with expiration passes."""
    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="tenant",
        permission="write",
        expires_at=expires,
    )
    assert resp.status_code == 201, resp.text
    key = resp.json()["api_key"]
    assert key["ownership"] == "service"
    assert key["owner_user_id"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_tenant_read_no_guardrails_needed(client, default_user_token):
    """Service tenant read key doesn't need IP/expiry guardrail."""
    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="tenant",
        permission="read",
    )
    assert resp.status_code == 201, resp.text
    key = resp.json()["api_key"]
    assert key["ownership"] == "service"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_survives_owner_deactivation(
    client, db_container, default_user, default_user_token
):
    """Service key continues to work after creator is deactivated."""
    # Create a service key (tenant read, no guardrail needed)
    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="tenant",
        permission="read",
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    # Verify key works
    probe = await client.get(
        _AUTH_ENDPOINT,
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 200, probe.text

    # Deactivate the creator
    await _deactivate_user(db_container, default_user.id)

    # Service key should still work
    probe2 = await client.get(
        _AUTH_ENDPOINT,
        headers={"X-API-Key": secret},
    )
    assert probe2.status_code == 200, (
        f"Service key should survive owner deactivation: {probe2.text}"
    )

    # Re-activate for cleanup
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.text("UPDATE users SET state = 'active' WHERE id = :uid"),
            {"uid": str(default_user.id)},
        )
        await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_survives_owner_deletion(
    client, db_container, default_user, default_user_token
):
    """Service key continues to work after creator is deleted (SET NULL)."""
    # Create a second admin user to be the creator
    async with db_container() as container:
        user_repo = container.user_repo()
        creator = await user_repo.add(
            UserAdd(
                email=f"creator-svc-{uuid4().hex[:8]}@example.com",
                username=f"creator_svc_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=default_user.tenant_id,
            )
        )
        # Make them admin
        session = container.session()
        await session.execute(
            sa.text(
                "INSERT INTO users_roles (user_id, role_id) "
                "SELECT :uid, id FROM roles "
                "WHERE name = 'Owner' AND tenant_id = :tid LIMIT 1"
            ),
            {"uid": str(creator.id), "tid": str(creator.tenant_id)},
        )

    # Re-fetch creator so permissions include the admin role
    async with db_container() as container:
        user_repo = container.user_repo()
        creator = await user_repo.get_user_by_id(creator.id)
        auth_service = container.auth_service()
        creator_token = auth_service.create_access_token_for_user(creator)

    # Create a service key under the creator
    resp = await _create_service_key(
        client,
        token=creator_token,
        scope_type="tenant",
        permission="read",
    )
    assert resp.status_code == 201, f"Creator failed to create service key: {resp.text}"
    secret = resp.json()["secret"]

    # Verify it works
    probe = await client.get(
        _AUTH_ENDPOINT,
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 200

    # Delete the creator — FK SET NULL should preserve the key
    await _delete_user(db_container, creator.id)

    # Service key should still work
    probe2 = await client.get(
        _AUTH_ENDPOINT,
        headers={"X-API-Key": secret},
    )
    assert probe2.status_code == 200, (
        f"Service key should survive owner deletion: {probe2.text}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_still_enforces_scope(client, default_user_token):
    """Service key with space scope cannot access resources in another space."""
    space_id = await _create_space(client, token=default_user_token)

    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="space",
        scope_id=space_id,
        permission="read",
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    # Create a different space
    other_space_id = await _create_space(client, token=default_user_token)

    # Try to access an assistant in the other space — should be denied by scope enforcement
    # First create an assistant in the other space
    asst_resp = await client.post(
        "/api/v1/assistants/",
        json={"name": f"test-asst-{uuid4().hex[:8]}", "space_id": other_space_id},
        headers={"Authorization": f"Bearer {default_user_token}"},
    )
    assert asst_resp.status_code == 200
    other_assistant_id = asst_resp.json()["id"]

    # Access with service key scoped to first space — should fail
    probe = await client.get(
        f"/api/v1/assistants/{other_assistant_id}/",
        headers={"X-API-Key": secret},
    )
    # Should be denied (403 scope mismatch or similar)
    assert probe.status_code in (401, 403), (
        f"Scope enforcement failed: {probe.status_code} {probe.text}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_space_scoped_can_read_space(client, default_user_token):
    """Space-scoped read service key can GET the space it's scoped to."""
    space_id = await _create_space(client, token=default_user_token)

    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="space",
        scope_id=space_id,
        permission="read",
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    probe = await client.get(
        f"/api/v1/spaces/{space_id}/",
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 200, (
        f"Space-scoped read key should access its own space: {probe.text}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_space_scoped_read_cannot_patch_space(
    client, default_user_token
):
    """Space-scoped read service key cannot PATCH the space (needs admin)."""
    space_id = await _create_space(client, token=default_user_token)

    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="space",
        scope_id=space_id,
        permission="read",
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    probe = await client.patch(
        f"/api/v1/spaces/{space_id}/",
        json={"name": "should-fail"},
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 403, (
        f"Read key should not be able to PATCH space: {probe.status_code}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_space_scoped_write_cannot_patch_space(
    client, default_user_token
):
    """Space-scoped write service key maps to EDITOR — cannot edit space settings."""
    space_id = await _create_space(client, token=default_user_token)

    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="space",
        scope_id=space_id,
        permission="write",
        expires_at=expires,
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    probe = await client.patch(
        f"/api/v1/spaces/{space_id}/",
        json={"name": "should-fail"},
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 403, (
        f"Write key (EDITOR) should not be able to PATCH space: {probe.status_code}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_space_scoped_admin_can_patch_space(
    client, default_user_token
):
    """Space-scoped admin service key maps to ADMIN — can edit space settings."""
    space_id = await _create_space(client, token=default_user_token)

    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="space",
        scope_id=space_id,
        permission="admin",
        expires_at=expires,
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    new_name = f"renamed-{uuid4().hex[:8]}"
    probe = await client.patch(
        f"/api/v1/spaces/{space_id}/",
        json={"name": new_name},
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 200, (
        f"Admin key should be able to PATCH space: {probe.text}"
    )
    assert probe.json()["name"] == new_name


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_survives_member_removal(
    client, db_container, default_user, default_user_token
):
    """Space-scoped service key still works after creator is removed from space."""
    space_id = await _create_space(client, token=default_user_token)

    resp = await _create_service_key(
        client,
        token=default_user_token,
        scope_type="space",
        scope_id=space_id,
        permission="read",
    )
    assert resp.status_code == 201
    secret = resp.json()["secret"]

    # Verify key works
    probe = await client.get(
        f"/api/v1/spaces/{space_id}/",
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 200

    # Remove the creator from the space
    await _remove_space_member(db_container, space_id, default_user.id)

    # Service key should still work — it's not tied to the user's membership
    probe2 = await client.get(
        f"/api/v1/spaces/{space_id}/",
        headers={"X-API-Key": secret},
    )
    assert probe2.status_code == 200, (
        f"Service key should survive member removal: {probe2.text}"
    )

    # Re-add the user for cleanup
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.text(
                "INSERT INTO spaces_users (space_id, user_id, role) "
                "VALUES (:sid, :uid, 'admin') ON CONFLICT DO NOTHING"
            ),
            {"sid": space_id, "uid": str(default_user.id)},
        )
        await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_space_scoped_lists_only_published_flows(
    client, flow_admin_token
):
    space_id = await _create_space(client, token=flow_admin_token)
    published_flow_id = await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name=f"published-flow-{uuid4().hex[:8]}",
    )
    await _publish_flow(client, token=flow_admin_token, flow_id=published_flow_id)
    await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name=f"draft-flow-{uuid4().hex[:8]}",
    )

    resp = await _create_service_key(
        client,
        token=flow_admin_token,
        scope_type="space",
        scope_id=space_id,
        permission="read",
    )
    assert resp.status_code == 201, resp.text
    secret = resp.json()["secret"]

    probe = await client.get(
        f"/api/v1/flows/?space_id={space_id}&limit=50&offset=0",
        headers={"X-API-Key": secret},
    )
    assert probe.status_code == 200, probe.text
    items = probe.json()["items"]
    assert [item["id"] for item in items] == [published_flow_id]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_direct_flow_get_requires_admin_and_preserves_runtime_projection(
    client, flow_admin_token
):
    space_id = await _create_space(client, token=flow_admin_token)
    published_flow_id = await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name=f"direct-published-flow-{uuid4().hex[:8]}",
    )
    await _publish_flow(client, token=flow_admin_token, flow_id=published_flow_id)
    draft_flow_id = await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name=f"direct-draft-flow-{uuid4().hex[:8]}",
    )

    read_resp = await _create_service_key(
        client,
        token=flow_admin_token,
        scope_type="space",
        scope_id=space_id,
        permission="read",
    )
    assert read_resp.status_code == 201, read_resp.text
    read_secret = read_resp.json()["secret"]

    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    admin_resp = await _create_service_key(
        client,
        token=flow_admin_token,
        scope_type="space",
        scope_id=space_id,
        permission="admin",
        expires_at=expires,
    )
    assert admin_resp.status_code == 201, admin_resp.text
    admin_secret = admin_resp.json()["secret"]

    admin_published = await client.get(
        f"/api/v1/flows/{published_flow_id}/",
        headers={"X-API-Key": admin_secret},
    )
    assert admin_published.status_code == 200, admin_published.text
    assert admin_published.json()["id"] == published_flow_id

    admin_draft = await client.get(
        f"/api/v1/flows/{draft_flow_id}/",
        headers={"X-API-Key": admin_secret},
    )
    assert admin_draft.status_code == 200, admin_draft.text
    assert admin_draft.json()["id"] == draft_flow_id
    assert admin_draft.json()["published_version"] is None

    read_published_direct = await client.get(
        f"/api/v1/flows/{published_flow_id}/",
        headers={"X-API-Key": read_secret},
    )
    _assert_service_key_admin_required(read_published_direct)

    read_published_runtime = await client.get(
        f"/api/v1/flows/{published_flow_id}/published/",
        headers={"X-API-Key": read_secret},
    )
    assert read_published_runtime.status_code == 200, read_published_runtime.text
    assert read_published_runtime.json()["id"] == published_flow_id

    read_draft_direct = await client.get(
        f"/api/v1/flows/{draft_flow_id}/",
        headers={"X-API-Key": read_secret},
    )
    _assert_service_key_admin_required(read_draft_direct)

    read_draft_runtime = await client.get(
        f"/api/v1/flows/{draft_flow_id}/published/",
        headers={"X-API-Key": read_secret},
    )
    assert read_draft_runtime.status_code == 404, read_draft_runtime.text


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("permission", ["read", "admin"])
async def test_json_input_steps_are_visible_only_with_edit_access(
    client, db_container, flow_admin_token, regular_user, permission
):
    space_id = await _create_space(client, token=flow_admin_token)
    flow_id = await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name="Structured input",
        question="{{flow_input.json.measurement}}",
    )
    await _publish_flow(client, token=flow_admin_token, flow_id=flow_id)
    runner_token = await _flow_runner_token(
        db_container, regular_user, space_id=space_id
    )
    personal_key = await client.post(
        "/api/v1/api-keys",
        json={
            "name": f"flow-reader-{uuid4().hex[:8]}",
            "key_type": "sk_",
            "ownership": "user",
            "scope_type": "space",
            "scope_id": space_id,
            "permission": permission,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        },
        headers={"Authorization": f"Bearer {flow_admin_token}"},
    )
    assert personal_key.status_code == 201, personal_key.text
    key = await _create_service_key(
        client,
        token=flow_admin_token,
        scope_type="space",
        scope_id=space_id,
        permission="admin",
        expires_at=(datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
    )
    assert key.status_code == 201
    url = f"/api/v1/flows/{flow_id}/run-contract/"
    editor = await client.get(
        url, headers={"Authorization": f"Bearer {flow_admin_token}"}
    )
    runner = await client.get(url, headers={"Authorization": f"Bearer {runner_token}"})
    personal = await client.get(
        url, headers={"X-API-Key": personal_key.json()["secret"]}
    )
    service = await client.get(url, headers={"X-API-Key": key.json()["secret"]})
    input_limit = editor.json()["json_input"]["max_bytes"]
    assert 0 < input_limit < get_settings().flow_max_inline_text_bytes
    for response in (editor, runner, personal, service):
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["requires_json_input"] is True
        assert response.json()["json_input"] == {
            "keys": ["json"],
            "requires_text": False,
            "max_bytes": input_limit,
        }
        assert "measurement" not in response.text
    (step,) = editor.json()["json_input_steps"]
    definition = await client.get(
        f"/api/v1/flows/{flow_id}/",
        headers={"Authorization": f"Bearer {flow_admin_token}"},
    )
    assert step == {
        "step_id": definition.json()["steps"][0]["id"],
        "step_order": 1,
        "in_request": False,
    }
    for response in (runner, personal, service):
        assert response.json()["json_input_steps"] == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_space_scoped_published_runtime_surfaces_work(
    client, flow_admin_token
):
    space_id = await _create_space(client, token=flow_admin_token)
    flow_id = await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name=f"runtime-flow-{uuid4().hex[:8]}",
    )
    await _publish_flow(client, token=flow_admin_token, flow_id=flow_id)

    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    resp = await _create_service_key(
        client,
        token=flow_admin_token,
        scope_type="space",
        scope_id=space_id,
        permission="admin",
        expires_at=expires,
    )
    assert resp.status_code == 201, resp.text
    secret = resp.json()["secret"]

    contract_resp = await client.get(
        f"/api/v1/flows/{flow_id}/run-contract/",
        headers={"X-API-Key": secret},
    )
    assert contract_resp.status_code == 200, contract_resp.text

    runtime_projection_resp = await client.get(
        f"/api/v1/flows/{flow_id}/published/",
        headers={"X-API-Key": secret},
    )
    assert runtime_projection_resp.status_code == 200, runtime_projection_resp.text
    runtime_projection = runtime_projection_resp.json()
    assert runtime_projection["id"] == flow_id
    assert runtime_projection["published_version"] == 1
    assert runtime_projection["runtime_paths"]["create_run"].endswith(
        f"/flows/{flow_id}/runs/"
    )
    # Keep the removed public field token split so the strict absence grep
    # catches accidental real references while this guard stays readable.
    assert "input" + "_policy" not in runtime_projection["runtime_paths"]

    graph_resp = await client.get(
        f"/api/v1/flows/{flow_id}/graph/",
        headers={"X-API-Key": secret},
    )
    assert graph_resp.status_code == 200, graph_resp.text

    create_run_resp = await client.post(
        f"/api/v1/flows/{flow_id}/runs/",
        json={"input_payload_json": {"text": "hello from service key"}},
        headers={"X-API-Key": secret},
    )
    assert create_run_resp.status_code == 201, create_run_resp.text
    service_run_id = create_run_resp.json()["id"]

    human_run_resp = await client.post(
        f"/api/v1/flows/{flow_id}/runs/",
        json={"input_payload_json": {"text": "hello from human"}},
        headers={"Authorization": f"Bearer {flow_admin_token}"},
    )
    assert human_run_resp.status_code == 201, human_run_resp.text
    human_run_id = human_run_resp.json()["id"]

    list_runs_resp = await client.get(
        f"/api/v1/flows/{flow_id}/runs/?limit=50&offset=0",
        headers={"X-API-Key": secret},
    )
    assert list_runs_resp.status_code == 200, list_runs_resp.text
    listed_ids = {item["id"] for item in list_runs_resp.json()["items"]}
    assert service_run_id in listed_ids
    assert human_run_id not in listed_ids


@pytest.mark.integration
@pytest.mark.asyncio
async def test_service_key_runtime_projection_hides_unpublished_flow(
    client, flow_admin_token
):
    space_id = await _create_space(client, token=flow_admin_token)
    flow_id = await _create_flow(
        client,
        token=flow_admin_token,
        space_id=space_id,
        name=f"draft-only-flow-{uuid4().hex[:8]}",
    )

    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    resp = await _create_service_key(
        client,
        token=flow_admin_token,
        scope_type="space",
        scope_id=space_id,
        permission="admin",
        expires_at=expires,
    )
    assert resp.status_code == 201, resp.text
    secret = resp.json()["secret"]

    runtime_projection_resp = await client.get(
        f"/api/v1/flows/{flow_id}/published/",
        headers={"X-API-Key": secret},
    )
    assert runtime_projection_resp.status_code == 404, runtime_projection_resp.text
