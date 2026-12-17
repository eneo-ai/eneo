from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.roles.permissions import Permission
from eneo.widgets.application.widget_template_service import WidgetTemplateService
from eneo.widgets.domain.exceptions import (
    WidgetTemplateConflictError,
    WidgetTemplateInUseError,
    WidgetTemplateLocksUnenforceableError,
)
from eneo.widgets.domain.widget import (
    Widget,
    WidgetLanguage,
    WidgetStatus,
    WidgetTheme,
    WidgetUpdate,
)
from eneo.widgets.domain.widget_template import (
    ALL_LOCK_GROUPS,
    TemplateLockGroup,
    WidgetTemplate,
)


class _InMemoryRepo:
    def __init__(self) -> None:
        self.rows: dict = {}
        self.locked_reads = 0

    async def add(self, template):
        template = template.model_copy(update={"id": uuid4()})
        self.rows[template.id] = template
        return template

    async def get(self, template_id, *, for_update=False):
        self.locked_reads += for_update
        return self.rows.get(template_id)

    async def list_by_tenant(self, tenant_id):
        return sorted(
            (t for t in self.rows.values() if t.tenant_id == tenant_id),
            key=lambda t: (not t.is_default, t.name),
        )

    async def update(self, template):
        self.rows[template.id] = template
        return template

    async def delete(self, template_id):
        self.rows.pop(template_id, None)

    async def lock_default(self, tenant_id):
        return None

    async def clear_default(self, tenant_id):
        for key, t in list(self.rows.items()):
            if t.tenant_id == tenant_id and t.is_default:
                self.rows[key] = t.model_copy(update={"is_default": False})


class _InMemoryWidgetRepo:
    def __init__(self) -> None:
        self.rows: dict = {}
        self.updates = 0

    async def add(self, widget):
        widget = widget.model_copy(update={"id": uuid4()})
        self.rows[widget.id] = widget
        return widget

    async def get(self, widget_id, *, for_update=False):
        return self.rows.get(widget_id)

    async def list_by_template(self, template_id, *, include_archived=False):
        return [
            w
            for w in self.rows.values()
            if w.template_id == template_id
            and (include_archived or w.status != WidgetStatus.ARCHIVED)
        ]

    async def follower_ids_by_template(self, tenant_id, template_id=None):
        ids: dict[UUID, list[UUID]] = {}
        for w in self.rows.values():
            if (
                w.tenant_id == tenant_id
                and w.template_id is not None
                and (template_id is None or template_id == w.template_id)
                and w.status != WidgetStatus.ARCHIVED
            ):
                ids.setdefault(w.template_id, []).append(w.id)
        return ids

    async def update(self, widget, *, check_revision=True, only=None):
        self.updates += 1
        widget = widget.model_copy(update={"revision": widget.revision + 1})
        self.rows[widget.id] = widget
        return widget


def _user(*permissions: Permission, tenant_id=None):
    return SimpleNamespace(
        id=uuid4(), tenant_id=tenant_id or uuid4(), permissions=set(permissions)
    )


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


def _template_service(user, repo=None, widget_repo=None, icon_repo=None):
    return WidgetTemplateService(
        user,
        repo or _InMemoryRepo(),
        widget_repo or _InMemoryWidgetRepo(),
        icon_repo or _FakeIconRepo(),
    )


async def _publish_current(service: WidgetTemplateService, template_id: UUID):
    template = await service.get_template(template_id)
    followers = await service.linked_widget_ids(template_id)
    return await service.publish_template(
        template_id,
        publication_fingerprint=template.publication_fingerprint(
            followers.get(template_id, [])
        ),
    )


