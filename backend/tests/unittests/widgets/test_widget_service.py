from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.main.exceptions import (
    BadRequestException,
    KnowledgeModelUnavailableException,
    ModelNotAvailableException,
    NoModelSelectedException,
    NotFoundException,
    SecurityClassificationMismatchException,
    UnauthorizedException,
)
from eneo.mcp_servers.domain.entities.mcp_server import MCPServerTool
from eneo.roles.permissions import Permission
from eneo.widgets.application.widget_service import WidgetService
from eneo.widgets.application.widget_target_lifecycle import audit_external_tools
from eneo.widgets.domain.exceptions import (
    WidgetAdminRequiredError,
    WidgetPolicyViolationError,
    WidgetPreviewUnavailableError,
    WidgetRevisionConflictError,
    WidgetServingBlockedError,
)
from eneo.widgets.domain.widget import BotProtection, Widget, WidgetStatus, WidgetUpdate


class _InMemoryRepo:
    def __init__(self) -> None:
        self.rows: dict = {}
        self.locked_reads: list = []
        # assistant id -> the space it is in, as the row lock would read it
        self.target_spaces: dict = {}
        self.revoked: list = []

    async def add(self, widget: Widget) -> Widget:
        widget = widget.model_copy(update={"id": uuid4()})
        self.rows[widget.id] = widget
        return widget

    async def get(self, widget_id, *, for_update=False):
        if for_update:
            self.locked_reads.append(widget_id)
        return self.rows.get(widget_id)

    async def get_by_public_id(self, public_id):
        return next((w for w in self.rows.values() if w.public_id == public_id), None)

    async def list_by_space(self, space_id):
        return [w for w in self.rows.values() if w.space_id == space_id]

    async def list_by_template(self, template_id):
        return [
            w
            for w in self.rows.values()
            if w.template_id == template_id and w.status != WidgetStatus.ARCHIVED
        ]

    async def is_target_published(self, widget):
        return True

    async def lock_target_space(self, target_id):
        return self.target_spaces.get(target_id)

    async def list_by_target(self, target_id):
        return [
            w
            for w in self.rows.values()
            if w.target_id == target_id and w.status != WidgetStatus.ARCHIVED
        ]

    async def revoke_tokens(self, tenant_id, *, bot_protection):
        self.revoked.append((tenant_id, bot_protection))
        return 0

    async def update(self, widget: Widget, *, check_revision=True, only=None) -> Widget:
        self.last_update = {"check_revision": check_revision, "only": only}
        self.rows[widget.id] = widget
        return widget


class _InMemoryTemplateRepo:
    def __init__(self) -> None:
        self.rows: dict = {}
        self.locked_reads: list = []

    async def add(self, template):
        template = template.model_copy(update={"id": uuid4()})
        self.rows[template.id] = template
        return template

    async def get(self, template_id, *, for_update=False):
        if for_update:
            self.locked_reads.append(template_id)
        return self.rows.get(template_id)

    async def list_by_tenant(self, tenant_id):
        return [t for t in self.rows.values() if t.tenant_id == tenant_id]

    async def update(self, template):
        self.rows[template.id] = template
        return template

    async def delete(self, template_id):
        self.rows.pop(template_id, None)

    async def lock_default(self, tenant_id):
        return None

    async def clear_default(self, tenant_id):
        return None


def _user(*permissions: Permission, widget_policy=None):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        permissions=set(permissions),
        tenant=SimpleNamespace(widget_policy=widget_policy or {}),
    )


def _space(space_id, assistant, *, can_edit=True, organization=False, personal=False):
    space = MagicMock()
    space.id = space_id
    space.assistant_ids = [assistant.id]
    space.security_classification = None
    space.is_organization.return_value = organization
    space.is_personal.return_value = personal
    space.get_assistant = MagicMock(
        side_effect=lambda aid: assistant
        if aid == assistant.id
        else (_ for _ in ()).throw(NotFoundException())
    )
    return space, can_edit


class _FakeIconRepo:
    """Records the icon lifecycle calls the services must make."""

    def __init__(self):
        self.attachable = []
        self.released = []
        self.deleted = []

    async def ensure_attachable(self, previous, requested, *, tenant_id, user_id):
        self.attachable.append((previous, requested, tenant_id, user_id))

    async def release_replaced(self, previous, requested):
        self.released.append((previous, requested))

    async def delete_if_unreferenced(self, icon_id):
        self.deleted.append(icon_id)
        return True


def _service(user, space, can_edit=True, repo=None, template_repo=None, icon_repo=None):
    space_service = MagicMock()
    space_service.get_space = AsyncMock(return_value=space)
    space_service.repo.one = AsyncMock(return_value=space)
    actor = MagicMock()
    actor.can_edit_assistants = MagicMock(return_value=can_edit)
    actor_manager = MagicMock()
    actor.can_read_space = MagicMock(return_value=True)
    space_service.get_actor_for_read = AsyncMock(return_value=actor)
    actor_manager.get_space_actor_from_space = MagicMock(return_value=actor)
    tenant_service = MagicMock()
    # Stands in for the tenants row: the lock reads it and the update writes
    # it, independently of the policy loaded with the user.
    stored = {"widget_policy": dict(user.tenant.widget_policy or {})}

    async def lock_widget_policy(tenant_id, *, shared=False):
        return dict(stored["widget_policy"])

    async def update_widget_policy(tenant_id, policy):
        stored["widget_policy"] = policy
        return SimpleNamespace(widget_policy=policy)

    tenant_service.lock_widget_policy = AsyncMock(side_effect=lock_widget_policy)
    tenant_service.update_widget_policy = AsyncMock(side_effect=update_widget_policy)
    tenant_service.stored = stored
    repo = repo or _InMemoryRepo()
    for assistant_id in space.assistant_ids:
        repo.target_spaces.setdefault(assistant_id, space.id)
    return WidgetService(
        rerank_service=AsyncMock(),
        assistant_service=SimpleNamespace(
            widget_prompt_tokens=AsyncMock(return_value=20),
            widget_web_search=AsyncMock(return_value=None),
        ),
        user=user,
        repo=repo,
        template_repo=template_repo or _InMemoryTemplateRepo(),
        space_service=space_service,
        actor_manager=actor_manager,
        tenant_service=tenant_service,
        icon_repo=icon_repo or _FakeIconRepo(),
        space_repo=SimpleNamespace(
            lock=AsyncMock(),
            get_widget_package_space=AsyncMock(return_value=space),
        ),
    )


@pytest.fixture
def assistant():
    return SimpleNamespace(
        name="Public",
        collections=[],
        websites=[],
        integration_knowledge_list=[],
        deferred_attachment_metadata=(),
        attachments=[],
        id=uuid4(),
        published=True,
        orchestrates=False,
        rerank_model_id=None,
        enabled_capabilities=[],
        completion_model=SimpleNamespace(supports_tool_calling=True),
        mcp_servers=[],
    )


async def _activate_reviewed(service: WidgetService, widget_id):
    view = await service.get_widget(widget_id)
    assert view.access_review is not None
    return await service.activate_widget(
        widget_id,
        revision=view.widget.revision,
        access_fingerprint=view.access_review.fingerprint,
    )


async def test_create_requires_widgets_permission_and_space_edit_rights(assistant):
    space, _ = _space(uuid4(), assistant)

    with pytest.raises(UnauthorizedException):
        await _service(_user(), space).create_widget(
            space_id=space.id, target_id=assistant.id, name="w"
        )

    with pytest.raises(UnauthorizedException):
        await _service(_user(Permission.WIDGETS), space, can_edit=False).create_widget(
            space_id=space.id, target_id=assistant.id, name="w"
        )

    view = await _service(_user(Permission.WIDGETS), space).create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    assert view.widget.status == WidgetStatus.DRAFT
    assert view.activation_blockers == ["allowed_origins_empty"]


