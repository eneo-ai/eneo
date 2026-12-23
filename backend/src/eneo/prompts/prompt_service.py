# Copyright (c) 2024 Sundsvalls Kommun


from typing import TYPE_CHECKING
from uuid import UUID

from eneo.authentication.principal import Principal
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.prompts.prompt import Prompt
from eneo.prompts.prompt_factory import PromptFactory
from eneo.prompts.prompt_repo import PromptRepository
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.actors import ActorManager
    from eneo.spaces.space_repo import SpaceRepository


def wrote_prompt(user: UserInDB, prompt: Prompt) -> bool:
    """Whether this principal wrote the prompt. Only its writer may change or
    remove it; a prompt with no writer left belongs to nobody."""
    principal = Principal.from_user(user)
    if principal.is_service_key:
        return prompt.created_by_service_id == principal.principal_service_id
    return prompt.user_id is not None and prompt.user_id == principal.principal_user_id


class PromptService:
    def __init__(
        self,
        user: UserInDB,
        repo: PromptRepository,
        factory: PromptFactory,
        space_repo: "SpaceRepository",
        actor_manager: "ActorManager",
    ) -> None:
        super().__init__()
        self.user = user
        self.repo = repo
        self.factory = factory
        self.space_repo = space_repo
        self.actor_manager = actor_manager

    async def get_prompt(self, id: UUID) -> Prompt:
        """A prompt of an assistant or an app the caller may read.

        A prompt is a version of the instructions of its assistant or app, so
        whoever can no longer read those cannot read it either, whoever wrote
        it. A prompt that belongs to neither is read by no one.
        """
        prompt = await self.repo.get(id)

        if prompt is None:
            raise NotFoundException()

        if prompt.tenant_id != self.user.tenant_id:
            raise UnauthorizedException()

        if not await self._may_read_a_parent(id):
            raise UnauthorizedException(
                "You do not have permission to read this prompt.",
                code="forbidden_action",
                context={
                    "resource_type": "prompt",
                    "action": "read",
                    "auth_layer": "domain_policy",
                },
            )

        return prompt

    async def _may_read_a_parent(self, prompt_id: UUID) -> bool:
        assistant_ids, app_ids = await self.repo.get_parent_ids(prompt_id)

        for assistant_id in assistant_ids:
            try:
                space = await self.space_repo.get_space_by_assistant(
                    assistant_id=assistant_id
                )
                assistant = space.get_assistant(assistant_id)
            except NotFoundException:
                continue
            actor = self.actor_manager.get_space_actor_from_space(space=space)
            if actor.can_read_assistant(assistant):
                return True

        for app_id in app_ids:
            try:
                space = await self.space_repo.get_space_by_app(app_id=app_id)
                app = space.get_app(app_id)
            except NotFoundException:
                continue
            actor = self.actor_manager.get_space_actor_from_space(space=space)
            if actor.can_read_app(app):
                return True

        return False

    async def create_prompt(
        self,
        text: str,
        description: str | None = None,
        owner_user_id: UUID | None = None,
    ):
        """Create a prompt.

        The prompt records who wrote it: the caller, a person or the service
        principal behind a service key. ``owner_user_id`` names a person
        instead: pass the owning resource's creator when the prompt is written
        as a child of an existing entity (an app's prompt being edited), so
        that person keeps the right to edit it.
        """
        creator = (
            Principal.from_user(self.user).creator_columns()
            if owner_user_id is None
            else {"user_id": owner_user_id, "created_by_service_id": None}
        )
        prompt = self.factory.create_prompt(
            text=text,
            description=description,
            user_id=creator["user_id"],
            created_by_service_id=creator["created_by_service_id"],
            tenant_id=self.user.tenant_id,
        )

        return await self.repo.add(prompt)

    async def update_prompt_description(
        self, id: UUID, description: str | None
    ) -> Prompt:
        prompt = await self.get_prompt(id)

        if not wrote_prompt(self.user, prompt):
            raise UnauthorizedException("Prompt belongs to other user")

        result = await self.repo.update_prompt_description(
            id=id, description=description
        )
        assert result is not None
        return result

    async def delete_prompt(self, id: UUID):
        prompt = await self.get_prompt(id)

        if not wrote_prompt(self.user, prompt):
            raise UnauthorizedException("Prompt belongs to other user")

        is_selected = await self.repo.is_selected(id)

        if is_selected:
            raise BadRequestException("You can not delete selected prompt.")

        await self.repo.delete_prompt(id)

    async def get_prompts_by_assistant(self, assistant_id: UUID):
        return await self.repo.get_prompts_by_assistant(assistant_id)

    async def get_prompts_by_app(self, app_id: UUID):
        return await self.repo.get_prompts_by_app(app_id=app_id)
