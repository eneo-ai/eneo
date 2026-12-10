"""Operational messages over HTTP: admin CRUD, the user banner list, targets,
space admins, public widgets, tenant isolation and audit rows."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.tables.audit_log_table import AuditLog
from eneo.operational_messages.operational_message_models import (
    OperationalMessageWrite,
)
from eneo.tenants.tenant import TenantBase
from eneo.users.user import UserAdd, UserState

ADMIN_URL = "/api/v1/admin/operational-messages/"
ACTIVE_URL = "/api/v1/operational-messages/active/"


def _iso(value: datetime) -> str:
    return value.isoformat()


@pytest.fixture
async def admin(db_container):
    async with db_container() as container:
        return await container.user_repo().get_user_by_email("test@example.com")


@pytest.fixture
async def admin_headers(db_container, patch_auth_service_jwt, admin):
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def user_headers(db_container, patch_auth_service_jwt, admin):
    async with db_container() as container:
        user = await container.user_repo().add(
            UserAdd(
                email=f"ops-msg-{uuid4().hex[:8]}@example.com",
                username=f"ops_msg_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=admin.tenant_id,
            )
        )
        token = container.auth_service().create_access_token_for_user(user)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.integration
async def test_admin_crud_round_trip_with_status_and_audit(
    client, admin_headers, db_container
):
    now = datetime.now(timezone.utc)
    created = await client.post(
        ADMIN_URL,
        json={
            "message": "We upgrade Eneo 08:00-12:30.",
            "severity": "warning",
            "starts_at": _iso(now + timedelta(days=1)),
            "ends_at": _iso(now + timedelta(days=1, hours=4)),
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    message_id = body["id"]
    assert body["status"] == "scheduled"
    assert body["severity"] == "warning"

    updated = await client.put(
        f"{ADMIN_URL}{message_id}/",
        json={
            "message": "Local models are slow. We are working on it.",
            "severity": "info",
            "starts_at": _iso(now - timedelta(minutes=5)),
            "ends_at": None,
        },
        headers=admin_headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "active"
    assert updated.json()["ends_at"] is None

    listed = await client.get(ADMIN_URL, headers=admin_headers)
    assert message_id in [item["id"] for item in listed.json()["items"]]

    deleted = await client.delete(f"{ADMIN_URL}{message_id}/", headers=admin_headers)
    assert deleted.status_code == 204
    gone = await client.delete(f"{ADMIN_URL}{message_id}/", headers=admin_headers)
    assert gone.status_code == 404

    async with db_container() as container:
        actions = (
            (
                await container.session().execute(
                    sa.select(AuditLog.action)
                    .where(AuditLog.entity_id == message_id)
                    .order_by(AuditLog.created_at)
                )
            )
            .scalars()
            .all()
        )
    assert actions == [
        "operational_message_created",
        "operational_message_updated",
        "operational_message_deleted",
    ]


@pytest.mark.integration
async def test_active_list_shows_only_current_messages_warnings_first(
    client, admin_headers, user_headers
):
    now = datetime.now(timezone.utc)
    payloads = {
        "info-no-end": {"severity": "info", "starts_at": now - timedelta(hours=1)},
        "warning-window": {
            "severity": "warning",
            "starts_at": now - timedelta(hours=2),
            "ends_at": now + timedelta(hours=2),
        },
        "scheduled": {"severity": "info", "starts_at": now + timedelta(hours=1)},
        "ended": {
            "severity": "warning",
            "starts_at": now - timedelta(hours=3),
            "ends_at": now - timedelta(hours=1),
        },
    }
    for text, fields in payloads.items():
        response = await client.post(
            ADMIN_URL,
            json={
                "message": text,
                **{
                    k: _iso(v) if isinstance(v, datetime) else v
                    for k, v in fields.items()
                },
            },
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text

    active = await client.get(ACTIVE_URL, headers=user_headers)
    assert active.status_code == 200, active.text
    assert [item["message"] for item in active.json()["items"]] == [
        "warning-window",
        "info-no-end",
    ]
    assert set(active.json()["items"][0]) == {
        "id",
        "message",
        "severity",
        "starts_at",
        "ends_at",
    }


@pytest.mark.integration
async def test_a_user_cannot_manage_messages(client, user_headers):
    now = _iso(datetime.now(timezone.utc))
    assert (await client.get(ADMIN_URL, headers=user_headers)).status_code == 403
    created = await client.post(
        ADMIN_URL, json={"message": "x", "starts_at": now}, headers=user_headers
    )
    assert created.status_code == 403


@pytest.mark.integration
@pytest.mark.parametrize(
    "payload",
    [
        {"message": "   "},
        {"message": "x", "ends_at": "2026-01-01T00:00:00+00:00"},
        {"message": "x", "severity": "critical"},
        {"message": "x", "starts_at": "2026-12-13T08:00:00"},
    ],
)
async def test_invalid_input_is_rejected(client, admin_headers, payload):
    body = {"starts_at": "2026-12-13T08:00:00+00:00", **payload}
    response = await client.post(ADMIN_URL, json=body, headers=admin_headers)
    assert response.status_code == 422, response.text


@pytest.mark.integration
async def test_messages_of_another_tenant_are_invisible(
    client, admin, admin_headers, user_headers, db_container
):
    now = datetime.now(timezone.utc)
    async with db_container() as container:
        tenant = await container.tenant_repo().add(
            TenantBase(name=f"ops-msg-{uuid4().hex[:8]}")
        )
        assert tenant is not None
        other = await container.operational_message_repo().add(
            tenant.id,
            OperationalMessageWrite(message="other tenant", starts_at=now),
            created_by=admin.id,
        )

    active = await client.get(ACTIVE_URL, headers=user_headers)
    assert "other tenant" not in [i["message"] for i in active.json()["items"]]
    listed = await client.get(ADMIN_URL, headers=admin_headers)
    assert str(other.id) not in [i["id"] for i in listed.json()["items"]]

    body = {"message": "taken over", "starts_at": _iso(now)}
    replaced = await client.put(
        f"{ADMIN_URL}{other.id}/", json=body, headers=admin_headers
    )
    assert replaced.status_code == 404
    deleted = await client.delete(f"{ADMIN_URL}{other.id}/", headers=admin_headers)
    assert deleted.status_code == 404


async def _space_with_assistant(client, headers, name: str) -> tuple[str, str]:
    space = await client.post(
        "/api/v1/spaces/", json={"name": f"{name}-{uuid4().hex[:8]}"}, headers=headers
    )
    assert space.status_code in (200, 201), space.text
    space_id = space.json()["id"]
    assistant = await client.post(
        f"/api/v1/spaces/{space_id}/applications/assistants/",
        json={"name": name},
        headers=headers,
    )
    assert assistant.status_code in (200, 201), assistant.text
    return space_id, assistant.json()["id"]


async def _model_of(db_container, admin, assistant_id: str) -> str:
    async with db_container() as container:
        context = await container.operational_message_repo().assistant_context(
            admin.tenant_id, UUID(assistant_id)
        )
    assert context is not None and context.completion_model_id is not None
    return str(context.completion_model_id)


@pytest.mark.integration
async def test_targeted_messages_show_only_with_their_assistant(
    client, admin, admin_headers, user_headers, db_container
):
    now = _iso(datetime.now(timezone.utc) - timedelta(minutes=1))
    space_id, assistant_id = await _space_with_assistant(
        client, admin_headers, "Bygglov"
    )
    _, other_assistant_id = await _space_with_assistant(client, admin_headers, "Annan")
    model_id = await _model_of(db_container, admin, assistant_id)

    targets = {
        "organisation": ("organisation", None),
        "space": ("space", space_id),
        "assistant": ("assistant", assistant_id),
        "model": ("model", model_id),
        "other assistant": ("assistant", other_assistant_id),
    }
    for text, (scope_type, scope_id) in targets.items():
        response = await client.post(
            ADMIN_URL,
            json={
                "message": text,
                "starts_at": now,
                "scope_type": scope_type,
                "scope_id": scope_id,
            },
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        if scope_type == "space":
            assert response.json()["scope_name"].startswith("Bygglov")
        if text == "assistant":
            assert response.json()["space_id"] == space_id
            assert response.json()["created_by"] == admin.email

    banner = await client.get(ACTIVE_URL, headers=user_headers)
    banner_texts = [i["message"] for i in banner.json()["items"]]
    assert "organisation" in banner_texts
    assert not {"space", "assistant", "model"} & set(banner_texts)

    with_assistant = await client.get(
        ACTIVE_URL, params={"assistant_id": assistant_id}, headers=user_headers
    )
    assert with_assistant.status_code == 200, with_assistant.text
    texts = {i["message"] for i in with_assistant.json()["items"]}
    assert {"space", "assistant", "model"} <= texts
    assert "organisation" not in texts
    assert "other assistant" not in texts


@pytest.mark.integration
@pytest.mark.parametrize(
    ("scope_type", "scope_id"),
    [("space", str(uuid4())), ("assistant", str(uuid4())), ("model", str(uuid4()))],
)
async def test_unknown_target_is_rejected(client, admin_headers, scope_type, scope_id):
    response = await client.post(
        ADMIN_URL,
        json={
            "message": "x",
            "starts_at": "2026-12-13T08:00:00+00:00",
            "scope_type": scope_type,
            "scope_id": scope_id,
        },
        headers=admin_headers,
    )
    assert response.status_code == 400, response.text


@pytest.mark.integration
async def test_space_admin_manages_the_spaces_messages(
    client, admin, admin_headers, user_headers, db_container
):
    now = _iso(datetime.now(timezone.utc))
    space_id, assistant_id = await _space_with_assistant(client, admin_headers, "Ytan")
    _, other_assistant_id = await _space_with_assistant(client, admin_headers, "Annan")
    space_url = f"/api/v1/spaces/{space_id}/operational-messages/"

    created = await client.post(
        space_url,
        json={
            "message": "From the space",
            "starts_at": now,
            "scope_type": "assistant",
            "scope_id": assistant_id,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    message_id = created.json()["id"]

    for scope_type, scope_id in [
        ("organisation", None),
        ("model", await _model_of(db_container, admin, assistant_id)),
        ("assistant", other_assistant_id),
    ]:
        outside = await client.post(
            space_url,
            json={
                "message": "x",
                "starts_at": now,
                "scope_type": scope_type,
                "scope_id": scope_id,
            },
            headers=admin_headers,
        )
        assert outside.status_code == 400, (scope_type, outside.text)

    listed = await client.get(space_url, headers=admin_headers)
    assert [i["id"] for i in listed.json()["items"]] == [message_id]
    # The central list shows it too.
    central = await client.get(ADMIN_URL, headers=admin_headers)
    assert message_id in [i["id"] for i in central.json()["items"]]

    # A member of the organisation outside the space cannot reach it.
    assert (await client.get(space_url, headers=user_headers)).status_code == 403
    denied = await client.delete(f"{space_url}{message_id}/", headers=user_headers)
    assert denied.status_code == 403

    deleted = await client.delete(f"{space_url}{message_id}/", headers=admin_headers)
    assert deleted.status_code == 204
    async with db_container() as container:
        actions = (
            (
                await container.session().execute(
                    sa.select(AuditLog.action)
                    .where(AuditLog.entity_id == message_id)
                    .order_by(AuditLog.created_at)
                )
            )
            .scalars()
            .all()
        )
    assert actions == ["operational_message_created", "operational_message_deleted"]


@pytest.mark.integration
async def test_public_widget_shows_only_public_messages(client, admin_headers):
    now = _iso(datetime.now(timezone.utc) - timedelta(minutes=1))
    space_id, assistant_id = await _space_with_assistant(
        client, admin_headers, "Publik"
    )
    for text, scope_type, scope_id, public in [
        ("org public", "organisation", None, True),
        ("org internal", "organisation", None, False),
        ("assistant public", "assistant", assistant_id, True),
        ("assistant internal", "assistant", assistant_id, False),
    ]:
        response = await client.post(
            ADMIN_URL,
            json={
                "message": text,
                "starts_at": now,
                "scope_type": scope_type,
                "scope_id": scope_id,
                "show_in_public": public,
            },
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text

    widget = await client.post(
        f"/api/v1/spaces/{space_id}/widgets/",
        json={"target_id": assistant_id, "name": "Publik"},
        headers=admin_headers,
    )
    assert widget.status_code in (200, 201), widget.text
    preview = await client.post(
        f"/api/v1/widgets/{widget.json()['id']}/preview-token/", headers=admin_headers
    )
    config = await client.get(
        f"/api/v1/widgets/{widget.json()['public_id']}/config/",
        headers={"Authorization": f"Bearer {preview.json()['token']}"},
    )
    assert config.status_code == 200, config.text
    texts = {i["message"] for i in config.json()["operational_messages"]}
    assert {"org public", "assistant public"} <= texts
    assert not {"org internal", "assistant internal"} & texts