async def test_create_rejects_assistant_outside_space(assistant):
    space, _ = _space(uuid4(), assistant)
    with pytest.raises(NotFoundException):
        await _service(_user(Permission.WIDGETS), space).create_widget(
            space_id=space.id, target_id=uuid4(), name="w"
        )


async def test_create_rejects_organization_space_even_for_an_editor(assistant):
    space, _ = _space(uuid4(), assistant, organization=True)
    repo = _InMemoryRepo()
    service = _service(_user(Permission.WIDGETS), space, repo=repo)

    with pytest.raises(BadRequestException, match="organization space"):
        await service.create_widget(space_id=space.id, target_id=assistant.id, name="w")
    assert repo.rows == {}


async def test_existing_organization_space_draft_cannot_be_activated(assistant):
    space, _ = _space(uuid4(), assistant, organization=True)
    repo = _InMemoryRepo()
    user = _user(Permission.WIDGETS, Permission.ADMIN)
    service = _service(user, space, repo=repo)
    widget = Widget.create(
        tenant_id=user.tenant_id,
        space_id=space.id,
        target_id=assistant.id,
        name="Existing draft",
    )
    widget.apply_update({"allowed_origins": ["https://a.se"]})
    widget = await repo.add(widget)

    view = await service.get_widget(widget.id)
    assert view.activation_blockers == ["organization_space_unsupported"]
    with pytest.raises(WidgetServingBlockedError) as exc:
        await _activate_reviewed(service, widget.id)
    assert exc.value.details() == {"blockers": ["organization_space_unsupported"]}
    assert repo.rows[widget.id].status == WidgetStatus.DRAFT


async def test_create_rejects_a_personal_space_even_for_an_editor(assistant):
    """A public widget needs a space the organization governs. Personal
    assistants are meant for a signed-in widget later, not this one."""
    space, _ = _space(uuid4(), assistant, personal=True)
    repo = _InMemoryRepo()
    service = _service(_user(Permission.WIDGETS), space, repo=repo)

    with pytest.raises(BadRequestException, match="personal space"):
        await service.create_widget(space_id=space.id, target_id=assistant.id, name="w")
    assert repo.rows == {}


async def test_existing_personal_space_draft_cannot_be_activated(assistant):
    space, _ = _space(uuid4(), assistant, personal=True)
    repo = _InMemoryRepo()
    user = _user(Permission.WIDGETS, Permission.ADMIN)
    service = _service(user, space, repo=repo)
    widget = Widget.create(
        tenant_id=user.tenant_id,
        space_id=space.id,
        target_id=assistant.id,
        name="Existing draft",
    )
    widget.apply_update({"allowed_origins": ["https://a.se"]})
    widget = await repo.add(widget)

    view = await service.get_widget(widget.id)
    assert view.activation_blockers == ["personal_space_unsupported"]
    with pytest.raises(WidgetServingBlockedError) as exc:
        await _activate_reviewed(service, widget.id)
    assert exc.value.details() == {"blockers": ["personal_space_unsupported"]}
    assert repo.rows[widget.id].status == WidgetStatus.DRAFT


async def test_widgets_are_tenant_isolated(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    owner = _user(Permission.WIDGETS)
    view = await _service(owner, space, repo=repo).create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    other = _service(_user(Permission.WIDGETS, Permission.ADMIN), space, repo=repo)
    with pytest.raises(NotFoundException):
        await other.get_widget(view.widget.id)


async def test_restricted_activation_requires_admin_and_reports_blockers(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    editor = _service(
        _user(Permission.WIDGETS, widget_policy={"require_admin_approval": True}),
        space,
        repo=repo,
    )
    view = await editor.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )

    with pytest.raises(UnauthorizedException):
        await _activate_reviewed(editor, view.widget.id)

    admin_user = _user(
        Permission.WIDGETS,
        Permission.ADMIN,
        widget_policy={"require_admin_approval": True},
    )
    admin_user.tenant_id = editor.user.tenant_id
    admin = _service(admin_user, space, repo=repo)
    with pytest.raises(WidgetServingBlockedError) as exc:
        await _activate_reviewed(admin, view.widget.id)
    assert exc.value.blockers == ["allowed_origins_empty"]
    assert exc.value.details() == {"blockers": ["allowed_origins_empty"]}

    await admin.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": view.widget.revision,
                "allowed_origins": ["https://www.kommun.se"],
            }
        ),
    )
    activated = await _activate_reviewed(admin, view.widget.id)
    assert activated.widget.status == WidgetStatus.ACTIVE
    assert activated.activation_blockers == []


@pytest.mark.parametrize("admin_required", [False, True])
@pytest.mark.parametrize("resource_approval", [False, True])
async def test_publication_and_resource_approval_are_independent(
    assistant, admin_required, resource_approval
):
    space, _ = _space(uuid4(), assistant)
    assistant.collections = [SimpleNamespace(id=uuid4(), name="Public information")]
    # In this test the publisher approves all configured collections.
    assistant.for_widget_visitor = lambda scope: assistant
    policy = {
        "require_admin_approval": admin_required,
        "require_access_approval": resource_approval,
    }
    editor = _service(_user(Permission.WIDGETS, widget_policy=policy), space)
    draft = await _activatable(editor, space, assistant)
    widget_id = draft.widget.id
    publisher = editor
    if admin_required:
        with pytest.raises(UnauthorizedException):
            await _activate_reviewed(editor, widget_id)
        admin = _user(Permission.ADMIN, widget_policy=policy)
        admin.tenant_id = editor.user.tenant_id
        publisher = _service(admin, space, repo=editor.repo)

    active = await _activate_reviewed(publisher, widget_id)
    assert active.widget.activated_by_user_id == publisher.user.id
    assert active.widget.approved_access == (
        draft.access_review.grants() if resource_approval else None
    )
    assistant.collections.append(SimpleNamespace(id=uuid4(), name="Added later"))
    paused = await editor.pause_widget(widget_id)
    assert paused.widget.status == WidgetStatus.PAUSED
    if admin_required:
        with pytest.raises(UnauthorizedException):
            await _activate_reviewed(editor, widget_id)
    resumed = await _activate_reviewed(publisher, widget_id)
    assert resumed.widget.status == WidgetStatus.ACTIVE
    if resource_approval:
        assert len(resumed.widget.approved_access) == 2


