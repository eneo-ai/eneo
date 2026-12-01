from collections.abc import MutableMapping
from typing import cast
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from eneo.actors import (
    ActorFactory,
    ActorManager,
    SpaceAction,
    SpaceActor,
    SpaceResourceType,
)
from eneo.actors.actors.space_actor import SpaceAccessFacts, SpaceRoleFact
from eneo.assistants.assistant import AssistantOrigin
from eneo.roles.permissions import Permission

# All tenant-level permissions — test users should have these by default
# so tests focus on space-role logic, not tenant-permission blocking
ALL_PERMISSIONS = set(Permission)

# Every mock space, user and key lives in this tenant unless a test says otherwise.
TENANT_ID = UUID("00000000-0000-0000-0000-00000000aaaa")
OTHER_TENANT_ID = UUID("00000000-0000-0000-0000-00000000bbbb")


# Mocking external dependencies
class MockUser:
    def __init__(self, id, permissions=None, role=None, user_groups_ids=None):
        self.id = id
        self.tenant_id = TENANT_ID
        if permissions is None:
            self.permissions = {Permission.SHARED_SPACES}
        else:
            self.permissions = permissions
        self.role = role
        self.user_groups_ids = user_groups_ids or set()
        # Matches UserInDB shape — always defined, None for token auth, set for
        # API-key auth. The consolidated is_service_api_key helper reads this.
        self.active_api_key = None


class MockGroupMember:
    def __init__(self, id, role):
        self.id = id
        self.role = role


class MockSpace:
    def __init__(
        self,
        user_id,
        personal=False,
        members=None,
        tenant_space_id=None,
        id=None,
        group_members=None,
        tenant_id=TENANT_ID,
    ):
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.personal = personal
        self.members = members or {}
        self.group_members = group_members or {}
        self.tenant_space_id = tenant_space_id
        self.id = id or "space-mock"

    def is_personal(self):
        return self.personal

    # Shared = saknar user_id men tenant_space_id är satt (pekar på org-space)
    def is_shared(self):
        return (self.user_id is None) and (self.tenant_space_id is not None)

    # Org = saknar både user_id och tenant_space_id
    def is_organization(self):
        return (self.user_id is None) and (self.tenant_space_id is None)


class MockSpaceRole:
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"


class MockPermission:
    ASSISTANTS = "assistants"
    GROUP_CHATS = "group_chats"
    COLLECTIONS = "collections"
    WEBSITES = "websites"
    SERVICES = "services"
    FLOWS = "flows"
    FLOWS_VIEW = "flows_view"
    FLOWS_RUN = "flows_run"
    FLOWS_MANAGE = "flows_manage"


def _actor(user, space: MockSpace) -> SpaceActor:
    facts = SpaceAccessFacts(
        id=space.id,
        tenant_id=space.tenant_id,
        user_id=space.user_id,
        tenant_space_id=space.tenant_space_id,
        members={
            member.id: SpaceRoleFact(id=member.id, role=member.role)
            for member in space.members.values()
        },
        group_members={
            member.id: SpaceRoleFact(id=member.id, role=member.role)
            for member in space.group_members.values()
        },
        default_assistant_id=None,
        assistant_ids=frozenset(
            assistant.id for assistant in getattr(space, "assistants", ())
        ),
        app_ids=frozenset(app.id for app in getattr(space, "apps", ())),
    )
    return SpaceActor(user, facts)


def test_space_access_facts_seal_member_snapshots() -> None:
    member_id = uuid4()
    source_members = {member_id: SpaceRoleFact(id=member_id, role=MockSpaceRole.VIEWER)}
    facts = SpaceAccessFacts(
        id=uuid4(),
        tenant_id=TENANT_ID,
        user_id=None,
        tenant_space_id=uuid4(),
        members=source_members,
        group_members={},
        default_assistant_id=None,
        assistant_ids=frozenset(),
        app_ids=frozenset(),
    )

    source_members[member_id] = SpaceRoleFact(
        id=member_id,
        role=MockSpaceRole.ADMIN,
    )

    assert facts.members[member_id].role == MockSpaceRole.VIEWER
    mutable_view = cast(MutableMapping[UUID, SpaceRoleFact], facts.members)
    with pytest.raises(TypeError):
        mutable_view[member_id] = SpaceRoleFact(
            id=member_id,
            role=MockSpaceRole.ADMIN,
        )


def test_space_access_facts_from_space_preserves_authorization_inputs() -> None:
    space_id = uuid4()
    user_id = uuid4()
    tenant_space_id = uuid4()
    member_id = uuid4()
    group_id = uuid4()
    default_assistant_id = uuid4()
    assistant_id = uuid4()
    unloaded_hidden_id = uuid4()
    flow_managed_id = uuid4()
    app_id = uuid4()
    space = MagicMock(
        id=space_id,
        user_id=user_id,
        tenant_space_id=tenant_space_id,
        members={
            member_id: MagicMock(id=member_id, role=MockSpaceRole.ADMIN),
        },
        group_members={
            group_id: MagicMock(id=group_id, role=MockSpaceRole.EDITOR),
        },
        default_assistant=MagicMock(id=default_assistant_id),
        assistants=[
            MagicMock(id=default_assistant_id),
            MagicMock(id=assistant_id),
            MagicMock(id=flow_managed_id, origin=AssistantOrigin.FLOW_MANAGED),
        ],
        apps=[MagicMock(id=app_id), MagicMock(id=None)],
        unloaded_hidden_assistant_ids=frozenset({unloaded_hidden_id}),
    )

    facts = SpaceAccessFacts.from_space(space)

    assert facts.id == space_id
    assert facts.user_id == user_id
    assert facts.tenant_space_id == tenant_space_id
    assert facts.members[member_id].role == MockSpaceRole.ADMIN
    assert facts.group_members[group_id].role == MockSpaceRole.EDITOR
    assert facts.default_assistant_id == default_assistant_id
    # A flow-managed assistant is never an API key scope.
    assert facts.assistant_ids == frozenset(
        {default_assistant_id, assistant_id, unloaded_hidden_id}
    )
    assert facts.app_ids == frozenset({app_id})


def test_actor_manager_adapts_full_space_to_canonical_access_facts() -> None:
    user = MockUser(id=uuid4())
    space = MagicMock(
        id=uuid4(),
        user_id=user.id,
        tenant_space_id=uuid4(),
        members={},
        group_members={},
        default_assistant=None,
        assistants=[],
        apps=[],
    )
    manager = ActorManager(user, ActorFactory())

    actor_from_space = manager.get_space_actor_from_space(space)
    direct_facts = SpaceAccessFacts.from_space(space)
    actor_from_facts = manager.get_space_actor(direct_facts)

    assert actor_from_space.space == direct_facts
    assert actor_from_facts.space is direct_facts
    assert actor_from_space.can_read_space()
    assert actor_from_facts.can_read_space()