async def test_review_binds_the_exact_follower_set_even_when_the_count_is_unchanged():
    repo = _InMemoryRepo()
    widgets = _InMemoryWidgetRepo()
    admin = _user(Permission.ADMIN)
    service = _template_service(admin, repo, widgets)
    template = await service.create_template(name="Kommunblå")
    template = (await _publish_current(service, template.id)).template
    draft = await service.update_template(
        template.id, {"theme": WidgetTheme(primary_color="#123456")}
    )
    no_followers = draft.publication_fingerprint([])
    first = _widget_for(draft)
    first.template_id = template.id
    linked = await widgets.add(first)
    with pytest.raises(WidgetTemplateConflictError):
        await service.publish_template(
            template.id, publication_fingerprint=no_followers
        )
    previous = draft.publication_fingerprint([linked.id])
    linked.status = WidgetStatus.ARCHIVED
    replacement = await widgets.add(first)
    with pytest.raises(WidgetTemplateConflictError):
        await service.publish_template(template.id, publication_fingerprint=previous)
    assert widgets.updates == 0
    assert (await service.get_template(template.id)).has_unpublished_changes
    published = await _publish_current(service, template.id)
    assert [w.id for w in published.synced_widgets] == [replacement.id]
    assert (await widgets.get(replacement.id)).theme.primary_color == "#123456"


async def test_admin_creates_updates_and_swaps_default():
    repo = _InMemoryRepo()
    admin = _user(Permission.ADMIN)
    service = _template_service(admin, repo)

    first = await service.create_template(name="Kommunblå", is_default=True)
    second = await service.create_template(name="Sekundär", language=WidgetLanguage.EN)
    assert first.is_default is True
    assert second.texts.subtitle != first.texts.subtitle  # english default

    updated = await service.update_template(
        second.id,
        {
            "is_default": True,
            "theme": WidgetTheme(primary_color="#123456"),
            "description": "  house   style ",
        },
    )
    assert updated.is_default is True
    assert updated.theme.primary_color == "#123456"
    assert updated.description == "house style"
    assert (await repo.get(first.id)).is_default is False

    listed = await service.list_templates()
    assert [t.name for t in listed] == ["Sekundär", "Kommunblå"]

    with pytest.raises(BadRequestException):
        await service.update_template(second.id, {"name": "   "})

    deleted = await service.delete_template(first.id)
    assert deleted.id == first.id
    with pytest.raises(NotFoundException):
        await service.get_template(first.id)


async def test_editors_read_but_never_write():
    repo = _InMemoryRepo()
    tenant = uuid4()
    admin = _template_service(_user(Permission.ADMIN, tenant_id=tenant), repo)
    created = await admin.create_template(name="Mall")

    editor = _template_service(_user(Permission.WIDGETS, tenant_id=tenant), repo)
    assert [t.id for t in await editor.list_templates()] == [created.id]
    assert (await editor.get_template(created.id)).name == "Mall"
    with pytest.raises(UnauthorizedException):
        await editor.create_template(name="Nej")
    with pytest.raises(UnauthorizedException):
        await editor.update_template(created.id, {"name": "Nej"})
    with pytest.raises(UnauthorizedException):
        await editor.delete_template(created.id)

    nobody = _template_service(_user(tenant_id=tenant), repo)
    with pytest.raises(UnauthorizedException):
        await nobody.list_templates()

    other_tenant = _template_service(_user(Permission.ADMIN), repo)
    with pytest.raises(NotFoundException):
        await other_tenant.get_template(created.id)


def _widget_for(template, **texts):
    widget = Widget.create(
        tenant_id=template.tenant_id, space_id=uuid4(), target_id=uuid4(), name="w"
    )
    widget.texts = widget.texts.model_copy(
        update={"suggested_questions": ["Egen fråga"], **texts}
    )
    return widget


def _house_style():
    template = WidgetTemplate.create(tenant_id=uuid4(), name="Mall")
    template.theme = WidgetTheme(
        primary_color="#ABCDEF",
        radius=4,
        header_color="#112233",
    )
    template.texts = template.texts.model_copy(
        update={
            "title": "Fråga oss",
            "footer_text": "Läs om personuppgifter",
            "suggested_questions": ["Mallfråga"],
        }
    )
    return template