async def test_admin_pause_survives_edits_and_policy_changes_until_admin_resumes(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    assert not editor.read_policy().require_admin_approval
    assert not editor.read_policy().require_access_approval
    draft = await _activatable(editor, space, assistant)
    widget_id = draft.widget.id
    active = await _activate_reviewed(editor, widget_id)
    changed = await editor.update_widget(
        widget_id,
        WidgetUpdate(revision=active.widget.revision, allowed_origins=["https://a.se"]),
    )
    assert changed.widget.allowed_origins == ["https://a.se"]

    admin_user = _user(Permission.ADMIN, widget_policy={"require_admin_approval": True})
    admin_user.tenant_id = editor.user.tenant_id
    admin = _service(admin_user, space, repo=editor.repo)
    stopped = await admin.pause_widget(widget_id)
    assert stopped.widget.status == WidgetStatus.PAUSED_BY_ADMIN
    with pytest.raises(WidgetPreviewUnavailableError):
        await editor.preview_token(widget_id)
    with pytest.raises(BadRequestException):
        await editor.pause_widget(widget_id)
    edited = await editor.update_widget(
        widget_id, WidgetUpdate(revision=stopped.widget.revision, name="Edited")
    )
    assert edited.widget.is_paused
    with pytest.raises(UnauthorizedException):
        await _activate_reviewed(editor, widget_id)
    await _activate_reviewed(admin, widget_id)
    await editor.pause_widget(widget_id)
    resumed = await _activate_reviewed(editor, widget_id)
    assert resumed.widget.activated_by_user_id == editor.user.id


async def test_delegation_needs_both_widgets_permission_and_edit_rights(assistant):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    draft = await _activatable(editor, space, assistant)
    for user, can_edit in [(_user(), True), (_user(Permission.WIDGETS), False)]:
        user.tenant_id = editor.user.tenant_id
        other = _service(user, space, repo=editor.repo, can_edit=can_edit)
        with pytest.raises(UnauthorizedException):
            await other.activate_widget(
                draft.widget.id,
                revision=draft.widget.revision,
                access_fingerprint=draft.access_review.fingerprint,
            )
    assert draft.widget.status == WidgetStatus.DRAFT


async def test_new_admin_requirement_invalidates_an_in_flight_editor_publication(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    draft = await _activatable(editor, space, assistant)
    editor.tenant_service.stored["widget_policy"] = {"require_admin_approval": True}
    with pytest.raises(WidgetRevisionConflictError):
        await _activate_reviewed(editor, draft.widget.id)
    assert draft.widget.status == WidgetStatus.DRAFT


async def test_new_admin_requirement_stops_in_flight_changes_to_live_rules(assistant):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    draft = await _activatable(editor, space, assistant)
    active = await _activate_reviewed(editor, draft.widget.id)
    editor.tenant_service.stored["widget_policy"] = {"require_admin_approval": True}
    with pytest.raises(WidgetRevisionConflictError):
        await editor.update_widget(
            active.widget.id,
            WidgetUpdate(
                revision=active.widget.revision, allowed_origins=["https://a.se"]
            ),
        )
    assert active.widget.allowed_origins == ["https://www.kommun.se"]


async def test_reactivating_an_active_widget_is_rejected(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    service = _service(_user(Permission.WIDGETS, Permission.ADMIN), space, repo=repo)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="a"
    )
    await service.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {"revision": view.widget.revision, "allowed_origins": ["https://a.se"]}
        ),
    )
    await _activate_reviewed(service, view.widget.id)
    with pytest.raises(BadRequestException):
        await _activate_reviewed(service, view.widget.id)


async def test_update_enforces_tenant_policy(assistant):
    space, _ = _space(uuid4(), assistant)
    user = _user(Permission.WIDGETS, widget_policy={"max_daily_token_budget": 50_000})
    service = _service(user, space)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    with pytest.raises(WidgetPolicyViolationError) as exc:
        await service.update_widget(
            view.widget.id,
            WidgetUpdate.model_validate(
                {
                    "revision": view.widget.revision,
                    "limits": {"daily_token_budget": 100_000},
                }
            ),
        )
    assert exc.value.code == "widget_policy_violation"
    assert exc.value.details() == {"violations": ["daily_token_budget_exceeds_policy"]}


async def test_admin_review_hides_filenames_but_checks_replaced_attachments(assistant):
    def replace_file():
        assistant.deferred_attachment_metadata = (
            SimpleNamespace(id=uuid4(), name="confidential.pdf"),
        )

    replace_file()
    space, _ = _space(uuid4(), assistant)
    owner = _user(Permission.ADMIN, Permission.WIDGETS)
    editor = _service(owner, space)
    created = await editor.create_widget(
        space_id=space.id, target_id=assistant.id, name="Public"
    )
    wid = created.widget.id
    updated = await editor.update_widget(
        wid,
        WidgetUpdate.model_validate(
            {"revision": created.widget.revision, "allowed_origins": ["https://a.se"]}
        ),
    )
    assert "confidential.pdf" not in updated.access_review.model_dump_json()
    admin = _user(Permission.ADMIN)
    admin.tenant_id = owner.tenant_id
    outsider = _service(admin, space, repo=editor.repo)
    outsider.space_service.get_actor_for_read = AsyncMock(
        side_effect=UnauthorizedException()
    )
    outsider.space_service.get_space = AsyncMock(side_effect=UnauthorizedException())

    async def review():
        details = await outsider.overview_details_of([updated.widget])
        return details[wid].access_review

    original = await review()
    assert "confidential.pdf" not in original.model_dump_json()
    assert (
        original.grants()[0].resource_id == assistant.deferred_attachment_metadata[0].id
    )
    replace_file()
    with pytest.raises(WidgetRevisionConflictError):
        await outsider.activate_widget(
            wid,
            revision=updated.widget.revision,
            access_fingerprint=original.fingerprint,
        )
    current = await review()
    activated = await outsider.activate_widget(
        wid, revision=updated.widget.revision, access_fingerprint=current.fingerprint
    )
    assert activated.widget.status == WidgetStatus.ACTIVE
    assert "confidential.pdf" not in activated.access_review.model_dump_json()


@pytest.mark.parametrize("flag", ["show_sources", "show_specialist_answers"])
async def test_review_includes_each_visitor_visibility_setting(assistant, flag):
    space, _ = _space(uuid4(), assistant)
    service = _service(_user(Permission.ADMIN, Permission.WIDGETS), space)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    value = not getattr(view.widget, flag)
    changed = await service.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate({"revision": view.widget.revision, flag: value}),
    )
    assert getattr(changed.access_review, flag) is value
    assert changed.access_review.fingerprint != view.access_review.fingerprint


async def test_admin_runs_the_lifecycle_outside_their_own_spaces(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin_user = _user(Permission.WIDGETS, Permission.ADMIN)
    editor = _service(admin_user, space, repo=repo)
    view = await editor.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    await editor.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {"revision": view.widget.revision, "allowed_origins": ["https://a.se"]}
        ),
    )

    outsider = _service(admin_user, space, repo=repo)
    outsider.space_service.get_space = AsyncMock(
        side_effect=UnauthorizedException("not a member")
    )
    activated = await _activate_reviewed(outsider, view.widget.id)
    assert activated.widget.status == WidgetStatus.ACTIVE
    # Only the update locked its row (before any icon lock); activation reads
    # plainly and relies on the revision.
    assert repo.locked_reads == [view.widget.id]
    paused = await outsider.pause_widget(view.widget.id)
    assert paused.widget.status == WidgetStatus.PAUSED_BY_ADMIN
    archived = await outsider.archive_widget(view.widget.id)
    assert archived.widget.status == WidgetStatus.ARCHIVED
    # Both write past the revision check, so both decide on a locked row.
    assert repo.locked_reads == [view.widget.id] * 3


async def test_pause_is_allowed_for_editors_and_admins(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin_user = _user(Permission.WIDGETS, Permission.ADMIN)
    admin = _service(admin_user, space, repo=repo)
    view = await admin.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    await admin.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {"revision": view.widget.revision, "allowed_origins": ["https://a.se"]}
        ),
    )
    await _activate_reviewed(admin, view.widget.id)

    editor_user = _user(Permission.WIDGETS)
    editor_user.tenant_id = admin_user.tenant_id
    viewer = _service(editor_user, space, repo=repo, can_edit=False)
    with pytest.raises(UnauthorizedException):
        await viewer.pause_widget(view.widget.id)
    editor = _service(editor_user, space, repo=repo)
    paused = await editor.pause_widget(view.widget.id)
    editor.space_repo.get_widget_package_space.assert_not_awaited()
    assert paused.widget.status == WidgetStatus.PAUSED
    # 1 from the allowed_origins update, 1 from the pause.
    assert paused.widget.token_generation == 2

    # The kill switch bypasses the revision check and writes lifecycle columns
    # only, so it can neither lose to an autosave nor overwrite one.
    assert repo.last_update == {
        "check_revision": False,
        "only": frozenset({"status", "paused_at", "token_generation"}),
    }

    viewer_user = _user()
    viewer_user.tenant_id = admin_user.tenant_id
    await _activate_reviewed(admin, view.widget.id)
    with pytest.raises(UnauthorizedException):
        await _service(viewer_user, space, repo=repo).pause_widget(view.widget.id)


