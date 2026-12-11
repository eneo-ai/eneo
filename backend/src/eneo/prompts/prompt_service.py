# Copyright (c) 2024 Sundsvalls Kommun


from typing import TYPE_CHECKING
from uuid import UUID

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

        ``owner_user_id`` overrides the caller's user id for the ``user_id``
        FK. Pass the owning resource's user_id when the prompt is created as
        a child of an existing entity (e.g. an assistant's or app's prompt
        being edited). Required when the caller is a service key, whose
        synthetic id has no row in ``users``.
        """
        prompt = self.factory.create_prompt(
            text=text,
            description=description,
            user_id=owner_user_id if owner_user_id is not None else self.user.id,
            tenant_id=self.user.tenant_id,
        )

        return await self.repo.add(prompt)

    async def update_prompt_description(
        self, id: UUID, description: str | None
    ) -> Prompt:
        prompt = await self.get_prompt(id)
        assert prompt.user is not None

        if prompt.user.id != self.user.id:
            raise UnauthorizedException("Prompt belongs to other user")

        result = await self.repo.update_prompt_description(
            id=id, description=description
        )
        assert result is not None
        return result

    async def delete_prompt(self, id: UUID):
        prompt = await self.get_prompt(id)
        assert prompt.user is not None

        if prompt.user.id != self.user.id:
            raise UnauthorizedException("Prompt belongs to other user")

        is_selected = await self.repo.is_selected(id)

        if is_selected:
            raise BadRequestException("You can not delete selected prompt.")

        await self.repo.delete_prompt(id)

    async def get_prompts_by_assistant(self, assistant_id: UUID):
        return await self.repo.get_prompts_by_assistant(assistant_id)

    async def get_prompts_by_app(self, app_id: UUID):
        return await self.repo.get_prompts_by_app(app_id=app_id)
