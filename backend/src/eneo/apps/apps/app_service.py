from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Optional, Union
from uuid import UUID

from eneo.ai_models.completion_models.completion_model import (
    CompletionModelResponse,
    ModelKwargs,
)
from eneo.apps.apps.api.app_models import InputField, InputFieldType
from eneo.apps.apps.app import App, AppContextValidationInput, is_audio, takes_audio
from eneo.apps.apps.app_factory import AppFactory
from eneo.apps.apps.app_repo import AppRepository
from eneo.authentication.api_key_scope_revoker import ApiKeyScopeRevoker
from eneo.authentication.auth_models import ApiKeyScopeType, ApiKeyStateReasonCode
from eneo.files.attachment_budget import assert_prompt_and_files_fit_context
from eneo.files.file_models import File
from eneo.files.file_service import FileService, require_requested_files
from eneo.files.transcriber import Transcriber
from eneo.icons.icon_repo import IconRepository
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    SecurityClassificationMismatchException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.main.models import (
    NOT_PROVIDED,
    ModelId,
    NotProvided,
    ResourcePermission,
    is_provided,
)
from eneo.prompts.prompt_service import PromptService
from eneo.skills.domain.skill import (
    AppPinAdvanceIncompatibleReason,
    ResolvedSkillBinding,
    SkillAttachmentLimitError,
    SkillBindingReference,
    SkillBindingRevisionConflictError,
    SkillComposition,
    SkillExecutionReference,
    SkillRuntimePolicy,
    compose_skill_instructions,
    validate_skill_binding_group,
)
from eneo.spaces.api.space_models import WizardType
from eneo.spaces.space import Space
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.actors import ActorManager, SpaceActor
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModelResponse,
    )
    from eneo.completion_models.application import CompletionModelCRUDService
    from eneo.completion_models.domain.completion_model import CompletionModel
    from eneo.completion_models.infrastructure.completion_service import (
        CompletionService,
    )
    from eneo.prompts.prompt import Prompt
    from eneo.skills.application.skill_service import SkillService
    from eneo.spaces.api.space_models import TemplateCreate
    from eneo.spaces.space_repo import SpaceRepository
    from eneo.templates.app_template.app_template_service import AppTemplateService
    from eneo.transcription_models.application.transcription_model_crud_service import (
        TranscriptionModelCRUDService,
    )


@dataclass(frozen=True)
class AppExecutionResult:
    response: CompletionModelResponse
    skill_provenance: tuple[SkillExecutionReference, ...]


@dataclass(frozen=True)
class AppExecutionPlan:
    app: App
    skill_provenance: tuple[SkillExecutionReference, ...]


@dataclass(frozen=True)
class AppUpdate:
    app: App
    # The app as this update found it, so that a change someone else made in the
    # meantime is not taken for a part of it.
    previous: App
    permissions: list[ResourcePermission]
    # The Skills it found, or None when it left them alone.
    previous_skills: Sequence[ResolvedSkillBinding] | None = None