def test_new_templates_lock_appearance_and_language_by_default():
    template = WidgetTemplate.create(tenant_id=uuid4(), name="Mall")
    assert template.locked_groups == [
        TemplateLockGroup.APPEARANCE,
        TemplateLockGroup.LANGUAGE,
    ]
    # Stored in a canonical order without duplicates, whatever the client sent.
    template.locked_groups = [
        TemplateLockGroup.WORDING,
        TemplateLockGroup.APPEARANCE,
        TemplateLockGroup.WORDING,
    ]
    assert template.locked_groups == [
        TemplateLockGroup.APPEARANCE,
        TemplateLockGroup.WORDING,
    ]


def test_linking_copies_every_templated_part_once():
    template = _house_style()
    widget = _widget_for(template)

    assert template.project_onto(widget, ALL_LOCK_GROUPS) is True
    assert widget.theme.primary_color == "#ABCDEF"
    assert widget.theme.header_color == "#112233"
    assert widget.texts.title == "Fråga oss"
    assert widget.texts.footer_text == "Läs om personuppgifter"
    # Suggested questions belong to the widget, not the template.
    assert widget.texts.suggested_questions == ["Egen fråga"]
    assert template.project_onto(widget, ALL_LOCK_GROUPS) is False


def test_projection_touches_only_the_given_groups():
    template = _house_style()
    widget = _widget_for(template, title="Egen titel")
    widget.theme = WidgetTheme(primary_color="#000000")

    changed = template.project_onto(widget, [TemplateLockGroup.APPEARANCE])
    assert changed is True
    assert widget.theme.primary_color == "#ABCDEF"
    assert widget.texts.title == "Egen titel"
    assert widget.texts.footer_text == ""


def test_locked_changes_names_only_locked_parts_that_differ():
    template = _house_style()
    template.locked_groups = [
        TemplateLockGroup.APPEARANCE,
        TemplateLockGroup.LEGAL_TEXTS,
    ]
    widget = _widget_for(template)
    template.project_onto(widget, ALL_LOCK_GROUPS)

    def locked(**changes: object) -> list[str]:
        update = WidgetUpdate.model_validate({"revision": widget.revision, **changes})
        return template.locked_changes(widget, update)

    texts = widget.texts.model_dump()
    assert locked(texts={**texts, "title": "Ny"}) == []
    assert locked(texts={**texts, "footer_text": "Ändrad", "subtitle": "Annan"}) == [
        "texts.subtitle",
        "texts.footer_text",
    ]
    assert locked(theme={**widget.theme.model_dump(), "radius": 20}) == ["theme"]
    assert locked(theme=widget.theme) == []
    assert locked(language="en") == []
    template.locked_groups = [TemplateLockGroup.LANGUAGE]
    assert locked(language="en") == ["language"]


def test_locking_legal_texts_requires_a_disclosure():
    template = _house_style()
    template.locked_groups = [TemplateLockGroup.LEGAL_TEXTS]
    assert template.lock_violations() == []
    template.texts = template.texts.model_copy(update={"subtitle": ""})
    assert template.lock_violations() == ["subtitle_required_for_legal_texts_lock"]


def test_publishing_freezes_the_draft_into_a_release():
    template = _house_style()
    assert template.published is None
    assert template.has_unpublished_changes is True

    template.publish(by=uuid4())
    assert template.published is not None
    assert template.published.theme.primary_color == "#ABCDEF"
    assert template.published.locked_groups == template.locked_groups
    assert template.has_unpublished_changes is False

    # Editing the draft leaves the release untouched until the next publication.
    template.theme = WidgetTheme(primary_color="#000000")
    assert template.published.theme.primary_color == "#ABCDEF"
    assert template.has_unpublished_changes is True
    template.locked_groups = [TemplateLockGroup.WORDING]
    template.publish(by=uuid4())
    assert template.published.theme.primary_color == "#000000"
    assert template.published.locked_groups == [TemplateLockGroup.WORDING]


