"""Operational messages: input rules, status, targets, and who may manage them."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.operational_messages.operational_message_models import (
    MESSAGE_MAX_LENGTH,
    OperationalMessage,
    OperationalMessageScope,
    OperationalMessageSeverity,
    OperationalMessageStatus,
    OperationalMessageWrite,
)
from eneo.operational_messages.operational_message_repo import AssistantContext
from eneo.operational_messages.operational_message_service import (
    OperationalMessageService,
)
from eneo.roles.permissions import Permission

NOW = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)


def _message(starts_at: datetime, ends_at: datetime | None) -> OperationalMessage:
    return OperationalMessage(
        id=uuid4(),
        tenant_id=uuid4(),
        message="Upgrade",
        severity=OperationalMessageSeverity.INFO,
        starts_at=starts_at,
        ends_at=ends_at,
        scope_type=OperationalMessageScope.ORGANISATION,
        scope_id=None,
        show_in_public=False,
        created_at=NOW,
        updated_at=NOW,
    )


class TestWrite:
    def test_no_end_is_allowed_and_severity_defaults_to_info(self):
        data = OperationalMessageWrite(message="Slow models", starts_at=NOW)
        assert data.ends_at is None
        assert data.severity is OperationalMessageSeverity.INFO

    def test_message_is_trimmed(self):
        data = OperationalMessageWrite(message="  Upgrade  ", starts_at=NOW)
        assert data.message == "Upgrade"

    @pytest.mark.parametrize("message", ["", "   ", "x" * (MESSAGE_MAX_LENGTH + 1)])
    def test_rejects_blank_or_long_message(self, message):
        with pytest.raises(ValidationError):
            OperationalMessageWrite(message=message, starts_at=NOW)

    @pytest.mark.parametrize("delta", [timedelta(0), timedelta(minutes=-1)])
    def test_end_must_be_after_start(self, delta):
        with pytest.raises(ValidationError):
            OperationalMessageWrite(message="x", starts_at=NOW, ends_at=NOW + delta)

    def test_rejects_time_without_zone(self):
        with pytest.raises(ValidationError):
            OperationalMessageWrite(message="x", starts_at=NOW.replace(tzinfo=None))

    def test_organisation_takes_no_target_id(self):
        with pytest.raises(ValidationError):
            _write(scope_id=uuid4())

    @pytest.mark.parametrize(
        "scope_type",
        [
            OperationalMessageScope.SPACE,
            OperationalMessageScope.ASSISTANT,
            OperationalMessageScope.MODEL,
        ],
    )
    def test_other_targets_need_an_id(self, scope_type):
        with pytest.raises(ValidationError):
            _write(scope_type=scope_type)

    def test_rejects_unknown_severity(self):
        with pytest.raises(ValidationError):
            OperationalMessageWrite(message="x", starts_at=NOW, severity="critical")


class TestStatus:
    def test_scheduled_before_start(self):
        item = _message(NOW + timedelta(hours=1), None)
        assert item.status_at(NOW) is OperationalMessageStatus.SCHEDULED

    def test_active_from_start_and_without_end(self):
        item = _message(NOW, None)
        assert item.status_at(NOW) is OperationalMessageStatus.ACTIVE
        assert (
            item.status_at(NOW + timedelta(days=365)) is OperationalMessageStatus.ACTIVE
        )

    def test_ended_at_end(self):
        item = _message(NOW - timedelta(hours=4), NOW)
        assert (
            item.status_at(NOW - timedelta(seconds=1))
            is OperationalMessageStatus.ACTIVE
        )
        assert item.status_at(NOW) is OperationalMessageStatus.ENDED


def _service(permissions: list[Permission], space_admin: bool = False):
    user = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), permissions=permissions)
    repo = AsyncMock()
    actor = SimpleNamespace(can_edit_space=lambda: space_admin)
    space_service = SimpleNamespace(
        get_space=AsyncMock(),
        actor_manager=SimpleNamespace(get_space_actor_from_space=lambda _: actor),
    )
    service = OperationalMessageService(
        user=user, repo=repo, space_service=space_service
    )
    return service, user, repo


def _write(scope_type=OperationalMessageScope.ORGANISATION, scope_id=None):
    return OperationalMessageWrite(
        message="x", starts_at=NOW, scope_type=scope_type, scope_id=scope_id
    )


class TestService:
    @pytest.mark.parametrize(
        "call",
        [
            lambda s: s.list_all(),
            lambda s: s.get(uuid4()),
            lambda s: s.create(OperationalMessageWrite(message="x", starts_at=NOW)),
            lambda s: s.replace(
                uuid4(), OperationalMessageWrite(message="x", starts_at=NOW)
            ),
            lambda s: s.delete(uuid4()),
        ],
    )
    async def test_admin_methods_need_admin(self, call):
        service, _, repo = _service(permissions=[])
        with pytest.raises(UnauthorizedException):
            await call(service)
        assert not repo.mock_calls

    async def test_any_user_reads_active_messages_of_own_tenant(self):
        service, user, repo = _service(permissions=[])
        repo.list_active.return_value = []
        await service.list_active()
        assert repo.list_active.await_args.args[0] == user.tenant_id

    async def test_unknown_or_other_tenant_message_is_not_found(self):
        service, user, repo = _service(permissions=[Permission.ADMIN])
        repo.get.return_value = None
        repo.replace.return_value = None
        repo.delete.return_value = False
        message_id = uuid4()
        with pytest.raises(NotFoundException):
            await service.get(message_id)
        with pytest.raises(NotFoundException):
            await service.replace(
                message_id, OperationalMessageWrite(message="x", starts_at=NOW)
            )
        with pytest.raises(NotFoundException):
            await service.delete(message_id)
        repo.get.assert_awaited_with(message_id, user.tenant_id)

    async def test_target_must_exist_in_tenant(self):
        service, _, repo = _service(permissions=[Permission.ADMIN])
        repo.model_exists.return_value = False
        with pytest.raises(BadRequestException):
            await service.create(_write(OperationalMessageScope.MODEL, uuid4()))
        repo.add.assert_not_awaited()

    async def test_assistant_messages_exclude_the_organisation(self):
        service, user, repo = _service(permissions=[])
        context = AssistantContext(uuid4(), uuid4(), uuid4())
        repo.assistant_context.return_value = context
        repo.list_active.return_value = []
        await service.list_active_for_assistant(context.assistant_id)
        kwargs = repo.list_active.await_args.kwargs
        assert kwargs["organisation"] is False
        assert kwargs["assistant"] == context

    async def test_unknown_assistant_has_no_messages(self):
        service, _, repo = _service(permissions=[])
        repo.assistant_context.return_value = None
        assert await service.list_active_for_assistant(uuid4()) == []
        repo.list_active.assert_not_awaited()


class TestSpaceAdmin:
    async def test_needs_the_space_admin_role(self):
        service, _, repo = _service(permissions=[Permission.ADMIN], space_admin=False)
        space_id = uuid4()
        with pytest.raises(UnauthorizedException):
            await service.list_for_space(space_id)
        with pytest.raises(UnauthorizedException):
            await service.create_in_space(
                space_id, _write(OperationalMessageScope.SPACE, space_id)
            )
        repo.add.assert_not_awaited()

    async def test_may_target_the_space_and_its_assistants(self):
        service, user, repo = _service(permissions=[], space_admin=True)
        space_id, assistant_id = uuid4(), uuid4()
        repo.assistant_context.return_value = AssistantContext(
            assistant_id, space_id, None
        )
        await service.create_in_space(
            space_id, _write(OperationalMessageScope.SPACE, space_id)
        )
        await service.create_in_space(
            space_id, _write(OperationalMessageScope.ASSISTANT, assistant_id)
        )
        assert repo.add.await_count == 2
        assert repo.add.await_args.args[2] == user.id

    @pytest.mark.parametrize(
        "make",
        [
            lambda space_id: _write(),
            lambda space_id: _write(OperationalMessageScope.MODEL, uuid4()),
            lambda space_id: _write(OperationalMessageScope.SPACE, uuid4()),
            lambda space_id: _write(OperationalMessageScope.ASSISTANT, uuid4()),
        ],
    )
    async def test_cannot_target_outside_the_space(self, make):
        service, _, repo = _service(permissions=[], space_admin=True)
        space_id = uuid4()
        # An assistant in another space.
        repo.assistant_context.return_value = AssistantContext(uuid4(), uuid4(), None)
        with pytest.raises(BadRequestException):
            await service.create_in_space(space_id, make(space_id))
        repo.add.assert_not_awaited()

    async def test_cannot_change_another_spaces_message(self):
        service, _, repo = _service(permissions=[], space_admin=True)
        space_id = uuid4()
        other = _message(NOW, None).model_copy(update={"space_id": uuid4()})
        repo.get.return_value = other
        with pytest.raises(NotFoundException):
            await service.delete_in_space(space_id, other.id)
        repo.delete.assert_not_awaited()
