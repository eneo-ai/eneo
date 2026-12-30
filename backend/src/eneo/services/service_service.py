from typing import TYPE_CHECKING
from uuid import UUID

from eneo.authentication.principal import Principal
from eneo.files.file_home import FileHomes
from eneo.groups_legacy.group_service import GroupService
from eneo.main.exceptions import BadRequestException, UnauthorizedException
from eneo.main.models import ResourcePermission
from eneo.questions.questions_repo import QuestionRepository
from eneo.roles.permissions import Permission, validate_permissions
from eneo.services.output_parsing.pydantic_model_factory import PydanticModelFactory
from eneo.services.service import (
    CreateSpaceService,
    Service,
    ServiceCreate,
    ServiceCreatePublic,
    ServiceUpdate,
    ServiceUpdatePublic,
)
from eneo.services.service_repo import ServiceRepository
from eneo.spaces.space_service import SpaceService
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.actors import ActorManager
    from eneo.completion_models.application import CompletionModelCRUDService
    from eneo.spaces.space import Space
    from eneo.spaces.space_repo import SpaceRepository


class ServiceService:
    def __init__(
        self,
        repo: ServiceRepository,
        space_repo: "SpaceRepository",
        question_repo: QuestionRepository,
        group_service: GroupService,
        user: UserInDB,
        completion_model_crud_service: "CompletionModelCRUDService",
        space_service: SpaceService,
        actor_manager: "ActorManager",
    ) -> None:
        super().__init__()
        self.repo = repo
        self.space_repo = space_repo
        self.question_repo = question_repo
        self.group_service = group_service
        self.user = user
        self.space_service = space_service
        self.completion_model_crud_service = completion_model_crud_service
        self.actor_manager = actor_manager

    async def _validate(self, service: ServiceCreate | ServiceUpdate):
        if service.json_schema is not None:
            PydanticModelFactory(service.json_schema).validate_schema()

        if service.completion_model_id is not None:  # pyright: ignore[reportUnnecessaryComparison]  # @partial_model makes fields Optional at runtime
            await self.completion_model_crud_service.get_completion_model(
                service.completion_model_id
            )

    async def _validate_same_embedding_model(
        self, service: ServiceCreate | ServiceUpdate | Service
    ) -> None:
        if not service.groups:
            return

        embedding_model_ids: set[UUID] = set()
        if service.groups:
            groups_in_db = await self.group_service.get_groups_by_ids(
                [group.id for group in service.groups]
            )

            embedding_model_ids.update(
                [group.embedding_model_id for group in groups_in_db]
            )

        if len(embedding_model_ids) > 1:
            raise BadRequestException("All groups must have the same embedding model")

    async def validate_space_service(self, service: Service, space: "Space") -> None:
        # validate completion mode
        if not space.is_completion_model_available(service.completion_model_id):
            raise BadRequestException("Completion model is not in space.")

        # validate groups
        for group in service.groups:
            if not space.is_group_in_space(group.id):
                raise BadRequestException("Group is not in space.")

        await self._validate_same_embedding_model(service)

    @validate_permissions(Permission.SERVICES)
    async def create_service(self, service: ServiceCreatePublic):
        service_create = ServiceCreate(
            **service.model_dump(),
            **Principal.from_user(self.user).creator_columns(),
        )

        await self._validate(service_create)
        await self._validate_same_embedding_model(service_create)

        return await self.repo.add(service_create)

    async def create_space_service(self, name: str, space_id: UUID):
        space = await self.space_service.get_space(space_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_create_services():
            raise UnauthorizedException(
                "User does not have permission to create services in this space"
            )

        completion_model = space.get_default_completion_model()

        if completion_model is None:
            raise BadRequestException(
                "Can not create an service in a space without enabled completion models"
            )

        service_create = CreateSpaceService(
            name=name,
            prompt="",
            **Principal.from_user(self.user).creator_columns(),
            space_id=space_id,
            completion_model_id=completion_model.id,
        )

        service_in_db = await self.repo.add(service_create)

        # TODO: Review how we get the permissions to the presentation layer
        permissions = actor.get_app_permissions()

        return service_in_db, permissions

    async def update_service(
        self, service_update_pub: ServiceUpdatePublic, service_id: UUID
    ) -> tuple[Service | None, list[ResourcePermission]]:
        space = await self.space_repo.get_space_by_service(service_id=service_id)
        _service_in_db = space.get_service(service_id=service_id)

        actor = self.actor_manager.get_space_actor_from_space(space)
        if not actor.can_edit_services():
            raise UnauthorizedException()

        service_update = ServiceUpdate(
            **service_update_pub.model_dump(exclude_unset=True),
            id=service_id,
        )

        await self._validate(service_update)
        await self._validate_same_embedding_model(service_update)

        service_in_db = await self.repo.update(service_update)

        if service_in_db is not None:
            await self.validate_space_service(service_in_db, space=space)

        # TODO: Review how we get the permissions to the presentation layer
        permissions = actor.get_app_permissions()

        return service_in_db, permissions

    async def _get_service_and_space(
        self, service_id: UUID
    ) -> tuple[Service, "Space", list[ResourcePermission]]:
        space = await self.space_repo.get_space_by_service(service_id=service_id)
        service = space.get_service(service_id=service_id)

        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_read_services():
            raise UnauthorizedException()

        # TODO: Review how we get the permissions to the presentation layer
        permissions = actor.get_app_permissions()

        return service, space, permissions

    async def get_service(
        self, service_id: UUID
    ) -> tuple[Service, list[ResourcePermission]]:
        service, _space, permissions = await self._get_service_and_space(service_id)

        return service, permissions

    async def get_runnable_service(self, service_id: UUID) -> Service:
        service, space, _permissions = await self._get_service_and_space(service_id)

        if not space.can_use_service(service):
            raise UnauthorizedException(
                "This service cannot be run in the current space configuration."
            )

        return service

    async def get_services(
        self, name: str | None = None, *, space_id: UUID | None = None
    ) -> list[Service | None]:
        return await self.repo.get_for_creator(
            Principal.from_user(self.user), search_query=name, space_id=space_id
        )

    async def delete_service(self, service_id: UUID):
        space = await self.space_repo.get_space_by_service(service_id=service_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_delete_services():
            raise UnauthorizedException()

        await self.repo.delete(service_id)

    async def get_service_runs(self, service_id: UUID):
        space = await self.space_repo.get_space_by_service(service_id=service_id)
        service = space.get_service(service_id=service_id)

        # Reading runs is determined by if the user can read the service
        actor = self.actor_manager.get_space_actor_from_space(space)
        if not actor.can_read_services():
            raise UnauthorizedException()

        runs = await self.question_repo.get_by_service(service.id)  # pyright: ignore[reportArgumentType]  # questions_repo.get_by_service has wrong int annotation; actual column is UUID
        return service, runs

    async def move_service_to_space(self, service_id: UUID, space_id: UUID):
        source_space = await self.space_repo.get_space_by_service(service_id=service_id)
        service = source_space.get_service(service_id)

        target_space = await self.space_service.get_space(space_id)
        source_space_actor = self.actor_manager.get_space_actor_from_space(source_space)
        target_space_actor = self.actor_manager.get_space_actor_from_space(target_space)

        if not source_space_actor.can_delete_services():
            raise UnauthorizedException(
                "User does not have permission to move service from space"
            )

        if not target_space_actor.can_create_services():
            raise UnauthorizedException(
                "User does not have permission to create service in the space"
            )

        assert service.completion_model is not None
        if not target_space.is_completion_model_in_space(service.completion_model.id):
            raise BadRequestException(
                f"Space does not have completion model {service.completion_model.name} enabled"
            )

        # Lock both spaces in a stable order before the files, then look at
        # the service again: a question that attached a file meanwhile has
        # committed and is seen, and one that comes later waits for the move.
        assert source_space.id is not None
        for locked_id in sorted({source_space.id, space_id}, key=str):
            await self.space_repo.lock(locked_id)
        current_space = await self.space_repo.get_space_by_service(
            service_id=service_id
        )
        if current_space.id != source_space.id:
            raise BadRequestException(
                "Service moved concurrently; reload before retrying"
            )
        # The Files that live in the source space and that only the service's
        # questions use follow it; one that something else uses too can
        # neither follow nor stay behind, so the move is refused, and the
        # refusal says what else uses it.
        await FileHomes(self.space_repo.session).move_with_service(
            service_id,
            source_space_id=source_space.id,
            target_space_id=space_id,
            tenant_id=self.user.tenant_id,
            viewer_user_id=self.user.id,
        )
        await self.repo.add_service_to_space(service_id=service_id, space_id=space_id)