async def test_saving_edits_the_draft_and_publishing_updates_the_followers():
    repo = _InMemoryRepo()
    widgets = _InMemoryWidgetRepo()
    admin = _user(Permission.ADMIN)
    service = _template_service(admin, repo, widgets)
    template = await service.create_template(name="Kommunblå")
    assert (await repo.get(template.id)).published is None
    template = (await _publish_current(service, template.id)).template
    assert template.published is not None and template.published_by_user_id == admin.id
    # Reads stay lock-free; every template write starts from a locked row.
    await service.get_template(template.id)
    assert repo.locked_reads == 1

    def follower(**overrides):
        widget = Widget.create(
            tenant_id=admin.tenant_id, space_id=uuid4(), target_id=uuid4(), name="w"
        )
        widget.template_id = template.id
        for key, value in overrides.items():
            setattr(widget, key, value)
        return widget

    linked = await widgets.add(follower())
    archived = await widgets.add(follower(status=WidgetStatus.ARCHIVED))
    stranger = await widgets.add(
        Widget.create(
            tenant_id=admin.tenant_id, space_id=uuid4(), target_id=uuid4(), name="s"
        )
    )

    # A save changes the draft only.
    draft = await service.update_template(
        template.id,
        {
            "theme": WidgetTheme(primary_color="#123456"),
            "texts": template.texts.model_copy(update={"title": "Fråga oss"}),
        },
    )
    assert draft.has_unpublished_changes is True
    assert draft.published is not None
    assert draft.published.theme.primary_color != "#123456"
    assert repo.locked_reads == 2
    assert (await widgets.get(linked.id)).theme.primary_color != "#123456"
    assert widgets.updates == 0

    # Publishing writes the locked groups onto the active followers.
    result = await _publish_current(service, template.id)
    assert result.template.has_unpublished_changes is False
    assert [w.id for w in result.synced_widgets] == [linked.id]
    synced = await widgets.get(linked.id)
    assert synced.theme.primary_color == "#123456"
    assert synced.revision == linked.revision + 1
    # Wording is not locked by default: the title stays the widget's own.
    assert synced.texts.title == ""
    assert (await widgets.get(archived.id)).theme.primary_color != "#123456"
    assert (await widgets.get(stranger.id)).theme.primary_color != "#123456"

    # Locking a further group takes effect with the publication that carries it.
    await service.update_template(
        template.id,
        {"locked_groups": [TemplateLockGroup.APPEARANCE, TemplateLockGroup.WORDING]},
    )
    assert (await widgets.get(linked.id)).texts.title == ""
    await _publish_current(service, template.id)
    assert (await widgets.get(linked.id)).texts.title == "Fråga oss"
    # Publishing without changes reports no follower.
    assert (await _publish_current(service, template.id)).synced_widgets == []

    # A lock whose values already match still changes what the editor may
    # touch, so the follower's revision moves and open editors reload.
    before = (await widgets.get(linked.id)).revision
    await service.update_template(
        template.id,
        {
            "locked_groups": [
                TemplateLockGroup.APPEARANCE,
                TemplateLockGroup.WORDING,
                TemplateLockGroup.LANGUAGE,
            ]
        },
    )
    result = await _publish_current(service, template.id)
    assert [w.id for w in result.synced_widgets] == [linked.id]
    assert (await widgets.get(linked.id)).revision == before + 1

    with pytest.raises(WidgetTemplateLocksUnenforceableError) as refused:
        await service.update_template(
            template.id,
            {
                "locked_groups": [TemplateLockGroup.LEGAL_TEXTS],
                "texts": template.texts.model_copy(update={"subtitle": ""}),
            },
        )
    # The editor pins the refusal to the subtitle field by this code.
    assert refused.value.code == "template_locks_unenforceable"
    assert refused.value.details() == {
        "violations": ["subtitle_required_for_legal_texts_lock"]
    }

    # The archived follower is history: it neither counts nor blocks.
    assert await service.linked_widget_ids() == {template.id: [linked.id]}
    locked_before_delete = repo.locked_reads
    with pytest.raises(WidgetTemplateInUseError) as in_use:
        await service.delete_template(template.id)
    assert in_use.value.linked_widgets == 1
    assert repo.locked_reads == locked_before_delete + 1


