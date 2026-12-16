# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


from collections.abc import Iterable
from typing import Any, Optional
from uuid import UUID

import sqlalchemy as sa

from eneo.database.database import AsyncSession
from eneo.database.tables.assistant_table import (
    Assistants,
    AssistantsGroups,
    AssistantSpecialists,
)
from eneo.database.tables.tenant_table import Tenants
from eneo.database.tables.widgets_table import Widgets
from eneo.main.exceptions import NotFoundException
from eneo.tenants.tenant import TenantState
from eneo.widgets.domain.exceptions import WidgetRevisionConflictError
from eneo.widgets.domain.widget import (
    BotProtection,
    Widget,
    WidgetLanguage,
    WidgetLimits,
    WidgetPersona,
    WidgetPrivacy,
    WidgetStatus,
    WidgetTargetType,
    WidgetTexts,
    WidgetTheme,
)
from eneo.widgets.domain.widget_access import WidgetGrant
from eneo.widgets.domain.widget_policy import WidgetPolicy
from eneo.widgets.domain.widget_repo import WidgetExposurePath


def to_entity(row: Widgets) -> Widget:
    return Widget(
        id=row.id,
        public_id=row.public_id,
        tenant_id=row.tenant_id,
        space_id=row.space_id,
        target_type=WidgetTargetType(row.target_type),
        target_id=row.target_id,
        status=WidgetStatus(row.status),
        token_generation=row.token_generation,
        revision=row.revision,
        name=row.name,
        texts=WidgetTexts.model_validate(row.texts or {}),
        theme=WidgetTheme.model_validate(row.theme or {}),
        persona=WidgetPersona.model_validate(row.persona or {}),
        limits=WidgetLimits.model_validate(row.limits or {}),
        privacy=WidgetPrivacy.model_validate(row.privacy or {}),
        language=WidgetLanguage(row.language),
        allowed_origins=list(row.allowed_origins or []),
        bot_protection=BotProtection(row.bot_protection),
        show_sources=row.show_sources,
        show_tool_activity=row.show_tool_activity,
        show_specialist_answers=row.show_specialist_answers,
        specialists_enabled=row.specialists_enabled,
        approved_access=[WidgetGrant.model_validate(raw) for raw in row.approved_access]
        if row.approved_access is not None
        else None,
        template_id=row.template_id,
        created_by_user_id=row.created_by_user_id,
        activated_by_user_id=row.activated_by_user_id,
        activated_at=row.activated_at,
        paused_at=row.paused_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_values(widget: Widget) -> dict[str, Any]:
    return {
        "public_id": widget.public_id,
        "tenant_id": widget.tenant_id,
        "space_id": widget.space_id,
        "target_type": widget.target_type.value,
        "target_id": widget.target_id,
        "status": widget.status.value,
        "token_generation": widget.token_generation,
        "name": widget.name,
        "texts": widget.texts.model_dump(mode="json"),
        "theme": widget.theme.model_dump(mode="json"),
        "persona": widget.persona.model_dump(mode="json"),
        "limits": widget.limits.model_dump(mode="json"),
        "privacy": widget.privacy.model_dump(mode="json"),
        "language": widget.language.value,
        "allowed_origins": list(widget.allowed_origins),
        "bot_protection": widget.bot_protection.value,
        "show_sources": widget.show_sources,
        "show_tool_activity": widget.show_tool_activity,
        "show_specialist_answers": widget.show_specialist_answers,
        "specialists_enabled": widget.specialists_enabled,
        "approved_access": [
            grant.model_dump(mode="json") for grant in widget.approved_access
        ]
        if widget.approved_access is not None
        else None,
        "template_id": widget.template_id,
        "created_by_user_id": widget.created_by_user_id,
        "activated_by_user_id": widget.activated_by_user_id,
        "activated_at": widget.activated_at,
        "paused_at": widget.paused_at,
    }


class WidgetRepoImpl:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, widget: Widget) -> Widget:
        stmt = sa.insert(Widgets).values(**_to_values(widget)).returning(Widgets)
        row = await self.session.scalar(stmt)
        assert row is not None
        return to_entity(row)

    async def get(self, widget_id: UUID, *, for_update: bool = False) -> Widget | None:
        """``for_update`` holds the row for the rest of the transaction. The
        lifecycle commands decide on what they read and write past the
        revision check, so the row must not move in between.

        ``FOR NO KEY UPDATE``, not ``FOR UPDATE``: a zero-retention answer keeps
        its conversation row, which references the widget, in the request
        transaction while it streams (``KEY SHARE`` on this row). The writers
        here never change the key, so they must not queue behind that stream;
        the kill switch has to land at once. Writers still exclude each other.
        """
        stmt = (
            sa.select(Widgets)
            .where(Widgets.id == widget_id)
            .execution_options(populate_existing=True)
        )
        if for_update:
            stmt = stmt.with_for_update(key_share=True)
        row = await self.session.scalar(stmt)
        return to_entity(row) if row is not None else None

    async def get_by_public_id(self, public_id: str) -> Widget | None:
        result = await self.session.execute(
            sa.select(Widgets, Tenants.widget_policy)
            .join(Tenants, Tenants.id == Widgets.tenant_id)
            .where(
                Widgets.public_id == public_id,
                Tenants.state != TenantState.SUSPENDED.value,
            )
        )
        found = result.first()
        if found is None:
            return None
        row, policy = found
        return WidgetPolicy.from_tenant(policy).serving(to_entity(row))

    async def policy_for(self, tenant_id: UUID) -> WidgetPolicy:
        return WidgetPolicy.from_tenant(
            await self.session.scalar(
                sa.select(Tenants.widget_policy).where(Tenants.id == tenant_id)
            )
        )

    async def lock_target_space(self, target_id: UUID) -> UUID | None:
        return await self.session.scalar(
            sa.select(Assistants.space_id)
            .where(Assistants.id == target_id)
            .with_for_update(read=True, key_share=True)
        )

    async def list_by_target(self, target_id: UUID) -> list[Widget]:
        rows = await self.session.scalars(
            sa.select(Widgets)
            .where(
                Widgets.target_type == WidgetTargetType.ASSISTANT.value,
                Widgets.target_id == target_id,
                Widgets.status != WidgetStatus.ARCHIVED.value,
            )
            .order_by(Widgets.created_at.asc())
            .with_for_update()
        )
        return [to_entity(row) for row in rows]

    async def _exposure_paths(
        self, tenant_id: UUID, condition: sa.ColumnElement[bool]
    ) -> list[WidgetExposurePath]:
        roots = (
            sa.select(
                Widgets.space_id,
                Widgets.target_id,
                Widgets.specialists_enabled,
                Widgets.approved_access,
            )
            .where(
                Widgets.tenant_id == tenant_id,
                Widgets.target_type == WidgetTargetType.ASSISTANT.value,
                Widgets.status == WidgetStatus.ACTIVE.value,
            )
            .distinct()
            .cte()
        )
        root_columns = (
            roots.c.space_id,
            roots.c.target_id,
            roots.c.specialists_enabled,
            roots.c.approved_access,
        )
        direct = sa.select(*root_columns, roots.c.target_id.label("assistant_id"))
        children = (
            sa.select(*root_columns, AssistantSpecialists.specialist_id)
            .join_from(
                roots,
                AssistantSpecialists,
                roots.c.target_id == AssistantSpecialists.assistant_id,
            )
            .where(roots.c.specialists_enabled)
        )
        paths = direct.union_all(children).subquery()
        rows = await self.session.execute(
            sa.select(
                paths.c.space_id,
                paths.c.target_id,
                paths.c.specialists_enabled,
                paths.c.approved_access,
                Assistants.id,
                Assistants.published,
            )
            .join_from(paths, Assistants, Assistants.id == paths.c.assistant_id)
            .where(Assistants.space_id == paths.c.space_id, condition)
        )
        return [
            WidgetExposurePath(
                space_id,
                root,
                enabled,
                member,
                published,
                tuple(WidgetGrant.model_validate(raw) for raw in grants or ()),
            )
            for space_id, root, enabled, grants, member, published in rows
        ]

    async def collection_exposure_paths(
        self, tenant_id: UUID, collection_id: UUID
    ) -> list[WidgetExposurePath]:
        return await self._exposure_paths(
            tenant_id,
            Assistants.id.in_(
                sa.select(AssistantsGroups.assistant_id).where(
                    AssistantsGroups.group_id == collection_id
                )
            ),
        )

    async def assistant_exposure_paths(
        self, tenant_id: UUID, target_id: UUID
    ) -> list[WidgetExposurePath]:
        return await self._exposure_paths(tenant_id, Assistants.id == target_id)

    async def serves_target(self, tenant_id: UUID, target_id: UUID) -> bool:
        return any(
            path.published
            for path in await self.assistant_exposure_paths(tenant_id, target_id)
        )

    async def is_published_specialist(self, widget: Widget, assistant_id: UUID) -> bool:
        return bool(
            await self.session.scalar(
                sa.select(
                    sa.exists().where(
                        AssistantSpecialists.assistant_id == widget.target_id,
                        AssistantSpecialists.specialist_id == assistant_id,
                        Assistants.id == AssistantSpecialists.specialist_id,
                        Assistants.space_id == widget.space_id,
                        Assistants.published,
                    )
                )
            )
        )

    async def revoke_tokens(
        self, tenant_id: UUID, *, bot_protection: BotProtection
    ) -> int:
        # The revision moves too: an editor holding the old one must reload
        # before a save could write the old generation back.
        result = await self.session.execute(
            sa.update(Widgets)
            .where(
                Widgets.tenant_id == tenant_id,
                Widgets.bot_protection == bot_protection.value,
                Widgets.status != WidgetStatus.ARCHIVED.value,
            )
            .values(
                token_generation=Widgets.token_generation + 1,
                revision=Widgets.revision + 1,
                updated_at=sa.func.now(),
            )
            .returning(Widgets.id)
        )
        return len(result.all())

    async def list_by_space(self, space_id: UUID) -> list[Widget]:
        rows = await self.session.scalars(
            sa.select(Widgets)
            .where(Widgets.space_id == space_id)
            .order_by(Widgets.created_at.desc())
        )
        return [to_entity(row) for row in rows]

    async def list_by_template(
        self, template_id: UUID, *, include_archived: bool = False
    ) -> list[Widget]:
        """The followers, locked for the rest of the transaction: a template
        publication writes onto them and must not race a concurrent editor.
        Archived widgets are frozen history and follow nothing."""
        stmt = sa.select(Widgets).where(Widgets.template_id == template_id)
        if not include_archived:
            stmt = stmt.where(Widgets.status != WidgetStatus.ARCHIVED.value)
        rows = await self.session.scalars(
            stmt.order_by(Widgets.created_at.asc(), Widgets.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return [to_entity(row) for row in rows]

    async def follower_ids_by_template(
        self, tenant_id: UUID, template_id: UUID | None = None
    ) -> dict[UUID, list[UUID]]:
        """Read only the IDs needed for the publication review, without locking."""
        stmt = sa.select(Widgets.template_id, Widgets.id).where(
            Widgets.tenant_id == tenant_id,
            Widgets.template_id.is_not(None),
            Widgets.status != WidgetStatus.ARCHIVED.value,
        )
        if template_id is not None:
            stmt = stmt.where(Widgets.template_id == template_id)
        followers: dict[UUID, list[UUID]] = {}
        for linked_id, widget_id in await self.session.execute(stmt):
            assert linked_id is not None
            followers.setdefault(linked_id, []).append(widget_id)
        return followers

    async def is_target_published(self, widget: Widget) -> bool:
        """Whether the assistant behind the widget is still published in its
        space; checked on the visitor surface so an unpublished assistant
        takes its widget offline instead of answering with a permission error."""
        if widget.target_type != WidgetTargetType.ASSISTANT:
            return False
        published = await self.session.scalar(
            sa.select(Assistants.published).where(
                Assistants.id == widget.target_id,
                Assistants.space_id == widget.space_id,
            )
        )
        return bool(published)

    async def update(
        self,
        widget: Widget,
        *,
        check_revision: bool = True,
        only: Optional[Iterable[str]] = None,
    ) -> Widget:
        """Write the widget back, bumping its revision.

        ``check_revision`` is the optimistic lock every configuration change
        uses. Lifecycle commands pass ``check_revision=False`` together with
        ``only`` (the columns they own), so pausing never loses to a
        concurrent autosave and never overwrites its content either.
        """
        if widget.id is None:
            raise NotFoundException("Widget has not been persisted.")
        if widget.is_serving_view:
            # Its values are the policy's caps, not the widget's settings.
            raise ValueError("The serving view of a widget is never written back.")
        values = _to_values(widget)
        if only is not None:
            wanted = set(only)
            values = {key: value for key, value in values.items() if key in wanted}
        values["revision"] = Widgets.revision + 1
        values["updated_at"] = sa.func.now()
        stmt = sa.update(Widgets).where(Widgets.id == widget.id)
        if check_revision:
            stmt = stmt.where(Widgets.revision == widget.revision)
        row = await self.session.scalar(stmt.values(**values).returning(Widgets))
        if row is None:
            if check_revision:
                raise WidgetRevisionConflictError()
            raise NotFoundException("Widget not found.")
        return to_entity(row)