@pytest.fixture()
def owner_user():
    return MockUser(id=1)


@pytest.fixture
def viewer_user():
    return MockUser(id=2, role=MockSpaceRole.VIEWER, permissions=ALL_PERMISSIONS)


@pytest.fixture
def editor_user():
    return MockUser(id=3, role=MockSpaceRole.EDITOR, permissions=ALL_PERMISSIONS)


@pytest.fixture
def admin_user():
    return MockUser(id=4, role=MockSpaceRole.ADMIN, permissions=ALL_PERMISSIONS)


@pytest.fixture
def non_admin_viewer():
    return MockUser(
        id=5,
        role=MockSpaceRole.VIEWER,
        permissions=ALL_PERMISSIONS - {Permission.ADMIN},
    )


@pytest.fixture
def organization_space():
    return MockSpace(user_id=None, personal=False, tenant_space_id=None, id="org-1")


@pytest.fixture
def personal_space(organization_space, owner_user):
    return MockSpace(
        user_id=owner_user.id,
        personal=True,
        tenant_space_id=organization_space.id,
        id="personal-1",
    )


@pytest.fixture
def shared_space(organization_space, viewer_user, editor_user, admin_user):
    return MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id=organization_space.id,
        members={user.id: user for user in [viewer_user, editor_user, admin_user]},
        id="shared-1",
    )


@pytest.mark.parametrize(
    ("role", "insight_enabled", "assistant_access", "can_view_insights"),
    [
        (MockSpaceRole.VIEWER, True, True, False),
        (MockSpaceRole.EDITOR, True, True, True),
        (MockSpaceRole.EDITOR, False, True, False),
        (MockSpaceRole.EDITOR, True, False, False),
    ],
)
def test_shared_assistant_insights_require_role_and_enabled_resource(
    shared_space: MockSpace,
    role: str,
    insight_enabled: bool,
    assistant_access: bool,
    can_view_insights: bool,
):
    permissions = {Permission.SHARED_SPACES}
    if assistant_access:
        permissions.add(Permission.ASSISTANTS)
    user = MockUser(id=uuid4(), permissions=permissions)
    shared_space.members[user.id] = MockGroupMember(id=user.id, role=role)
    assistant = MagicMock(id=uuid4(), published=True, insight_enabled=insight_enabled)
    shared_space.assistants = [assistant]
    actor = _actor(user, shared_space)

    # A converted group chat is an ordinary assistant, also for its insights.
    assistant.metadata_json = {"migrated_from_group_chat": True}
    assert actor.can_read_assistants() is assistant_access
    assert actor.can_access_insight_assistant(assistant=assistant) is can_view_insights


def test_owner_can_read_personal_space(owner_user: MockUser, personal_space: MockSpace):
    actor = _actor(owner_user, personal_space)
    assert actor.can_perform_action(
        action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
    )


def test_owner_cannot_edit_personal_space(
    owner_user: MockUser, personal_space: MockSpace
):
    actor = _actor(owner_user, personal_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


def test_personal_space_owner_manages_its_api_keys(
    owner_user: MockUser, personal_space: MockSpace
):
    """A personal space cannot be edited and has no admin role, so its owner
    is who may hold a key for it."""
    actor = _actor(owner_user, personal_space)
    assert not actor.can_edit_space()
    assert actor.can_manage_api_keys()


def test_nobody_else_manages_a_personal_spaces_api_keys(
    admin_user: MockUser, personal_space: MockSpace
):
    assert Permission.ADMIN in admin_user.permissions
    assert not _actor(admin_user, personal_space).can_manage_api_keys()


def test_shared_space_api_keys_stay_with_the_space_admin(
    admin_user: MockUser, editor_user: MockUser, shared_space: MockSpace
):
    assert _actor(admin_user, shared_space).can_manage_api_keys()
    assert not _actor(editor_user, shared_space).can_manage_api_keys()


def test_admin_can_edit_shared_space(admin_user: MockUser, shared_space: MockSpace):
    actor = _actor(admin_user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
        )
        is True
    )


def test_editor_cannot_edit_shared_space(
    editor_user: MockUser, shared_space: MockSpace
):
    actor = _actor(editor_user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


def test_viewer_cannot_edit_shared_space(
    editor_user: MockUser, shared_space: MockSpace
):
    actor = _actor(editor_user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


def test_owner_can_not_create_services_without_services_permission(
    owner_user: MockUser, personal_space: MockSpace
):
    actor = _actor(owner_user, personal_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE, resource_type=SpaceResourceType.SERVICE
        )
        is False
    )

    owner_user.permissions.add(MockPermission.SERVICES)
    actor = _actor(owner_user, personal_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE, resource_type=SpaceResourceType.SERVICE
        )
        is True
    )


def test_no_one_can_publish_apps_in_personal_space(
    owner_user: MockUser, personal_space: MockSpace
):
    actor = _actor(owner_user, personal_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.PUBLISH, resource_type=SpaceResourceType.APP
        )
        is False
    )


def test_no_one_can_publish_services_in_personal_space(
    owner_user: MockUser, personal_space: MockSpace
):
    actor = _actor(owner_user, personal_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.PUBLISH, resource_type=SpaceResourceType.SERVICE
        )
        is False
    )


def test_viewers_can_only_read_published_resources(
    viewer_user: MockUser, shared_space: MockSpace
):
    resource = MagicMock(published=False)
    viewer = _actor(viewer_user, shared_space)

    assert (
        viewer.can_perform_action(
            action=SpaceAction.READ,
            resource_type=SpaceResourceType.ASSISTANT,
            resource=resource,
        )
        is False
    )
    assert (
        viewer.can_perform_action(
            action=SpaceAction.READ,
            resource_type=SpaceResourceType.APP,
            resource=resource,
        )
        is False
    )

    # Test with published resources
    published_resource = MagicMock(published=True)

    assert (
        viewer.can_perform_action(
            action=SpaceAction.READ,
            resource_type=SpaceResourceType.ASSISTANT,
            resource=published_resource,
        )
        is True
    )
    assert (
        viewer.can_perform_action(
            action=SpaceAction.READ,
            resource_type=SpaceResourceType.APP,
            resource=published_resource,
        )
        is True
    )


