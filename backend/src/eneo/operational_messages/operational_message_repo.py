from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import aliased

from eneo.database.database import AsyncSession
from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.operational_messages_table import OperationalMessages
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.users_table import Users
from eneo.operational_messages.operational_message_models import (
    OperationalMessage,
    OperationalMessageScope,
    OperationalMessageSeverity,
    OperationalMessageWrite,
)

_M = OperationalMessages

# A message with its target's name, the space to link to and its creator's email;
# the outer joins make each of the three null when there is none.
_Row = tuple[OperationalMessages, str, UUID, str]

_SCOPE_COLUMN = {
    OperationalMessageScope.SPACE: "space_id",
    OperationalMessageScope.ASSISTANT: "assistant_id",
    OperationalMessageScope.MODEL: "completion_model_id",
}


@dataclass(frozen=True)
class AssistantContext:
    """What decides which targeted messages show with an assistant."""

    assistant_id: UUID
    space_id: UUID | None
    completion_model_id: UUID | None


class OperationalMessageRepository:
    """Every query is limited to one tenant."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self.session = session

    @staticmethod
    def _select() -> sa.Select[_Row]:
        target_space = aliased(Spaces)
        return (
            sa.select(
                _M,
                sa.func.coalesce(
                    target_space.name, Assistants.name, CompletionModels.nickname
                ).label("scope_name"),
                sa.func.coalesce(_M.space_id, Assistants.space_id).label(
                    "display_space_id"
                ),
                Users.email.label("created_by"),
            )
            .outerjoin(target_space, target_space.id == _M.space_id)
            .outerjoin(Assistants, Assistants.id == _M.assistant_id)
            .outerjoin(CompletionModels, CompletionModels.id == _M.completion_model_id)
            .outerjoin(Users, Users.id == _M.created_by_user_id)
        )

    @staticmethod
    def _to_domain(row: sa.Row[_Row]) -> OperationalMessage:
        message: OperationalMessages = row[0]
        return OperationalMessage(
            id=message.id,
            tenant_id=message.tenant_id,
            message=message.message,
            severity=OperationalMessageSeverity(message.severity),
            starts_at=message.starts_at,
            ends_at=message.ends_at,
            scope_type=OperationalMessageScope(message.scope_type),
            scope_id=message.space_id
            or message.assistant_id
            or message.completion_model_id,
            show_in_public=message.show_in_public,
            created_at=message.created_at,
            updated_at=message.updated_at,
            scope_name=row.scope_name,
            space_id=row.display_space_id,
            created_by=row.created_by,
        )

    async def _all(self, stmt: sa.Select[_Row]) -> list[OperationalMessage]:
        rows = (await self.session.execute(stmt)).all()
        return [self._to_domain(row) for row in rows]

    async def list_by_tenant(
        self, tenant_id: UUID, space_id: UUID | None = None
    ) -> list[OperationalMessage]:
        """Every message, or with ``space_id`` those for the space and its assistants."""
        stmt = self._select().where(_M.tenant_id == tenant_id)
        if space_id is not None:
            stmt = stmt.where(
                sa.or_(_M.space_id == space_id, Assistants.space_id == space_id)
            )
        return await self._all(stmt.order_by(_M.starts_at.desc()))

    async def list_active(
        self,
        tenant_id: UUID,
        now: datetime,
        *,
        organisation: bool,
        assistant: AssistantContext | None = None,
        public_only: bool = False,
    ) -> list[OperationalMessage]:
        """Active messages for the organisation and/or one assistant's targets."""
        targets: list[sa.ColumnElement[bool]] = []
        if organisation:
            targets.append(_M.scope_type == OperationalMessageScope.ORGANISATION.value)
        if assistant is not None:
            targets.append(_M.assistant_id == assistant.assistant_id)
            if assistant.space_id is not None:
                targets.append(_M.space_id == assistant.space_id)
            if assistant.completion_model_id is not None:
                targets.append(_M.completion_model_id == assistant.completion_model_id)
        if not targets:
            return []
        stmt = (
            self._select()
            .where(_M.tenant_id == tenant_id)
            .where(sa.or_(*targets))
            .where(_M.starts_at <= now)
            .where(sa.or_(_M.ends_at.is_(None), _M.ends_at > now))
        )
        if public_only:
            stmt = stmt.where(_M.show_in_public.is_(True))
        # Warnings first, then the newest.
        stmt = stmt.order_by((_M.severity == "warning").desc(), _M.starts_at.desc())
        return await self._all(stmt)

    async def get(self, id: UUID, tenant_id: UUID) -> OperationalMessage | None:
        stmt = self._select().where(_M.id == id).where(_M.tenant_id == tenant_id)
        row = (await self.session.execute(stmt)).one_or_none()
        return None if row is None else self._to_domain(row)

    async def add(
        self, tenant_id: UUID, data: OperationalMessageWrite, created_by: UUID
    ) -> OperationalMessage:
        stmt = (
            sa.insert(_M)
            .values(
                tenant_id=tenant_id,
                created_by_user_id=created_by,
                **self._values(data),
            )
            .returning(_M.id)
        )
        id = (await self.session.execute(stmt)).scalar_one()
        item = await self.get(id, tenant_id)
        assert item is not None
        return item

    async def replace(
        self, id: UUID, tenant_id: UUID, data: OperationalMessageWrite
    ) -> OperationalMessage | None:
        stmt = (
            sa.update(_M)
            .where(_M.id == id)
            .where(_M.tenant_id == tenant_id)
            .values(**self._values(data), updated_at=sa.func.now())
            .returning(_M.id)
        )
        if (await self.session.execute(stmt)).scalar_one_or_none() is None:
            return None
        return await self.get(id, tenant_id)

    async def delete(self, id: UUID, tenant_id: UUID) -> bool:
        stmt = (
            sa.delete(_M)
            .where(_M.id == id)
            .where(_M.tenant_id == tenant_id)
            .returning(_M.id)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def assistant_context(
        self, tenant_id: UUID, assistant_id: UUID
    ) -> AssistantContext | None:
        """The assistant's space and model, if it belongs to the tenant."""
        stmt = (
            sa.select(Assistants.space_id, Assistants.completion_model_id)
            .join(Spaces, Spaces.id == Assistants.space_id)
            .where(Assistants.id == assistant_id)
            .where(Spaces.tenant_id == tenant_id)
        )
        row = (await self.session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return AssistantContext(
            assistant_id=assistant_id,
            space_id=row.space_id,
            completion_model_id=row.completion_model_id,
        )

    async def space_exists(self, tenant_id: UUID, space_id: UUID) -> bool:
        stmt = sa.select(Spaces.id).where(
            Spaces.id == space_id, Spaces.tenant_id == tenant_id
        )
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def model_exists(self, tenant_id: UUID, model_id: UUID) -> bool:
        """A global model, or one of the tenant's own."""
        stmt = sa.select(CompletionModels.id).where(
            CompletionModels.id == model_id,
            sa.or_(
                CompletionModels.tenant_id.is_(None),
                CompletionModels.tenant_id == tenant_id,
            ),
        )
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    @staticmethod
    def _values(data: OperationalMessageWrite) -> dict[str, object]:
        values: dict[str, object] = {
            "message": data.message,
            "severity": data.severity.value,
            "starts_at": data.starts_at,
            "ends_at": data.ends_at,
            "scope_type": data.scope_type.value,
            "show_in_public": data.show_in_public,
            "space_id": None,
            "assistant_id": None,
            "completion_model_id": None,
        }
        column = _SCOPE_COLUMN.get(data.scope_type)
        if column is not None:
            values[column] = data.scope_id
        return values
