from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.prompts.prompt_service import PromptService

ASSISTANT_ID = uuid4()
APP_ID = uuid4()


@pytest.fixture
def service():
    """A caller who may read every assistant and app, and a prompt of one
    assistant in the caller's tenant, written by someone else."""
    user = MagicMock()
    repo = AsyncMock()
    repo.get.return_value = MagicMock(tenant_id=user.tenant_id)
    repo.get_parent_ids.return_value = ([ASSISTANT_ID], [])
    actor = MagicMock()
    actor.can_read_assistant.return_value = True
    actor.can_read_app.return_value = True
    actor_manager = MagicMock()
    actor_manager.get_space_actor_from_space.return_value = actor
    # A space hands out its assistants and apps without awaiting.
    space_repo = AsyncMock()
    space_repo.get_space_by_assistant.return_value = MagicMock()
    space_repo.get_space_by_app.return_value = MagicMock()
    return PromptService(
        user=user,
        repo=repo,
        factory=MagicMock(),
        space_repo=space_repo,
        actor_manager=actor_manager,
    )


def _actor(service: PromptService) -> MagicMock:
    return service.actor_manager.get_space_actor_from_space.return_value


def _written_by_the_caller(service: PromptService) -> None:
    service.repo.get.return_value = MagicMock(
        user=service.user, tenant_id=service.user.tenant_id
    )


async def test_prompt_not_found(service: PromptService):
    service.repo.get.return_value = None
    with pytest.raises(NotFoundException):
        await service.get_prompt(MagicMock())


async def test_prompt_of_another_tenant_is_refused(service: PromptService):
    service.repo.get.return_value = MagicMock(tenant_id=uuid4())
    with pytest.raises(UnauthorizedException):
        await service.get_prompt(MagicMock())
    service.repo.get_parent_ids.assert_not_awaited()


async def test_prompt_is_read_on_the_terms_of_its_assistant(service: PromptService):
    prompt = await service.get_prompt(MagicMock())

    assert prompt is service.repo.get.return_value
    space = service.space_repo.get_space_by_assistant.return_value
    space.get_assistant.assert_called_once_with(ASSISTANT_ID)
    _actor(service).can_read_assistant.assert_called_once_with(
        space.get_assistant.return_value
    )


async def test_prompt_is_read_on_the_terms_of_its_app(service: PromptService):
    service.repo.get_parent_ids.return_value = ([], [APP_ID])
    _actor(service).can_read_assistant.return_value = False

    prompt = await service.get_prompt(MagicMock())

    assert prompt is service.repo.get.return_value
    space = service.space_repo.get_space_by_app.return_value
    _actor(service).can_read_app.assert_called_once_with(space.get_app.return_value)


@pytest.mark.parametrize("parents", [([ASSISTANT_ID], []), ([], [APP_ID])])
async def test_prompt_is_refused_without_access_to_its_parent(
    service: PromptService, parents
):
    """Knowing a prompt's id is not enough: the caller must be allowed to read
    the assistant or app it belongs to."""
    service.repo.get_parent_ids.return_value = parents
    _actor(service).can_read_assistant.return_value = False
    _actor(service).can_read_app.return_value = False

    with pytest.raises(UnauthorizedException) as refused:
        await service.get_prompt(MagicMock())
    assert refused.value.code == "forbidden_action"


async def test_prompt_of_no_assistant_or_app_is_refused(service: PromptService):
    service.repo.get_parent_ids.return_value = ([], [])
    with pytest.raises(UnauthorizedException):
        await service.get_prompt(MagicMock())


async def test_parent_the_caller_cannot_see_gives_no_access(service: PromptService):
    service.space_repo.get_space_by_assistant.side_effect = NotFoundException()
    with pytest.raises(UnauthorizedException):
        await service.get_prompt(MagicMock())


async def test_only_owner_can_update_description(service: PromptService):
    with pytest.raises(UnauthorizedException, match="other user"):
        await service.update_prompt_description(id=MagicMock(), description=MagicMock())
    service.repo.update_prompt_description.assert_not_awaited()


async def test_only_owner_can_delete(service: PromptService):
    with pytest.raises(UnauthorizedException, match="other user"):
        await service.delete_prompt(MagicMock())
    service.repo.delete_prompt.assert_not_awaited()


async def test_owner_without_access_to_the_parent_cannot_change_the_prompt(
    service: PromptService,
):
    """Having written a prompt does not outlast access to its assistant."""
    _written_by_the_caller(service)
    _actor(service).can_read_assistant.return_value = False

    with pytest.raises(UnauthorizedException):
        await service.update_prompt_description(id=MagicMock(), description="new")
    with pytest.raises(UnauthorizedException):
        await service.delete_prompt(MagicMock())
    service.repo.update_prompt_description.assert_not_awaited()
    service.repo.delete_prompt.assert_not_awaited()


async def test_owner_with_access_deletes_the_prompt(service: PromptService):
    _written_by_the_caller(service)
    service.repo.is_selected.return_value = False

    await service.delete_prompt(MagicMock())

    service.repo.delete_prompt.assert_awaited_once()


async def test_cant_delete_selected_prompt(service: PromptService):
    service.repo.is_selected.return_value = True
    _written_by_the_caller(service)

    with pytest.raises(BadRequestException):
        await service.delete_prompt(MagicMock())