async def test_archived_followers_never_block_deletion():
    repo = _InMemoryRepo()
    widgets = _InMemoryWidgetRepo()
    admin = _user(Permission.ADMIN)
    service = _template_service(admin, repo, widgets)
    created = await service.create_template(name="Kommunblå")
    template = (await _publish_current(service, created.id)).template

    follower = Widget.create(
        tenant_id=admin.tenant_id, space_id=uuid4(), target_id=uuid4(), name="w"
    )
    follower.template_id = template.id
    linked = await widgets.add(follower)

    with pytest.raises(WidgetTemplateInUseError):
        await service.delete_template(template.id)
    assert await service.linked_widget_ids() == {template.id: [linked.id]}

    # An archived widget cannot be detached, so it must not hold the template.
    widgets.rows[linked.id] = linked.model_copy(
        update={"status": WidgetStatus.ARCHIVED}
    )
    await service.delete_template(template.id)
    assert await repo.get(template.id) is None


def _persona_template(avatar_icon_id=None):
    from eneo.widgets.domain.widget import WidgetPersona

    template = WidgetTemplate.create(tenant_id=uuid4(), name="Mall")
    template.persona = WidgetPersona(name="Sigge", avatar_icon_id=avatar_icon_id)
    template.locked_groups = [TemplateLockGroup.PERSONA]
    return template


def test_persona_is_a_templated_part_with_its_own_lock():
    from eneo.widgets.domain.widget import WidgetPersona

    avatar = uuid4()
    template = _persona_template(avatar)
    widget = _widget_for(template)
    own_avatar = uuid4()
    widget.persona = WidgetPersona(name="Egen", avatar_icon_id=own_avatar)

    # Linking copies it with everything else; the release carries it too.
    assert template.project_onto(widget, ALL_LOCK_GROUPS) is True
    assert widget.persona.name == "Sigge" and widget.persona.avatar_icon_id == avatar
    assert template.draft_release().persona == template.persona
    assert template.project_onto(widget, [TemplateLockGroup.PERSONA]) is False

    # A locked persona refuses a different value and passes the same one.
    same = WidgetUpdate(revision=widget.revision, persona=widget.persona)
    changed = WidgetUpdate(
        revision=widget.revision, persona=WidgetPersona(name="Annan")
    )
    assert template.locked_changes(widget, same) == []
    assert template.locked_changes(widget, changed) == ["persona"]
    template.locked_groups = []
    assert template.locked_changes(widget, changed) == []

    # Not locked by default: a new template only governs look and language.
    assert (
        TemplateLockGroup.PERSONA
        not in WidgetTemplate.create(tenant_id=uuid4(), name="Ny").locked_groups
    )