# Group Membership Tests


@pytest.fixture
def group_member_user():
    """A user who is a member of group 100."""
    return MockUser(id=10, user_groups_ids={100}, permissions=ALL_PERMISSIONS)


@pytest.fixture
def multi_group_user():
    """A user who is a member of multiple groups."""
    return MockUser(id=11, user_groups_ids={100, 200, 300}, permissions=ALL_PERMISSIONS)


@pytest.fixture
def space_with_group_admin(organization_space):
    """A space with a group that has admin role."""
    return MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id=organization_space.id,
        members={},
        group_members={100: MockGroupMember(id=100, role="admin")},
        id="space-with-group-admin",
    )


@pytest.fixture
def space_with_group_editor(organization_space):
    """A space with a group that has editor role."""
    return MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id=organization_space.id,
        members={},
        group_members={100: MockGroupMember(id=100, role="editor")},
        id="space-with-group-editor",
    )


@pytest.fixture
def space_with_group_viewer(organization_space):
    """A space with a group that has viewer role."""
    return MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id=organization_space.id,
        members={},
        group_members={100: MockGroupMember(id=100, role="viewer")},
        id="space-with-group-viewer",
    )


@pytest.fixture
def space_with_multiple_groups(organization_space):
    """A space with multiple groups at different roles."""
    return MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id=organization_space.id,
        members={},
        group_members={
            100: MockGroupMember(id=100, role="viewer"),
            200: MockGroupMember(id=200, role="editor"),
            300: MockGroupMember(id=300, role="admin"),
        },
        id="space-with-multiple-groups",
    )


def test_user_can_access_space_via_group_membership(
    group_member_user: MockUser, space_with_group_admin: MockSpace
):
    """Test that a user can access a space through group membership."""
    actor = _actor(group_member_user, space_with_group_admin)
    assert actor.can_perform_action(
        action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
    )


def test_group_admin_can_edit_space(
    group_member_user: MockUser, space_with_group_admin: MockSpace
):
    """Test that a user with admin role via group can edit the space."""
    actor = _actor(group_member_user, space_with_group_admin)
    assert actor.can_perform_action(
        action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
    )


def test_group_editor_cannot_edit_space(
    group_member_user: MockUser, space_with_group_editor: MockSpace
):
    """Test that a user with editor role via group cannot edit the space."""
    actor = _actor(group_member_user, space_with_group_editor)
    assert (
        actor.can_perform_action(
            action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


def test_group_viewer_can_only_read(
    group_member_user: MockUser, space_with_group_viewer: MockSpace
):
    """Test that a user with viewer role via group can only read."""
    actor = _actor(group_member_user, space_with_group_viewer)

    # Can read the space
    assert actor.can_perform_action(
        action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
    )

    # Cannot create or edit
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE, resource_type=SpaceResourceType.ASSISTANT
        )
        is False
    )


def test_highest_role_is_used_with_multiple_groups(
    multi_group_user: MockUser, space_with_multiple_groups: MockSpace
):
    """Test that when a user is in multiple groups, the highest role is used."""
    # User is in groups 100 (viewer), 200 (editor), 300 (admin)
    actor = _actor(multi_group_user, space_with_multiple_groups)

    # Should have admin privileges (highest role)
    assert actor.can_perform_action(
        action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
    )
    assert actor.can_perform_action(
        action=SpaceAction.DELETE, resource_type=SpaceResourceType.SPACE
    )


def test_direct_membership_overrides_group_membership(organization_space):
    """Test that direct membership with higher role takes precedence."""
    # User is a direct viewer but group admin
    user = MockUser(id=20, role="viewer", user_groups_ids={100})
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id=organization_space.id,
        members={20: MockUser(id=20, role="viewer")},
        group_members={100: MockGroupMember(id=100, role="admin")},
        id="space-mixed",
    )

    actor = _actor(user, space)

    # Should have admin privileges (highest from group)
    assert actor.can_perform_action(
        action=SpaceAction.EDIT, resource_type=SpaceResourceType.SPACE
    )


def test_user_without_membership_cannot_access(
    group_member_user: MockUser, shared_space: MockSpace
):
    """Test that a user without any membership cannot access the space."""
    # User is only in group 100, but shared_space has no group members
    actor = _actor(group_member_user, shared_space)

    # Should not have any access (user 10 is not a direct member or in any group)
    assert (
        actor.can_perform_action(
            action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


def test_group_admin_can_manage_group_members(
    group_member_user: MockUser, space_with_group_admin: MockSpace
):
    """Test that admin via group can manage group members."""
    actor = _actor(group_member_user, space_with_group_admin)

    assert actor.can_perform_action(
        action=SpaceAction.READ, resource_type=SpaceResourceType.GROUP_MEMBER
    )
    assert actor.can_perform_action(
        action=SpaceAction.CREATE, resource_type=SpaceResourceType.GROUP_MEMBER
    )
    assert actor.can_perform_action(
        action=SpaceAction.EDIT, resource_type=SpaceResourceType.GROUP_MEMBER
    )
    assert actor.can_perform_action(
        action=SpaceAction.DELETE, resource_type=SpaceResourceType.GROUP_MEMBER
    )


def test_group_editor_cannot_manage_group_members(
    group_member_user: MockUser, space_with_group_editor: MockSpace
):
    """Test that editor via group cannot manage group members."""
    actor = _actor(group_member_user, space_with_group_editor)

    # Editors have no group member permissions
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE, resource_type=SpaceResourceType.GROUP_MEMBER
        )
        is False
    )
    assert (
        actor.can_perform_action(
            action=SpaceAction.DELETE, resource_type=SpaceResourceType.GROUP_MEMBER
        )
        is False
    )


# ---------------------------------------------------------------------------
# Service API key role derivation
# ---------------------------------------------------------------------------


class MockServiceKey:
    """Minimal stand-in for ApiKeyV2InDB used by SpaceActor."""

    def __init__(
        self,
        scope_type,
        scope_id,
        permission,
        ownership="service",
        tenant_id=TENANT_ID,
    ):
        self.scope_type = scope_type
        self.scope_id = scope_id
        self.permission = permission
        self.ownership = ownership
        self.tenant_id = tenant_id


class MockServiceUser(MockUser):
    def __init__(self, active_api_key, **kwargs):
        super().__init__(**kwargs)
        self.active_api_key = active_api_key


class MockAssistant:
    def __init__(self, id):
        self.id = id


class MockApp:
    def __init__(self, id):
        self.id = id


