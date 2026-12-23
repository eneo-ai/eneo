"""Keeping a synced table's original bytes beside its indexed text.

Decides whether the bytes of one downloaded file can be stored (storage
admission, object store, quota) and how they relate to the original already
attached to the document. It writes no document: publication belongs to
SharePointIndex. A refusal never fails the item; it leaves a note in the sync
log and the file is indexed as text.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from enum import Enum
from typing import TYPE_CHECKING
from uuid import uuid4

from eneo.info_blobs.info_blob import (
    CapturedKnowledgeOriginal,
    PreparedKnowledgeOriginal,
)
from eneo.info_blobs.originals import prepared_knowledge_original
from eneo.integration.domain.skip_reasons import OriginalNotKeptCause, skipped_by_code
from eneo.integration.infrastructure.content_service.originals import (
    original_media_type,
)
from eneo.integration.infrastructure.content_service.types import SyncStats
from eneo.main.exceptions import QuotaExceededException
from eneo.main.logging import get_logger
from eneo.object_content.content import ObjectContentError
from eneo.object_content.deployment_policy import (
    UploadAdmissionSnapshot,
    load_upload_admission_snapshot,
)
from eneo.object_content.runtime import object_content_runtime

if TYPE_CHECKING:
    from eneo.info_blobs.info_blob_repo import InfoBlobOriginal
    from eneo.info_blobs.info_blob_service import InfoBlobService
    from eneo.integration.infrastructure.content_service.utils import (
        DownloadedOriginal,
    )
    from eneo.object_content.content_service import ObjectContentService


logger = get_logger(__name__)


class AttachedOriginal(Enum):
    """How the active version's original relates to the downloaded file."""

    # The attached bytes are the file's bytes (or there is nothing to compare).
    CURRENT = "current"
    # Retained new bytes differ from the attached ones: publish, attach them.
    REPLACE = "replace"
    # The file changed but its bytes were not retained: the attached original
    # would serve the previous table, so it has to go.
    STALE = "stale"


def attached_original_state(
    attached: InfoBlobOriginal | None,
    original: PreparedKnowledgeOriginal | None,
    incoming_sha: bytes | None,
) -> AttachedOriginal:
    """How the active version's original relates to the file just downloaded.

    ``incoming_sha`` is the digest of the downloaded bytes, whether or not
    they could be retained as ``original``.
    """
    if original is not None:
        incoming_sha = original.captured.sha256
    if incoming_sha is None:
        # No bytes by policy (not a tabular file): nothing to compare.
        return AttachedOriginal.CURRENT
    attached_sha = attached.sha256 if attached is not None and attached.usable else None
    if attached_sha == incoming_sha:
        return AttachedOriginal.CURRENT
    if original is not None:
        return AttachedOriginal.REPLACE
    if attached_sha is None:
        return AttachedOriginal.CURRENT
    return AttachedOriginal.STALE


async def _byte_chunks(
    data: bytes, chunk_size: int = 256 * 1024
) -> AsyncGenerator[bytes]:
    for start in range(0, len(data), chunk_size):
        yield data[start : start + chunk_size]


class SharePointOriginals:
    """One sync's access to the content store. Without one, only text is kept."""

    def __init__(
        self,
        info_blob_service: InfoBlobService,
        object_content: ObjectContentService | None,
    ) -> None:
        self.info_blob_service = info_blob_service
        self.object_content = object_content
        self._admission: UploadAdmissionSnapshot | None = None

    async def _upload_admission(self) -> UploadAdmissionSnapshot:
        """The deployment's storage target and knowledge-file limit, read once per sync."""
        if self._admission is None:
            self._admission = await load_upload_admission_snapshot(
                self.info_blob_service.repo.session,
                inline_maximum_bytes=object_content_runtime.inline_maximum_bytes,
                object_store_maximum_bytes=(
                    object_content_runtime.object_store_maximum_bytes
                ),
                object_store_revision=(
                    object_content_runtime.object_store_configuration_revision
                ),
            )
        return self._admission

    @staticmethod
    def _note_not_kept(
        stats: SyncStats, filename: str, cause: OriginalNotKeptCause
    ) -> None:
        # The document is still indexed, so this is a note, not a skipped item.
        stats["skipped_details"].append(
            skipped_by_code(filename, "original_not_kept", cause=cause)
        )

    @asynccontextmanager
    async def prepared(
        self, download: DownloadedOriginal, *, stats: SyncStats
    ) -> AsyncGenerator[PreparedKnowledgeOriginal | None]:
        """Capture ``download`` as a publishable original, or yield None.

        The capture (and, for an object store, its upload lease) lives for the
        block, so the caller publishes inside it.
        """
        filename = download.file_name
        media_type = original_media_type(filename, download.content_type)
        if media_type is None or self.object_content is None:
            yield None
            return
        async with AsyncExitStack() as stack:
            prepared: PreparedKnowledgeOriginal | None = None
            try:
                admission = await self._upload_admission()
                maximum = admission.knowledge_file_maximum_bytes
                if len(download.data) > maximum:
                    self._note_not_kept(stats, filename, "file_size")
                else:
                    target = admission.new_write_storage_target
                    await self.object_content.ensure_target_ready(
                        target, object_store_revision=admission.object_store_revision
                    )
                    captured = await stack.enter_async_context(
                        self.object_content.capture_for_target(
                            _byte_chunks(download.data),
                            storage_kind=target,
                            declared_media_type=media_type,
                            verified_media_type=media_type,
                            business_maximum_bytes=maximum,
                            object_store_revision=admission.object_store_revision,
                        )
                    )
                    prepared = await stack.enter_async_context(
                        prepared_knowledge_original(
                            object_content=self.object_content,
                            captured_original=CapturedKnowledgeOriginal(
                                job_id=uuid4(),
                                original_filename=filename[:255],
                                policy_revision=admission.policy_revision,
                                storage_kind=target,
                                captured=captured,
                            ),
                        )
                    )
            except (ObjectContentError, ValueError) as exc:
                logger.warning(
                    "Original of a synced file not kept, indexing text only (%s)",
                    type(exc).__name__,
                )
                self._note_not_kept(stats, filename, "storage")
                prepared = None
            yield prepared

    async def fits_quota(
        self,
        original: PreparedKnowledgeOriginal,
        *,
        text: str,
        filename: str,
        stats: SyncStats,
        replaces: InfoBlobOriginal | None = None,
    ) -> bool:
        """Whether keeping ``original`` stays within the tenant's retained size.

        Quota is otherwise enforced when the whole sync commits, where one
        oversized original would roll back every document. Checking per item
        lets the sync keep the text and drop only the bytes.

        Only the growth counts. Unchanged bytes share the stored object, and a
        changed table releases the bytes the superseded version held, so a
        same-size edit near the quota is not dropped (and the old table not
        left attached) because its replacement was charged as new storage.
        """
        if (
            replaces is not None
            and replaces.usable
            and replaces.sha256 == original.captured.sha256
        ):
            new_bytes = 0
        else:
            released = replaces.size_bytes if replaces is not None else 0
            new_bytes = max(original.captured.size_bytes - released, 0)
        try:
            await self.info_blob_service.quota_service.ensure_capacity(
                new_bytes + len(text.encode("utf-8"))
            )
        except QuotaExceededException:
            self._note_not_kept(stats, filename, "quota")
            return False
        return True
