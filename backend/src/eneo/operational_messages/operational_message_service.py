from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.operational_messages.operational_message_models import (
    OperationalMessage,
    OperationalMessageScope,
    OperationalMessageWrite,
)
from eneo.operational_messages.operational_message_repo import (
    OperationalMessageRepository,
)
from eneo.roles.permissions import Permission, validate_permission
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.spaces.space_service import SpaceService


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def list_public(
    repo: OperationalMessageRepository, tenant_id: UUID, assistant_id: UUID
) -> list[OperationalMessage]:
    """What a public widget for the assistant shows: only messages marked public."""
    context = await repo.assistant_context(tenant_id, assistant_id)
    return await repo.list_active(
        tenant_id,
        utc_now(),
        organisation=True,
        assistant=context,
        public_only=True,
    )


class OperationalMessageService:
    """Organisation admins manage every message from the admin page.

    A space admin manages the messages for their space and its assistants
    from the space; they cannot target the organisation or a model, as both
    reach people outside the space.
    """

    def __init__(
        self,
        user: UserInDB,
        repo: OperationalMessageRepository,
        space_service: "SpaceService",
    ) -> None:
        super().__init__()
        self.user = user
        self.repo = repo
        self.space_service = space_service

    async def list_active(self) -> list[OperationalMessage]:
        """Any user of the organisation may read what shows to everyone now."""
        return await self.repo.list_active(
            self.user.tenant_id, utc_now(), organisation=True
        )

    async def list_active_for_assistant(
        self, assistant_id: UUID
    ) -> list[OperationalMessage]:
        """What shows with one assistant now, beside the organisation's banner."""
        context = await self.repo.assistant_context(self.user.tenant_id, assistant_id)
        if context is None:
            return []
        return await self.repo.list_active(
            self.user.tenant_id, utc_now(), organisation=False, assistant=context
        )

    # Organisation admins

    async def list_all(self) -> list[OperationalMessage]:
        validate_permission(self.user, Permission.ADMIN)
        return await self.repo.list_by_tenant(self.user.tenant_id)

    async def get(self, id: UUID) -> OperationalMessage:
        validate_permission(self.user, Permission.ADMIN)
        return await self._get(id)

    async def create(self, data: OperationalMessageWrite) -> OperationalMessage:
        validate_permission(self.user, Permission.ADMIN)
        await self._validate_target(data)
        return await self.repo.add(self.user.tenant_id, data, self.user.id)

    async def replace(
        self, id: UUID, data: OperationalMessageWrite
    ) -> OperationalMessage:
        validate_permission(self.user, Permission.ADMIN)
        await self._validate_target(data)
        return await self._replace(id, data)

    async def delete(self, id: UUID) -> None:
        validate_permission(self.user, Permission.ADMIN)
        await self._delete(id)

    # Space admins

    async def list_for_space(self, space_id: UUID) -> list[OperationalMessage]:
        await self._authorize_space(space_id)
        return await self.repo.list_by_tenant(self.user.tenant_id, space_id=space_id)

    async def get_in_space(self, space_id: UUID, id: UUID) -> OperationalMessage:
        await self._authorize_space(space_id)
        item = await self._get(id)
        if item.space_id != space_id:
            raise NotFoundException()
        return item

    async def create_in_space(
        self, space_id: UUID, data: OperationalMessageWrite
    ) -> OperationalMessage:
        await self._authorize_space(space_id)
        await self._validate_space_target(space_id, data)
        return await self.repo.add(self.user.tenant_id, data, self.user.id)

    async def replace_in_space(
        self, space_id: UUID, id: UUID, data: OperationalMessageWrite
    ) -> OperationalMessage:
        await self.get_in_space(space_id, id)
        await self._validate_space_target(space_id, data)
        return await self._replace(id, data)

    async def delete_in_space(self, space_id: UUID, id: UUID) -> None:
        await self.get_in_space(space_id, id)
        await self._delete(id)

    # Helpers

    async def _get(self, id: UUID) -> OperationalMessage:
        item = await self.repo.get(id, self.user.tenant_id)
        if item is None:
            raise NotFoundException()
        return item

    async def _replace(
        self, id: UUID, data: OperationalMessageWrite
    ) -> OperationalMessage:
        item = await self.repo.replace(id, self.user.tenant_id, data)
        if item is None:
            raise NotFoundException()
        return item

    async def _delete(self, id: UUID) -> None:
        if not await self.repo.delete(id, self.user.tenant_id):
            raise NotFoundException()

    async def _authorize_space(self, space_id: UUID) -> None:
        space = await self.space_service.get_space(space_id)
        actor = self.space_service.actor_manager.get_space_actor_from_space(space)
        if actor.can_edit_space():
            return
        raise UnauthorizedException(
            "Managing a space's operational messages requires the space admin role.",
            code="forbidden_action",
            context={
                "resource_type": "operational_message",
                "action": "edit",
                "auth_layer": "domain_policy",
            },
        )

    async def _validate_target(self, data: OperationalMessageWrite) -> None:
        tenant_id = self.user.tenant_id
        scope_id = data.scope_id
        if data.scope_type == OperationalMessageScope.ORGANISATION or scope_id is None:
            return
        if data.scope_type == OperationalMessageScope.SPACE:
            found = await self.repo.space_exists(tenant_id, scope_id)
        elif data.scope_type == OperationalMessageScope.ASSISTANT:
            found = await self.repo.assistant_context(tenant_id, scope_id) is not None
        else:
            found = await self.repo.model_exists(tenant_id, scope_id)
        if not found:
            raise BadRequestException(
                f"The {data.scope_type.value} the message targets was not found.",
                code="operational_message_target_not_found",
            )

    async def _validate_space_target(
        self, space_id: UUID, data: OperationalMessageWrite
    ) -> None:
        if data.scope_type == OperationalMessageScope.SPACE:
            if data.scope_id == space_id:
                return
        elif data.scope_type == OperationalMessageScope.ASSISTANT and data.scope_id:
            context = await self.repo.assistant_context(
                self.user.tenant_id, data.scope_id
            )
            if context is not None and context.space_id == space_id:
                return
        raise BadRequestException(
            "From a space, a message can only target the space or one of its assistants.",
            code="operational_message_target_outside_space",
        )