class MockSpaceWithResources(MockSpace):
    def __init__(self, *, assistants=None, apps=None, **kwargs):
        super().__init__(**kwargs)
        self.assistants = assistants or []
        self.apps = apps or []


def test_service_key_tenant_scoped_grants_viewer():
    key = MockServiceKey("tenant", None, "read")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    assert actor.can_read_space()


def test_service_key_tenant_scoped_admin_grants_edit():
    key = MockServiceKey("tenant", None, "admin")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    assert actor.can_edit_space()


def test_service_key_space_scoped_matching():
    key = MockServiceKey("space", "s1", "read")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    assert actor.can_read_space()


def test_service_key_space_scoped_non_matching():
    key = MockServiceKey("space", "s1", "read")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="other")
    actor = _actor(user, space)
    assert not actor.can_read_space()


def test_service_key_assistant_scoped_matching():
    key = MockServiceKey("assistant", "asst-1", "write")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpaceWithResources(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        assistants=[MockAssistant("asst-1")],
    )
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert actor.can_read_assistants()


def test_service_key_assistant_scoped_non_matching():
    key = MockServiceKey("assistant", "asst-other", "write")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpaceWithResources(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        assistants=[MockAssistant("asst-1")],
    )
    actor = _actor(user, space)
    assert not actor.can_read_space()


def test_service_key_tenant_scoped_write_grants_editor():
    """Write permission → EDITOR: can CRUD resources but NOT edit space."""
    key = MockServiceKey("tenant", None, "write")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert actor.can_read_assistants()
    assert actor.can_create_assistants()
    assert actor.can_edit_assistants()
    assert actor.can_delete_assistants()
    assert not actor.can_edit_space()
    assert not actor.can_delete_space()


def test_service_key_app_scoped_matching():
    key = MockServiceKey("app", "app-1", "write")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpaceWithResources(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        apps=[MockApp("app-1")],
    )
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert actor.can_read_apps()


def test_service_key_app_scoped_non_matching():
    key = MockServiceKey("app", "app-other", "write")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpaceWithResources(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        apps=[MockApp("app-1")],
    )
    actor = _actor(user, space)
    assert not actor.can_read_space()


def test_user_key_does_not_trigger_service_role():
    """A user key (ownership=user) with active_api_key set must NOT derive a
    synthetic role — it should fall through to normal membership checks."""
    key = MockServiceKey("tenant", None, "admin", ownership="user")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    # User has no membership → should be denied even though key has admin
    assert not actor.can_read_space()


def test_service_key_no_key_returns_none():
    """Regular user without active_api_key — actor should fall through."""
    user = MockUser(id=99)
    space = MockSpace(user_id=None, personal=False, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    # No membership, no service key → can_read_space should be False
    assert not actor.can_read_space()


# ---------------------------------------------------------------------------
# User-owned key caps membership role (defense in depth)
# ---------------------------------------------------------------------------


def test_user_key_read_caps_admin_member_to_viewer():
    """A user-owned read key held by a space admin must behave as a viewer."""
    admin_user = MockUser(id=42, role="admin")
    key = MockServiceKey("tenant", None, "read", ownership="user")
    user = MockServiceUser(id=42, active_api_key=key, role="admin")
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        members={admin_user.id: admin_user},
    )
    space.members = {user.id: MockUser(id=user.id, role="admin")}
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert not actor.can_edit_space()
    assert not actor.can_delete_space()
    assert not actor.can_create_assistants()
    assert not actor.can_edit_assistants()
    assert not actor.can_delete_assistants()


def test_user_key_admin_does_not_upgrade_viewer_member():
    """A user-owned admin key held by a viewer must still behave as a viewer."""
    key = MockServiceKey("tenant", None, "admin", ownership="user")
    user = MockServiceUser(id=42, active_api_key=key, role="viewer")
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        members={user.id: MockUser(id=user.id, role="viewer")},
    )
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert not actor.can_edit_space()
    assert not actor.can_create_assistants()


def test_user_key_admin_matches_admin_member():
    """Admin user + admin key → admin (min preserves the shared level)."""
    key = MockServiceKey("tenant", None, "admin", ownership="user")
    user = MockServiceUser(id=42, active_api_key=key, role="admin")
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        members={user.id: MockUser(id=user.id, role="admin")},
    )
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert actor.can_edit_space()
    assert actor.can_delete_space()


def test_user_key_scope_not_covering_space_denies_access():
    """A user-owned key scoped to space-B must not grant access to space-A,
    even when the user has direct admin membership in space-A. The credential
    in hand does not extend to space-A."""
    key = MockServiceKey("space", "space-B", "admin", ownership="user")
    user = MockServiceUser(id=42, active_api_key=key, role="admin")
    space_a = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="space-A",
        members={user.id: MockUser(id=user.id, role="admin")},
    )
    actor = _actor(user, space_a)
    assert not actor.can_read_space()


def test_bearer_user_without_key_keeps_full_membership_role():
    """Bearer-auth flows leave active_api_key unset — no cap, full role."""
    user = MockUser(id=42, role="admin")
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        members={user.id: MockUser(id=user.id, role="admin")},
    )
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert actor.can_edit_space()
    assert actor.can_delete_space()


def test_shared_space_flow_access_accepts_legacy_flows_permission_alias():
    user = MockUser(id=42, role="admin", permissions=[Permission.FLOWS])
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1",
        id="s1",
        members={user.id: MockUser(id=user.id, role="admin")},
    )

    actor = SpaceActor(user, space)

    assert actor.can_read_flows()
    assert actor.can_create_flows()
    assert actor.can_edit_flows()
    assert actor.can_delete_flows()
    assert actor.can_publish_flows()


def test_personal_space_owner_with_read_key_can_still_read():
    """Personal space owner with a user-owned read key must retain READ
    actions (reading resources, asking assistants). Owner-only read actions
    should pass; mutating actions must be filtered out."""
    key = MockServiceKey("space", "personal-s1", "read", ownership="user")
    user = MockServiceUser(
        id=42,
        active_api_key=key,
        permissions=[
            Permission.ASSISTANTS,
            Permission.APPS,
            Permission.COLLECTIONS,
        ],
    )
    space = MockSpace(user_id=42, personal=True, id="personal-s1")
    actor = _actor(user, space)
    assert actor.can_read_space()
    assert actor.can_read_assistants()
    assert actor.can_read_apps()
    assert actor.can_read_collections()
    assert not actor.can_edit_space()
    assert not actor.can_delete_space()
    assert not actor.can_create_assistants()
    assert not actor.can_edit_assistants()
    assert not actor.can_delete_assistants()