async def test_reading_widget_configuration_needs_the_widgets_permission(assistant):
    """Origins, limits and privacy are for widget managers, not every member."""
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    owner = _user(Permission.WIDGETS)
    view = await _service(owner, space, repo=repo).create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )

    member = _user()
    member.tenant_id = owner.tenant_id
    reader = _service(member, space, can_edit=False, repo=repo)
    with pytest.raises(UnauthorizedException):
        await reader.get_widget(view.widget.id)
    with pytest.raises(UnauthorizedException):
        await reader.list_widgets(space.id)

    # The tenant-wide permission, granted for another space, does not open
    # this space's configuration to someone who only views it here.
    viewer_elsewhere = _user(Permission.WIDGETS)
    viewer_elsewhere.tenant_id = owner.tenant_id
    viewer = _service(viewer_elsewhere, space, can_edit=False, repo=repo)
    with pytest.raises(UnauthorizedException):
        await viewer.get_widget(view.widget.id)
    with pytest.raises(UnauthorizedException):
        await viewer.list_widgets(space.id)

    admin = _user(Permission.ADMIN)
    admin.tenant_id = owner.tenant_id
    assert (
        await _service(admin, space, can_edit=False, repo=repo).get_widget(
            view.widget.id
        )
    ).widget.id == view.widget.id

    updated = await _service(owner, space, repo=repo).update_widget(
        view.widget.id,
        WidgetUpdate(revision=view.widget.revision, name="Allowed"),
    )
    assert updated.widget.name == "Allowed"


async def test_policy_update_merges_and_validates(assistant):
    space, _ = _space(uuid4(), assistant)
    service = _service(
        _user(Permission.ADMIN, widget_policy={"max_retention_days": 90}), space
    )
    policy = await service.update_policy({"max_daily_token_budget": 10_000})
    assert policy.max_retention_days == 90
    assert policy.max_daily_token_budget == 10_000

    with pytest.raises(BadRequestException):
        await service.update_policy({"min_retention_days": 400})

    # Editors read the policy so they can hold their fields to it.
    editor = _service(
        _user(Permission.WIDGETS, widget_policy={"max_retention_days": 90}), space
    )
    assert editor.read_policy().max_retention_days == 90
    with pytest.raises(UnauthorizedException):
        _service(_user(), space).read_policy()

    with pytest.raises(UnauthorizedException):
        await _service(_user(Permission.WIDGETS), space).update_policy({})


async def test_policy_update_merges_into_the_locked_row_not_the_request_snapshot(
    assistant,
):
    """Two administrators saving different fields keep both changes."""
    space, _ = _space(uuid4(), assistant)
    service = _service(
        _user(Permission.ADMIN, widget_policy={"max_retention_days": 90}), space
    )
    # Another request committed meanwhile; this user's snapshot is older.
    service.tenant_service.stored["widget_policy"] = {
        "max_retention_days": 30,
        "allow_bot_protection_none": False,
    }

    policy = await service.update_policy({"max_daily_token_budget": 10_000})

    assert policy.max_retention_days == 30
    assert policy.allow_bot_protection_none is False
    assert policy.max_daily_token_budget == 10_000
    service.tenant_service.lock_widget_policy.assert_awaited_once_with(
        service.user.tenant_id
    )


async def _linked_setup(assistant):
    from eneo.widgets.domain.widget import WidgetTheme
    from eneo.widgets.domain.widget_template import TemplateLockGroup, WidgetTemplate

    user = _user(Permission.WIDGETS)
    space, _ = _space(uuid4(), assistant)
    template_repo = _InMemoryTemplateRepo()
    template = WidgetTemplate.create(tenant_id=user.tenant_id, name="Kommunblå")
    template.theme = WidgetTheme(primary_color="#123456", radius=4)
    template.texts = template.texts.model_copy(
        update={"title": "Fråga oss", "footer_text": "Personuppgifter hanteras…"}
    )
    template.locked_groups = [
        TemplateLockGroup.APPEARANCE,
        TemplateLockGroup.LEGAL_TEXTS,
    ]
    template.publish(by=user.id)
    template = await template_repo.add(template)
    service = _service(user, space, template_repo=template_repo)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w", template_id=template.id
    )
    # The release is read under lock so a publication cannot slip in between.
    assert template_repo.locked_reads == [template.id]
    return service, view, template


async def test_linked_widget_copies_the_template_and_reports_the_link(assistant):
    service, view, template = await _linked_setup(assistant)
    widget = view.widget
    assert widget.template_id == template.id
    assert widget.theme.primary_color == "#123456"
    assert widget.texts.title == "Fråga oss"  # unlocked groups are copied once
    assert widget.texts.footer_text == "Personuppgifter hanteras…"
    assert view.template is not None and view.template.locked_groups == [
        "appearance",
        "legal_texts",
    ]
    fetched = await service.get_widget(widget.id)
    assert fetched.template is not None and fetched.template.id == template.id
    listed = await service.list_widgets(widget.space_id)
    assert listed[0].template is not None and listed[0].template.id == template.id


async def test_update_rejects_locked_parts_and_accepts_the_rest(assistant):
    from eneo.widgets.domain.exceptions import WidgetFieldLockedError

    service, view, template = await _linked_setup(assistant)
    widget = view.widget
    texts = widget.texts.model_dump()

    with pytest.raises(WidgetFieldLockedError) as locked:
        await service.update_widget(
            widget.id,
            WidgetUpdate.model_validate(
                {
                    "revision": widget.revision,
                    "theme": {**widget.theme.model_dump(), "primary_color": "#000000"},
                }
            ),
        )
    assert locked.value.fields == ["theme"]
    assert locked.value.code == "field_locked_by_template"

    with pytest.raises(WidgetFieldLockedError) as locked:
        await service.update_widget(
            widget.id,
            WidgetUpdate.model_validate(
                {"revision": widget.revision, "texts": {**texts, "footer_text": "Egen"}}
            ),
        )
    assert locked.value.fields == ["texts.footer_text"]

    # The texts group is sent whole: unchanged locked values pass and the
    # unlocked title (wording) is editable.
    updated = await service.update_widget(
        widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": widget.revision,
                "texts": {**texts, "title": "Egen titel"},
                "theme": widget.theme.model_dump(),
                "language": widget.language.value,
            }
        ),
    )
    assert updated.widget.texts.title == "Egen titel"
    assert updated.widget.texts.footer_text == "Personuppgifter hanteras…"


async def test_detaching_keeps_values_and_frees_every_part(assistant):
    service, view, template = await _linked_setup(assistant)
    widget = view.widget

    detached = await service.detach_template(widget.id, revision=widget.revision)
    assert detached.widget.template_id is None
    assert detached.template is None
    assert detached.widget.theme.primary_color == "#123456"

    updated = await service.update_widget(
        detached.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": detached.widget.revision,
                "theme": {**widget.theme.model_dump(), "primary_color": "#000000"},
            }
        ),
    )
    assert updated.widget.theme.primary_color == "#000000"

    relinked = await service.link_template(
        updated.widget.id, template.id, revision=updated.widget.revision
    )
    assert relinked.widget.template_id == template.id
    assert relinked.widget.theme.primary_color == "#123456"
    assert service.template_repo.locked_reads == [template.id, template.id]


