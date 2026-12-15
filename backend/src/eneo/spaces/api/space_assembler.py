from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, TypeVar, cast
from uuid import UUID

from eneo.assistants.api.assistant_models import (
    AssistantSparse,
    AssistantType,
    MCPServerPublicDict,
)
from eneo.authentication.auth_models import ResourcePermissions
from eneo.collections.presentation.collection_models import CollectionPublic
from eneo.completion_models.presentation import CompletionModelPublic
from eneo.embedding_models.presentation.embedding_model_models import (
    EmbeddingModelPublic,
)
from eneo.group_chat.presentation.models import GroupChatSparse
from eneo.integration.presentation.assemblers.integration_knowledge_assembler import (
    IntegrationKnowledgeAssembler,
)
from eneo.integration.presentation.models import IntegrationKnowledgePublic
from eneo.main.models import PaginatedPermissions, ResourcePermission
from eneo.mcp_servers.presentation.assemblers.mcp_server_assembler import (
    MCPServerAssembler,
    sees_connection_details,
)
from eneo.roles.permissions import Permission
from eneo.security_classifications.presentation.security_classification_models import (
    SecurityClassificationPublic,
)
from eneo.services.service import Service, ServiceSparse
from eneo.spaces.api.space_models import (
    Applications,
    AppSparse,
    CreateSpaceServiceResponse,
    Knowledge,
    SpaceDashboard,
    SpaceGroupMember,
    SpaceLinkedModels,
    SpaceMember,
    SpaceModelLink,
    SpacePublic,
    SpaceRole,
    SpaceRoleValue,
    SpaceSparse,
    SpaceTranscriptionServiceLink,
    UpdateSpaceDryRunResponse,
)
from eneo.spaces.space import Space
from eneo.spaces.space_applications_projection import (
    AppApplicationsProjection,
    AssistantApplicationsProjection,
    GroupChatApplicationsProjection,
    ServiceApplicationsProjection,
    SpaceApplicationsProjection,
)
from eneo.spaces.space_service import SpaceSecurityClassificationImpactAnalysis
from eneo.transcription_models.presentation import TranscriptionModelPublic
from eneo.users.user import UserInDB
from eneo.websites.presentation.website_models import WebsitePublic

if TYPE_CHECKING:
    from eneo.actors import ActorManager, SpaceActor
    from eneo.ai_models.ai_model import AIModel
    from eneo.assistants.api.assistant_assembler import AssistantAssembler
    from eneo.assistants.assistant import Assistant
    from eneo.completion_models.domain import CompletionModel
    from eneo.completion_models.presentation import CompletionModelAssembler
    from eneo.embedding_models.domain.embedding_model import EmbeddingModel
    from eneo.governance_policy.domain.policy_resolver import EffectiveConfig
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )
    from eneo.transcription_models.domain.transcription_model import (
        TranscriptionModel,
    )
    from eneo.transcription_services.models import TranscriptionServiceConnection

_M = TypeVar("_M", bound="AIModel")