class AppService:
    def __init__(
        self,
        user: UserInDB,
        repo: AppRepository,
        space_repo: "SpaceRepository",
        factory: AppFactory,
        completion_model_crud_service: "CompletionModelCRUDService",
        file_service: FileService,
        prompt_service: PromptService,
        transcriber: Transcriber,
        app_template_service: "AppTemplateService",
        actor_manager: "ActorManager",
        transcription_model_crud_service: "TranscriptionModelCRUDService",
        completion_service: "CompletionService",
        icon_repo: IconRepository,
        skill_service: "SkillService",
        api_key_scope_revoker: ApiKeyScopeRevoker | None = None,
    ):
        super().__init__()
        self.user = user
        self.repo = repo
        self.space_repo = space_repo
        self.factory = factory
        self.completion_model_crud_service = completion_model_crud_service
        self.file_service = file_service
        self.prompt_service = prompt_service
        self.transcriber = transcriber
        self.app_template_service = app_template_service
        self.actor_manager = actor_manager
        self.transcription_model_crud_service = transcription_model_crud_service
        self.completion_service = completion_service
        self.icon_repo = icon_repo
        self.skill_service = skill_service
        self.api_key_scope_revoker = api_key_scope_revoker
        self._logger = get_logger(__name__)

    async def _compose_app_prompt(
        self,
        app: App,
        *,
        skill_provenance: tuple[SkillExecutionReference, ...] | None = None,
    ) -> SkillComposition:
        base_instructions = app.get_prompt_text()
        if skill_provenance is not None:
            return await self.skill_service.compose_for_execution_snapshot(
                tenant_id=app.tenant_id,
                space_id=app.space_id,
                provenance=skill_provenance,
                base_instructions=base_instructions,
            )
        if app.id is None:
            return compose_skill_instructions(
                base_instructions=base_instructions, bindings=[]
            )
        return await self.skill_service.compose_for_app(
            app_id=app.id,
            base_instructions=base_instructions,
        )

    async def _lock_app(self, app_id: UUID) -> App:
        """Read an app to change it, once any other change to it has ended.

        The whole app is written back, so a change that starts from an older
        read undoes what someone else has saved since.
        """
        app = await self.repo.get_for_update(app_id)
        if app is None:
            raise NotFoundException()
        return app

    async def _validate_configured_context(
        self,
        *,
        app: App,
        composition: SkillComposition,
        prompt_files: Sequence[File] | None = None,
        validate_base_without_skills: bool = False,
    ) -> None:
        if not composition.provenance and not validate_base_without_skills:
            return
        model = app.completion_model
        if model is None:
            return
        if prompt_files is not None:
            files_to_check = list(prompt_files)
        elif model.vision and app.attachments:
            files_to_check = await self.file_service.with_derived_images(
                app.attachments
            )
        else:
            files_to_check = app.attachments
        self._assert_context_fits(
            model_name=model.name,
            max_input_tokens=model.max_input_tokens,
            prompt_text=composition.prompt,
            files=files_to_check,
        )

    @staticmethod
    def _assert_context_fits(
        *,
        model_name: str,
        max_input_tokens: int,
        prompt_text: str,
        files: Sequence[File],
    ) -> None:
        assert_prompt_and_files_fit_context(
            max_input_tokens=max_input_tokens,
            model_name=model_name,
            prompt_text=prompt_text,
            files=list(files),
        )

    def candidate_pin_incompatible_reason(
        self,
        *,
        validation_input: AppContextValidationInput,
        bindings: Sequence[ResolvedSkillBinding],
        skill_id: UUID,
        from_revision_id: UUID,
        candidate_binding: ResolvedSkillBinding,
        completion_prompt_files: Sequence[File],
        runtime_policy: SkillRuntimePolicy,
    ) -> AppPinAdvanceIncompatibleReason | None:
        current_binding = next(
            (
                binding
                for binding in bindings
                if binding.skill_id == skill_id
                and binding.skill_revision_id == from_revision_id
            ),
            None,
        )
        assert current_binding is not None
        resolved_candidate = replace(
            candidate_binding,
            position=current_binding.position,
            activation_mode=current_binding.activation_mode,
        )
        candidate_bindings = [
            resolved_candidate if binding is current_binding else binding
            for binding in bindings
        ]
        try:
            validate_skill_binding_group(
                candidate_bindings,
                max_attached_skills=runtime_policy.max_attached_skills,
            )
        except SkillAttachmentLimitError:
            return AppPinAdvanceIncompatibleReason.ATTACHMENT_LIMIT
        except SkillBindingRevisionConflictError:
            return AppPinAdvanceIncompatibleReason.CONFLICTING_REVISIONS
        composition = compose_skill_instructions(
            base_instructions=validation_input.prompt_text, bindings=candidate_bindings
        )
        model = validation_input.completion_model
        if model is None:
            return None
        try:
            self._assert_context_fits(
                model_name=model.name,
                max_input_tokens=model.max_input_tokens,
                prompt_text=composition.prompt,
                files=completion_prompt_files,
            )
        except BadRequestException:
            return AppPinAdvanceIncompatibleReason.CONTEXT_WINDOW
        return None

    async def create_app(
        self, name: str, space: Space, template_data: Optional["TemplateCreate"] = None
    ) -> tuple[App, list[ResourcePermission]]:
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_create_apps():
            raise UnauthorizedException(
                "You do not have permission to create apps in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "create",
                    "auth_layer": "domain_policy",
                },
            )

        completion_model = await self.get_completion_model(space=space)

        if not template_data:
            app = self.factory.create_app(
                user=self.user,
                space=space,
                name=name,
                completion_model=completion_model,
                transcription_model=None,
            )
            app_in_db = await self.repo.add(app, space=space)
        else:
            app_in_db = await self._create_from_template(
                space=space,
                template_data=template_data,
                name=name,
                completion_model=completion_model,
            )

        return self._for_presentation(app_in_db, space, actor)

    @staticmethod
    def _for_presentation(
        app: App, space: Space, actor: "SpaceActor"
    ) -> tuple[App, list[ResourcePermission]]:
        """Add what depends on the space and on the caller."""
        app.transcription_model_usable = (
            app.transcription_model is not None
            and space.can_use_transcription_model(app.transcription_model)
        )

        # TODO: Review how we get the permissions to the presentation layer
        return app, actor.get_app_permissions()

    async def _create_from_template(
        self,
        space: "Space",
        template_data: "TemplateCreate",
        completion_model: "CompletionModel",
        name: str | None = None,
    ):
        template = await self.app_template_service.get_consumable_app_template(
            app_template_id=template_data.id
        )

        if (
            template.completion_model
            and template.completion_model.id
            and space.is_completion_model_available(template.completion_model.id)
        ):
            completion_model = space.get_completion_model(template.completion_model.id)

        # Validate incoming data
        template.validate_wizard_data(template_data=template_data)

        attachments = await self.file_service.get_files_by_ids(
            file_ids=template_data.get_ids_by_type(wizard_type=WizardType.attachments)
        )

        prompt = None
        if template.prompt_text:
            prompt = await self.prompt_service.create_prompt(text=template.prompt_text)

        input_fields = [
            InputField(
                type=InputFieldType(template.input_type),
                description=template.input_description,
            )
        ]

        app = self.factory.create_app_from_template(
            user=self.user,
            template=template,
            name=name or template.name,
            prompt=prompt,
            attachments=attachments,
            completion_model=completion_model,
            input_fields=input_fields,
            space=space,
        )

        return await self.repo.add(app, space=space)

    async def get_completion_model(self, space: Space) -> "CompletionModel":
        """Get a completion model for the space."""
        completion_model = space.get_default_completion_model() or (
            space.get_latest_completion_model()
            if not space.is_personal()
            else await self.completion_model_crud_service.get_default_completion_model()
        )

        if completion_model is None:
            raise BadRequestException(
                "No completion model available. Please enable a completion model in the space before creating an app."
            )

        return completion_model

    async def get_app(self, app_id: UUID) -> tuple[App, list[ResourcePermission]]:
        space = await self.space_repo.get_space_by_app(app_id=app_id)
        app = space.get_app(app_id=app_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_read_app(app=app):
            raise UnauthorizedException(
                "You do not have permission to read apps in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "read",
                    "auth_layer": "domain_policy",
                },
            )

        return self._for_presentation(app, space, actor)

    async def update_app(
        self,
        app_id: UUID,
        name: str | None = None,
        description: str | None = None,
        completion_model_id: UUID | None = None,
        completion_model_kwargs: ModelKwargs | None = None,
        input_fields: list[InputField] | None = None,
        attachment_ids: list[ModelId] | None = None,
        prompt_text: str | None = None,
        prompt_description: str | None = None,
        transcription_model_id: UUID | None = None,
        data_retention_days: Union[int, None, NotProvided] = NOT_PROVIDED,
        icon_id: Union[UUID, None, NotProvided] = NOT_PROVIDED,
        skill_references: list[SkillBindingReference] | None = None,
    ) -> AppUpdate:
        space = await self.space_repo.get_space_by_app(app_id=app_id)
        space.get_app(app_id=app_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_edit_apps():
            raise UnauthorizedException(
                "You do not have permission to edit apps in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "update",
                    "auth_layer": "domain_policy",
                },
            )

        if is_provided(data_retention_days) and not actor.can_edit_retention():
            raise UnauthorizedException(
                "Only space admins can change conversation retention",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "update_retention",
                    "auth_layer": "domain_policy",
                },
            )

        if completion_model_id is not None and not space.is_completion_model_available(
            completion_model_id=completion_model_id
        ):
            raise BadRequestException(
                "The completion model is not enabled in the space."
            )
        if (
            transcription_model_id is not None
            and not space.is_transcription_model_in_space(
                transcription_model_id=transcription_model_id
            )
        ):
            raise BadRequestException(
                "The transcription model is not enabled in the space."
            )
        requests_audio = input_fields is not None and takes_audio(input_fields)
        default = await self.repo.lock_model_choices(
            space=space,
            editing_app_id=app_id,
            tenant_id=self.user.tenant_id,
            completion_model_id=completion_model_id,
            transcription_model_id=transcription_model_id,
            choose_default=requests_audio,
        )

        # Saving replaces the whole app, including its model references. Even
        # a rename must use the current row after a concurrent model migration.
        app = await self._lock_app(app_id)
        previous = copy(app)
        await self.icon_repo.ensure_attachable(
            previous.icon_id,
            icon_id,
            tenant_id=self.user.tenant_id,
            user_id=self.user.id,
        )

        completion_model = None
        if completion_model_id is not None:
            completion_model = (
                await self.completion_model_crud_service.get_completion_model(
                    completion_model_id
                )
            )

        transcription_model = None
        if transcription_model_id is not None and (
            app.transcription_model is None
            or app.transcription_model.id != transcription_model_id
        ):
            transcription_model = (
                await self.transcription_model_crud_service.get_transcription_model(
                    model_id=transcription_model_id
                )
            )
            if not space.can_choose_transcription_model(transcription_model):
                raise SecurityClassificationMismatchException(
                    "The transcription model does not meet the space's security classification."
                )
        elif requests_audio and not app.takes_audio and app.transcription_model is None:
            transcription_model = default

        attachments = None
        if attachment_ids is not None:
            attachments = await self.file_service.get_files_by_ids(
                [attachment.id for attachment in attachment_ids]
            )

        prompt = None
        if prompt_text is not None:
            # Attribute the prompt to the app's owner, not the caller.
            # Keeps service-key edits FK-safe (synthetic id has no `users`
            # row) and makes admin edits to others' apps attribute
            # correctly.
            prompt = await self.prompt_service.create_prompt(
                text=prompt_text,
                description=prompt_description,
                owner_user_id=app.user_id,
            )

        app.update(
            name=name,
            description=description,
            completion_model=completion_model,
            completion_model_kwargs=completion_model_kwargs,
            input_fields=input_fields,
            attachments=attachments,
            prompt=prompt,
            transcription_model=transcription_model,
            data_retention_days=data_retention_days,
            icon_id=icon_id,
        )

        previous_skills = None
        if skill_references is not None:
            replacement = await self.skill_service.replace_app_bindings(
                space_id=app.space_id,
                app_id=app_id,
                references=skill_references,
            )
            previous_skills = replacement.previous

        if (
            attachments is not None
            or completion_model is not None
            or prompt is not None
            or skill_references is not None
        ):
            composition = await self._compose_app_prompt(app)
            await self._validate_configured_context(
                app=app,
                composition=composition,
                validate_base_without_skills=skill_references is not None,
            )

        app_in_db = await self.repo.update(app)
        await self.icon_repo.release_replaced(previous.icon_id, icon_id)

        updated, permissions = self._for_presentation(app_in_db, space, actor)
        return AppUpdate(
            app=updated,
            previous=previous,
            permissions=permissions,
            previous_skills=previous_skills,
        )

    async def delete_app(self, app_id: UUID):
        space = await self.space_repo.get_space_by_app(app_id=app_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_delete_apps():
            raise UnauthorizedException(
                "You do not have permission to delete apps in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "delete",
                    "auth_layer": "domain_policy",
                },
            )

        if self.api_key_scope_revoker is not None:
            try:
                await self.api_key_scope_revoker.revoke_scope(
                    scope_type=ApiKeyScopeType.APP,
                    scope_id=app_id,
                    reason_code=ApiKeyStateReasonCode.SCOPE_REMOVED,
                    reason_text="App deleted",
                )
            except Exception:
                self._logger.exception(
                    "Failed to revoke API keys for deleted app",
                    extra={"app_id": str(app_id)},
                )

        icon_id = await self.repo.delete(app_id)

        if icon_id:
            await self.icon_repo.delete_if_unreferenced(icon_id)

    async def _get_runnable_app(self, app_id: UUID) -> tuple[Space, App]:
        space = await self.space_repo.get_space_by_app(app_id=app_id)
        app = space.get_app(app_id=app_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_read_app(app=app):
            raise UnauthorizedException(
                "You do not have permission to run this app.",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "run",
                    "auth_layer": "domain_policy",
                },
            )

        space.can_run_app(app)
        return space, app

    async def prepare_app_run(self, app_id: UUID) -> AppExecutionPlan:
        space, app = await self._get_runnable_app(app_id)
        if app.takes_audio:
            space.require_transcription_model(app)
        composition = await self._compose_app_prompt(app)
        await self._validate_configured_context(
            app=app,
            composition=composition,
        )
        return AppExecutionPlan(
            app=app,
            skill_provenance=composition.provenance,
        )

    async def run_app(
        self,
        app_id: UUID,
        file_ids: list[UUID],
        text: str | None,
        skill_provenance: tuple[SkillExecutionReference, ...] | None = None,
    ) -> AppExecutionResult:
        space, app = await self._get_runnable_app(app_id)
        composition = await self._compose_app_prompt(
            app,
            skill_provenance=skill_provenance,
        )

        files = await self.file_service.get_files_by_ids(
            file_ids=file_ids, include_transcription=True
        )
        require_requested_files(file_ids, files)
        # The app may have been given another input since the run was queued, so
        # the run's own files decide whether there is audio to transcribe.
        if any(is_audio(file) for file in files):
            space.require_transcription_model(app)

        # Document-derived images (e.g. rendered PDF pages) enrich the
        # completion payload only — the run's recorded input files stay the
        # user's own uploads.
        prompt_files = app.attachments
        if app.completion_model is not None and app.completion_model.vision:
            files = await self.file_service.with_derived_images(files)
            if app.attachments:
                prompt_files = await self.file_service.with_derived_images(
                    app.attachments
                )
                app.attachments = prompt_files

        await self._validate_configured_context(
            app=app,
            composition=composition,
            prompt_files=prompt_files,
        )
        response = await app.run(
            files=files,
            text=text,
            completion_service=self.completion_service,
            transcriber=self.transcriber,
            prompt_override=composition.prompt if composition.provenance else None,
        )
        return AppExecutionResult(
            response=response,
            skill_provenance=composition.provenance,
        )

    async def get_prompts_by_app(self, app_id: UUID) -> list["Prompt"]:
        space = await self.space_repo.get_space_by_app(app_id=app_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_read_prompts_of_apps():
            raise UnauthorizedException(
                "You do not have permission to read prompts for this app.",
                code="forbidden_action",
                context={
                    "resource_type": "prompt",
                    "action": "read",
                    "auth_layer": "domain_policy",
                },
            )

        return await self.prompt_service.get_prompts_by_app(app_id=app_id)

    async def publish_app(
        self, app_id: "UUID", publish: bool
    ) -> tuple[App, list[ResourcePermission]]:
        space = await self.space_repo.get_space_by_app(app_id=app_id)
        space.get_app(app_id=app_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_publish_apps():
            raise UnauthorizedException(
                "Publishing apps is not allowed for your current space role.",
                code="forbidden_action",
                context={
                    "resource_type": "app",
                    "action": "publish",
                    "auth_layer": "domain_policy",
                },
            )

        app = await self._lock_app(app_id)
        if publish:
            composition = await self._compose_app_prompt(app)
            await self._validate_configured_context(app=app, composition=composition)

        app.update(published=publish)

        app_in_db = await self.repo.update(app)

        return self._for_presentation(app_in_db, space, actor)