async def test_widgets_follow_only_published_templates(assistant):
    from eneo.widgets.domain.exceptions import WidgetTemplateNotPublishedError
    from eneo.widgets.domain.widget import WidgetTheme
    from eneo.widgets.domain.widget_template import WidgetTemplate

    user = _user(Permission.WIDGETS)
    space, _ = _space(uuid4(), assistant)
    template_repo = _InMemoryTemplateRepo()
    draft = await template_repo.add(
        WidgetTemplate.create(tenant_id=user.tenant_id, name="Utkast")
    )
    service = _service(user, space, template_repo=template_repo)

    with pytest.raises(WidgetTemplateNotPublishedError):
        await service.create_widget(
            space_id=space.id, target_id=assistant.id, name="w", template_id=draft.id
        )

    # Linking takes the published release, not the draft being edited.
    draft.theme = WidgetTheme(primary_color="#123456")
    draft.publish(by=user.id)
    draft.theme = WidgetTheme(primary_color="#000000")
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w", template_id=draft.id
    )
    assert view.widget.theme.primary_color == "#123456"

    # A template of another organisation cannot be followed, whatever its id.
    foreign = await template_repo.add(
        WidgetTemplate.create(tenant_id=uuid4(), name="Främmande")
    )
    with pytest.raises(NotFoundException):
        await service.create_widget(
            space_id=space.id, target_id=assistant.id, name="w", template_id=foreign.id
        )


async def _serving_widget(assistant, *, widget_policy=None):
    space, _ = _space(uuid4(), assistant)
    user = _user(Permission.WIDGETS, Permission.ADMIN, widget_policy=widget_policy)
    service = _service(user, space)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    await service.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {"revision": view.widget.revision, "allowed_origins": ["https://a.se"]}
        ),
    )
    return service, (await _activate_reviewed(service, view.widget.id)).widget


@pytest.mark.parametrize(
    ("change", "blocker"),
    [
        (
            lambda w: {"texts": {**w.texts.model_dump(), "subtitle": ""}},
            "subtitle_empty",
        ),
        (lambda w: {"allowed_origins": []}, "allowed_origins_empty"),
    ],
)
async def test_an_active_widget_cannot_be_edited_out_of_serving(
    assistant, change, blocker
):
    service, widget = await _serving_widget(assistant)
    with pytest.raises(WidgetServingBlockedError) as exc:
        await service.update_widget(
            widget.id,
            WidgetUpdate.model_validate(
                {"revision": widget.revision, **change(widget)}
            ),
        )
    assert exc.value.code == "widget_serving_blocked"
    assert exc.value.blockers == [blocker]

    # A draft may pass through the same state on its way to activation.
    space, _ = _space(uuid4(), assistant)
    draft_service = _service(_user(Permission.WIDGETS), space)
    draft = (
        await draft_service.create_widget(
            space_id=space.id, target_id=assistant.id, name="d"
        )
    ).widget
    view = await draft_service.update_widget(
        draft.id,
        WidgetUpdate.model_validate({"revision": draft.revision, **change(draft)}),
    )
    assert blocker in view.activation_blockers


async def test_linking_an_active_widget_to_a_release_without_disclosure_is_refused(
    assistant,
):
    from eneo.widgets.domain.widget_template import TemplateLockGroup, WidgetTemplate

    service, widget = await _serving_widget(assistant)
    template = WidgetTemplate.create(tenant_id=service.user.tenant_id, name="Tyst")
    template.texts = template.texts.model_copy(update={"subtitle": ""})
    template.locked_groups = [TemplateLockGroup.APPEARANCE]
    template.publish(by=service.user.id)
    template = await service.template_repo.add(template)

    with pytest.raises(WidgetServingBlockedError) as exc:
        await service.link_template(widget.id, template.id, revision=widget.revision)
    assert exc.value.blockers == ["subtitle_empty"]


async def test_a_tightened_policy_holds_edits_to_the_settings_they_change(assistant):
    service, widget = await _serving_widget(assistant)
    assert widget.limits.daily_token_budget == 500_000
    service.user.tenant.widget_policy = {"max_daily_token_budget": 100_000}

    renamed = await service.update_widget(
        widget.id,
        WidgetUpdate.model_validate({"revision": widget.revision, "name": "Nytt namn"}),
    )
    assert renamed.widget.name == "Nytt namn"
    assert renamed.activation_blockers == ["daily_token_budget_exceeds_policy"]

    limits = widget.limits.model_dump()
    with pytest.raises(WidgetPolicyViolationError) as exc:
        await service.update_widget(
            widget.id,
            WidgetUpdate.model_validate(
                {
                    "revision": widget.revision,
                    "limits": {**limits, "daily_token_budget": 400_000},
                }
            ),
        )
    assert exc.value.violations == ["daily_token_budget_exceeds_policy"]

    compliant = await service.update_widget(
        widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": widget.revision,
                "limits": {**limits, "daily_token_budget": 100_000},
            }
        ),
    )
    assert compliant.activation_blockers == []


async def test_activation_reports_policy_violations_as_structured_codes(assistant):
    space, _ = _space(uuid4(), assistant)
    user = _user(
        Permission.WIDGETS,
        Permission.ADMIN,
        widget_policy={"allow_bot_protection_none": True},
    )
    service = _service(user, space)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    await service.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": view.widget.revision,
                "allowed_origins": ["https://a.se"],
                "bot_protection": "none",
            }
        ),
    )
    user.tenant.widget_policy = {"allow_bot_protection_none": False}
    with pytest.raises(WidgetPolicyViolationError) as exc:
        await _activate_reviewed(service, view.widget.id)
    assert exc.value.details() == {"violations": ["bot_protection_none_not_allowed"]}


async def test_forbidding_bot_protection_none_revokes_tokens_minted_without_it(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    user = _user(Permission.ADMIN, widget_policy={"allow_bot_protection_none": True})
    service = _service(user, space, repo=repo)

    await service.update_policy({"max_daily_token_budget": 10_000})
    await service.update_policy({"allow_bot_protection_none": True})
    assert repo.revoked == []

    await service.update_policy({"allow_bot_protection_none": False})
    assert repo.revoked == [(user.tenant_id, BotProtection.NONE)]


async def test_create_refuses_an_assistant_that_left_the_space_meanwhile(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    service = _service(_user(Permission.WIDGETS), space, repo=repo)
    repo.target_spaces[assistant.id] = uuid4()
    with pytest.raises(NotFoundException):
        await service.create_widget(space_id=space.id, target_id=assistant.id, name="w")
    assert repo.rows == {}


async def test_persona_avatar_is_checked_before_the_write_and_released_after(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    repo, icons = _InMemoryRepo(), _FakeIconRepo()
    user = _user(Permission.WIDGETS)
    service = _service(user, space, repo=repo, icon_repo=icons)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    first, second = uuid4(), uuid4()

    updated = await service.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": view.widget.revision,
                "persona": {"name": "Sigge", "avatar_icon_id": first},
            }
        ),
    )
    assert updated.widget.persona.avatar_icon_id == first
    # The row was locked before the icons (see IconRepository.lock_for_change).
    assert repo.locked_reads == [view.widget.id]
    assert icons.attachable == [(None, first, user.tenant_id, user.id)]
    assert icons.released == [(None, first)]

    await service.update_widget(
        updated.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": updated.widget.revision,
                "persona": {"name": "Sigge", "avatar_icon_id": second},
            }
        ),
    )
    assert icons.attachable[-1] == (first, second, user.tenant_id, user.id)
    assert icons.released[-1] == (first, second)

    # An update that leaves the persona alone neither checks nor releases.
    icons.attachable.clear()
    icons.released.clear()
    current = await service.get_widget(view.widget.id)
    await service.update_widget(
        current.widget.id,
        WidgetUpdate.model_validate(
            {"revision": current.widget.revision, "name": "Ny"}
        ),
    )
    assert icons.attachable == [(second, second, user.tenant_id, user.id)]
    assert icons.released == [(second, second)]