class SpaceAssembler:
    def __init__(
        self,
        user: UserInDB,
        assistant_assembler: "AssistantAssembler",
        completion_model_assembler: "CompletionModelAssembler",
        actor_manager: "ActorManager",
    ):
        super().__init__()
        self.user = user
        self.assistant_assembler = assistant_assembler
        self.completion_model_assembler = completion_model_assembler
        self.actor_manager = actor_manager

    @staticmethod
    def _required_datetime(value: datetime | None) -> datetime:
        assert value is not None
        return value

    @staticmethod
    def _assistant_user_id(assistant: "Assistant") -> UUID:
        assert assistant.user is not None
        return assistant.user.id

    @staticmethod
    def _applications_projection_from_space(
        space: Space,
    ) -> SpaceApplicationsProjection:
        from eneo.actors.actors.space_actor import SpaceAccessFacts

        return SpaceApplicationsProjection(
            access=SpaceAccessFacts.from_space(space),
            assistants=tuple(
                AssistantApplicationsProjection(
                    id=assistant.id,
                    created_at=SpaceAssembler._required_datetime(assistant.created_at),
                    updated_at=SpaceAssembler._required_datetime(assistant.updated_at),
                    name=assistant.name,
                    completion_model_kwargs=assistant.completion_model_kwargs,
                    logging_enabled=assistant.logging_enabled,
                    user_id=SpaceAssembler._assistant_user_id(assistant),
                    published=assistant.published,
                    description=assistant.description,
                    metadata_json=assistant.metadata_json,
                    icon_id=assistant.icon_id,
                    completion_model_id=(
                        assistant.completion_model.id
                        if assistant.completion_model is not None
                        else None
                    ),
                    insight_enabled=assistant.insight_enabled,
                    specialist_ids=tuple(
                        specialist.id for specialist in assistant.specialists
                    ),
                )
                for assistant in space.assistants
            ),
            group_chats=tuple(
                GroupChatApplicationsProjection(
                    id=group_chat.id,
                    created_at=SpaceAssembler._required_datetime(group_chat.created_at),
                    updated_at=SpaceAssembler._required_datetime(group_chat.updated_at),
                    name=group_chat.name,
                    user_id=group_chat.user_id,
                    published=group_chat.published,
                    metadata_json=group_chat.metadata_json,
                    icon_id=group_chat.icon_id,
                    insight_enabled=group_chat.insight_enabled,
                )
                for group_chat in space.group_chats
            ),
            apps=tuple(
                AppApplicationsProjection(
                    id=app.id,
                    created_at=SpaceAssembler._required_datetime(app.created_at),
                    updated_at=SpaceAssembler._required_datetime(app.updated_at),
                    name=app.name,
                    description=app.description,
                    published=app.published,
                    user_id=app.user_id,
                    icon_id=app.icon_id,
                )
                for app in space.apps
                if app.id is not None
            ),
            services=tuple(
                ServiceApplicationsProjection(
                    id=service.id,
                    created_at=SpaceAssembler._required_datetime(service.created_at),
                    updated_at=SpaceAssembler._required_datetime(service.updated_at),
                    name=service.name,
                    prompt=service.prompt,
                    completion_model_kwargs=service.completion_model_kwargs,
                    user_id=service.user_id,
                )
                for service in space.services
            ),
        )

    def from_applications_projection(
        self, projection: SpaceApplicationsProjection
    ) -> Applications:
        applications = self._get_applications_model(projection)
        self._apply_api_key_applications_caps(applications)
        return applications

    def _set_permissions_on_resources(self, space: Space) -> None:
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        for collection in space.collections:
            collection.permissions = actor.get_collection_permissions()

        for website in space.websites:
            website.permissions = actor.get_website_permissions()

        integration_permissions = actor.get_integrations_permissions()
        for knowledge in space.integration_knowledge_list:
            knowledge.permissions = self._integration_item_permissions(
                knowledge, space.id, integration_permissions
            )

    def integration_item_permissions(
        self, knowledge: "IntegrationKnowledge", *, space_id: UUID, actor: "SpaceActor"
    ) -> list[ResourcePermission]:
        """What the caller may do with one item seen from ``space_id``, within
        the API key's knowledge permission."""
        permissions = self._integration_item_permissions(
            knowledge, space_id, actor.get_integrations_permissions()
        )
        rp = self._get_api_key_resource_permissions()
        if rp is None:
            return permissions
        return self._cap_permissions(permissions, rp.knowledge.value)

    def _integration_item_permissions(
        self,
        knowledge: "IntegrationKnowledge",
        space_id: UUID | None,
        permissions: list[ResourcePermission],
    ) -> list[ResourcePermission]:
        # The integration service renames, syncs and deletes an item only from
        # the space that owns it, and what the organization's SharePoint app
        # imported only for an admin.
        if knowledge.space_id == space_id and (
            knowledge.user_integration.auth_type != "tenant_app"
            or Permission.ADMIN in self.user.permissions
        ):
            return permissions
        return [
            permission
            for permission in permissions
            if permission not in (ResourcePermission.EDIT, ResourcePermission.DELETE)
        ]

    def _get_api_key_resource_permissions(self) -> ResourcePermissions | None:
        """Return the effective fine-grained resource permissions from the API key, if any."""
        key = getattr(self.user, "active_api_key", None)
        if key is None:
            return None
        rp = key.resource_permissions
        if rp is None:
            return None
        if isinstance(rp, dict):
            return ResourcePermissions.model_validate(rp)
        return rp

    @staticmethod
    def _cap_permissions(
        permissions: list[ResourcePermission],
        level: str,
    ) -> list[ResourcePermission]:
        """Filter a permissions list down to what the API key level allows.

        Mapping from resource_permissions level to allowed actions:
          none  → nothing
          read  → READ, INSIGHT_VIEW
          write → READ, CREATE, EDIT, DELETE, PUBLISH, INSIGHT_VIEW
          admin → everything (no filtering)
        """
        if level == "admin":
            return permissions
        if level == "none":
            return []

        if level == "read":
            allowed = {ResourcePermission.READ, ResourcePermission.INSIGHT_VIEW}
        else:  # write
            allowed = {
                ResourcePermission.READ,
                ResourcePermission.CREATE,
                ResourcePermission.EDIT,
                ResourcePermission.DELETE,
                ResourcePermission.PUBLISH,
                ResourcePermission.INSIGHT_VIEW,
            }
        return [p for p in permissions if p in allowed]

    def _apply_api_key_resource_caps(
        self, applications: "Applications", knowledge: "Knowledge"
    ) -> None:
        """Intersect reported permissions with API key resource_permissions.

        Mutates the PaginatedPermissions objects in-place so the response
        only advertises actions the caller can actually perform.
        """
        rp = self._get_api_key_resource_permissions()
        if rp is None:
            return

        cap = self._cap_permissions

        self._apply_api_key_applications_caps(applications)

        knowledge.groups.permissions = cap(
            knowledge.groups.permissions, rp.knowledge.value
        )
        knowledge.websites.permissions = cap(
            knowledge.websites.permissions, rp.knowledge.value
        )
        knowledge.integration_knowledge_list.permissions = cap(
            knowledge.integration_knowledge_list.permissions, rp.knowledge.value
        )

        for collection in knowledge.groups.items:
            if hasattr(collection, "permissions"):
                collection.permissions = cap(collection.permissions, rp.knowledge.value)
        for website in knowledge.websites.items:
            if hasattr(website, "permissions"):
                website.permissions = cap(website.permissions, rp.knowledge.value)
        for item in knowledge.integration_knowledge_list.items:
            item.permissions = cap(item.permissions, rp.knowledge.value)

    def _apply_api_key_applications_caps(self, applications: Applications) -> None:
        rp = self._get_api_key_resource_permissions()
        if rp is None:
            return
        cap = self._cap_permissions
        applications.assistants.permissions = cap(
            applications.assistants.permissions, rp.assistants.value
        )
        applications.group_chats.permissions = cap(
            applications.group_chats.permissions, rp.assistants.value
        )
        applications.apps.permissions = cap(
            applications.apps.permissions, rp.apps.value
        )
        applications.services.permissions = cap(
            applications.services.permissions, rp.apps.value
        )
        for assistant in applications.assistants.items:
            assistant.permissions = cap(assistant.permissions, rp.assistants.value)
        for group_chat in applications.group_chats.items:
            group_chat.permissions = cap(group_chat.permissions, rp.assistants.value)
        for app in applications.apps.items:
            app.permissions = cap(app.permissions, rp.apps.value)
        for service in applications.services.items:
            service.permissions = cap(service.permissions, rp.apps.value)

    def _cap_space_permissions(
        self, permissions: list[ResourcePermission]
    ) -> list[ResourcePermission]:
        """Cap space-level permissions using the API key's spaces resource permission."""
        rp = self._get_api_key_resource_permissions()
        if rp is None:
            return permissions
        return self._cap_permissions(permissions, rp.spaces.value)

    def _get_assistant_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        return self._get_assistant_permissions_from_actor(actor)

    @staticmethod
    def _get_assistant_permissions_from_actor(
        actor: "SpaceActor",
    ) -> list[ResourcePermission]:
        permissions: list[ResourcePermission] = []

        if actor.can_read_assistants():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_assistants():
            permissions.append(ResourcePermission.CREATE)
        if actor.can_publish_assistants():
            permissions.append(ResourcePermission.PUBLISH)

        return permissions

    def _get_group_chat_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        return self._get_group_chat_permissions_from_actor(actor)

    @staticmethod
    def _get_group_chat_permissions_from_actor(
        actor: "SpaceActor",
    ) -> list[ResourcePermission]:
        permissions: list[ResourcePermission] = []
        if actor.can_read_group_chats():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_group_chats():
            permissions.append(ResourcePermission.CREATE)
        if actor.can_publish_group_chats():
            permissions.append(ResourcePermission.PUBLISH)

        return permissions

    def _get_app_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        return self._get_app_permissions_from_actor(actor)

    @staticmethod
    def _get_app_permissions_from_actor(
        actor: "SpaceActor",
    ) -> list[ResourcePermission]:
        permissions: list[ResourcePermission] = []

        if actor.can_read_apps():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_apps():
            permissions.append(ResourcePermission.CREATE)
        if actor.can_publish_apps():
            permissions.append(ResourcePermission.PUBLISH)

        return permissions

    def _get_service_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        return self._get_service_permissions_from_actor(actor)

    @staticmethod
    def _get_service_permissions_from_actor(
        actor: "SpaceActor",
    ) -> list[ResourcePermission]:
        permissions: list[ResourcePermission] = []

        if actor.can_read_services():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_services():
            permissions.append(ResourcePermission.CREATE)

        return permissions

    def _get_skill_permissions(self, space: Space) -> list[ResourcePermission]:
        if getattr(self.user, "active_api_key", None) is not None:
            return []

        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_skills():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_skills():
            permissions.append(ResourcePermission.CREATE)
        if actor.can_edit_skills():
            permissions.append(ResourcePermission.EDIT)
        if actor.can_delete_skills():
            permissions.append(ResourcePermission.DELETE)

        return permissions

    def _get_collection_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_collections():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_collections():
            permissions.append(ResourcePermission.CREATE)

        return permissions

    def _get_website_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_websites():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_websites():
            permissions.append(ResourcePermission.CREATE)

        return permissions

    def _get_integration_knowledge_permissions(
        self, space: Space
    ) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_integrations():
            permissions.append(ResourcePermission.READ)
        if actor.can_create_integrations():
            permissions.append(ResourcePermission.CREATE)
        if actor.can_delete_integrations():
            permissions.append(ResourcePermission.DELETE)

        return permissions

    def _get_default_assistant_permissions(
        self, space: Space
    ) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_default_assistant():
            permissions.append(ResourcePermission.READ)

        if actor.can_edit_default_assistant():
            permissions.append(ResourcePermission.EDIT)

        return permissions

    def _get_member_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_members():
            permissions.append(ResourcePermission.READ)

        if actor.can_edit_space():
            permissions.extend(
                [
                    ResourcePermission.ADD,
                    ResourcePermission.EDIT,
                    ResourcePermission.REMOVE,
                ]
            )

        return permissions

    def _get_group_member_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_group_members():
            permissions.append(ResourcePermission.READ)

        if actor.can_add_group_members():
            permissions.append(ResourcePermission.ADD)

        if actor.can_edit_group_members():
            permissions.append(ResourcePermission.EDIT)

        if actor.can_delete_group_members():
            permissions.append(ResourcePermission.REMOVE)

        return permissions

    def _get_space_permissions(self, space: Space) -> list[ResourcePermission]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        permissions: list[ResourcePermission] = []

        if actor.can_read_space():
            permissions.append(ResourcePermission.READ)

        if actor.can_edit_space():
            permissions.append(ResourcePermission.EDIT)

        if actor.can_delete_space():
            permissions.append(ResourcePermission.DELETE)

        return permissions

    def _sort_members(self, space: Space) -> list[SpaceMember]:
        if not space.members:
            return []

        current_user = space.members.get(self.user.id)
        if current_user is None:
            return list(space.members.values())

        return [current_user] + [
            member for member in space.members.values() if member.id != self.user.id
        ]

    def _get_assistant_model(
        self,
        assistant: AssistantApplicationsProjection,
        permissions: list[ResourcePermission],
        consultable_assistant_ids: frozenset[UUID],
        configuration_ids: frozenset[UUID] | None,
    ) -> AssistantSparse:
        return AssistantSparse(
            created_at=assistant.created_at,
            updated_at=assistant.updated_at,
            id=assistant.id,
            name=assistant.name,
            completion_model_kwargs=assistant.completion_model_kwargs,
            logging_enabled=assistant.logging_enabled,
            user_id=assistant.user_id,
            published=assistant.published,
            permissions=permissions,
            description=assistant.description,
            type=AssistantType.ASSISTANT,
            metadata_json=assistant.metadata_json,
            icon_id=assistant.icon_id,
            completion_model_id=assistant.completion_model_id,
            specialist_ids=[
                specialist_id
                for specialist_id in assistant.specialist_ids
                if specialist_id in consultable_assistant_ids
            ],
            configured_specialist_ids=(
                [
                    specialist_id
                    for specialist_id in assistant.specialist_ids
                    if specialist_id in configuration_ids
                ]
                if configuration_ids is not None
                else None
            ),
        )

    def _get_group_chat_model(
        self,
        group_chat: GroupChatApplicationsProjection,
        permissions: list[ResourcePermission],
    ) -> GroupChatSparse:
        return GroupChatSparse(
            created_at=group_chat.created_at,
            updated_at=group_chat.updated_at,
            name=group_chat.name,
            id=group_chat.id,
            user_id=group_chat.user_id,
            published=group_chat.published,
            permissions=permissions,
            type="group-chat",
            metadata_json=group_chat.metadata_json,
            icon_id=group_chat.icon_id,
        )

    def _get_app_model(
        self,
        app: AppApplicationsProjection,
        permissions: list[ResourcePermission],
    ) -> AppSparse:
        return AppSparse(
            created_at=app.created_at,
            updated_at=app.updated_at,
            id=app.id,
            name=app.name,
            description=app.description,
            published=app.published,
            user_id=app.user_id,
            permissions=permissions,
            icon_id=app.icon_id,
        )

    def _get_applications_model(
        self,
        projection: SpaceApplicationsProjection,
        only_published: bool = False,
    ) -> Applications:
        actor = self.actor_manager.get_space_actor(projection.access)
        listed_assistants = [
            assistant
            for assistant in projection.assistants
            if actor.can_read_assistant(assistant=assistant)
            and (not only_published or assistant.published)
        ]
        consultable_assistant_ids = frozenset(
            assistant.id
            for assistant in listed_assistants
            if actor.can_consult_specialist(assistant)
        )
        # Editing uses the same session and permission boundary as draft tests.
        # Neither list may reveal a link to an assistant omitted from this response.
        configuration_ids = (
            frozenset(assistant.id for assistant in listed_assistants)
            if not only_published and actor.can_test_draft_specialists()
            else None
        )
        return Applications(
            assistants=PaginatedPermissions[AssistantSparse](
                items=[
                    self._get_assistant_model(
                        assistant,
                        actor.get_assistant_permissions(assistant),
                        consultable_assistant_ids,
                        configuration_ids,
                    )
                    for assistant in listed_assistants
                ],
                permissions=self._get_assistant_permissions_from_actor(actor),
            ),
            group_chats=PaginatedPermissions[GroupChatSparse](
                items=[
                    self._get_group_chat_model(
                        group_chat,
                        actor.get_group_chat_permissions(group_chat),
                    )
                    for group_chat in projection.group_chats
                    if actor.can_read_group_chat(group_chat=group_chat)
                    and (not only_published or group_chat.published)
                ],
                permissions=self._get_group_chat_permissions_from_actor(actor),
            ),
            apps=PaginatedPermissions[AppSparse](
                items=[
                    self._get_app_model(app, actor.get_app_permissions())
                    for app in projection.apps
                    if actor.can_read_app(app=app)
                    and (not only_published or app.published)
                ],
                permissions=self._get_app_permissions_from_actor(actor),
            ),
            services=PaginatedPermissions[ServiceSparse](
                items=[
                    self._get_service_model(
                        service,
                        actor.get_service_permissions(),
                    )
                    for service in projection.services
                    if actor.can_read_services()
                ]
                if not only_published
                else [],
                permissions=self._get_service_permissions_from_actor(actor),
            ),
        )

    def _get_service_model(
        self,
        service: ServiceApplicationsProjection,
        permissions: list[ResourcePermission],
    ) -> ServiceSparse:
        return ServiceSparse(
            created_at=service.created_at,
            updated_at=service.updated_at,
            id=service.id,
            name=service.name,
            prompt=service.prompt,
            completion_model_kwargs=service.completion_model_kwargs,
            user_id=service.user_id,
            permissions=permissions,
        )

    def _get_knowledge_model(self, space: Space) -> Knowledge:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        return Knowledge(
            groups=PaginatedPermissions[CollectionPublic](
                items=(
                    [
                        CollectionPublic.from_domain(collection)
                        for collection in space.collections
                    ]
                    if actor.can_read_collections()
                    else []
                ),
                permissions=self._get_collection_permissions(space),
            ),
            websites=PaginatedPermissions[WebsitePublic](
                items=[
                    WebsitePublic.from_domain(website)
                    for website in space.websites
                    if actor.can_read_websites()
                ],
                permissions=self._get_website_permissions(space),
            ),
            integration_knowledge_list=PaginatedPermissions[IntegrationKnowledgePublic](
                items=IntegrationKnowledgeAssembler.to_knowledge_model_list(
                    items=space.integration_knowledge_list
                ),
                permissions=self._get_integration_knowledge_permissions(space),
            ),
        )

    def _embedding_models_public(
        self, models: Sequence["EmbeddingModel"]
    ) -> list[EmbeddingModelPublic]:
        return [
            EmbeddingModelPublic.from_domain(model)
            for model in models
            if model.is_org_enabled
        ]

    def _completion_models_public(
        self, models: Sequence["CompletionModel"]
    ) -> list[CompletionModelPublic]:
        return [
            self.completion_model_assembler.from_completion_model_to_model(
                completion_model=model,
                show_pricing=self.user.can_view_model_pricing,
            )
            for model in models
            if self._completion_model_available(model)
        ]

    @staticmethod
    def _completion_model_available(model: "CompletionModel") -> bool:
        return (
            model.is_org_enabled
            and model.migrated_to_model_id is None
            and model.deleted_at is None
        )

    @staticmethod
    def _links(
        space: Space, models: Sequence[_M], available: Callable[[_M], bool]
    ) -> list[SpaceModelLink]:
        return [
            SpaceModelLink(
                id=model.id,
                name=model.name,
                nickname=model.nickname,
                meets_security_classification=(
                    space.allows_security_classification(model)
                ),
                available=available(model),
            )
            for model in models
        ]

    @staticmethod
    def _service_links(
        space: Space, connections: Sequence["TranscriptionServiceConnection"]
    ) -> list[SpaceTranscriptionServiceLink]:
        return [
            SpaceTranscriptionServiceLink(
                id=connection.id,
                name=connection.name,
                meets_security_classification=space.allows_security_classification(
                    connection
                ),
                available=connection.can_access,
                is_default=connection.is_default,
            )
            for connection in connections
        ]

    def _transcription_models_public(
        self, models: Sequence["TranscriptionModel"]
    ) -> list[TranscriptionModelPublic]:
        return [
            TranscriptionModelPublic.from_domain(model)
            for model in models
            if model.is_org_enabled
        ]

    def _get_security_classification_model(
        self, space: Space
    ) -> SecurityClassificationPublic | None:
        return (
            SecurityClassificationPublic.from_domain(space.security_classification)
            if space.security_classification
            else None
        )

    def from_space_to_model(
        self,
        space: Space,
        default_assistant_effective_config: "EffectiveConfig | None" = None,
    ) -> SpacePublic:
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        self._set_permissions_on_resources(space)
        applications = self._get_applications_model(
            self._applications_projection_from_space(space)
        )
        knowledge = self._get_knowledge_model(space)
        self._apply_api_key_resource_caps(applications, knowledge)
        members = PaginatedPermissions[SpaceMember](
            items=self._sort_members(space),
            permissions=self._cap_space_permissions(
                self._get_member_permissions(space)
            ),
        )
        group_members = PaginatedPermissions[SpaceGroupMember](
            items=list(space.group_members.values()),
            permissions=self._cap_space_permissions(
                self._get_group_member_permissions(space)
            ),
        )
        embedding_models = self._embedding_models_public(space.embedding_models)
        completion_models = self._completion_models_public(space.completion_models)
        transcription_models = self._transcription_models_public(
            space.transcription_models
        )
        # Every link, marked, so an edit of the model lists can resubmit
        # the ones the usable lists hide.
        linked_models = SpaceLinkedModels(
            completion_models=self._links(
                space,
                space.linked_completion_models,
                self._completion_model_available,
            ),
            embedding_models=self._links(
                space,
                space.linked_embedding_models,
                lambda model: model.is_org_enabled,
            ),
            transcription_models=self._links(
                space,
                space.linked_transcription_models,
                lambda model: model.is_org_enabled,
            ),
        )

        default_assistant = None
        if space.default_assistant is not None:
            space_default_assistant = space.default_assistant
            da_permissions = self._get_default_assistant_permissions(space)
            rp = self._get_api_key_resource_permissions()
            if rp is not None:
                da_permissions = self._cap_permissions(
                    da_permissions, rp.assistants.value
                )
            default_assistant = (
                self.assistant_assembler.from_assistant_to_default_assistant_model(
                    space_default_assistant,
                    permissions=da_permissions,
                    effective_config=default_assistant_effective_config,
                )
            )
        available_roles = [
            SpaceRole(value=cast("SpaceRoleValue", role))
            for role in cast(list[object], actor.get_available_roles())
        ]
        security_classification = None
        if self.user.tenant.security_enabled:
            security_classification = self._get_security_classification_model(space)

        mcp_servers: list[MCPServerPublicDict] = [
            cast(
                MCPServerPublicDict,
                MCPServerAssembler.to_dict_with_tools(
                    server, with_address=sees_connection_details(self.user)
                ),
            )
            for server in space.mcp_servers
        ]

        assert space.id is not None
        return SpacePublic(
            created_at=space.created_at,
            updated_at=space.updated_at,
            id=space.id,
            name=space.name,
            description=space.description,
            embedding_models=embedding_models,
            completion_models=completion_models,
            transcription_models=transcription_models,
            linked_models=linked_models,
            transcription_services=self._service_links(
                space, space.linked_transcription_services
            ),
            mcp_servers=mcp_servers,
            enabled_capabilities=space.enabled_capabilities,
            available_capabilities=space.available_capabilities,
            default_assistant=default_assistant,
            applications=applications,
            knowledge=knowledge,
            members=members,
            group_members=group_members,
            skill_permissions=self._get_skill_permissions(space),
            personal=space.is_personal(),
            organization=space.is_organization(),
            organization_space_id=(
                space.id if space.is_organization() else space.tenant_space_id
            ),
            permissions=self._cap_space_permissions(self._get_space_permissions(space)),
            available_roles=available_roles,
            security_classification=security_classification,
            data_retention_days=space.data_retention_days,
            icon_id=space.icon_id,
        )

    def from_space_to_sparse_model(
        self, space: Space, include_applications: bool
    ) -> SpaceSparse:
        assert space.id is not None
        space_sparse = SpaceSparse(
            created_at=space.created_at,
            updated_at=space.updated_at,
            id=space.id,
            name=space.name,
            description=space.description,
            personal=space.is_personal(),
            organization=space.is_organization(),
            permissions=self._get_space_permissions(space),
            data_retention_days=space.data_retention_days,
            icon_id=space.icon_id,
        )

        if include_applications:
            self._set_permissions_on_resources(space)
            default_assistant = None
            if space.default_assistant is not None:
                space_default_assistant = space.default_assistant
                default_assistant = (
                    self.assistant_assembler.from_assistant_to_default_assistant_model(
                        space_default_assistant,
                        permissions=self._get_default_assistant_permissions(space),
                    )
                )
            applications = self._get_applications_model(
                self._applications_projection_from_space(space),
                only_published=True,
            )
            space_sparse.applications = applications
            space_sparse.default_assistant = default_assistant

        return space_sparse

    def from_space_to_dashboard_model(
        self, space: Space, only_published: bool
    ) -> SpaceDashboard:
        self._set_permissions_on_resources(space)
        applications = self._get_applications_model(
            self._applications_projection_from_space(space),
            only_published=only_published,
        )

        default_assistant = None
        if space.default_assistant is not None:
            space_default_assistant = space.default_assistant
            default_assistant = (
                self.assistant_assembler.from_assistant_to_default_assistant_model(
                    space_default_assistant,
                    permissions=self._get_default_assistant_permissions(space),
                )
            )

        assert space.id is not None
        return SpaceDashboard(
            created_at=space.created_at,
            updated_at=space.updated_at,
            id=space.id,
            name=space.name,
            description=space.description,
            personal=space.is_personal(),
            organization=space.is_organization(),
            permissions=self._get_space_permissions(space),
            applications=applications,
            default_assistant=default_assistant,
            data_retention_days=space.data_retention_days,
            icon_id=space.icon_id,
        )

    @staticmethod
    def from_service_to_model(
        service: Service, permissions: list[ResourcePermission] | None = None
    ) -> CreateSpaceServiceResponse:
        permissions = permissions or []

        # TODO: Look into how we surface permissions to the presentation layer
        return CreateSpaceServiceResponse(
            **service.model_dump(exclude={"permissions"}), permissions=permissions
        )

    def from_security_classification_impact_analysis_to_model(
        self, result: SpaceSecurityClassificationImpactAnalysis
    ) -> UpdateSpaceDryRunResponse:
        space = self.from_space_to_model(result.space)

        from eneo.mcp_servers.presentation.assemblers.mcp_server_assembler import (
            MCPServerAssembler,
        )

        applications = space.applications
        if applications is None:
            applications = Applications(
                assistants=PaginatedPermissions[AssistantSparse](items=[]),
                group_chats=PaginatedPermissions[GroupChatSparse](items=[]),
                apps=PaginatedPermissions[AppSparse](items=[]),
                services=PaginatedPermissions[ServiceSparse](items=[]),
            )

        return UpdateSpaceDryRunResponse(
            capabilities=result.affected_capabilities,
            assistants=[
                item
                for item in applications.assistants.items
                if item.id in result.affected_assistant_ids
            ],
            group_chats=[
                item
                for item in applications.group_chats.items
                if item.id in result.affected_group_chat_ids
            ],
            apps=[
                item
                for item in applications.apps.items
                if item.id in result.affected_app_ids
            ],
            services=[
                item
                for item in applications.services.items
                if item.id in result.affected_service_ids
            ],
            completion_models=[
                self.completion_model_assembler.from_completion_model_to_model(
                    cm, show_pricing=self.user.can_view_model_pricing
                )
                for cm in result.affected_completion_models
            ],
            embedding_models=[
                EmbeddingModelPublic.from_domain(em)
                for em in result.affected_embedding_models
            ],
            transcription_models=[
                TranscriptionModelPublic.from_domain(tm)
                for tm in result.affected_transcription_models
            ],
            transcription_services=self._service_links(
                result.space, result.affected_transcription_services
            ),
            mcp_servers=[
                cast(
                    MCPServerPublicDict,
                    MCPServerAssembler.to_dict_with_tools(
                        s, with_address=sees_connection_details(self.user)
                    ),
                )
                for s in result.affected_mcp_servers
            ],
        )