def test_personal_space_owner_with_write_key_can_edit_but_not_delete():
    """Personal space owner + write key → can read/create/edit/publish but
    DELETE requires admin at the HTTP layer, so it must be filtered too."""
    key = MockServiceKey("space", "personal-s1", "write", ownership="user")
    user = MockServiceUser(
        id=42,
        active_api_key=key,
        permissions=[
            Permission.ASSISTANTS,
            Permission.APPS,
            Permission.COLLECTIONS,
        ],
    )
    space = MockSpace(user_id=42, personal=True, id="personal-s1")
    actor = _actor(user, space)
    assert actor.can_read_assistants()
    assert actor.can_create_assistants()
    assert actor.can_edit_assistants()
    assert not actor.can_delete_assistants()


@pytest.mark.parametrize(
    ("permission", "ownership", "can_manage"),
    [
        ("read", "user", False),
        ("write", "user", True),
        ("admin", "user", True),
        ("admin", "service", False),
    ],
)
def test_personal_space_api_key_management_through_a_key(
    permission, ownership, can_manage
):
    """The owner's own key keeps its read/write ceiling; a service key is not
    the owner, whatever its permission."""
    key = MockServiceKey("space", "personal-s1", permission, ownership=ownership)
    user = MockServiceUser(id=42, active_api_key=key)
    space = MockSpace(user_id=42, personal=True, id="personal-s1")
    assert _actor(user, space).can_manage_api_keys() is can_manage


# Integration Knowledge Permission Tests - Shared Spaces