async def test_linking_a_template_releases_the_widgets_own_avatar(assistant):
    from eneo.widgets.domain.widget import WidgetPersona
    from eneo.widgets.domain.widget_template import WidgetTemplate

    space, _ = _space(uuid4(), assistant)
    repo, template_repo, icons = (
        _InMemoryRepo(),
        _InMemoryTemplateRepo(),
        _FakeIconRepo(),
    )
    admin = _user(Permission.WIDGETS, Permission.ADMIN)
    service = _service(
        admin, space, repo=repo, template_repo=template_repo, icon_repo=icons
    )
    template_avatar, own_avatar = uuid4(), uuid4()
    template = WidgetTemplate.create(tenant_id=admin.tenant_id, name="Mall")
    template.persona = WidgetPersona(name="Sigge", avatar_icon_id=template_avatar)
    template.publish(by=admin.id)
    template = await template_repo.add(template)

    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    view = await service.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": view.widget.revision,
                "persona": {"name": "Egen", "avatar_icon_id": own_avatar},
            }
        ),
    )
    icons.released.clear()
    linked = await service.link_template(
        view.widget.id, template.id, revision=view.widget.revision
    )
    assert linked.widget.persona.avatar_icon_id == template_avatar
    assert icons.released == [(own_avatar, template_avatar)]


@pytest.mark.parametrize(
    "failure",
    [
        NoModelSelectedException("x"),
        ModelNotAvailableException("x"),
        KnowledgeModelUnavailableException("x"),
        SecurityClassificationMismatchException("x"),
    ],
    ids=lambda failure: type(failure).__name__,
)
async def test_a_target_the_space_cannot_ask_blocks_activation(assistant, failure):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    view = await editor.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    await editor.update_widget(
        view.widget.id,
        WidgetUpdate.model_validate(
            {
                "revision": view.widget.revision,
                "allowed_origins": ["https://www.kommun.se"],
            }
        ),
    )
    space.can_ask_assistant = MagicMock(side_effect=failure)

    assert (await editor.get_widget(view.widget.id)).activation_blockers == [
        "target_cannot_answer"
    ]
    space.can_ask_assistant.assert_called_with(assistant=assistant)

    admin_user = _user(Permission.ADMIN)
    admin_user.tenant_id = editor.user.tenant_id
    with pytest.raises(WidgetServingBlockedError) as exc:
        await _activate_reviewed(
            _service(admin_user, space, repo=editor.repo), view.widget.id
        )
    assert exc.value.blockers == ["target_cannot_answer"]


