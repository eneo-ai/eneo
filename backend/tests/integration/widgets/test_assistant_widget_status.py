"""Assistant editors learn that a widget publishes the assistant, and nothing more."""

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from eneo.database.database import sessionmanager
from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import Assistants
from eneo.main.models import ModelId
from eneo.roles.permissions import Permission
from eneo.roles.role import RoleCreate
from eneo.users.user import UserAdd, UserState


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _user_token(db_container, permissions: list[Permission]) -> tuple[str, str]:
    async with db_container() as container:
        admin = await container.user_repo().get_user_by_email("test@example.com")
        role = await container.role_repo().create_role(
            RoleCreate(
                name=f"assistant-editor-{uuid4().hex[:8]}",
                permissions=permissions,
                tenant_id=admin.tenant_id,
            )
        )
        user = await container.user_repo().add(
            UserAdd(
                email=f"assistant-editor-{uuid4().hex[:8]}@example.com",
                username=f"assistant_editor_{uuid4().hex[:8]}",
                state=UserState.ACTIVE,
                tenant_id=admin.tenant_id,
                roles=[ModelId(id=role.id)],
            )
        )
        token = container.auth_service().create_access_token_for_user(user)
        return str(user.id), token


async def _status(client, token, assistant_id):
    return await client.get(
        f"/api/v1/assistants/{assistant_id}/widget-status/", headers=_auth(token)
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_space_editor_without_widget_access_sees_the_widget_publishes_the_assistant(
    client, db_container, patch_auth_service_jwt, admin_token, active_widget
):
    space_id = active_widget["space_id"]
    assistant_id = active_widget["target_id"]
    editor_id, editor_token = await _user_token(db_container, [Permission.ASSISTANTS])
    resp = await client.post(
        f"/api/v1/spaces/{space_id}/members/",
        json={"id": editor_id, "role": "editor"},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 200, resp.text

    resp = await client.get(
        f"/api/v1/spaces/{space_id}/widgets/", headers=_auth(editor_token)
    )
    assert resp.status_code == 403, resp.text

    resp = await _status(client, editor_token, assistant_id)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "widget_exposure": "active",
        "serves_active_widget": True,
        "exposed_on_publication": False,
    }

    resp = await client.post(
        f"/api/v1/widgets/{active_widget['id']}/pause/", headers=_auth(admin_token)
    )
    assert resp.status_code == 200, resp.text
    resp = await _status(client, editor_token, assistant_id)
    assert resp.json() == {
        "widget_exposure": "none",
        "serves_active_widget": False,
        "exposed_on_publication": False,
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_only_an_active_widget_of_this_assistant_counts(
    client, admin_token, active_widget
):
    resp = await client.post(
        f"/api/v1/spaces/{active_widget['space_id']}/applications/assistants/",
        json={"name": "Grannen"},
        headers=_auth(admin_token),
    )
    neighbour = resp.json()["id"]
    resp = await _status(client, admin_token, neighbour)
    assert resp.json() == {
        "widget_exposure": "none",
        "serves_active_widget": False,
        "exposed_on_publication": False,
    }

    resp = await client.post(
        f"/api/v1/spaces/{active_widget['space_id']}/widgets/",
        json={"target_id": neighbour, "name": "Utkast"},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 201, resp.text
    resp = await _status(client, admin_token, neighbour)
    assert resp.json() == {
        "widget_exposure": "none",
        "serves_active_widget": False,
        "exposed_on_publication": False,
    }

    resp = await client.post(
        f"/api/v1/widgets/{active_widget['id']}/archive/", headers=_auth(admin_token)
    )
    assert resp.status_code == 200, resp.text
    resp = await _status(client, admin_token, active_widget["target_id"])
    assert resp.json() == {
        "widget_exposure": "none",
        "serves_active_widget": False,
        "exposed_on_publication": False,
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_someone_who_cannot_read_the_assistant_learns_nothing(
    client, db_container, patch_auth_service_jwt, active_widget
):
    _, outsider_token = await _user_token(db_container, [Permission.ASSISTANTS])
    resp = await _status(client, outsider_token, active_widget["target_id"])
    assert resp.status_code in (403, 404), resp.text
    assert "serves_active_widget" not in resp.text


@dataclass(frozen=True)
class SharedWidgetPackage:
    editor_token: str
    child: str
    ready: str
    collection: str
    widgets: tuple[str, str]


@pytest.fixture
async def shared_package(client, db_container, admin_token, active_widget):
    space = active_widget["space_id"]
    headers = _auth(admin_token)
    apps = f"/api/v1/spaces/{space}/applications/assistants/"
    async with sessionmanager.session() as db, db.begin():
        await db.execute(
            sa.update(CompletionModels)
            .where(
                CompletionModels.id
                == sa.select(Assistants.completion_model_id)
                .where(Assistants.id == UUID(active_widget["target_id"]))
                .scalar_subquery()
            )
            .values(supports_tool_calling=True)
        )

    child = (
        await client.post(apps, json={"name": "Policy specialist"}, headers=headers)
    ).json()["id"]
    collection = (
        await client.post(
            f"/api/v1/spaces/{space}/knowledge/groups/",
            json={"name": "Policy notes"},
            headers=headers,
        )
    ).json()["id"]
    updated = await client.post(
        f"/api/v1/assistants/{child}/",
        json={"groups": [{"id": collection}]},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    second_root = (
        await client.post(apps, json={"name": "Second assistant"}, headers=headers)
    ).json()["id"]
    ready = (
        await client.post(apps, json={"name": "Available specialist"}, headers=headers)
    ).json()["id"]
    published = await client.post(
        f"/api/v1/assistants/{ready}/publish/",
        params={"published": "true"},
        headers=headers,
    )
    assert published.status_code == 200
    for root in (active_widget["target_id"], second_root):
        updated = await client.post(
            f"/api/v1/assistants/{root}/",
            json={
                "specialists": [
                    {"id": child, "user_description": "Policy questions"},
                    {"id": ready, "user_description": "General questions"},
                ]
            },
            headers=headers,
        )
        assert updated.status_code == 200, updated.text
    await client.post(
        f"/api/v1/assistants/{second_root}/publish/",
        params={"published": "true"},
        headers=headers,
    )
    second = (
        await client.post(
            f"/api/v1/spaces/{space}/widgets/",
            json={"target_id": second_root, "name": "Second widget"},
            headers=headers,
        )
    ).json()
    configured = await client.patch(
        f"/api/v1/widgets/{second['id']}/",
        json={
            "revision": second["revision"],
            "allowed_origins": ["https://example.org"],
        },
        headers=headers,
    )
    assert configured.status_code == 200, configured.text
    activated = await client.post(
        f"/api/v1/widgets/{second['id']}/activate/",
        headers=headers,
        json={
            "revision": configured.json()["revision"],
            "access_fingerprint": configured.json()["access_review"]["fingerprint"],
        },
    )
    assert activated.status_code == 200, activated.text

    editor_id, editor = await _user_token(
        db_container, [Permission.ASSISTANTS, Permission.COLLECTIONS]
    )
    added = await client.post(
        f"/api/v1/spaces/{space}/members/",
        json={"id": editor_id, "role": "editor"},
        headers=headers,
    )
    assert added.status_code == 200, added.text
    assert (
        await client.get(f"/api/v1/spaces/{space}/widgets/", headers=_auth(editor))
    ).status_code == 403

    return SharedWidgetPackage(
        editor, child, ready, collection, (active_widget["id"], second["id"])
    )


async def assert_exposure(client, package, specialist_state, collection_state=None):
    collection_state = collection_state or specialist_state
    response = await _status(client, package.editor_token, package.child)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "widget_exposure": specialist_state,
        "serves_active_widget": specialist_state == "active",
        "exposed_on_publication": specialist_state == "on_publication",
    }
    detail = await client.get(
        f"/api/v1/groups/{package.collection}/", headers=_auth(package.editor_token)
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["widget_exposure"] == collection_state
    assert detail.json()["serves_active_widget"] is (collection_state == "active")
    assert detail.json()["exposed_on_publication"] is (
        collection_state == "on_publication"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_editor_sees_exposure_until_both_widgets_pause(
    client, admin_token, shared_package
):
    headers = _auth(admin_token)
    await assert_exposure(client, shared_package, "on_publication")
    for publish in (True, False, True):
        response = await client.post(
            f"/api/v1/assistants/{shared_package.child}/publish/",
            params={"published": publish},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        await assert_exposure(
            client, shared_package, "active" if publish else "on_publication"
        )

    for widget_id, still_active in zip(
        shared_package.widgets, (True, False), strict=True
    ):
        response = await client.post(
            f"/api/v1/widgets/{widget_id}/pause/", headers=headers
        )
        assert response.status_code == 200, response.text
        await assert_exposure(
            client, shared_package, "active" if still_active else "none"
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_one_repaired_specialist_restores_shared_collection_access(
    client, admin_token, shared_package, reference_base_url
):
    headers = _auth(admin_token)
    published = await client.post(
        f"/api/v1/assistants/{shared_package.child}/publish/",
        params={"published": True},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    child, ready = shared_package.child, shared_package.ready
    upload = await client.post(
        "/api/v1/files/",
        files={
            "upload_file": (
                "fees.txt",
                ("Fee per application. " * 40000).encode(),
                "text/plain",
            )
        },
        headers=headers,
    )
    assert upload.status_code == 200, upload.text
    for specialist in (child, ready):
        updated = await client.post(
            f"/api/v1/assistants/{specialist}/",
            headers=headers,
            json={
                "attachments": [{"id": upload.json()["id"], "inline_text": False}],
                "groups": [{"id": shared_package.collection}],
            },
        )
        assert updated.status_code == 200, updated.text
    await assert_exposure(client, shared_package, "unavailable")
    for specialist in (ready, child):
        fixed = await client.post(
            f"/api/v1/assistants/{specialist}/",
            json={"attachments": []},
            headers=headers,
        )
        assert fixed.status_code == 200, fixed.text
        await assert_exposure(
            client,
            shared_package,
            "unavailable" if specialist == ready else "active",
            "active",
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_collection_keeps_its_publication_warning_with_a_blocked_published_route(
    client, admin_token, shared_package
):
    headers = _auth(admin_token)
    configured = await client.post(
        f"/api/v1/assistants/{shared_package.ready}/",
        json={"groups": [{"id": shared_package.collection}]},
        headers=headers,
    )
    assert configured.status_code == 200, configured.text

    async def detail():
        response = await client.get(
            f"/api/v1/groups/{shared_package.collection}/",
            headers=_auth(shared_package.editor_token),
        )
        assert response.status_code == 200, response.text
        return response.json()

    live = await detail()
    assert live["widget_exposure"] == "active"
    assert live["exposed_on_publication"] is True

    async with sessionmanager.session() as db, db.begin():
        await db.execute(
            sa.update(Assistants)
            .where(Assistants.id == UUID(shared_package.ready))
            .values(completion_model_id=None)
        )

    before = await detail()
    assert before["widget_exposure"] == "unavailable"
    assert before["serves_active_widget"] is False
    assert before["exposed_on_publication"] is True

    published = await client.post(
        f"/api/v1/assistants/{shared_package.child}/publish/",
        params={"published": True},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    after = await detail()
    assert after["widget_exposure"] == "active"
    assert after["serves_active_widget"] is True
    assert after["exposed_on_publication"] is False
