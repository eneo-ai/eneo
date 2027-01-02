from typing import TYPE_CHECKING, cast
from uuid import UUID

from eneo.apps.apps.api.app_models import (
    AppPublic,
    InputField,
    InputFieldPublic,
    InputFieldType,
)
from eneo.apps.apps.app import App
from eneo.completion_models.presentation import CompletionModelAssembler
from eneo.files.audio import AudioMimeTypes
from eneo.files.file_models import (
    AcceptedFileType,
    FilePublic,
    FileRestrictions,
    Limit,
)
from eneo.files.image import ImageMimeTypes
from eneo.files.text import TextMimeTypes
from eneo.object_content.deployment_policy import UploadAdmissionSnapshot
from eneo.prompts.api.prompt_assembler import PromptAssembler
from eneo.transcription_models.presentation import SpaceTranscriptionModelPublic

if TYPE_CHECKING:
    from eneo.main.models import ResourcePermission
    from eneo.users.user import UserInDB

# Max files per input type
_TEXT_MAX_FILES = 3
_AUDIO_MAX_FILES = 1
_IMAGE_MAX_FILES = 2


class AppAssembler:
    def __init__(
        self,
        user: "UserInDB",
        prompt_assembler: PromptAssembler,
        upload_admission: UploadAdmissionSnapshot,
    ):
        super().__init__()
        self.user = user
        self.prompt_assembler = prompt_assembler
        self.upload_admission = upload_admission

    def _get_accepted_file_types(
        self, input_type: InputFieldType
    ) -> list[AcceptedFileType]:
        match input_type:
            case InputFieldType.TEXT_FIELD:
                return []
            case InputFieldType.TEXT_UPLOAD:
                return [
                    AcceptedFileType.for_mimetype(
                        mimetype=mimetype,
                        size_limit=self.upload_admission.session_file_maximum_bytes,
                    )
                    for mimetype in TextMimeTypes.values()
                ]
            case InputFieldType.AUDIO_UPLOAD:
                return [
                    AcceptedFileType.for_mimetype(
                        mimetype=mimetype,
                        size_limit=self.upload_admission.session_audio_maximum_bytes,
                    )
                    for mimetype in AudioMimeTypes.values()
                ]
            case InputFieldType.AUDIO_RECORDER:
                return [
                    AcceptedFileType.for_mimetype(
                        mimetype=mimetype,
                        size_limit=self.upload_admission.session_audio_maximum_bytes,
                    )
                    for mimetype in AudioMimeTypes.values()
                ]
            case InputFieldType.IMAGE_UPLOAD:
                return [
                    AcceptedFileType.for_mimetype(
                        mimetype=mimetype,
                        size_limit=self.upload_admission.session_image_maximum_bytes,
                    )
                    for mimetype in ImageMimeTypes.values()
                ]

    def _get_limit(self, input_type: InputFieldType) -> Limit:
        match input_type:
            case InputFieldType.TEXT_FIELD:
                return Limit(max_files=0, max_size=0)
            case InputFieldType.TEXT_UPLOAD:
                return Limit(
                    max_files=_TEXT_MAX_FILES,
                    max_size=_TEXT_MAX_FILES
                    * self.upload_admission.session_file_maximum_bytes,
                )
            case InputFieldType.AUDIO_UPLOAD:
                return Limit(
                    max_files=_AUDIO_MAX_FILES,
                    max_size=_AUDIO_MAX_FILES
                    * self.upload_admission.session_audio_maximum_bytes,
                )
            case InputFieldType.AUDIO_RECORDER:
                return Limit(
                    max_files=_AUDIO_MAX_FILES,
                    max_size=_AUDIO_MAX_FILES
                    * self.upload_admission.session_audio_maximum_bytes,
                )
            case InputFieldType.IMAGE_UPLOAD:
                return Limit(
                    max_files=_IMAGE_MAX_FILES,
                    max_size=_IMAGE_MAX_FILES
                    * self.upload_admission.session_image_maximum_bytes,
                )

    def _get_input_fields(
        self, input_fields: list[InputField]
    ) -> list[InputFieldPublic]:
        def _get_input_field(input_field: InputField) -> InputFieldPublic:
            accepted_file_types = self._get_accepted_file_types(
                input_type=input_field.type
            )
            limit = self._get_limit(input_type=input_field.type)

            return InputFieldPublic(
                **input_field.model_dump(),
                accepted_file_types=accepted_file_types,
                limit=limit,
            )

        return [_get_input_field(input_field) for input_field in input_fields]

    def from_app_to_model(
        self, app: App, permissions: list["ResourcePermission"] | None = None
    ) -> AppPublic:
        permissions = permissions or []

        input_fields = self._get_input_fields(app.input_fields)
        attachments = [
            FilePublic(**attachment.model_dump()) for attachment in app.attachments
        ]
        prompt = (
            self.prompt_assembler.from_prompt_to_model(app.prompt)
            if app.prompt is not None
            else None
        )
        completion_model = (
            CompletionModelAssembler.from_completion_model_to_sparse(
                completion_model=app.completion_model,
                show_pricing=self.user.can_view_model_pricing,
            )
            if app.completion_model is not None
            else None
        )
        # No defensive coalesce: the App constructor enforces non-None, so
        # falling back to `ModelKwargs()` here would silently hide an
        # upstream regression instead of letting it surface.
        model_kwargs = app.completion_model_kwargs
        allowed_attachments = FileRestrictions(
            accepted_file_types=[
                AcceptedFileType.for_mimetype(
                    mimetype=mimetype,
                    size_limit=self.upload_admission.session_file_maximum_bytes,
                )
                for mimetype in TextMimeTypes.values()
            ],
            limit=Limit(
                max_files=_TEXT_MAX_FILES,
                max_size=_TEXT_MAX_FILES
                * self.upload_admission.session_file_maximum_bytes,
            ),
        )

        transcription_model = (
            SpaceTranscriptionModelPublic.for_space(
                app.transcription_model, usable=app.transcription_model_usable
            )
            if app.transcription_model is not None
            else None
        )

        return AppPublic(
            created_at=app.created_at,
            updated_at=app.updated_at,
            id=cast(UUID, app.id),
            name=app.name,
            description=app.description,
            input_fields=input_fields,
            attachments=attachments,
            prompt=prompt,
            completion_model=completion_model,
            completion_model_kwargs=model_kwargs,
            allowed_attachments=allowed_attachments,
            published=app.published,
            permissions=permissions,
            transcription_model=transcription_model,
            data_retention_days=app.data_retention_days,
            icon_id=app.icon_id,
        )
