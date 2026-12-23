from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Optional, TypeVar
from uuid import UUID

from eneo.actors import SpaceAction, SpaceResourceType
from eneo.admin.quota_service import QuotaService, enforce_quota_on_commit
from eneo.authentication.auth_models import ApiKeyScopeType
from eneo.groups_legacy.group_service import GroupService
from eneo.info_blobs.info_blob import (
    CapturedKnowledgeOriginal,
    InfoBlobAdd,
    InfoBlobInDB,
    InfoBlobInDBNoText,
    InfoBlobMetadataFilter,
    InfoBlobMetadataFilterPublic,
    InfoBlobOriginalUnavailableError,
    InfoBlobUpdate,
    PreparedKnowledgeOriginal,
)
from eneo.info_blobs.info_blob_repo import (
    InfoBlobPublication,
    InfoBlobRepository,
    WebsiteContentFolderPage,
    WebsiteInfoBlobPage,
)
from eneo.main.exceptions import (
    BadRequestException,
    NameCollisionException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.object_content.content import (
    ContentAccessClass,
    ContentIntent,
    ContentReadGrant,
    StorageKind,
)
from eneo.object_content.content_repository import PreparedContent
from eneo.object_content.content_service import (
    ObjectContentService,
    detach_content_read,
)
from eneo.spaces.utils.space_utils import effective_space_ids
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.actors import ActorManager
    from eneo.actors.actors.space_actor import SpaceActor
    from eneo.embedding_models.domain.embedding_model import EmbeddingModel
    from eneo.embedding_models.infrastructure.datastore import Datastore
    from eneo.spaces.space_repo import SpaceRepository
    from eneo.spaces.space_service import SpaceService
    from eneo.websites.infrastructure.update_website_size_service import (
        UpdateWebsiteSizeService,
    )


InfoBlobT = TypeVar("InfoBlobT", bound=InfoBlobInDBNoText)


@dataclass(frozen=True, slots=True)
class _PublicationMatch:
    publication: InfoBlobPublication | None
    same_searchable_content: bool
    same_original: bool


@dataclass(frozen=True, slots=True)
class InfoBlobDownload:
    chunks: AsyncGenerator[bytes, None]
    content_length: int
    media_type: str
    filename: str
    sha256: bytes
    _close: Callable[[], Awaitable[None]]

    async def aclose(self) -> None:
        await self._close()


async def open_info_blob_original_download(
    *,
    repo: InfoBlobRepository,
    object_content: ObjectContentService,
    info_blob_id: UUID,
    expected_tenant_id: UUID,
) -> InfoBlobDownload:
    session = repo.session
    if session.in_transaction():
        raise RuntimeError("InfoBlob downloads require a non-ambient transaction")
    async with session.begin():
        reference = await repo.get_original(info_blob_id)
        if reference is None or not reference.usable:
            raise InfoBlobOriginalUnavailableError()
        if reference.tenant_id != expected_tenant_id:
            raise UnauthorizedException("Token not valid for this InfoBlob")
    opened = await detach_content_read(
        object_content.open_content(
            ContentReadGrant(
                content_id=reference.content_id,
                tenant_id=reference.tenant_id,
                access_class=reference.access_class,
            )
        )
    )

    return InfoBlobDownload(
        chunks=opened.chunks,
        content_length=opened.content_length,
        media_type=opened.media_type,
        filename=reference.original_filename,
        sha256=reference.sha256,
        _close=opened.aclose,
    )


def _can_read_source_in(actor: "SpaceActor", info_blob: InfoBlobInDB) -> bool:
    """A space grants a fallback read only if the tenant permission for the
    blob's source type allows reading it, so a permission an administrator
    removed (``collections``) is not bypassed by reading a document by id.
    The space role is already covered by ``can_read_info_blobs``; website and
    integration reads need no tenant permission by existing design."""
    if info_blob.group_id is not None:
        resource_type = SpaceResourceType.COLLECTION
    elif info_blob.website_id is not None:
        resource_type = SpaceResourceType.WEBSITE
    elif info_blob.integration_knowledge_id is not None:
        resource_type = SpaceResourceType.INTEGRATION_KNOWLEDGE
    else:
        return False
    return actor.tenant_permits(action=SpaceAction.READ, resource_type=resource_type)


class InfoBlobService:
    def __init__(
        self,
        *,
        repo: InfoBlobRepository,
        space_repo: "SpaceRepository",
        user: UserInDB,
        quota_service: QuotaService,
        group_service: GroupService,
        update_website_size_service: "UpdateWebsiteSizeService",
        space_service: "SpaceService",
        actor_manager: "ActorManager",
        datastore: "Datastore",
        object_content: ObjectContentService,
    ) -> None:
        super().__init__()
        self.repo = repo
        self.space_repo = space_repo
        self.group_service = group_service
        self.update_website_size_service = update_website_size_service
        self.user = user
        self.quota_service = quota_service
        self.space_service = space_service
        self.actor_manager = actor_manager
        self.datastore = datastore
        self.object_content = object_content

    async def _prepare_original(
        self,
        info_blob: InfoBlobAdd,
        original: PreparedKnowledgeOriginal,
    ) -> PreparedContent:
        intent = ContentIntent(
            tenant_id=info_blob.tenant_id,
            created_by_user_id=info_blob.user_id,
            access_class=ContentAccessClass.PRIVATE_RESOURCE,
            idempotency_key=f"knowledge-original-job:{original.job_id}",
            producer_receipt=(
                f"knowledge-job:{original.job_id}:original:"
                f"policy-revision:{original.policy_revision}"
            ),
        )
        if original.storage_kind is StorageKind.POSTGRES_INLINE:
            return await self.object_content.prepare_in_transaction(
                self.repo.session,
                intent=intent,
                content=original.captured,
                storage_kind=original.storage_kind,
            )

        assert original.publication is not None
        (prepared,) = await self.object_content.adopt_verified_in_transaction(
            self.repo.session,
            intents=(intent,),
            contents=(original.captured,),
            publication=original.publication,
        )
        return prepared

    async def precheck_knowledge_upload_capacity(
        self,
        *,
        group_id: UUID,
        title: str,
        embedding_model_id: UUID,
        original: CapturedKnowledgeOriginal,
    ) -> None:
        """Reject known quota failures before costly processing.

        This is deliberately weaker than the final transactional check. An
        identical retained original bypasses it so exact refreshes and repairs
        remain possible at full quota. Otherwise the upload is credited with
        the search data of the version it would replace; final publication
        stays authoritative.
        """
        active = await self.repo.find_active_upload(
            group_id=group_id,
            title=title,
            original_sha256=original.captured.sha256,
        )
        if active is None:
            await self.quota_service.ensure_capacity(original.captured.size_bytes)
            return
        if (
            active.embedding_model_id == embedding_model_id
            and active.original_sha256 == original.captured.sha256
        ):
            return
        await self.quota_service.ensure_capacity(
            original.captured.size_bytes,
            released=await self.repo.releasable_search_bytes([active.info_blob_id]),
        )

    async def precheck_knowledge_publication_capacity(
        self,
        info_blob: InfoBlobAdd,
        *,
        embedding_model: "EmbeddingModel",
        original: CapturedKnowledgeOriginal,
    ) -> None:
        """Reject combined original and text growth before remote publication.

        Chunks and concurrent quota changes remain protected by the final
        transactional check. Exact refreshes and repairs add no retained size
        and therefore bypass this preliminary check.
        """
        text_bytes = info_blob.text.encode("utf-8")
        if info_blob.content_hash is None:
            info_blob.content_hash = sha256(text_bytes).digest()

        async with self.repo.session.begin_nested():
            match = await self._lock_publication_match(
                info_blob,
                embedding_model=embedding_model,
                original=original,
            )
            if match.same_searchable_content and match.same_original:
                return
            replaced = match.publication.info_blob if match.publication else None
            await self.quota_service.ensure_capacity(
                original.captured.size_bytes + len(text_bytes),
                released=(
                    await self.repo.releasable_search_bytes([replaced.id])
                    if replaced is not None
                    else None
                ),
            )

    async def _lock_publication_match(
        self,
        info_blob: InfoBlobAdd,
        *,
        embedding_model: "EmbeddingModel",
        original: CapturedKnowledgeOriginal | None,
    ) -> _PublicationMatch:
        original_sha256 = original.captured.sha256 if original is not None else None
        await self.repo.lock_publication_identity(
            info_blob,
            original_sha256=original_sha256,
        )
        active_publication = await self.repo.get_active_for_publication(
            info_blob,
            original_sha256=original_sha256,
        )
        active = (
            active_publication.info_blob if active_publication is not None else None
        )
        same_searchable_content = (
            active is not None
            and active.content_hash == info_blob.content_hash
            and active.embedding_model_id == embedding_model.id
        )
        existing_original = (
            active_publication.original if active_publication is not None else None
        )
        same_original = (
            original is not None
            and existing_original is not None
            and existing_original.sha256 == original.captured.sha256
        )
        return _PublicationMatch(
            publication=active_publication,
            same_searchable_content=same_searchable_content,
            same_original=same_original,
        )

    async def _refresh_healthy_reupload(
        self,
        info_blob: InfoBlobAdd,
        *,
        active: InfoBlobInDB,
        original: CapturedKnowledgeOriginal,
    ) -> InfoBlobInDB:
        refreshed = await self.repo.refresh_publication_metadata(active.id, info_blob)
        await self.repo.refresh_original_filename(
            info_blob_id=active.id,
            original_filename=original.original_filename,
        )
        return refreshed

    async def try_refresh_healthy_reupload(
        self,
        info_blob: InfoBlobAdd,
        *,
        embedding_model: "EmbeddingModel",
        original: CapturedKnowledgeOriginal,
    ) -> InfoBlobInDB | None:
        if info_blob.content_hash is None:
            info_blob.content_hash = sha256(info_blob.text.encode("utf-8")).digest()

        async with self.repo.session.begin_nested():
            match = await self._lock_publication_match(
                info_blob,
                embedding_model=embedding_model,
                original=original,
            )
            if not match.same_searchable_content or not match.same_original:
                return None
            assert match.publication is not None
            if (
                match.publication.original is None
                or not match.publication.original.usable
            ):
                return None
            return await self._refresh_healthy_reupload(
                info_blob,
                active=match.publication.info_blob,
                original=original,
            )

    async def _get_actor(
        self, info_blob: Optional[InfoBlobInDB], group_id: Optional[UUID]
    ):
        if info_blob is None and group_id is None:
            raise ValueError("One of info_blob and group_id has to exist")

        if group_id is not None:
            space = await self.space_repo.get_space_by_collection(
                collection_id=group_id
            )

        else:
            assert info_blob is not None
            if info_blob.group_id is not None:
                space = await self.space_repo.get_space_by_collection(
                    info_blob.group_id
                )
            elif info_blob.website_id is not None:
                space = await self.space_repo.get_space_by_website(info_blob.website_id)
            elif info_blob.integration_knowledge_id is not None:
                space = await self.space_repo.get_space_by_integration_knowledge(
                    info_blob.integration_knowledge_id
                )
            else:
                raise ValueError("InfoBlob missing scope reference")

        return self.actor_manager.get_space_actor_from_space(space)

    async def _validate(
        self,
        info_blob: Optional[InfoBlobInDB],
        action: SpaceAction = SpaceAction.READ,
    ):
        if info_blob is None:
            raise NotFoundException("InfoBlob not found")

        await self._can_perform_action(
            info_blob=info_blob, group_id=None, action=action
        )

    async def _can_perform_action(
        self,
        info_blob: Optional[InfoBlobInDB] = None,
        group_id: Optional[UUID] = None,
        action: SpaceAction = SpaceAction.READ,
    ):
        actor = await self._get_actor(info_blob=info_blob, group_id=group_id)
        match action:
            case SpaceAction.READ:
                if actor.can_read_info_blobs():
                    return
                # Match UserService._enforce_api_key_scope: scoped blob requests
                # are bound to the source's owning space.
                key = self.user.active_api_key
                if info_blob is not None and (
                    key is None or key.scope_type == ApiKeyScopeType.TENANT
                ):
                    for access in await self.space_repo.get_info_blob_read_access(
                        info_blob
                    ):
                        candidate = self.actor_manager.get_space_actor(access)
                        if candidate.can_read_info_blobs() and _can_read_source_in(
                            candidate, info_blob
                        ):
                            return
                raise UnauthorizedException()
            case SpaceAction.CREATE:
                if not actor.can_create_info_blobs():
                    raise UnauthorizedException()
            case SpaceAction.EDIT:
                if not actor.can_edit_info_blobs():
                    raise UnauthorizedException(
                        "You do not have permission to edit this info blob."
                    )
            case SpaceAction.DELETE:
                if not actor.can_delete_info_blobs():
                    raise UnauthorizedException()
            case _:
                # Fail closed: an action this check does not know about must
                # not pass silently.
                raise UnauthorizedException(
                    "This action is not permitted on info blobs."
                )

    async def publish_info_blob_without_validation(
        self,
        info_blob: InfoBlobAdd,
        *,
        embedding_model: "EmbeddingModel",
        original: PreparedKnowledgeOriginal | None = None,
        attach_original_in_place: bool = False,
    ) -> InfoBlobInDB:
        """Publish ``info_blob`` as the active version of its source.

        Only the active version keeps a claim on original bytes: a superseded
        version releases its reference, and a new version whose bytes are
        unchanged shares the existing content object instead of storing a copy.

        An original arriving for unchanged text normally starts a new version,
        as a re-upload does. ``attach_original_in_place`` instead attaches it
        to the active version without re-embedding; synchronisation uses this
        when it starts retaining originals for documents it already indexed.
        """
        if info_blob.content_hash is None:
            info_blob.content_hash = sha256(info_blob.text.encode("utf-8")).digest()

        async with self.repo.session.begin_nested():
            match = await self._lock_publication_match(
                info_blob,
                embedding_model=embedding_model,
                original=original,
            )
            active_publication = match.publication
            active = (
                active_publication.info_blob if active_publication is not None else None
            )
            if match.same_searchable_content and original is None:
                assert active is not None
                return await self.repo.refresh_publication_metadata(
                    active.id, info_blob
                )

            existing_original = (
                active_publication.original if active_publication is not None else None
            )
            if match.same_searchable_content and match.same_original:
                assert active is not None
                assert original is not None
                assert existing_original is not None
                if existing_original.usable:
                    return await self._refresh_healthy_reupload(
                        info_blob,
                        active=active,
                        original=original,
                    )

                prepared = await self._prepare_original(info_blob, original)
                await self.repo.replace_original_reference(
                    info_blob_id=active.id,
                    content_id=prepared.id,
                    original_filename=original.original_filename,
                )
                await self.repo.refresh_publication_metadata(active.id, info_blob)
                return await self.update_info_blob_size(active.id)

            if (
                attach_original_in_place
                and match.same_searchable_content
                and original is not None
                and existing_original is None
            ):
                # Unchanged text that now comes with an original: attach it
                # to the active version without re-chunking or re-embedding.
                assert active is not None
                prepared = await self._prepare_original(info_blob, original)
                await self.repo.add_original_reference(
                    info_blob_id=active.id,
                    content_id=prepared.id,
                    original_filename=original.original_filename,
                )
                await self.repo.refresh_publication_metadata(active.id, info_blob)
                updated = await self.update_info_blob_size(active.id)
                await self.quota_service.ensure_capacity(0)
            else:
                source_id = active.source_id if active is not None else None
                if active is not None and not await self.repo.supersede(active.id):
                    raise RuntimeError(
                        "The active knowledge version changed during publish"
                    )

                releasable = (
                    await self.repo.releasable_search_bytes([active.id])
                    if active is not None
                    else {}
                )
                size_of_text = await self.quota_service.add_text(
                    info_blob.text, released=releasable
                )
                info_blob.size = size_of_text
                published = await self.repo.add(info_blob, source_id=source_id)
                await self.datastore.add(
                    info_blob=published,
                    embedding_model=embedding_model,
                )
                if original is not None:
                    if (
                        match.same_original
                        and existing_original is not None
                        and existing_original.usable
                    ):
                        # Same bytes behind new text: share the content object.
                        content_id = existing_original.content_id
                    else:
                        prepared = await self._prepare_original(info_blob, original)
                        content_id = prepared.id
                    await self.repo.add_original_reference(
                        info_blob_id=published.id,
                        content_id=content_id,
                        original_filename=original.original_filename,
                    )
                if active is not None:
                    if existing_original is not None:
                        # The superseded version keeps its text, not its bytes.
                        # Release after the new reference exists so a shared
                        # object never drops to zero references in between.
                        await self.repo.release_original_reference(active.id)
                        await self.update_info_blob_size(active.id)
                    await self.repo.release_replaced_search_data([active.id])
                updated = await self.update_info_blob_size(published.id)
                await self.quota_service.ensure_capacity(0)

        enforce_quota_on_commit(
            self.repo.session,
            tenant_id=info_blob.tenant_id,
            user_id=info_blob.user_id,
        )
        return updated

    async def add_info_blobs(
        self,
        group_id: UUID,
        info_blobs: list[InfoBlobAdd],
        *,
        embedding_model: "EmbeddingModel",
    ) -> list[InfoBlobInDB]:
        await self._can_perform_action(group_id=group_id, action=SpaceAction.CREATE)

        published = [
            await self.publish_info_blob_without_validation(
                blob,
                embedding_model=embedding_model,
            )
            for blob in info_blobs
        ]
        return await self._project_original_availability(published)

    async def update_info_blob(self, info_blob: InfoBlobUpdate):
        current_info_blob = await self.repo.get(info_blob.id)
        # Authorize on the stored blob before anything is written.
        await self._validate(current_info_blob, action=SpaceAction.EDIT)
        assert current_info_blob is not None

        if info_blob.title:
            if current_info_blob.group_id is None:
                raise BadRequestException(
                    "Cannot update title for info blobs without a group."
                )
            info_blob_with_same_name = await self.repo.get_by_title_and_group(
                info_blob.title, current_info_blob.group_id
            )

            if info_blob_with_same_name is not None:
                raise NameCollisionException(
                    "Info blob with same name already exists in the same group"
                )

        info_blob_updated = await self.repo.update(info_blob)

        return (await self._project_original_availability([info_blob_updated]))[0]

    async def release_original_without_validation(
        self, info_blob_id: UUID
    ) -> InfoBlobInDB:
        """Drop a version's original bytes while keeping its indexed text.

        For a synchronisation that learns the file changed but could not
        retain the new bytes: the attached original would otherwise keep
        serving the old table to the tools. The size is recomputed so quota
        accounting sees the release.
        """
        await self.repo.release_original_reference(info_blob_id)
        return await self.update_info_blob_size(info_blob_id)

    async def update_info_blob_size(self, info_blob_id: UUID):
        updated_info_blob = await self.repo.update_size(info_blob_id=info_blob_id)
        assert updated_info_blob is not None

        if updated_info_blob.group_id is not None:
            await self.group_service.update_group_size(updated_info_blob.group_id)
        if updated_info_blob.website_id is not None:
            await self.update_website_size_service.update_website_size(
                updated_info_blob.website_id
            )

        return updated_info_blob

    async def get_by_id(self, id: UUID):
        blob = await self.repo.get(id)

        await self._validate(blob)

        return (await self._project_original_availability([blob]))[0]

    async def _project_original_availability(
        self, blobs: list[InfoBlobT]
    ) -> list[InfoBlobT]:
        return await self.repo.hydrate_original_availability(blobs)

    async def ensure_original_available(self, info_blob_id: UUID) -> InfoBlobInDB:
        blob = await self.get_by_id(info_blob_id)
        if not blob.original_available:
            raise InfoBlobOriginalUnavailableError()
        return blob

    async def get_by_user(
        self,
        metadata_filter: InfoBlobMetadataFilter | None = None,
        space_id_filter: UUID | None = None,
    ):
        if space_id_filter is not None:
            info_blobs = await self.repo.get_by_user_and_space(
                user_id=self.user.id, space_ids=[space_id_filter]
            )
        else:
            info_blobs = await self.repo.get_by_user(user_id=self.user.id)

        if metadata_filter:
            filter_dict = metadata_filter.model_dump(exclude_none=True)

            def filter_func(item: InfoBlobInDBNoText) -> bool:
                item_dict = item.model_dump()
                return filter_dict.items() <= item_dict.items()

            info_blobs = [blob for blob in info_blobs if filter_func(blob)]

        return await self._project_original_availability(info_blobs)

    async def get_by_filter(
        self,
        metadata_filter: InfoBlobMetadataFilterPublic,
    ):
        metadata_filter_with_user = InfoBlobMetadataFilter(
            **metadata_filter.model_dump(exclude_none=True), user_id=self.user.id
        )
        return await self.get_by_user(metadata_filter_with_user)

    async def get_by_group(self, id: UUID) -> list[InfoBlobInDBNoText]:
        group = await self.group_service.get_group(id)
        return await self._project_original_availability(
            await self.repo.get_by_group(group.id)
        )

    async def _authorize_website_info_blobs(self, id: UUID) -> None:
        space = await self.space_service.get_space_by_website(website_id=id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_read_info_blobs():
            raise UnauthorizedException()

    async def get_by_website(self, id: UUID) -> list[InfoBlobInDBNoText]:
        await self._authorize_website_info_blobs(id)
        return await self._project_original_availability(
            await self.repo.get_by_website(website_id=id)
        )

    async def get_by_website_page(
        self,
        id: UUID,
        *,
        limit: int,
        cursor: UUID | None = None,
        q: str = "",
        prefix: str = "",
    ) -> WebsiteInfoBlobPage:
        await self._authorize_website_info_blobs(id)
        page = await self.repo.get_by_website_page(
            website_id=id,
            limit=limit,
            cursor=cursor,
            q=q,
            prefix=prefix,
        )
        return WebsiteInfoBlobPage(
            items=await self._project_original_availability(page.items),
            total_count=page.total_count,
            next_cursor=page.next_cursor,
        )

    async def get_website_folders(
        self,
        id: UUID,
        *,
        prefix: str = "",
        cursor: str | None = None,
        limit: int = 100,
    ) -> WebsiteContentFolderPage:
        await self._authorize_website_info_blobs(id)
        return await self.repo.get_website_folders(
            website_id=id, prefix=prefix, cursor=cursor, limit=limit
        )

    async def delete(self, id: UUID):
        # Fetch the blob first to validate authorization BEFORE deleting
        blob = await self.repo.get(id)

        # Validate authorization before performing deletion
        await self._validate(blob, action=SpaceAction.DELETE)

        # Only delete if authorization check passes
        info_blob_deleted = await self.repo.delete(id)
        return (await self._project_original_availability([info_blob_deleted]))[0]

    async def get_for_space(
        self, space_id: UUID, *, limit: int | None = None
    ) -> list[InfoBlobInDBNoText]:
        space = await self.space_repo.one(space_id)

        actor = self.actor_manager.get_space_actor_from_space(space)
        if not actor.can_read_info_blobs():
            raise UnauthorizedException()

        space_ids = effective_space_ids(space)

        return await self._project_original_availability(
            await self.repo.list_by_space_ids(  # type: ignore[attr-defined]
                space_ids=space_ids,
                include_groups=True,
                include_websites=True,
                include_integrations=True,
                limit=limit,
                order_desc=True,
            )
        )
