import io
from collections import defaultdict
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import UploadFile
from starlette.datastructures import Headers

from eneo.authentication.auth_models import is_service_api_key
from eneo.authentication.principal_types import PrincipalType
from eneo.files.audio import AudioDecodeLimits
from eneo.files.file_content_loader import FileContentLoader
from eneo.files.file_models import (
    File,
    FileContentRangeError,
    FileContentVariant,
    FileDeletionPreview,
    FileInfo,
    FileInUseError,
    FileMetadata,
    FileMetadataCreate,
    FileOrigin,
    FileOriginalNotFoundError,
    FileOwner,
    FilePublic,
    FileType,
    FileUsageKind,
    FileUsageSummary,
)
from eneo.files.file_protocol import (
    FileProtocol,
    PendingFileContent,
    PreparedFileUpload,
    upload_limit,
)
from eneo.files.file_repo import (
    FileContentReferenceRecord,
    FileRepository,
    LegacyAudioSlice,
    LegacyFileContentRecord,
    LegacyFileInfoRecord,
    legacy_primary_file_variant,
    original_download_variants,
    primary_file_variants,
    project_file_info,
    readable_original_reference,
    select_file_content_variant,
    select_primary_file_content,
)
from eneo.files.file_usage import FileUsageRepository
from eneo.files.generated_documents import validate_generated_document
from eneo.files.text import PdfExtractionLimits
from eneo.files.upload_access import require_file_read_permission
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.object_content.content import (
    ByteRange,
    CapturedContent,
    ContentAccessClass,
    ContentIntent,
    ContentReadGrant,
    ContentState,
    InvalidContentRangeError,
    StorageKind,
)
from eneo.object_content.content_service import (
    ObjectContentService,
    VerifiedObjectPublication,
    detach_content_read,
)
from eneo.object_content.deployment_policy import UploadAdmissionSnapshot
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.audit.application.audit_service import AuditService


def require_requested_files(file_ids: Iterable[UUID], files: Sequence[File]) -> None:
    """Refuse a request that names a File the caller can no longer send.

    ``get_files_by_ids`` returns only the caller's own Files whose content is
    available. A File that was deleted after its last use (the daily cleanup,
    or a conversation deleted meanwhile) is simply absent. Sending the message
    or run without it would hide the loss, so the request fails here with the
    missing ids and the user uploads the File again.
    """
    found = {file.id for file in files}
    missing = [
        str(file_id) for file_id in dict.fromkeys(file_ids) if file_id not in found
    ]
    if not missing:
        return
    if len(missing) == 1:
        raise BadRequestException(
            f"The attached file is no longer available: {missing[0]}. Upload it again."
        )
    raise BadRequestException(
        "The attached files are no longer available: "
        f"{', '.join(missing)}. Upload them again."
    )


@dataclass(frozen=True, slots=True)
class FileDownload:
    file_id: UUID
    tenant_id: UUID
    chunks: AsyncGenerator[bytes]
    content_length: int
    media_type: str
    filename: str
    sha256: bytes
    content_range: str | None
    range_supported: bool
    _close: Callable[[], Awaitable[None]] = field(repr=False)
    verified_path: Path | None = None

    async def aclose(self) -> None:
        await self._close()


async def _bytes_source(payload: bytes) -> AsyncGenerator[bytes]:
    yield payload


@dataclass(frozen=True, slots=True)
class _CapturedPendingContent:
    pending: PendingFileContent
    captured: CapturedContent


@dataclass(frozen=True, slots=True)
class _CapturedPreparedFile:
    prepared: PreparedFileUpload
    contents: tuple[_CapturedPendingContent, ...]


@dataclass(frozen=True, slots=True)
class _PersistedCapturedFile:
    metadata: FileMetadata
    references: tuple[FileContentReferenceRecord, ...]