async def test_a_target_that_is_gone_is_not_also_reported_as_unable_to_answer(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    service = _service(_user(Permission.WIDGETS), space)
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    space.get_assistant.side_effect = NotFoundException()

    blockers = (await service.get_widget(view.widget.id)).activation_blockers

    assert "target_not_published" in blockers
    assert "target_cannot_answer" not in blockers


async def test_blockers_of_many_widgets_load_each_space_once(assistant):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    first = await editor.create_widget(
        space_id=space.id, target_id=assistant.id, name="a"
    )
    second = await editor.create_widget(
        space_id=space.id, target_id=assistant.id, name="b"
    )
    space.can_ask_assistant = MagicMock(side_effect=ModelNotAvailableException("x"))

    details = await editor.overview_details_of([first.widget, second.widget])

    assert {
        widget_id: detail.activation_blockers for widget_id, detail in details.items()
    } == {
        first.widget.id: ["allowed_origins_empty", "target_cannot_answer"],
        second.widget.id: ["allowed_origins_empty", "target_cannot_answer"],
    }
    assert all(
        not detail.access_review.has("tool", "allowed") for detail in details.values()
    )
    editor.space_repo.get_widget_package_space.assert_awaited_once_with(
        space.id, {assistant.id}
    )


# --- MCP servers outside Eneo (security audit M1) -----------------------------


def _tool(name, *, enabled=True):
    return MCPServerTool(
        mcp_server_id=uuid4(),
        id=uuid4(),
        name=name,
        enabled_override=enabled,
        description=name,
    )


def _external_server(
    name, tools=(), *, purpose="general", is_internal=False, enabled=True
):
    """An MCP server as the assistant entity carries it."""
    return SimpleNamespace(
        id=uuid4(),
        name=name,
        purpose=purpose,
        is_enabled=enabled,
        is_internal=is_internal,
        http_auth_type="none",
        tools_loaded=True,
        tools=[_tool(tool) for tool in tools],
    )


async def _activatable(service, space, assistant):
    view = await service.create_widget(
        space_id=space.id, target_id=assistant.id, name="w"
    )
    return await service.update_widget(
        view.widget.id,
        WidgetUpdate(
            revision=view.widget.revision, allowed_origins=["https://www.kommun.se"]
        ),
    )


async def test_review_counts_replaced_grants_without_disclosing_former_resources(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    user = _user(Permission.WIDGETS, widget_policy={"require_access_approval": True})
    editor = _service(user, space)
    previous = SimpleNamespace(id=uuid4(), name="Same name")
    assistant.collections = [previous]
    draft = await _activatable(editor, space, assistant)
    widget = draft.widget
    widget.approved_access = draft.access_review.grants()
    assistant.collections = [SimpleNamespace(id=uuid4(), name=previous.name)]
    assistant.mcp_servers = [_external_server("Office", ["search", "lookup"])]
    review = (await editor.get_widget(widget.id)).access_review
    assert review.model_dump()["changes_since_approval"] == [
        {"kind": "collection", "added": 1, "removed": 1},
        {"kind": "tool", "added": 2, "removed": 0},
    ]
    assert str(previous.id) not in review.model_dump_json()
    assert "previous_grants" not in review.model_dump()

    user.tenant.widget_policy = {"require_access_approval": False}
    assert (
        await editor.get_widget(widget.id)
    ).access_review.changes_since_approval == []


async def test_review_includes_the_limits_visitors_actually_encounter(assistant):
    space, _ = _space(uuid4(), assistant)
    editor = _service(_user(Permission.WIDGETS), space)
    draft = await _activatable(editor, space, assistant)
    widget = draft.widget
    widget.limits.messages_per_visitor_10min = 3
    widget.limits.messages_per_ip_hour = 17
    widget.limits.max_question_chars = 725
    widget.limits.max_session_turns = 12

    view = (await editor.overview_details_of([widget]))[widget.id]
    review = view.access_review
    assert review.messages_per_visitor_10min == 3
    assert review.messages_per_ip_hour == 17
    assert review.max_question_chars == 725
    assert review.max_session_turns == 12
    assert (
        review.fingerprint
        == (await editor.get_widget(widget.id)).access_review.fingerprint
    )

    widget.limits.messages_per_ip_hour = 18
    assert (
        review.fingerprint
        != (await editor.get_widget(widget.id)).access_review.fingerprint
    )
    editor.user.tenant.widget_policy = {"max_retention_days": 0}
    assert (await editor.get_widget(widget.id)).access_review.max_session_turns == 1
    assert widget.limits.max_session_turns == 12


async def test_archived_widget_never_reviews_later_assistant_changes(assistant):
    space, _ = _space(uuid4(), assistant)
    user = _user(Permission.ADMIN, Permission.WIDGETS)
    admin = _service(user, space)
    draft = await _activatable(admin, space, assistant)
    await _activate_reviewed(admin, draft.widget.id)
    archived = (await admin.archive_widget(draft.widget.id)).widget
    user.tenant.widget_policy = {"require_access_approval": True}
    assistant.collections = [SimpleNamespace(id=uuid4(), name="New collection")]
    assistant.mcp_servers = [_external_server("New server", ["new_tool"])]
    admin.space_repo.get_widget_package_space.reset_mock()

    overview = await admin.overview_details_of([archived])
    for view in (
        overview[archived.id],
        await admin.get_widget(archived.id),
        *(await admin.list_widgets(space.id)),
    ):
        assert view.activation_blockers == ["archived"]
        assert view.access_review is None
    with pytest.raises(WidgetServingBlockedError) as error:
        await admin.activate_widget(
            archived.id,
            revision=archived.revision,
            access_fingerprint=draft.access_review.fingerprint,
        )
    assert error.value.blockers == ["archived"]
    admin.space_repo.get_widget_package_space.assert_not_awaited()


async def test_search_provider_is_shared_per_space_but_approvals_are_per_widget(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    user = _user(Permission.WIDGETS, widget_policy={"require_access_approval": True})
    editor = _service(user, space)
    first = await _activatable(editor, space, assistant)
    second = await _activatable(editor, space, assistant)
    space.enabled_capabilities = assistant.enabled_capabilities = ["web_search"]
    lookup = editor.assistant_service.widget_web_search
    lookup.return_value = _external_server("Search", ["search"], purpose="web_search")
    review = (await editor.get_widget(first.widget.id)).access_review
    assert review.changes_since_approval == []
    first.widget.approved_access = review.grants()
    lookup.reset_mock()

    widgets = [first.widget, second.widget]
    views = await editor.overview_details_of(widgets)
    assert views[first.widget.id].access_review.has("web_search", "allowed")
    assert views[first.widget.id].access_review.changes_since_approval == []
    assert views[second.widget.id].access_review.has("web_search", "pending")
    lookup.assert_awaited_once_with(space)

    # A missing provider is also resolved only once, and only for this read.
    lookup.reset_mock()
    lookup.return_value = None
    views = await editor.overview_details_of(widgets)
    assert all(v.access_review.has("web_search", "unavailable") for v in views.values())
    assert views[first.widget.id].access_review.model_dump()[
        "changes_since_approval"
    ] == [{"kind": "web_search", "added": 0, "removed": 1}]
    lookup.assert_awaited_once_with(space)


async def test_widget_activation_and_visitor_view_follow_the_available_specialists(
    assistant,
):
    child = SimpleNamespace(
        name="Public",
        collections=[],
        websites=[],
        integration_knowledge_list=[],
        deferred_attachment_metadata=(),
        attachments=[],
        id=uuid4(),
        published=False,
        completion_model=assistant.completion_model,
        enabled_capabilities=["web_search"],
        mcp_servers=[_external_server("Office", ["search"])],
        rerank_model_id=uuid4(),
    )
    assistant.specialist_ids = {child.id}
    assistant.orchestrates = True
    space, _ = _space(uuid4(), assistant)
    space.assistants = [assistant, child]
    space.enabled_capabilities = ["web_search"]
    admin = _service(_user(Permission.ADMIN, Permission.WIDGETS), space)
    view = await _activatable(admin, space, assistant)
    assert "no_available_specialists" in view.activation_blockers
    assert not view.access_review.has("tool", "allowed")
    assert not view.access_review.has("web_search", "allowed")
    child.published = True
    admin.rerank_service.selectable.return_value = False
    with pytest.raises(WidgetServingBlockedError):
        await _activate_reviewed(admin, view.widget.id)
    assistant.rerank_model_id = uuid4()
    admin.rerank_service.selectable.side_effect = (
        lambda model_id, _: model_id != assistant.rerank_model_id
    )
    blocked = await admin.get_widget(view.widget.id)
    assert blocked.activation_blockers == ["target_cannot_answer"]
    with pytest.raises(WidgetServingBlockedError):
        await _activate_reviewed(admin, view.widget.id)
    assistant.rerank_model_id = None
    live = await _activate_reviewed(admin, view.widget.id)
    assert not live.activation_blockers
    assert [server["name"] for server in audit_external_tools(live.access_review)] == [
        "Office"
    ]
    assert not live.access_review.has("web_search", "allowed")
    assert live.access_review.has("web_search", "unavailable")


async def test_a_new_tool_requires_a_fresh_review_even_without_grant_enforcement(
    assistant,
):
    space, _ = _space(uuid4(), assistant)
    admin = _service(_user(Permission.ADMIN, Permission.WIDGETS), space)
    draft = await _activatable(admin, space, assistant)
    assert not draft.access_review.approval_required
    assistant.mcp_servers = [_external_server("Office", ["search"])]
    with pytest.raises(WidgetRevisionConflictError):
        await admin.activate_widget(
            draft.widget.id,
            revision=draft.widget.revision,
            access_fingerprint=draft.access_review.fingerprint,
        )
    assert admin.repo.rows[draft.widget.id].status == WidgetStatus.DRAFT
    live = await _activate_reviewed(admin, draft.widget.id)
    assert live.access_review.has("tool", "allowed")
    assert live.widget.approved_access is None


async def test_activation_lists_the_enabled_external_tools(assistant):
    server = _external_server("Ärendesystemet", ["search_cases", "create_case"])
    server.tools[0].display_name = "Sök ärende"
    server.tools.append(_tool("delete_case", enabled=False))
    assistant.mcp_servers = [server]
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin_user = _user(Permission.WIDGETS, Permission.ADMIN)
    admin = _service(admin_user, space, repo=repo)
    view = await _activatable(admin, space, assistant)
    widget_id = view.widget.id
    create, search = server.tools[1], server.tools[0]

    # The tools the assistant has switched on, by their admin display name.
    assert audit_external_tools(view.access_review)[0] == {
        "id": str(server.id),
        "name": "Ärendesystemet",
        "tools": [
            {"id": str(create.id), "name": "create_case"},
            {"id": str(search.id), "name": "Sök ärende"},
        ],
    }
    activated = await _activate_reviewed(admin, widget_id)
    assert activated.widget.status == WidgetStatus.ACTIVE


async def test_the_policy_can_forbid_external_servers(assistant):
    server = _external_server("Ärendesystemet", ["create_case"])
    assistant.mcp_servers = [server]
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin = _service(
        _user(
            Permission.WIDGETS,
            Permission.ADMIN,
            widget_policy={"allow_external_tools": False},
        ),
        space,
        repo=repo,
    )
    view = await _activatable(admin, space, assistant)
    assert view.activation_blockers == ["external_tools_not_allowed"]

    with pytest.raises(WidgetServingBlockedError) as exc:
        await _activate_reviewed(admin, view.widget.id)
    assert exc.value.blockers == ["external_tools_not_allowed"]
    assert repo.rows[view.widget.id].status == WidgetStatus.DRAFT


async def test_a_live_widget_is_flagged_when_the_policy_turns_external_servers_off(
    assistant,
):
    server = _external_server("Ärendesystemet", ["create_case"])
    assistant.mcp_servers = [server]
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin_user = _user(Permission.WIDGETS, Permission.ADMIN)
    admin = _service(admin_user, space, repo=repo)
    view = await _activatable(admin, space, assistant)
    await _activate_reviewed(admin, view.widget.id)

    await admin.update_policy({"allow_external_tools": False})
    admin_user.tenant.widget_policy = admin.tenant_service.stored["widget_policy"]
    live = await admin.get_widget(view.widget.id)
    assert live.widget.status == WidgetStatus.ACTIVE
    assert live.activation_blockers == ["external_tools_not_allowed"]
    details = await admin.overview_details_of([live.widget])
    assert details[live.widget.id].activation_blockers == ["external_tools_not_allowed"]
    assert not details[live.widget.id].access_review.has("tool", "allowed")
    assert details[live.widget.id].access_review.has("tool", "blocked")


async def test_only_tools_switched_on_at_general_servers_outside_eneo_count(
    assistant,
):
    nothing_on = _external_server("Bokningen")
    nothing_on.tools = [_tool("book_slot", enabled=False)]
    assistant.mcp_servers = [
        _external_server("Sökleverantören", ["search"], purpose="web_search"),
        _external_server("Kunskap", ["search"], is_internal=True),
        _external_server("Avstängd", ["create_case"], enabled=False),
        nothing_on,
    ]
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin = _service(_user(Permission.WIDGETS, Permission.ADMIN), space, repo=repo)
    view = await _activatable(admin, space, assistant)
    assert not view.access_review.has("tool", "allowed")
    activated = await _activate_reviewed(admin, view.widget.id)
    assert activated.widget.status == WidgetStatus.ACTIVE


# --- governed settings on an active widget (L2, L3) --------------------------


async def test_restricted_live_settings_require_admin(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    editor_user = _user(
        Permission.WIDGETS, widget_policy={"require_admin_approval": True}
    )
    editor = _service(editor_user, space, repo=repo)
    admin_user = _user(
        Permission.WIDGETS,
        Permission.ADMIN,
        widget_policy={"require_admin_approval": True},
    )
    admin_user.tenant_id = editor_user.tenant_id
    admin = _service(admin_user, space, repo=repo)

    view = await _activatable(editor, space, assistant)
    widget_id = view.widget.id
    # A draft's rules are the editor's to set.
    view = await editor.update_widget(
        widget_id,
        WidgetUpdate(
            revision=view.widget.revision,
            privacy={"retention_days": 7},  # type: ignore[arg-type]
        ),
    )
    await _activate_reviewed(admin, widget_id)

    def update(**fields):
        return WidgetUpdate(revision=repo.rows[widget_id].revision, **fields)

    with pytest.raises(WidgetAdminRequiredError) as exc:
        await editor.update_widget(widget_id, update(allowed_origins=["https://a.se"]))
    assert exc.value.status_code == 403
    assert exc.value.details() == {"fields": ["allowed_origins"]}
    with pytest.raises(WidgetAdminRequiredError) as exc:
        await editor.update_widget(
            widget_id,
            update(
                privacy={"retention_days": 1, "store_feedback_text": True},  # type: ignore[arg-type]
                allowed_origins=["https://a.se"],
            ),
        )
    assert exc.value.details() == {"fields": ["allowed_origins", "privacy"]}
    assert repo.rows[widget_id].allowed_origins == ["https://www.kommun.se"]

    # The same values again are no change, and the rest of the widget stays the editor's.
    await editor.update_widget(
        widget_id, update(allowed_origins=["https://www.kommun.se/"], name="Chatten")
    )
    assert repo.rows[widget_id].name == "Chatten"
    await editor.update_widget(
        widget_id,
        update(limits={"daily_token_budget": 100_000}),  # type: ignore[arg-type]
    )

    changed = await admin.update_widget(
        widget_id, update(allowed_origins=["https://a.se"])
    )
    assert changed.widget.allowed_origins == ["https://a.se"]
    assert changed.previous is not None
    assert changed.previous.allowed_origins == ["https://www.kommun.se"]

    # Paused, the widget's rules are the editor's again.
    await editor.pause_widget(widget_id)
    await editor.update_widget(widget_id, update(allowed_origins=["https://b.se"]))
    assert repo.rows[widget_id].allowed_origins == ["https://b.se"]


async def test_restricted_live_detach_requires_admin(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    editor_user = _user(
        Permission.WIDGETS, widget_policy={"require_admin_approval": True}
    )
    editor = _service(editor_user, space, repo=repo)
    admin_user = _user(
        Permission.WIDGETS,
        Permission.ADMIN,
        widget_policy={"require_admin_approval": True},
    )
    admin_user.tenant_id = editor_user.tenant_id
    admin = _service(admin_user, space, repo=repo)
    view = await _activatable(editor, space, assistant)
    widget_id = view.widget.id
    await _activate_reviewed(admin, widget_id)
    template_id = uuid4()
    repo.rows[widget_id] = repo.rows[widget_id].model_copy(
        update={"template_id": template_id}
    )

    with pytest.raises(WidgetAdminRequiredError) as exc:
        await editor.detach_template(widget_id, revision=repo.rows[widget_id].revision)
    assert exc.value.details() == {"fields": ["template"]}
    assert repo.rows[widget_id].template_id == template_id

    detached = await admin.detach_template(
        widget_id, revision=repo.rows[widget_id].revision
    )
    assert detached.widget.template_id is None
    assert detached.previous is not None
    assert detached.previous.template_id == template_id

    # Paused, an editor detaches.
    repo.rows[widget_id] = repo.rows[widget_id].model_copy(
        update={"template_id": template_id}
    )
    await editor.pause_widget(widget_id)
    await editor.detach_template(widget_id, revision=repo.rows[widget_id].revision)
    assert repo.rows[widget_id].template_id is None


async def test_restricted_live_template_switch_requires_admin(assistant):
    from eneo.widgets.domain.widget_template import WidgetTemplate

    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    template_repo = _InMemoryTemplateRepo()
    editor_user = _user(
        Permission.WIDGETS, widget_policy={"require_admin_approval": True}
    )
    editor = _service(editor_user, space, repo=repo, template_repo=template_repo)
    admin_user = _user(
        Permission.WIDGETS,
        Permission.ADMIN,
        widget_policy={"require_admin_approval": True},
    )
    admin_user.tenant_id = editor_user.tenant_id
    admin = _service(admin_user, space, repo=repo, template_repo=template_repo)
    templates = []
    for name in ("Kommunblå", "Kontrast"):
        template = WidgetTemplate.create(tenant_id=editor_user.tenant_id, name=name)
        template.publish(by=admin_user.id)
        templates.append(await template_repo.add(template))
    first, second = templates
    view = await _activatable(editor, space, assistant)
    widget_id = view.widget.id
    await _activate_reviewed(admin, widget_id)

    def revision():
        return repo.rows[widget_id].revision

    # A first template, and the same one again, only add locks.
    await editor.link_template(widget_id, first.id, revision=revision())
    relinked = await editor.link_template(widget_id, first.id, revision=revision())
    assert relinked.previous is not None
    assert relinked.previous.template_id == first.id

    with pytest.raises(WidgetAdminRequiredError) as exc:
        await editor.link_template(widget_id, second.id, revision=revision())
    assert exc.value.details() == {"fields": ["template"]}
    assert repo.rows[widget_id].template_id == first.id

    switched = await admin.link_template(widget_id, second.id, revision=revision())
    assert switched.widget.template_id == second.id

    # Paused, an editor switches.
    await editor.pause_widget(widget_id)
    await editor.link_template(widget_id, first.id, revision=revision())
    assert repo.rows[widget_id].template_id == first.id


# --- preview tokens (L4) ------------------------------------------------------


async def test_preview_tokens_are_minted_for_drafts_and_active_widgets_only(assistant):
    space, _ = _space(uuid4(), assistant)
    repo = _InMemoryRepo()
    admin = _service(_user(Permission.WIDGETS, Permission.ADMIN), space, repo=repo)
    view = await _activatable(admin, space, assistant)
    widget_id = view.widget.id

    token, _ = await admin.preview_token(widget_id)
    assert token
    await _activate_reviewed(admin, widget_id)
    token, _ = await admin.preview_token(widget_id)
    assert token

    await admin.pause_widget(widget_id)
    with pytest.raises(WidgetPreviewUnavailableError) as exc:
        await admin.preview_token(widget_id)
    assert exc.value.code == "preview_unavailable_while_paused"

    await admin.archive_widget(widget_id)
    with pytest.raises(BadRequestException):
        await admin.preview_token(widget_id)
