# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Protocol
from uuid import UUID

from eneo.widgets.domain.widget import BotProtection, Widget
from eneo.widgets.domain.widget_access import WidgetGrant
from eneo.widgets.domain.widget_policy import WidgetPolicy


class WidgetExposure(str, Enum):
    NONE = "none"
    ON_PUBLICATION = "on_publication"
    ACTIVE = "active"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class WidgetExposureAssessment:
    """Current visitor reachability and whether publishing a linked draft can add a route."""

    current: WidgetExposure = WidgetExposure.NONE
    exposed_on_publication: bool = False


@dataclass(frozen=True)
class WidgetExposurePath:
    """A configured route through an active widget. Multiple widgets may share it."""

    space_id: UUID
    target_id: UUID
    specialists_enabled: bool
    assistant_id: UUID
    published: bool
    approved_access: tuple[WidgetGrant, ...] = ()


class WidgetRepo(Protocol):
    async def assistant_exposure_paths(
        self, tenant_id: UUID, target_id: UUID
    ) -> list[WidgetExposurePath]: ...

    async def add(self, widget: Widget) -> Widget: ...

    async def get(
        self, widget_id: UUID, *, for_update: bool = False
    ) -> Widget | None: ...

    async def get_by_public_id(self, public_id: str) -> Widget | None:
        """The widget as the visitor surface serves it: within its tenant's
        widget policy (``WidgetPolicy.serving``). Never write it back. None
        while the tenant is suspended."""
        ...

    async def is_published_specialist(
        self, widget: Widget, assistant_id: UUID
    ) -> bool: ...

    async def collection_exposure_paths(
        self, tenant_id: UUID, collection_id: UUID
    ) -> list[WidgetExposurePath]: ...

    async def policy_for(self, tenant_id: UUID) -> WidgetPolicy: ...

    async def lock_target_space(self, target_id: UUID) -> UUID | None:
        """The space the target assistant is in, share-locked until the
        transaction ends so it cannot move or be deleted meanwhile."""
        ...

    async def list_by_target(self, target_id: UUID) -> list[Widget]:
        """The widgets serving the assistant that are not archived, locked
        for the rest of the transaction."""
        ...

    async def serves_target(self, tenant_id: UUID, target_id: UUID) -> bool:
        """Whether a published assistant is configured on an active widget (audit metadata)."""
        ...

    async def revoke_tokens(
        self, tenant_id: UUID, *, bot_protection: BotProtection
    ) -> int:
        """Bump the token generation of the tenant's live widgets that use
        ``bot_protection``; returns how many changed."""
        ...

    async def list_by_space(self, space_id: UUID) -> list[Widget]: ...

    async def list_by_template(
        self, template_id: UUID, *, include_archived: bool = False
    ) -> list[Widget]: ...

    async def follower_ids_by_template(
        self, tenant_id: UUID, template_id: UUID | None = None
    ) -> dict[UUID, list[UUID]]: ...

    async def is_target_published(self, widget: Widget) -> bool: ...

    async def update(
        self,
        widget: Widget,
        *,
        check_revision: bool = True,
        only: Optional[Iterable[str]] = None,
    ) -> Widget: ...