class FileService:
    """Own File identity and authorization while delegating durable bytes."""

    def __init__(
        self,
        user: UserInDB | None,
        repo: FileRepository,
        protocol: FileProtocol,
        object_content: ObjectContentService,
        upload_admission: UploadAdmissionSnapshot | None = None,
        owner: FileOwner | None = None,
        origin: FileOrigin | None = None,
        audit_service: "AuditService | None" = None,
    ):
        if user is not None and owner is not None:
            raise ValueError("FileService accepts either a user or an explicit owner")
        self._audit_service = audit_service
        self.user = user
        self._explicit_owner = owner
        self._origin = origin
        self.repo = repo
        self.protocol = protocol
        self._object_content = object_content
        self._upload_admission = upload_admission
        self._content_loader = FileContentLoader(repo, object_content)
        self._usage = FileUsageRepository(repo.session)

    def with_origin(self, origin: FileOrigin) -> "FileService":
        """The same service, recording ``origin`` on every File it creates.

        A separate instance, so the service it came from, and anything else
        holding it, keeps recording no origin."""
        return FileService(
            self.user,
            self.repo,
            self.protocol,
            self._object_content,
            self._upload_admission,
            owner=self._explicit_owner,
            origin=origin,
        )

    @asynccontextmanager
    async def _write_transaction(self) -> AsyncGenerator[None]:
        session = self.repo.session
        if session.in_transaction():
            yield
            return
        async with session.begin():
            yield

    @asynccontextmanager
    async def prepare_document_upload(
        self,
        upload_file: UploadFile,
    ) -> AsyncGenerator[PreparedFileUpload]:
        """Prepare exact document bytes under the configured upload admission."""

        self._owner()
        async with self.protocol.prepare_document_upload(
            upload_file,
            upload_admission_snapshot=self._require_upload_admission(),
        ) as prepared:
            yield prepared

    async def save_prepared_file(self, prepared: PreparedFileUpload) -> FileInfo:
        """Persist a validated prepared File through durable object content."""

        self._owner()
        file_id = await self._persist_prepared_file(prepared)
        return await self.get_file_by_id(file_id)

    async def save_generated_file(
        self,
        *,
        payload: bytes,
        name: str,
        mimetype: str,
        file_type: FileType,
    ) -> FileInfo:
        """Persist server-generated bytes without routing them through upload policy."""

        return await self.save_prepared_file(
            PreparedFileUpload(
                name=name,
                file_type=file_type,
                display_media_type=mimetype,
                contents=(
                    PendingFileContent(
                        variant=FileContentVariant.GENERATED_ARTIFACT,
                        chunks=_bytes_source(payload),
                        declared_media_type=mimetype,
                        verified_media_type=mimetype,
                    ),
                ),
            )
        )

    async def save_file(
        self,
        upload_file: UploadFile,
        *,
        max_size: int | None = None,
        before_commit: Callable[[FileInfo, float | None], Awaitable[None]]
        | None = None,
        pdf_limits: PdfExtractionLimits | None = None,
        audio_limits: AudioDecodeLimits | None = None,
    ) -> FileInfo:
        """Persist one file family and optionally join a dependent SQL write.

        ``before_commit`` runs after the File rows are staged but inside the same
        SQL transaction, with the audio's length when ``audio_limits`` measured
        it (None otherwise). Raising from it rolls back the File rows as well.
        Audio clearly longer than ``audio_limits`` is refused before it is kept.
        """
        snapshot = self._require_upload_admission()
        storage_target = snapshot.new_write_storage_target
        if (
            storage_target is StorageKind.OBJECT_STORE
            and self.repo.session.in_transaction()
        ):
            raise RuntimeError(
                "Object-store File admission requires a non-ambient transaction"
            )
        await self._object_content.ensure_target_ready(
            storage_target,
            object_store_revision=snapshot.object_store_revision,
        )

        async with self.protocol.prepare_upload(
            upload_file,
            upload_admission_snapshot=snapshot,
            max_size=max_size,
            pdf_limits=pdf_limits,
            audio_limits=audio_limits,
        ) as prepared:
            async with AsyncExitStack() as capture_stack:
                family = tuple(
                    [
                        await self._capture_prepared_file(
                            capture_stack,
                            prepared,
                            storage_kind=storage_target,
                            business_maximum_bytes=upload_limit(
                                prepared.file_type, snapshot=snapshot, max_size=max_size
                            ).maximum_bytes,
                        )
                    ]
                    + [
                        await self._capture_prepared_file(
                            capture_stack,
                            derivative,
                            storage_kind=storage_target,
                            business_maximum_bytes=upload_limit(
                                derivative.file_type,
                                snapshot=snapshot,
                                max_size=max_size,
                            ).maximum_bytes,
                        )
                        for derivative in prepared.derivatives
                    ]
                )

                if storage_target is StorageKind.POSTGRES_INLINE:
                    async with self._write_transaction():
                        root = await self._persist_captured_file(
                            family[0],
                            policy_revision=snapshot.policy_revision,
                        )
                        for derivative in family[1:]:
                            await self._persist_captured_file(
                                derivative,
                                policy_revision=snapshot.policy_revision,
                                parent_file_id=root.metadata.id,
                            )
                        file = project_file_info(
                            root.metadata,
                            list(root.references),
                        )
                        if before_commit is not None:
                            await before_commit(file, prepared.audio_seconds)
                    file.has_text = prepared.has_text
                    return file

                contents = tuple(
                    entry.captured
                    for captured_file in family
                    for entry in captured_file.contents
                )
                async with self._object_content.upload_for_publication(
                    contents,
                    object_store_revision=snapshot.object_store_revision,
                ) as publication:
                    async with self._write_transaction():
                        file = await self._publish_verified_family(
                            family,
                            publication=publication,
                            policy_revision=snapshot.policy_revision,
                        )
                        if before_commit is not None:
                            await before_commit(file, prepared.audio_seconds)
                    file.has_text = prepared.has_text
                    return file

    async def _capture_prepared_file(
        self,
        stack: AsyncExitStack,
        prepared: PreparedFileUpload,
        *,
        storage_kind: StorageKind,
        business_maximum_bytes: int | None,
    ) -> _CapturedPreparedFile:
        contents: list[_CapturedPendingContent] = []
        for pending in prepared.contents:
            source_business_maximum_bytes = (
                business_maximum_bytes
                if pending.variant is FileContentVariant.ORIGINAL
                else None
            )
            captured = await stack.enter_async_context(
                self._object_content.capture_for_target(
                    pending.chunks,
                    storage_kind=storage_kind,
                    declared_media_type=pending.declared_media_type,
                    verified_media_type=pending.verified_media_type,
                    business_maximum_bytes=source_business_maximum_bytes,
                    object_store_revision=(
                        self._upload_admission.object_store_revision
                        if self._upload_admission is not None
                        else None
                    ),
                )
            )
            contents.append(
                _CapturedPendingContent(
                    pending=pending,
                    captured=captured,
                )
            )
        return _CapturedPreparedFile(
            prepared=prepared,
            contents=tuple(contents),
        )

    async def _persist_captured_file(
        self,
        captured_file: _CapturedPreparedFile,
        *,
        policy_revision: int | None = None,
        parent_file_id: UUID | None = None,
        revises_file_id: UUID | None = None,
    ) -> _PersistedCapturedFile:
        metadata = await self._add_metadata(
            captured_file,
            parent_file_id=parent_file_id,
            revises_file_id=revises_file_id,
        )
        references: list[FileContentReferenceRecord] = []
        for entry in captured_file.contents:
            stored = await self._object_content.prepare_in_transaction(
                self.repo.session,
                intent=self._content_intent(
                    metadata.id,
                    entry.pending,
                    policy_revision=policy_revision,
                ),
                content=entry.captured,
                storage_kind=StorageKind.POSTGRES_INLINE,
            )
            references.append(
                await self._add_content_reference(
                    metadata.id,
                    entry,
                    content_id=stored.id,
                    storage_kind=stored.storage_kind,
                )
            )
        return _PersistedCapturedFile(
            metadata=metadata,
            references=tuple(references),
        )

    async def _publish_verified_family(
        self,
        family: tuple[_CapturedPreparedFile, ...],
        *,
        publication: VerifiedObjectPublication,
        policy_revision: int,
    ) -> FileInfo:
        root_metadata = await self._add_metadata(family[0])
        metadata = [root_metadata]
        for derivative in family[1:]:
            metadata.append(
                await self._add_metadata(
                    derivative,
                    parent_file_id=root_metadata.id,
                )
            )

        entries = tuple(
            (file_metadata, entry)
            for file_metadata, captured_file in zip(metadata, family, strict=True)
            for entry in captured_file.contents
        )
        stored = await self._object_content.adopt_verified_in_transaction(
            self.repo.session,
            intents=tuple(
                self._content_intent(
                    file_metadata.id,
                    entry.pending,
                    policy_revision=policy_revision,
                )
                for file_metadata, entry in entries
            ),
            contents=tuple(entry.captured for _metadata, entry in entries),
            publication=publication,
        )
        root_references: list[FileContentReferenceRecord] = []
        for (file_metadata, entry), content in zip(entries, stored, strict=True):
            reference = await self._add_content_reference(
                file_metadata.id,
                entry,
                content_id=content.id,
                storage_kind=content.storage_kind,
            )
            if file_metadata.id == root_metadata.id:
                root_references.append(reference)
        return project_file_info(root_metadata, root_references)

    async def _add_metadata(
        self,
        captured_file: _CapturedPreparedFile,
        *,
        parent_file_id: UUID | None = None,
        revises_file_id: UUID | None = None,
    ) -> FileMetadata:
        owner = self._owner()
        origin = self._origin
        prepared = captured_file.prepared
        return await self.repo.add_metadata(
            FileMetadataCreate(
                name=prepared.name,
                file_type=prepared.file_type,
                mimetype=prepared.display_media_type,
                owner_type=owner.owner_type,
                owner_user_id=owner.owner_user_id,
                owner_service_id=owner.owner_service_id,
                tenant_id=owner.tenant_id,
                parent_file_id=parent_file_id,
                revises_file_id=revises_file_id,
                origin_space_id=origin.space_id if origin else None,
                origin_flow_id=origin.flow_id if origin else None,
                origin_flow_run_id=origin.flow_run_id if origin else None,
            )
        )

    def _content_intent(
        self,
        file_id: UUID,
        pending: PendingFileContent,
        *,
        policy_revision: int | None,
    ) -> ContentIntent:
        owner = self._owner()
        idempotency_key = f"file:{file_id}:{pending.variant.value}:{pending.ordinal}"
        receipt = idempotency_key
        # Inline-pinned generated images keep their pre-policy receipt.
        if policy_revision is not None:
            receipt = f"{receipt}:policy_revision={policy_revision}"
        return ContentIntent(
            tenant_id=owner.tenant_id,
            created_by_user_id=owner.created_by_user_id,
            access_class=ContentAccessClass.PRIVATE_RESOURCE,
            idempotency_key=idempotency_key,
            producer_receipt=receipt,
        )

    async def _add_content_reference(
        self,
        file_id: UUID,
        entry: _CapturedPendingContent,
        *,
        content_id: UUID,
        storage_kind: StorageKind,
    ) -> FileContentReferenceRecord:
        pending = entry.pending
        captured = entry.captured
        await self.repo.add_content_reference(
            file_id=file_id,
            content_id=content_id,
            variant=pending.variant,
            ordinal=pending.ordinal,
            page_number=pending.page_number,
            width=pending.width,
            height=pending.height,
            duration_ms=pending.duration_ms,
        )
        return FileContentReferenceRecord(
            file_id=file_id,
            content_id=content_id,
            variant=pending.variant,
            ordinal=pending.ordinal,
            page_number=pending.page_number,
            width=pending.width,
            height=pending.height,
            duration_ms=pending.duration_ms,
            sha256=captured.sha256,
            size_bytes=captured.size_bytes,
            media_type=captured.verified_media_type,
            access_class=ContentAccessClass.PRIVATE_RESOURCE,
            state=ContentState.AVAILABLE,
            storage_kind=storage_kind,
        )

    def _require_upload_admission(self) -> UploadAdmissionSnapshot:
        if self._upload_admission is None:
            raise RuntimeError("Upload admission snapshot is required")
        return self._upload_admission

    async def save_image_from_bytes(
        self,
        image_data: bytes,
        name: str = "generated_image.jpeg",
        mimetype: str = "image/jpeg",
    ) -> File:
        self._authenticated_user()
        prepared = PreparedFileUpload(
            name=name,
            file_type=FileType.IMAGE,
            display_media_type=mimetype,
            contents=(
                PendingFileContent(
                    variant=FileContentVariant.GENERATED_ARTIFACT,
                    chunks=_bytes_source(image_data),
                    declared_media_type=mimetype,
                    verified_media_type=mimetype,
                ),
            ),
        )
        # Read back inside the same transaction: with autobegin off, a session
        # outside a request scope (a streaming response) has no transaction
        # once the write block closes, so a read after it would fail.
        async with self._write_transaction():
            file_id = await self._persist_prepared_file(prepared)
            return await self._generated_file(file_id, image_data)

    async def _generated_file(self, file_id: UUID, data: bytes) -> File:
        """The File for content a tool produced and this service just stored.

        ``original_available`` is read from what was stored, by the loader's
        rule. The completion layer mints a reference URL only for a file that
        carries it, and that URL is how a later tool in the same answer is
        handed the file. Call inside the write transaction.
        """
        info = await self.get_file_by_id(file_id)
        references = await self.repo.get_content_references([file_id])
        original = readable_original_reference(
            info.file_type,
            references,
            object_store_configured=self._object_content.object_store_configured,
        )
        return File(
            **info.model_dump(),
            blob=data,
            text=None,
            transcription=None,
            original_available=original is not None,
        )

    async def save_generated_document(
        self,
        data: bytes,
        name: str,
        mimetype: str,
        *,
        revises_file_id: UUID | None = None,
    ) -> File:
        """Persist a tool-generated document (DOCX, XLSX, PDF) as a File.

        The bytes must pass the format checks in ``generated_documents``
        (raises ``GeneratedDocumentRejected``). The document is then prepared
        exactly like an uploaded one, so it keeps its exact original (signed
        references and downloads work) and gains extracted text; page images
        are not derived. Like generated images it is stored inline.

        ``revises_file_id`` names the version of a conversation document the
        bytes were edited from. The caller has reached that file through an
        authorized conversation; this method records the link and checks
        nothing further about it.
        """
        self._authenticated_user()
        validate_generated_document(data, mimetype)
        upload = UploadFile(
            file=io.BytesIO(data),
            filename=name,
            headers=Headers({"content-type": mimetype}),
        )
        async with self.protocol.prepare_upload(
            upload,
            max_size=get_settings().mcp_tool_file_max_bytes,
        ) as prepared:
            async with self._write_transaction():
                file_id = await self._persist_prepared_file(
                    replace(prepared, derivatives=()),
                    revises_file_id=revises_file_id,
                )
                return await self._generated_file(file_id, data)

    async def _persist_prepared_file(
        self,
        prepared: PreparedFileUpload,
        *,
        revises_file_id: UUID | None = None,
    ) -> UUID:
        async with AsyncExitStack() as capture_stack:
            captured = await self._capture_prepared_file(
                capture_stack,
                prepared,
                storage_kind=StorageKind.POSTGRES_INLINE,
                business_maximum_bytes=None,
            )
            async with self._write_transaction():
                persisted = await self._persist_captured_file(
                    captured, revises_file_id=revises_file_id
                )
        return persisted.metadata.id

    # The ``files`` grant is checked in get_files_by_ids and get_file_infos,
    # the lookups a request's own file ids go through. The single-file and
    # derived-image lookups also serve files no request named as an upload (a
    # tool's fresh output, the export of a generated document, images derived
    # from an assistant's attachments), so they must stay open to a key
    # without ``files: read``. Never hand them an id taken from a request.
    async def get_file_by_id(self, file_id: UUID) -> FileInfo:
        metadata = await self.repo.get_by_id(file_id=file_id)
        self._require_owner(metadata, action="read")
        return await self._file_info(metadata)

    async def get_public_file_by_id(self, file_id: UUID) -> FilePublic:
        metadata = await self.repo.get_by_id(file_id=file_id)
        self._require_owner(metadata, action="read")
        return (await self._project_public_files([metadata]))[0]

    async def require_upload_read(self) -> None:
        await require_file_read_permission(
            self._authenticated_user(), self._audit_service
        )

    async def get_files_by_ids(
        self,
        file_ids: list[UUID],
        include_transcription: bool = True,
        include_text_original_bytes: bool = False,
    ) -> list[File]:
        # An explicit owner is a platform path (a flow run reading its own
        # files) with no API key to hold a grant.
        if file_ids and self.user is not None:
            await self.require_upload_read()
        metadata = await self.repo.get_list_by_id_and_owner(
            ids=file_ids,
            owner=self._owner(),
        )
        return await self._hydrate_files(
            metadata,
            include_transcription=include_transcription,
            include_text_original_bytes=include_text_original_bytes,
        )

    async def get_owned_file_infos(self, file_ids: list[UUID]) -> list[FileInfo]:
        """Identify owned files without reading their bytes.

        Same owner filtering as ``get_files_by_ids`` — unknown or unowned ids
        are absent rather than an error, so the caller reports which of its
        requested files are missing. ``get_file_infos`` instead rejects the
        whole request, which a runtime step must not do.
        """
        metadata = await self.repo.get_list_by_id_and_owner(
            ids=file_ids,
            owner=self._owner(),
        )
        references = await self.repo.get_content_references(
            [file.id for file in metadata]
        )
        legacy_infos = await self.repo.get_legacy_infos([file.id for file in metadata])
        by_file = self._references_by_file(references)
        legacy_by_file = self._legacy_infos_by_file(legacy_infos)
        return [
            project_file_info(
                file,
                by_file[file.id],
                legacy_by_file[file.id],
            )
            for file in metadata
        ]

    async def get_public_files(self) -> list[FilePublic]:
        metadata = await self.repo.get_list_by_owner(self._owner())
        return await self._project_public_files(metadata)

    async def get_public_files_by_ids(self, file_ids: list[UUID]) -> list[FilePublic]:
        metadata = await self.repo.get_list_by_id_and_owner(
            ids=file_ids, owner=self._owner()
        )
        by_id = {file.id: file for file in metadata}
        return await self._project_public_files(
            [by_id[file_id] for file_id in file_ids if file_id in by_id]
        )

    async def get_derived_images(self, parent_ids: list[UUID]) -> list[File]:
        metadata = await self.repo.get_by_parent_ids(
            parent_ids=parent_ids,
            owner=self._owner(),
        )
        files = await self._hydrate_files(metadata)
        return [file for file in files if file.file_type == FileType.IMAGE]

    async def with_derived_images(self, files: list[File]) -> list[File]:
        parent_ids = [file.id for file in files if file.file_type == FileType.TEXT]
        if not parent_ids:
            return files
        derived = await self.get_derived_images(parent_ids=parent_ids)
        present = {file.id for file in files}
        return files + [file for file in derived if file.id not in present]

    async def get_file_infos(self, file_ids: list[UUID]) -> list[FileInfo]:
        # A queued App run resolves its inputs here and later executes as the
        # plain owner, so the caller's grant is checked where the ids are named.
        if file_ids:
            await self.require_upload_read()
        metadata = await self.repo.get_by_ids(file_ids)
        for file in metadata:
            self._require_owner(file, action="read")
        references = await self.repo.get_content_references(
            [file.id for file in metadata]
        )
        legacy_infos = await self.repo.get_legacy_infos([file.id for file in metadata])
        by_file = self._references_by_file(references)
        legacy_by_file = self._legacy_infos_by_file(legacy_infos)
        return [
            project_file_info(
                file,
                by_file[file.id],
                legacy_by_file[file.id],
            )
            for file in metadata
        ]

    async def get_deletion_preview(self, file_id: UUID) -> FileDeletionPreview:
        owner = self._owner()
        metadata = await self.repo.get_by_id_and_owner_for_lifecycle(
            file_id=file_id,
            owner=owner,
        )
        if metadata is None:
            raise NotFoundException()
        family_ids = await self._usage.list_family(
            root_file_id=file_id,
            tenant_id=owner.tenant_id,
        )
        if not family_ids:
            raise NotFoundException()
        return await self._deletion_preview(
            file_id=file_id,
            family_ids=family_ids,
        )

    async def delete_file(self, id: UUID) -> FileInfo:
        owner = self._owner()
        async with self._write_transaction():
            metadata = await self.repo.get_by_id_and_owner_for_lifecycle(
                file_id=id,
                owner=owner,
            )
            if metadata is None:
                raise NotFoundException()
            family_ids = await self._usage.lock_family(
                root_file_id=id,
                tenant_id=owner.tenant_id,
            )
            if not family_ids:
                raise NotFoundException()
            preview = await self._deletion_preview(
                file_id=id,
                family_ids=family_ids,
            )
            if not preview.can_delete:
                raise FileInUseError(preview)

            info = await self._file_info(metadata)
            deleted = await self.repo.delete_by_owner_for_lifecycle(
                id=id,
                owner=owner,
            )
            if deleted is None:
                raise NotFoundException()
            return info

    async def _deletion_preview(
        self,
        *,
        file_id: UUID,
        family_ids: list[UUID],
    ) -> FileDeletionPreview:
        usage = {
            item.kind: item.count
            for item in await self._usage.count_product_usage(family_ids)
        }
        blockers = [
            FileUsageSummary(kind=kind, count=usage[kind])
            for kind in FileUsageKind
            if kind in usage
        ]
        return FileDeletionPreview(
            file_id=file_id,
            can_delete=not blockers,
            affected_file_count=len(family_ids),
            blockers=blockers,
            flow_versions=(
                await self._usage.list_flow_version_holders(family_ids)
                if FileUsageKind.FLOW_VERSION in usage
                else []
            ),
        )

    async def get_file_content(
        self,
        file_id: UUID,
        *,
        include_text_original_bytes: bool = False,
    ) -> File:
        metadata = await self.repo.get_by_id(file_id=file_id)
        self._require_owner(metadata, action="read_content")
        return (
            await self._hydrate_files(
                [metadata],
                include_text_original_bytes=include_text_original_bytes,
            )
        )[0]

    async def get_audio_download(self, file_id: UUID) -> FileDownload:
        metadata = await self.repo.get_by_id(file_id=file_id)
        self._require_owner(metadata, action="read_content")
        if metadata.file_type is not FileType.AUDIO:
            raise ValueError("File needs to be an audio file")
        references = await self.repo.get_content_references([file_id])
        original = self._first_reference(references, FileContentVariant.ORIGINAL)
        if original is None:
            return await self._open_legacy_audio_download(metadata, range_header=None)
        return await self._open_download(
            metadata, original, range_header=None, require_local_path=True
        )

    async def get_owned_file_for_key_share(
        self,
        file_id: UUID,
        *,
        include_text_original_bytes: bool = False,
    ) -> File:
        """Fence deletion while an owned File is adopted by another resource."""

        metadata = await self.repo.get_by_id_and_owner_for_key_share(
            file_id=file_id,
            owner=self._owner(),
        )
        if metadata is None:
            raise NotFoundException()
        return (
            await self._hydrate_files(
                [metadata],
                include_text_original_bytes=include_text_original_bytes,
            )
        )[0]

    async def save_transcription(self, file_id: UUID, transcription: str) -> str:
        owner = self._owner()
        async with self._write_transaction():
            metadata = await self.repo.get_by_id_for_update(file_id)
            self._require_owner(metadata, action="update")
            if metadata.file_type is not FileType.AUDIO:
                raise ValueError("Only audio files can own a transcription")

            references = await self.repo.get_content_references([file_id])
            existing = self._first_reference(
                references,
                FileContentVariant.TRANSCRIPTION,
            )
            if existing is not None:
                return (await self._read_bytes(metadata, existing)).decode("utf-8")

            legacy = await self.repo.get_legacy_content(
                {file_id: {FileContentVariant.TRANSCRIPTION}}
            )
            if legacy:
                return legacy[0].payload.decode("utf-8")

            payload = transcription.encode("utf-8")
            async with self._object_content.capture_for_target(
                _bytes_source(payload),
                storage_kind=StorageKind.POSTGRES_INLINE,
                declared_media_type="text/plain",
                verified_media_type="text/plain",
            ) as captured:
                prepared = await self._object_content.prepare_in_transaction(
                    self.repo.session,
                    intent=ContentIntent(
                        tenant_id=metadata.tenant_id,
                        created_by_user_id=owner.created_by_user_id,
                        access_class=ContentAccessClass.PRIVATE_RESOURCE,
                        idempotency_key=f"file:{metadata.id}:transcription:0",
                        producer_receipt=f"file:{metadata.id}:transcription:0",
                    ),
                    content=captured,
                    storage_kind=StorageKind.POSTGRES_INLINE,
                )
                await self.repo.add_content_reference(
                    file_id=metadata.id,
                    content_id=prepared.id,
                    variant=FileContentVariant.TRANSCRIPTION,
                )
        return transcription

    async def get_download_no_auth(
        self,
        file_id: UUID,
        *,
        tenant_id: UUID,
        range_header: str | None = None,
    ) -> FileDownload:
        session = self.repo.session
        if session.in_transaction():
            raise RuntimeError("File downloads require a non-ambient transaction")
        async with session.begin():
            metadata = await self.repo.get_by_id(
                file_id=file_id,
                tenant_id=tenant_id,
            )
            references = await self.repo.get_content_references([file_id])
            if (
                metadata.file_type is FileType.AUDIO
                and self._first_reference(references, FileContentVariant.ORIGINAL)
                is None
            ):
                legacy_audio_info = await self._legacy_audio_info(metadata.id)
                if legacy_audio_info is not None:
                    return await self._open_legacy_audio_download(
                        metadata,
                        range_header=range_header,
                        info=legacy_audio_info,
                    )
                legacy_content = []
            else:
                legacy_content = await self._legacy_primary_content(
                    metadata,
                    references,
                )
            reference = self._primary_content(
                metadata,
                references,
                legacy_content,
            )
        return await self._open_download(
            metadata,
            reference,
            range_header=range_header,
        )

    async def ensure_original_available(self, file_id: UUID) -> FileMetadata:
        metadata = await self.repo.get_by_id(file_id=file_id)
        self._require_owner(metadata, action="read")
        references = await self.repo.get_content_references([file_id])
        if self._first_reference(references, FileContentVariant.ORIGINAL) is not None:
            return metadata
        legacy_original_available = any(
            info.original_available
            for info in await self.repo.get_legacy_infos([file_id])
        )
        if not legacy_original_available:
            raise FileOriginalNotFoundError()
        return metadata

    async def get_original_download_no_auth(
        self,
        file_id: UUID,
        *,
        tenant_id: UUID,
        range_header: str | None = None,
    ) -> FileDownload:
        session = self.repo.session
        if session.in_transaction():
            raise RuntimeError("File downloads require a non-ambient transaction")
        async with session.begin():
            metadata = await self.repo.get_by_id(
                file_id=file_id,
                tenant_id=tenant_id,
            )
            references = await self.repo.get_content_references([file_id])
            if (
                metadata.file_type is FileType.AUDIO
                and self._first_reference(references, FileContentVariant.ORIGINAL)
                is None
            ):
                return await self._open_legacy_audio_download(
                    metadata,
                    range_header=range_header,
                )
            legacy_content = (
                []
                if self._first_reference(references, FileContentVariant.ORIGINAL)
                is not None
                else await self.repo.get_legacy_content(
                    {file_id: {FileContentVariant.ORIGINAL}}
                )
            )
            reference = self._original_content(
                references,
                legacy_content,
                metadata.file_type,
            )
        return await self._open_download(
            metadata,
            reference,
            range_header=range_header,
        )

    async def _open_download(
        self,
        metadata: FileMetadata,
        reference: FileContentReferenceRecord | LegacyFileContentRecord,
        *,
        range_header: str | None,
        require_local_path: bool = False,
    ) -> FileDownload:
        if isinstance(reference, LegacyFileContentRecord):
            # Legacy non-audio storage cannot select a range; HTTP permits returning the complete representation.
            return self._open_legacy_download(metadata, reference)

        self._parse_requested_range(range_header, size_bytes=reference.size_bytes)
        grant = ContentReadGrant(
            content_id=reference.content_id,
            tenant_id=metadata.tenant_id,
            access_class=reference.access_class,
        )

        opened = await detach_content_read(
            self._object_content.open_content(
                grant,
                range_header=range_header,
                require_local_path=require_local_path,
            )
        )

        return FileDownload(
            file_id=metadata.id,
            tenant_id=metadata.tenant_id,
            chunks=opened.chunks,
            content_length=opened.content_length,
            media_type=opened.media_type,
            filename=(
                self._legacy_text_filename(metadata.name)
                if reference.variant is FileContentVariant.EXTRACTED_TEXT
                else metadata.name
            ),
            sha256=reference.sha256,
            content_range=opened.content_range,
            range_supported=True,
            _close=opened.aclose,
            verified_path=opened.verified_path,
        )

    def _open_legacy_download(
        self,
        metadata: FileMetadata,
        content: LegacyFileContentRecord,
    ) -> FileDownload:
        async def stream() -> AsyncGenerator[bytes]:
            yield content.payload

        async def close() -> None:
            return None

        return FileDownload(
            file_id=metadata.id,
            tenant_id=metadata.tenant_id,
            chunks=stream(),
            content_length=content.size_bytes,
            media_type=content.media_type,
            filename=(
                self._legacy_text_filename(metadata.name)
                if content.variant is FileContentVariant.EXTRACTED_TEXT
                else metadata.name
            ),
            sha256=content.sha256,
            content_range=None,
            range_supported=metadata.file_type is FileType.AUDIO,
            _close=close,
        )

    async def _open_legacy_audio_download(
        self,
        metadata: FileMetadata,
        *,
        range_header: str | None,
        info: LegacyFileInfoRecord | None = None,
    ) -> FileDownload:
        if info is None:
            info = await self._legacy_audio_info(metadata.id)
        if info is None:
            raise NotFoundException(f"File {metadata.id} has no durable content")
        selected_range = self._parse_requested_range(
            range_header,
            size_bytes=info.size_bytes,
        )
        content = await self.repo.get_legacy_audio_slice(
            metadata.id,
            selected_range,
        )
        if content is None:
            raise NotFoundException(f"File {metadata.id} has no durable content")
        return self._legacy_audio_file_download(
            metadata,
            content,
            sha256=info.sha256,
            selected_range=selected_range,
        )

    @staticmethod
    def _legacy_audio_file_download(
        metadata: FileMetadata,
        content: LegacyAudioSlice,
        *,
        sha256: bytes,
        selected_range: ByteRange | None,
    ) -> FileDownload:
        async def stream() -> AsyncGenerator[bytes]:
            yield content.payload

        async def close() -> None:
            return None

        return FileDownload(
            file_id=metadata.id,
            tenant_id=metadata.tenant_id,
            chunks=stream(),
            content_length=len(content.payload),
            media_type=content.media_type,
            filename=metadata.name,
            sha256=sha256,
            content_range=(
                None if selected_range is None else selected_range.response_header
            ),
            range_supported=True,
            _close=close,
        )

    async def _legacy_audio_info(self, file_id: UUID) -> LegacyFileInfoRecord | None:
        return next(
            (
                info
                for info in await self.repo.get_legacy_infos([file_id])
                if info.variant is FileContentVariant.ORIGINAL
            ),
            None,
        )

    @staticmethod
    def _parse_requested_range(
        range_header: str | None,
        *,
        size_bytes: int,
    ) -> ByteRange | None:
        if range_header is None:
            return None
        try:
            return ByteRange.parse(range_header, size_bytes=size_bytes)
        except InvalidContentRangeError as exc:
            raise FileContentRangeError(
                str(exc),
                total_size=size_bytes,
            ) from exc

    @staticmethod
    def _legacy_text_filename(filename: str) -> str:
        stem, separator, _extension = filename.rpartition(".")
        return f"{stem}.txt" if separator else f"{filename}.txt"

    async def _file_info(self, metadata: FileMetadata) -> FileInfo:
        references = await self.repo.get_content_references([metadata.id])
        legacy_infos = await self.repo.get_legacy_infos([metadata.id])
        return project_file_info(metadata, references, legacy_infos)

    async def _project_public_files(
        self,
        metadata: list[FileMetadata],
    ) -> list[FilePublic]:
        references = await self.repo.get_content_references(
            [file.id for file in metadata]
        )
        by_file = self._references_by_file(references)
        legacy_infos = await self.repo.get_legacy_infos([file.id for file in metadata])
        legacy_info_by_file = {info.file_id: info for info in legacy_infos}
        transcription_requests = {
            file.id: {FileContentVariant.TRANSCRIPTION}
            for file in metadata
            if self._first_reference(
                by_file[file.id],
                FileContentVariant.TRANSCRIPTION,
            )
            is None
        }
        legacy_content = await self.repo.get_legacy_content(transcription_requests)
        legacy_by_file = self._legacy_content_by_file(legacy_content)
        transcription_by_file: dict[
            UUID,
            FileContentReferenceRecord | LegacyFileContentRecord,
        ] = {}
        grants: list[ContentReadGrant] = []
        for file in metadata:
            transcription_reference = select_file_content_variant(
                by_file[file.id],
                legacy_by_file[file.id],
                FileContentVariant.TRANSCRIPTION,
            )
            if transcription_reference is None:
                continue
            transcription_by_file[file.id] = transcription_reference
            if isinstance(transcription_reference, FileContentReferenceRecord):
                grants.append(
                    ContentReadGrant(
                        content_id=transcription_reference.content_id,
                        tenant_id=file.tenant_id,
                        access_class=transcription_reference.access_class,
                    )
                )
        payloads = await self._object_content.read_content_bytes(grants)

        projected: list[FilePublic] = []
        for file in metadata:
            file_references = by_file[file.id]
            file_legacy_info = legacy_info_by_file.get(file.id)
            info = project_file_info(
                file,
                file_references,
                [] if file_legacy_info is None else [file_legacy_info],
            )
            transcription_reference = transcription_by_file.get(file.id)
            transcription = (
                None
                if transcription_reference is None
                else (
                    transcription_reference.payload
                    if isinstance(transcription_reference, LegacyFileContentRecord)
                    else payloads[transcription_reference.content_id]
                ).decode("utf-8")
            )
            projected.append(
                FilePublic(
                    **info.model_dump(),
                    transcription=transcription,
                    # Same readability rule as the loader's
                    # ``original_available``: a stored original counts only
                    # while this deployment can serve its bytes.
                    has_download_reference=(
                        file.file_type is FileType.TEXT
                        and (
                            readable_original_reference(
                                file.file_type,
                                file_references,
                                object_store_configured=(
                                    self._object_content.object_store_configured
                                ),
                            )
                            is not None
                            or (
                                file_legacy_info is not None
                                and file_legacy_info.original_available
                            )
                        )
                    ),
                )
            )
        return projected

    async def _hydrate_files(
        self,
        metadata: list[FileMetadata],
        *,
        include_transcription: bool = True,
        include_text_original_bytes: bool = False,
    ) -> list[File]:
        loaded = await self._content_loader.load(
            metadata,
            include_transcription=include_transcription,
            include_text_original_bytes=include_text_original_bytes,
        )
        return [loaded[file.id] for file in metadata]

    async def _read_bytes(
        self,
        file: FileMetadata,
        reference: FileContentReferenceRecord,
    ) -> bytes:
        grant = ContentReadGrant(
            content_id=reference.content_id,
            tenant_id=file.tenant_id,
            access_class=reference.access_class,
        )
        async with self._object_content.open_content(grant) as opened:
            return b"".join([chunk async for chunk in opened.chunks])

    @staticmethod
    def _references_by_file(
        references: list[FileContentReferenceRecord],
    ) -> defaultdict[UUID, list[FileContentReferenceRecord]]:
        by_file: defaultdict[UUID, list[FileContentReferenceRecord]] = defaultdict(list)
        for reference in references:
            by_file[reference.file_id].append(reference)
        return by_file

    @staticmethod
    def _legacy_content_by_file(
        contents: list[LegacyFileContentRecord],
    ) -> defaultdict[UUID, list[LegacyFileContentRecord]]:
        by_file: defaultdict[UUID, list[LegacyFileContentRecord]] = defaultdict(list)
        for content in contents:
            by_file[content.file_id].append(content)
        return by_file

    @staticmethod
    def _legacy_infos_by_file(
        infos: list[LegacyFileInfoRecord],
    ) -> defaultdict[UUID, list[LegacyFileInfoRecord]]:
        by_file: defaultdict[UUID, list[LegacyFileInfoRecord]] = defaultdict(list)
        for info in infos:
            by_file[info.file_id].append(info)
        return by_file

    async def _legacy_primary_content(
        self,
        file: FileMetadata,
        references: list[FileContentReferenceRecord],
    ) -> list[LegacyFileContentRecord]:
        variant = legacy_primary_file_variant(
            file.file_type,
            parent_file_id=file.parent_file_id,
        )
        for preferred_variant in primary_file_variants(file.file_type):
            if self._first_reference(references, preferred_variant) is not None:
                return []
            if preferred_variant is variant:
                break
        return await self.repo.get_legacy_content({file.id: {variant}})

    @staticmethod
    def _first_reference(
        references: list[FileContentReferenceRecord],
        variant: FileContentVariant,
    ) -> FileContentReferenceRecord | None:
        return next(
            (reference for reference in references if reference.variant is variant),
            None,
        )

    def _primary_content(
        self,
        file: FileMetadata,
        references: list[FileContentReferenceRecord],
        legacy_content: list[LegacyFileContentRecord],
    ) -> FileContentReferenceRecord | LegacyFileContentRecord:
        reference = select_primary_file_content(
            file.file_type,
            references,
            legacy_content,
        )
        if reference is not None:
            return reference
        raise NotFoundException(f"File {file.id} has no durable content")

    @staticmethod
    def _original_content(
        references: list[FileContentReferenceRecord],
        legacy_content: list[LegacyFileContentRecord],
        file_type: FileType = FileType.TEXT,
    ) -> FileContentReferenceRecord | LegacyFileContentRecord:
        # Same variant list as the loader's ``original_available`` flag, so a
        # file the prompt references as downloadable is always servable here.
        for variant in original_download_variants(file_type):
            reference = select_file_content_variant(
                references,
                legacy_content,
                variant,
            )
            if reference is not None:
                return reference
        raise FileOriginalNotFoundError()

    def _require_owner(self, file: FileMetadata, *, action: str) -> None:
        if self._owner().matches(file):
            return
        raise UnauthorizedException(
            "You can only access files you own.",
            code="forbidden_action",
            context={
                "resource_type": "file",
                "action": action,
                "auth_layer": "domain_policy",
            },
        )

    def _owner(self) -> FileOwner:
        if self._explicit_owner is not None:
            return self._explicit_owner
        user = self._authenticated_user()
        if not is_service_api_key(user):
            return FileOwner(
                tenant_id=user.tenant_id,
                owner_type=PrincipalType.USER,
                owner_user_id=user.id,
            )

        key = user.active_api_key
        if key is None or key.service_principal_id is None:
            raise UnauthorizedException("Service key owner identity is unavailable")
        return FileOwner(
            tenant_id=user.tenant_id,
            owner_type=PrincipalType.SERVICE_KEY,
            owner_service_id=key.service_principal_id,
        )

    def _authenticated_user(self) -> UserInDB:
        if self.user is None:
            raise UnauthorizedException("Authentication is required")
        return self.user