async def test_template_avatars_follow_the_icon_lifecycle():
    """Only the admin's own upload becomes the avatar, a replaced one is
    released, and a deleted template releases what only it showed."""
    repo, widgets, icons = _InMemoryRepo(), _InMemoryWidgetRepo(), _FakeIconRepo()
    admin = _user(Permission.ADMIN)
    service = _template_service(admin, repo, widgets, icons)
    template = await service.create_template(name="Mall")
    first, second = uuid4(), uuid4()

    template = await service.update_template(
        template.id,
        {"persona": {"name": "Sigge", "avatar_icon_id": first}},
    )
    assert icons.attachable == [(None, first, admin.tenant_id, admin.id)]
    assert icons.released == [(None, first)]

    template = await service.update_template(
        template.id, {"persona": {"name": "Sigge", "avatar_icon_id": second}}
    )
    assert icons.attachable[-1] == (first, second, admin.tenant_id, admin.id)
    assert icons.released[-1] == (first, second)

    # Publishing puts the avatar on the followers, releasing what they showed.
    template = await service.update_template(
        template.id, {"locked_groups": [TemplateLockGroup.PERSONA]}
    )
    published = (await _publish_current(service, template.id)).template
    follower = _widget_for(published)
    follower.template_id = published.id
    follower.persona = follower.persona.model_copy(
        update={"name": "Egen", "avatar_icon_id": first}
    )
    follower = await widgets.add(follower)
    icons.released.clear()
    await service.update_template(
        template.id, {"persona": {"name": "Sigge", "avatar_icon_id": second}}
    )
    result = await _publish_current(service, template.id)
    assert [w.id for w in result.synced_widgets] == [follower.id]
    assert (await widgets.get(follower.id)).persona.avatar_icon_id == second
    assert icons.deleted == [first]

    # Deleting the template releases the draft's and the release's avatars.
    widgets.rows.clear()
    icons.deleted.clear()
    await service.delete_template(template.id)
    assert icons.deleted == [second]


async def test_publication_releases_replaced_avatars_once_each_in_id_order():
    """Two followers show the same two icons in opposite order; a publication
    takes their icon locks after every follower is written, each once and in
    id order, so a concurrent publication cannot wait on it the other way."""
    repo, widgets, icons = _InMemoryRepo(), _InMemoryWidgetRepo(), _FakeIconRepo()
    service = _template_service(_user(Permission.ADMIN), repo, widgets, icons)
    template = await service.create_template(name="Mall")
    low, high, avatar = UUID(int=1), UUID(int=2), uuid4()
    template = await service.update_template(
        template.id,
        {
            "persona": {"name": "Sigge", "avatar_icon_id": avatar},
            "locked_groups": [TemplateLockGroup.PERSONA],
        },
    )
    for shown in (high, low, high):
        follower = _widget_for(template)
        follower.template_id = template.id
        follower.persona = follower.persona.model_copy(
            update={"name": "Egen", "avatar_icon_id": shown}
        )
        await widgets.add(follower)
    icons.deleted.clear()

    result = await _publish_current(service, template.id)

    assert len(result.synced_widgets) == 3
    assert icons.deleted == [low, high]


async def test_making_a_template_default_clears_the_old_one_before_touching_icons():
    """Both rows, then the icon: an avatar edit on the former default holds
    its row and then wants the icon, so the new default must not hold the
    icon while waiting for that row."""
    order: list[str] = []

    class _OrderedRepo(_InMemoryRepo):
        async def clear_default(self, tenant_id):
            order.append("clear_default")
            await super().clear_default(tenant_id)

    class _OrderedIcons(_FakeIconRepo):
        async def ensure_attachable(self, previous, requested, *, tenant_id, user_id):
            order.append("ensure_attachable")
            await super().ensure_attachable(
                previous, requested, tenant_id=tenant_id, user_id=user_id
            )

    repo, widgets, icons = _OrderedRepo(), _InMemoryWidgetRepo(), _OrderedIcons()
    admin = _user(Permission.ADMIN)
    service = _template_service(admin, repo, widgets, icons)
    shared = uuid4()
    former = await service.create_template(name="Standard", is_default=True)
    template = await service.create_template(name="Ny")
    await service.update_template(
        template.id, {"persona": {"name": "Sigge", "avatar_icon_id": shared}}
    )
    order.clear()

    updated = await service.update_template(
        template.id,
        {"is_default": True, "persona": {"name": "Sigge", "avatar_icon_id": None}},
    )

    assert updated.is_default is True
    assert (await repo.get(former.id)).is_default is False
    assert order == ["clear_default", "ensure_attachable"]