def test_viewer_cannot_create_integration_knowledge_in_shared_space(
    viewer_user: MockUser, shared_space: MockSpace
):
    """Viewers should only be able to read integration knowledge, not create."""
    actor = _actor(viewer_user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_viewer_cannot_edit_integration_knowledge_in_shared_space(
    viewer_user: MockUser, shared_space: MockSpace
):
    actor = _actor(viewer_user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.EDIT,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_viewer_cannot_delete_integration_knowledge_in_shared_space(
    viewer_user: MockUser, shared_space: MockSpace
):
    actor = _actor(viewer_user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.DELETE,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_viewer_can_read_integration_knowledge_in_shared_space(
    viewer_user: MockUser, shared_space: MockSpace
):
    actor = _actor(viewer_user, shared_space)
    assert actor.can_perform_action(
        action=SpaceAction.READ,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


def test_editor_can_create_integration_knowledge_in_shared_space(
    editor_user: MockUser, shared_space: MockSpace
):
    actor = _actor(editor_user, shared_space)
    assert actor.can_perform_action(
        action=SpaceAction.CREATE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


def test_editor_can_delete_integration_knowledge_in_shared_space(
    editor_user: MockUser, shared_space: MockSpace
):
    actor = _actor(editor_user, shared_space)
    assert actor.can_perform_action(
        action=SpaceAction.DELETE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


def test_admin_can_create_integration_knowledge_in_shared_space(
    admin_user: MockUser, shared_space: MockSpace
):
    actor = _actor(admin_user, shared_space)
    assert actor.can_perform_action(
        action=SpaceAction.CREATE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


def test_admin_can_delete_integration_knowledge_in_shared_space(
    admin_user: MockUser, shared_space: MockSpace
):
    actor = _actor(admin_user, shared_space)
    assert actor.can_perform_action(
        action=SpaceAction.DELETE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


# Integration Knowledge Permission Tests - Organization Spaces


def test_viewer_cannot_create_integration_knowledge_in_org_space(
    non_admin_viewer: MockUser, organization_space: MockSpace
):
    organization_space.members = {non_admin_viewer.id: non_admin_viewer}
    actor = _actor(non_admin_viewer, organization_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_viewer_cannot_delete_integration_knowledge_in_org_space(
    non_admin_viewer: MockUser, organization_space: MockSpace
):
    organization_space.members = {non_admin_viewer.id: non_admin_viewer}
    actor = _actor(non_admin_viewer, organization_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.DELETE,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_viewer_cannot_read_integration_knowledge_in_org_space(
    non_admin_viewer: MockUser, organization_space: MockSpace
):
    """Org spaces only grant permissions to admins, not viewers."""
    organization_space.members = {non_admin_viewer.id: non_admin_viewer}
    actor = _actor(non_admin_viewer, organization_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.READ,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_admin_can_read_integration_knowledge_in_org_space(
    admin_user: MockUser, organization_space: MockSpace
):
    organization_space.members = {admin_user.id: admin_user}
    actor = _actor(admin_user, organization_space)
    assert actor.can_perform_action(
        action=SpaceAction.READ,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


def test_admin_can_create_integration_knowledge_in_org_space(
    admin_user: MockUser, organization_space: MockSpace
):
    organization_space.members = {admin_user.id: admin_user}
    actor = _actor(admin_user, organization_space)
    assert actor.can_perform_action(
        action=SpaceAction.CREATE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


# Integration Knowledge Permission Tests - Group Membership


def test_group_viewer_cannot_create_integration_knowledge(
    group_member_user: MockUser, space_with_group_viewer: MockSpace
):
    """Viewer via group membership should not be able to create integration knowledge."""
    actor = _actor(group_member_user, space_with_group_viewer)
    assert (
        actor.can_perform_action(
            action=SpaceAction.CREATE,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        )
        is False
    )


def test_group_editor_can_create_integration_knowledge(
    group_member_user: MockUser, space_with_group_editor: MockSpace
):
    """Editor via group membership should be able to create integration knowledge."""
    actor = _actor(group_member_user, space_with_group_editor)
    assert actor.can_perform_action(
        action=SpaceAction.CREATE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


def test_group_admin_can_create_integration_knowledge(
    group_member_user: MockUser, space_with_group_admin: MockSpace
):
    """Admin via group membership should be able to create integration knowledge."""
    actor = _actor(group_member_user, space_with_group_admin)
    assert actor.can_perform_action(
        action=SpaceAction.CREATE,
        resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
    )


# shared_spaces tenant permission — gates space CREATION only, not viewing.
# Membership alone is the authoritative read/edit gate on a shared space.


def _permissions_without_shared_spaces():
    return {p for p in ALL_PERMISSIONS if p != Permission.SHARED_SPACES}


def test_member_without_shared_spaces_can_read_shared_space(
    shared_space: MockSpace,
):
    """A direct member of a shared space retains access even without the
    tenant-level `shared_spaces` permission — the permission gates creation
    only. This is the post-narrowing semantic (April 2026)."""
    user = MockUser(
        id=42,
        role=MockSpaceRole.ADMIN,
        permissions=_permissions_without_shared_spaces(),
    )
    shared_space.members = {user.id: user}
    actor = _actor(user, shared_space)
    assert actor.can_perform_action(
        action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
    )


def test_non_member_without_shared_spaces_has_no_role_on_shared_space(
    shared_space: MockSpace,
):
    """A non-member still cannot access a shared space regardless of the
    tenant permission — the permission was never the authorizer; membership is."""
    user = MockUser(
        id=43,
        role=MockSpaceRole.ADMIN,
        permissions=_permissions_without_shared_spaces(),
    )
    actor = _actor(user, shared_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


def test_admin_without_shared_spaces_retains_org_space_access(
    organization_space: MockSpace,
):
    """Org-space access is governed by ORG_SPACE_PERMISSIONS, not shared_spaces.
    A tenant admin who opts out of Delat participation must still manage the hub."""
    admin = MockUser(
        id=99,
        role=MockSpaceRole.ADMIN,
        permissions=_permissions_without_shared_spaces(),
    )
    organization_space.members = {admin.id: admin}
    actor = _actor(admin, organization_space)
    assert actor.can_perform_action(
        action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
    )


def test_viewer_without_shared_spaces_has_no_org_space_access(
    organization_space: MockSpace,
):
    """A member who is not a tenant admin has no org-space permissions,
    regardless of shared_spaces."""
    viewer = MockUser(
        id=100,
        role=MockSpaceRole.VIEWER,
        permissions=_permissions_without_shared_spaces() - {Permission.ADMIN},
    )
    organization_space.members = {viewer.id: viewer}
    actor = _actor(viewer, organization_space)
    assert (
        actor.can_perform_action(
            action=SpaceAction.READ, resource_type=SpaceResourceType.SPACE
        )
        is False
    )


# Resource tenant-permission gate applies to shared spaces too — regression
# guard for the bug where the gate was scoped to `is_personal()` only, letting
# any EDITOR/ADMIN member create websites in a shared space even when their
# role lacked the `websites` tenant permission (fixed in #348). READ stays
# exempt so distributed knowledge remains visible.


def _permissions_without_websites():
    return {p for p in ALL_PERMISSIONS if p != Permission.WEBSITES}


def test_editor_without_websites_cannot_create_website_in_shared_space(
    shared_space: MockSpace,
):
    user = MockUser(
        id=50,
        role=MockSpaceRole.EDITOR,
        permissions=_permissions_without_websites(),
    )
    shared_space.members = {user.id: user}
    actor = _actor(user, shared_space)
    assert actor.can_create_websites() is False


def test_admin_without_websites_cannot_create_website_in_shared_space(
    shared_space: MockSpace,
):
    user = MockUser(
        id=51,
        role=MockSpaceRole.ADMIN,
        permissions=_permissions_without_websites(),
    )
    shared_space.members = {user.id: user}
    actor = _actor(user, shared_space)
    assert actor.can_create_websites() is False
    assert actor.can_edit_websites() is False
    assert actor.can_delete_websites() is False


def test_editor_without_websites_can_still_read_websites_in_shared_space(
    shared_space: MockSpace,
):
    """READ is exempt from the tenant gate so members keep seeing distributed
    web knowledge even when their role omits the `websites` permission."""
    user = MockUser(
        id=52,
        role=MockSpaceRole.EDITOR,
        permissions=_permissions_without_websites(),
    )
    shared_space.members = {user.id: user}
    actor = _actor(user, shared_space)
    assert actor.can_read_websites() is True


def test_editor_with_websites_can_create_website_in_shared_space(
    shared_space: MockSpace,
):
    """Counterpart: the gate must not over-block — an EDITOR member whose role
    includes `websites` retains full CRUD."""
    user = MockUser(
        id=53,
        role=MockSpaceRole.EDITOR,
        permissions=ALL_PERMISSIONS,
    )
    shared_space.members = {user.id: user}
    actor = _actor(user, shared_space)
    assert actor.can_create_websites() is True


def test_owner_without_websites_cannot_create_website_in_personal_space(
    personal_space: MockSpace,
):
    """The same tenant gate also covers personal spaces."""
    owner = MockUser(id=54, permissions=_permissions_without_websites())
    personal_space.user_id = owner.id
    actor = _actor(owner, personal_space)
    assert actor.can_create_websites() is False


# --- Personal chat (default assistant) permission ------------------------------
# The personal chat is the personal space's default assistant. It is gated by
# its own PERSONAL_CHAT permission, decoupled from ASSISTANTS, so a baseline role
# can grant the chat without granting management of assistants — and vice versa.


def test_owner_cannot_read_personal_default_assistant_without_personal_chat(
    personal_space: MockSpace,
):
    owner = MockUser(id=60, permissions={Permission.ASSISTANTS})
    personal_space.user_id = owner.id
    actor = _actor(owner, personal_space)
    assert actor.can_read_default_assistant() is False
    assert actor.can_edit_default_assistant() is False


def test_owner_can_read_personal_default_assistant_with_personal_chat(
    personal_space: MockSpace,
):
    owner = MockUser(id=61, permissions={Permission.PERSONAL_CHAT})
    personal_space.user_id = owner.id
    actor = _actor(owner, personal_space)
    assert actor.can_read_default_assistant() is True
    assert actor.can_edit_default_assistant() is True


def test_personal_chat_is_decoupled_from_assistants(personal_space: MockSpace):
    """PERSONAL_CHAT alone unlocks the chat; ASSISTANTS is not required."""
    owner = MockUser(id=62, permissions={Permission.PERSONAL_CHAT})
    personal_space.user_id = owner.id
    actor = _actor(owner, personal_space)
    assert actor.can_read_default_assistant() is True
    assert actor.can_read_assistants() is False


def test_assistants_permission_does_not_grant_personal_chat(
    personal_space: MockSpace,
):
    """ASSISTANTS manages assistants but does not unlock the personal chat."""
    owner = MockUser(id=63, permissions={Permission.ASSISTANTS})
    personal_space.user_id = owner.id
    actor = _actor(owner, personal_space)
    assert actor.can_read_assistants() is True
    assert actor.can_read_default_assistant() is False


def test_personal_chat_does_not_gate_shared_space_default_assistant(
    shared_space: MockSpace,
):
    """The PERSONAL_CHAT gate applies only to the personal space. A shared-space
    member reads that space's default assistant via space membership, regardless
    of the PERSONAL_CHAT permission."""
    member = MockUser(id=64, role=MockSpaceRole.EDITOR, permissions=set())
    shared_space.members = {member.id: member}
    actor = _actor(member, shared_space)
    assert actor.can_read_default_assistant() is True


# --- Skill permissions ---------------------------------------------------------


_ALL_SKILL_ACTIONS = (True, True, True, True)
_READ_ONLY_SKILL_ACTIONS = (True, False, False, False)
_NO_SKILL_ACTIONS = (False, False, False, False)


def _skill_actions(actor: SpaceActor) -> tuple[bool, bool, bool, bool]:
    return (
        actor.can_read_skills(),
        actor.can_create_skills(),
        actor.can_edit_skills(),
        actor.can_delete_skills(),
    )


@pytest.mark.parametrize(
    ("space_kind", "role", "permissions", "expected"),
    [
        (
            "shared",
            MockSpaceRole.VIEWER,
            {Permission.SKILLS},
            _READ_ONLY_SKILL_ACTIONS,
        ),
        (
            "shared",
            MockSpaceRole.EDITOR,
            {Permission.SKILLS},
            _READ_ONLY_SKILL_ACTIONS,
        ),
        (
            "shared",
            MockSpaceRole.EDITOR,
            {Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _ALL_SKILL_ACTIONS,
        ),
        (
            "shared",
            MockSpaceRole.ADMIN,
            {Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _ALL_SKILL_ACTIONS,
        ),
        (
            "personal",
            "owner",
            {Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _ALL_SKILL_ACTIONS,
        ),
        (
            "organization",
            MockSpaceRole.VIEWER,
            {Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _NO_SKILL_ACTIONS,
        ),
        (
            "organization",
            MockSpaceRole.EDITOR,
            {Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _NO_SKILL_ACTIONS,
        ),
        (
            "organization",
            MockSpaceRole.ADMIN,
            {Permission.ADMIN, Permission.SKILLS},
            _READ_ONLY_SKILL_ACTIONS,
        ),
        (
            "organization",
            MockSpaceRole.ADMIN,
            {Permission.ADMIN, Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _ALL_SKILL_ACTIONS,
        ),
        # A former admin keeps the membership row but no longer the role.
        (
            "organization",
            MockSpaceRole.ADMIN,
            {Permission.SKILLS, Permission.SKILLS_MANAGEMENT},
            _NO_SKILL_ACTIONS,
        ),
    ],
)
def test_skill_actions_follow_space_role(
    space_kind: str,
    role: str,
    permissions: set[Permission],
    expected: tuple[bool, bool, bool, bool],
):
    user = MockUser(id=70, role=role, permissions=permissions)

    if space_kind == "personal":
        space = MockSpace(user_id=user.id, personal=True, id="personal-skills")
    else:
        space = MockSpace(
            user_id=None,
            personal=False,
            tenant_space_id="org-1" if space_kind == "shared" else None,
            id=f"{space_kind}-skills",
            members={user.id: user},
        )

    assert _skill_actions(_actor(user, space)) == expected


@pytest.mark.parametrize(
    ("space_kind", "role", "permissions"),
    [
        ("shared", MockSpaceRole.EDITOR, {Permission.ASSISTANTS}),
        ("organization", MockSpaceRole.ADMIN, {Permission.ADMIN}),
        ("personal", "owner", {Permission.ASSISTANTS}),
        ("personal", "owner", {Permission.SKILLS_MANAGEMENT}),
    ],
)
def test_skill_actions_require_tenant_skill_permission(
    space_kind: str,
    role: str,
    permissions: set[Permission],
):
    user = MockUser(id=71, role=role, permissions=permissions)

    if space_kind == "personal":
        space = MockSpace(user_id=user.id, personal=True, id="personal-no-skills")
    else:
        space = MockSpace(
            user_id=None,
            personal=False,
            tenant_space_id="org-1" if space_kind == "shared" else None,
            id=f"{space_kind}-no-skills",
            members={user.id: user},
        )

    assert _skill_actions(_actor(user, space)) == _NO_SKILL_ACTIONS


# ---------------------------------------------------------------------------
# personal_skills: own Skills in your own personal space, nothing else
# ---------------------------------------------------------------------------


def test_personal_skills_permits_every_skill_action_in_own_personal_space():
    user = MockUser(
        id=72,
        role="owner",
        permissions={Permission.PERSONAL_CHAT, Permission.PERSONAL_SKILLS},
    )
    space = MockSpace(user_id=user.id, personal=True, id="personal-own-skills")

    assert _skill_actions(_actor(user, space)) == _ALL_SKILL_ACTIONS


@pytest.mark.parametrize(
    ("permissions", "can_use"),
    [
        ({Permission.PERSONAL_CHAT, Permission.PERSONAL_SKILLS}, False),
        ({Permission.PERSONAL_SKILLS, Permission.SKILLS}, True),
    ],
)
def test_attaching_skills_in_own_personal_space_needs_use_skills(
    permissions: set[Permission], can_use: bool
):
    user = MockUser(id=76, role="owner", permissions=permissions)
    space = MockSpace(user_id=user.id, personal=True, id="personal-attach-skills")

    actor = _actor(user, space)

    assert actor.can_read_skills()
    assert actor.can_use_skills() is can_use


@pytest.mark.parametrize(
    ("space_kind", "role"),
    [
        ("shared", MockSpaceRole.EDITOR),
        ("shared", MockSpaceRole.ADMIN),
        ("organization", MockSpaceRole.ADMIN),
    ],
)
def test_personal_skills_grants_nothing_outside_personal_spaces(
    space_kind: str, role: str
):
    user = MockUser(
        id=73,
        role=role,
        permissions={Permission.PERSONAL_SKILLS, Permission.ADMIN}
        if space_kind == "organization"
        else {Permission.PERSONAL_SKILLS},
    )
    space = MockSpace(
        user_id=None,
        personal=False,
        tenant_space_id="org-1" if space_kind == "shared" else None,
        id=f"{space_kind}-personal-skills-only",
        members={user.id: user},
    )

    assert _skill_actions(_actor(user, space)) == _NO_SKILL_ACTIONS


def test_personal_skills_grants_nothing_in_another_users_personal_space():
    other = MockUser(id=75, permissions={Permission.PERSONAL_SKILLS})
    space = MockSpace(user_id=74, personal=True, id="someone-elses-personal")

    actor = _actor(other, space)

    assert _skill_actions(actor) == _NO_SKILL_ACTIONS
    assert not actor.tenant_permits(SpaceAction.READ, SpaceResourceType.SKILL)


# ---------------------------------------------------------------------------
# API keys never reach outside their own tenant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("permission", ["read", "write", "admin"])
def test_tenant_key_has_no_role_in_foreign_tenant_space(permission):
    key = MockServiceKey("tenant", None, permission)
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(
        user_id=None, tenant_space_id="org-2", id="s2", tenant_id=OTHER_TENANT_ID
    )
    actor = _actor(user, space)
    assert actor._get_role() is None
    assert not actor.can_read_space()
    assert not actor.can_edit_space()


def test_tenant_key_keeps_role_in_own_tenant_space():
    key = MockServiceKey("tenant", None, "admin")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, tenant_space_id="org-1", id="s1")
    actor = _actor(user, space)
    assert actor.can_edit_space()


def test_space_key_has_no_role_in_foreign_tenant_space_even_when_ids_match():
    key = MockServiceKey("space", "s1", "admin")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(
        user_id=None, tenant_space_id="org-2", id="s1", tenant_id=OTHER_TENANT_ID
    )
    actor = _actor(user, space)
    assert actor._get_role() is None


def test_assistant_key_has_no_role_in_foreign_tenant_space():
    key = MockServiceKey("assistant", "a1", "write")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpaceWithResources(
        user_id=None,
        tenant_space_id="org-2",
        id="s1",
        tenant_id=OTHER_TENANT_ID,
        assistants=[MockAssistant("a1")],
    )
    actor = _actor(user, space)
    assert actor._get_role() is None


def test_user_key_has_no_role_in_foreign_tenant_space_despite_membership():
    """A user-owned key is confined to its tenant even if the user somehow
    holds a membership row in a foreign space."""
    key = MockServiceKey("tenant", None, "admin", ownership="user")
    user = MockServiceUser(
        id=42, active_api_key=key, role="admin", permissions=ALL_PERMISSIONS
    )
    space = MockSpace(
        user_id=None,
        tenant_space_id="org-2",
        id="s2",
        tenant_id=OTHER_TENANT_ID,
        members={42: MockGroupMember(42, "admin")},
    )
    actor = _actor(user, space)
    assert actor._get_role() is None


def test_key_denies_when_facts_carry_no_tenant():
    key = MockServiceKey("tenant", None, "admin")
    user = MockServiceUser(id=99, active_api_key=key)
    space = MockSpace(user_id=None, tenant_space_id="org-1", id="s1", tenant_id=None)
    actor = _actor(user, space)
    assert actor._get_role() is None


# Organization space: the role follows the tenant admin permission held now.
# Membership rows are added for admins and outlive a revoked admin role.


@pytest.mark.parametrize("tenant_id", [TENANT_ID, OTHER_TENANT_ID, None])
@pytest.mark.parametrize("credential", ["session", "user", "service"])
@pytest.mark.parametrize("has_member_row", [False, True])
def test_org_admin_access_stays_within_the_authenticated_tenant(
    tenant_id, credential, has_member_row
):
    user = MockUser(id=200, role=MockSpaceRole.ADMIN, permissions=ALL_PERMISSIONS)
    if credential != "session":
        user.active_api_key = MockServiceKey(
            "tenant", None, "admin", ownership=credential
        )
    space = MockSpace(
        user_id=None,
        tenant_space_id=None,
        tenant_id=tenant_id,
        members={user.id: user} if has_member_row else {},
    )
    actor = _actor(user, space)

    allowed = tenant_id == TENANT_ID
    assert actor.can_read_space() is allowed
    assert actor.can_read_assistants() is allowed
    assert actor.can_create_assistants() is allowed
    assert actor.can_delete_space() is allowed


@pytest.mark.parametrize(
    ("member_role", "is_admin", "has_access"),
    [
        (MockSpaceRole.ADMIN, False, False),
        (None, True, True),
        (MockSpaceRole.VIEWER, True, True),
        (None, False, False),
    ],
    ids=["former-admin", "admin-without-row", "admin-with-any-row", "outsider"],
)
def test_org_space_role_follows_the_admin_permission_not_the_membership_row(
    organization_space: MockSpace, member_role, is_admin, has_access
):
    permissions = ALL_PERMISSIONS if is_admin else ALL_PERMISSIONS - {Permission.ADMIN}
    user = MockUser(id=200, role=member_role, permissions=permissions)
    if member_role is not None:
        organization_space.members = {user.id: user}
    actor = _actor(user, organization_space)

    checks = [
        actor.can_read_space(),
        actor.can_edit_space(),
        actor.can_delete_space(),
        actor.can_read_members(),
        actor.can_create_assistants(),
        actor.can_perform_action(
            action=SpaceAction.DELETE,
            resource_type=SpaceResourceType.INTEGRATION_KNOWLEDGE,
        ),
        actor.can_perform_action(
            action=SpaceAction.CREATE, resource_type=SpaceResourceType.COLLECTION
        ),
    ]
    assert checks == [has_access] * len(checks)


def test_org_space_ignores_an_admin_group_role_of_a_non_admin(
    organization_space: MockSpace,
):
    group_id = uuid4()
    user = MockUser(
        id=201,
        permissions=ALL_PERMISSIONS - {Permission.ADMIN},
        user_groups_ids={group_id},
    )
    organization_space.group_members = {
        group_id: MockGroupMember(id=group_id, role=MockSpaceRole.ADMIN)
    }
    actor = _actor(user, organization_space)

    assert not actor.can_read_space()
    assert not actor.can_create_assistants()


@pytest.mark.parametrize(
    ("is_admin", "can_read", "can_create"),
    [(True, True, False), (False, False, False)],
    ids=["admin", "former-admin"],
)
def test_a_user_key_for_the_org_space_needs_its_owner_to_be_an_admin(
    organization_space: MockSpace, is_admin, can_read, can_create
):
    key = MockServiceKey("space", organization_space.id, "read", ownership="user")
    permissions = ALL_PERMISSIONS if is_admin else ALL_PERMISSIONS - {Permission.ADMIN}
    user = MockServiceUser(
        id=202, active_api_key=key, role=MockSpaceRole.ADMIN, permissions=permissions
    )
    organization_space.members = {user.id: user}
    actor = _actor(user, organization_space)

    assert actor.can_read_space() is can_read
    assert actor.can_read_assistants() is can_read
    # A read-only key never creates, whoever owns it.
    assert actor.can_create_assistants() is can_create
