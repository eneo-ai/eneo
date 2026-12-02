from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.database.database import DatabaseSessionManager, sessionmanager
from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.app_table import AppRuns, Apps
from eneo.database.tables.files_table import Files
from eneo.database.tables.flow_tables import (
    FlowRuntimeUploadedFiles,
    Flows,
    FlowTemplateAssets,
    FlowVersionFileReferences,
)
from eneo.database.tables.object_content_table import (
    FileContentReferences,
    InlineContentPayloads,
    ObjectContents,
    ObjectStoreObjects,
)
from eneo.database.tables.questions_table import Questions, QuestionsFiles
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.users_table import Users
from eneo.files.file_models import (
    FileContentVariant,
    FileFlowVersionHolder,
    FileInUseError,
    FileType,
    FileUsageKind,
)
from eneo.files.file_repo import FileRepository
from eneo.files.file_retention import FileRetentionReason
from eneo.files.file_service import FileService
from eneo.files.file_usage import FileUsageRepository
from eneo.files.unused_file_cleanup import delete_unused_root_files
from eneo.flows.infrastructure.flow_run_history_purge_repo import (
    FlowRunHistoryPurgeRepository,
)
from eneo.flows.infrastructure.flow_version_repo import FlowVersionRepository
from eneo.object_content.content import (
    ContentAccessClass,
    ContentIntent,
    ContentReadGrant,
    ContentState,
    StorageKind,
    capture_content,
)
from eneo.object_content.content_service import ObjectContentService
from eneo.object_content.object_store_provider import ObjectStoreProvider
from eneo.object_content.reconciliation import ObjectContentReconciler
from eneo.object_content.s3_object_store import ObjectStoreNotFoundError
from eneo.sessions.sessions_repo import SessionRepository
from eneo.users.user import UserInDB
from tests.integration.data_retention.retention_support import run_registered_retention
from tests.integration.object_content.conftest import RealObjectStore
from tests.integration.object_content.test_file_family_visibility import (
    _add_pending_reference,
)
from tests.integration.test_unused_file_cleanup import _create_app_run, _payload_source


async def _owner_ids(database: DatabaseSessionManager) -> tuple[UUID, UUID]:
    async with database.session() as session, session.begin():
        row = (await session.execute(sa.select(Users.tenant_id, Users.id))).one()
        return row.tenant_id, row.id


async def _add_file(
    session,
    *,
    tenant_id: UUID,
    user_id: UUID,
    name: str,
    parent_file_id: UUID | None = None,
) -> Files:
    file = Files(
        name=name,
        mimetype="text/plain",
        file_type=FileType.TEXT.value,
        tenant_id=tenant_id,
        owner_type="user",
        owner_user_id=user_id,
        parent_file_id=parent_file_id,
    )
    session.add(file)
    await session.flush()
    return file


async def _add_question_file(
    session,
    *,
    tenant_id: UUID,
    user_id: UUID,
    file_id: UUID,
) -> QuestionsFiles:
    chat_session = Sessions(user_id=user_id, name="File usage test")
    session.add(chat_session)
    await session.flush()
    question = Questions(
        question="Use this attachment",
        answer="",
        num_tokens_question=0,
        num_tokens_answer=0,
        tenant_id=tenant_id,
        session_id=chat_session.id,
    )
    session.add(question)
    await session.flush()
    relation = QuestionsFiles(
        question_id=question.id,
        file_id=file_id,
        type="user",
    )
    session.add(relation)
    await session.flush()
    return relation


def _service(
    *,
    session,
    tenant_id: UUID,
    user_id: UUID,
) -> FileService:
    return FileService(
        user=UserInDB.model_construct(id=user_id, tenant_id=tenant_id),
        repo=FileRepository(session),
        protocol=AsyncMock(),
        object_content=AsyncMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "storage_kind",
    [
        pytest.param(
            StorageKind.POSTGRES_INLINE, id="inline-shared-file-then-active-removal"
        ),
        pytest.param(StorageKind.OBJECT_STORE, id="s3-shared-file-then-active-removal"),
    ],
)
async def test_app_run_retention_releases_shared_file_before_active_store_removal(
    retention_session: AsyncSession,
    admin_user: UserInDB,
    completion_model_factory: Callable[
        [AsyncSession, str], Awaitable[CompletionModels]
    ],
    app_factory: Callable[[AsyncSession, str, UUID], Awaitable[Apps]],
    real_object_store: RealObjectStore,
    storage_kind: StorageKind,
) -> None:
    """Kills deleting a still-used File and bypassing OC's active-store cleanup."""
    session = retention_session
    model = await completion_model_factory(session, "gpt-4")
    app = await app_factory(session, "Retention content ownership", model.id)
    app.data_retention_days = 1
    shared = await _add_file(
        session,
        tenant_id=admin_user.tenant_id,
        user_id=admin_user.id,
        name="shared.txt",
    )
    old_run = await _create_app_run(session, app, days_old=2, file=shared)
    recent_run = await _create_app_run(session, app, days_old=0, file=shared)
    settings = real_object_store.settings
    provider = (
        ObjectStoreProvider.fixed(settings, real_object_store.store)
        if storage_kind is StorageKind.OBJECT_STORE
        else None
    )
    service = ObjectContentService(
        settings, sessionmanager, object_store_provider=provider
    )
    reconciler = ObjectContentReconciler(
        settings, sessionmanager, object_store_provider=provider
    )
    payload = b"One file used by two independently retained app runs"
    async with capture_content(
        _payload_source(payload),
        declared_media_type="text/plain",
        verified_media_type="text/plain",
        maximum_size_bytes=len(payload),
        spool_memory_bytes=len(payload),
        multipart_part_bytes=len(payload),
    ) as captured:
        content = await service.prepare_in_transaction(
            session,
            intent=ContentIntent(
                tenant_id=admin_user.tenant_id,
                created_by_user_id=admin_user.id,
                access_class=ContentAccessClass.PRIVATE_RESOURCE,
                idempotency_key=f"file:{shared.id}:original:0",
                producer_receipt=f"file:{shared.id}:original:0",
            ),
            content=captured,
            storage_kind=storage_kind,
        )
        session.add(
            FileContentReferences(
                file_id=shared.id,
                content_id=content.id,
                variant=FileContentVariant.ORIGINAL.value,
                ordinal=0,
            )
        )
        await session.commit()
        if storage_kind is StorageKind.OBJECT_STORE:
            await service.store_and_verify(content_id=content.id, content=captured)
    async with session.begin():
        object_key = await session.scalar(
            sa.select(ObjectStoreObjects.object_key).where(
                ObjectStoreObjects.content_id == content.id
            )
        )
    for age, references, state in (
        (timedelta(hours=1), 1, ContentState.AVAILABLE),
        (timedelta(days=2), 0, ContentState.DELETE_PENDING),
    ):
        report = await run_registered_retention(
            session, now=recent_run.created_at + age
        )
        assert report.counts["app_runs.app_runs_deleted"] == 1
        assert report.counts.get("app_runs.files_in_use", 0) == references
        assert report.counts.get("app_runs.files_deleted", 0) == 1 - references
        assert await session.get(AppRuns, old_run.id) is None
        assert (await session.get(AppRuns, recent_run.id) is not None) == bool(
            references
        )
        assert (await session.get(Files, shared.id) is not None) == bool(references)
        assert (
            await session.execute(
                sa.select(ObjectContents.reference_count, ObjectContents.state).where(
                    ObjectContents.id == content.id
                )
            )
        ).one() == (references, state.value)
        if storage_kind is StorageKind.POSTGRES_INLINE:
            assert (
                await session.scalar(
                    sa.select(InlineContentPayloads.payload).where(
                        InlineContentPayloads.content_id == content.id
                    )
                )
                == payload
            )
        else:
            assert object_key is not None
            assert (await real_object_store.store.head(object_key)).size_bytes == len(
                payload
            )
        await session.commit()
        result = await reconciler.run_once()
        if references:
            assert result.inline_deleted == result.content_processed == 0
            assert await service.read_content_bytes(
                [
                    ContentReadGrant(
                        content_id=content.id,
                        tenant_id=admin_user.tenant_id,
                        access_class=ContentAccessClass.PRIVATE_RESOURCE,
                    )
                ]
            ) == {content.id: payload}
        else:
            assert result.inline_deleted + result.content_processed == 1
            async with session.begin():
                assert (
                    await session.scalar(
                        sa.select(ObjectContents.state).where(
                            ObjectContents.id == content.id
                        )
                    )
                    == ContentState.TOMBSTONED.value
                )
                if storage_kind is StorageKind.POSTGRES_INLINE:
                    assert await session.get(InlineContentPayloads, content.id) is None
            if storage_kind is StorageKind.OBJECT_STORE:
                assert object_key is not None
                with pytest.raises(ObjectStoreNotFoundError):
                    await real_object_store.store.head(object_key)


@pytest.mark.asyncio
async def test_used_depth_two_descendant_blocks_root_deletion(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        root = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="root.txt",
        )
        child = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="child.txt",
            parent_file_id=root.id,
        )
        grandchild = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="grandchild.txt",
            parent_file_id=child.id,
        )
        relation = await _add_question_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            file_id=grandchild.id,
        )
        root_id = root.id
        relation_key = (relation.question_id, relation.file_id)

    async with object_content_database.session() as session, session.begin():
        service = _service(
            session=session,
            tenant_id=tenant_id,
            user_id=user_id,
        )
        preview = await service.get_deletion_preview(root_id)
        assert preview.can_delete is False
        assert preview.affected_file_count == 3
        assert [(blocker.kind, blocker.count) for blocker in preview.blockers] == [
            (FileUsageKind.CHAT_ATTACHMENT, 1)
        ]

        with pytest.raises(FileInUseError) as exc_info:
            await service.delete_file(root_id)
        assert exc_info.value.preview == preview

        # Mutant: retention checks only root usage and cascades away a used child.
        retained = await FileUsageRepository(session).delete_unused_root(
            root_id, max_rows=100, max_files=100, max_family_rows=100
        )
        assert retained.reason is FileRetentionReason.IN_USE
        assert retained.deleted_members == 0

    async with object_content_database.session() as session, session.begin():
        assert (
            await session.scalar(
                sa.select(sa.func.count())
                .select_from(Files)
                .where(Files.id.in_([root_id, relation_key[1]]))
            )
        ) == 2
        assert await session.get(QuestionsFiles, relation_key) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "members,references,rows,files,cap,reason,spent",
    [
        (1, 0, 2, 1, 10, FileRetentionReason.INSUFFICIENT_BUDGET, 1),
        (1, 0, 3, 1, 3, FileRetentionReason.DELETED, 3),
        (2, 0, 5, 2, 10, FileRetentionReason.INSUFFICIENT_BUDGET, 2),
        (2, 0, 10, 2, 5, FileRetentionReason.FAMILY_EXCEEDS_BUDGET, 2),
        (2, 0, 6, 2, 6, FileRetentionReason.DELETED, 6),
        (1, 1, 4, 1, 10, FileRetentionReason.INSUFFICIENT_BUDGET, 3),
        (1, 1, 10, 1, 4, FileRetentionReason.FAMILY_EXCEEDS_BUDGET, 3),
        (1, 1, 5, 1, 5, FileRetentionReason.DELETED, 5),
        (2, 0, 6, 1, 10, FileRetentionReason.INSUFFICIENT_BUDGET, 2),
        (10, 0, 6, 10, 100, FileRetentionReason.INSUFFICIENT_BUDGET, 3),
    ],
)
async def test_bounded_release_admits_the_whole_family_or_keeps_every_row(
    object_content_database: DatabaseSessionManager,
    members: int,
    references: int,
    rows: int,
    files: int,
    cap: int,
    reason: FileRetentionReason,
    spent: int,
) -> None:
    """Mutants: omit child/reference cost, ignore the cap, or delete before fit."""
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        root = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="bounded.txt"
        )
        file_ids = [root.id]
        for _ in range(members - 1):
            child = await _add_file(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                name="derived.txt",
                parent_file_id=root.id,
            )
            file_ids.append(child.id)
        for ordinal in range(references):
            await _add_pending_reference(
                session,
                file_id=root.id,
                tenant_id=tenant_id,
                user_id=user_id,
                variant=FileContentVariant.ORIGINAL,
                ordinal=ordinal,
            )
        root_id = root.id

    async with object_content_database.session() as session, session.begin():
        result = await FileUsageRepository(session).delete_unused_root(
            root_id, max_rows=rows, max_files=files, max_family_rows=cap
        )
        assert result.reason is reason
        assert result.rows == spent
        assert result.tenant_id == tenant_id
        deleted = reason is FileRetentionReason.DELETED
        assert result.needs_rollback is not deleted
        assert result.files == result.deleted_members == (members if deleted else 0)
        assert result.deleted_roots == int(deleted)
        assert result.deleted_references == (references if deleted else 0)

    async with object_content_database.session() as session, session.begin():
        remaining = list(
            await session.scalars(sa.select(Files.id).where(Files.id.in_(file_ids)))
        )
        assert set(remaining) == (set() if deleted else set(file_ids))
        retained_references = await session.scalar(
            sa.select(sa.func.count())
            .select_from(FileContentReferences)
            .where(FileContentReferences.file_id == root_id)
        )
        assert retained_references == (0 if deleted else references)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["root", "child", "dependency"])
async def test_a_locked_member_keeps_the_whole_family_and_does_not_block_the_next(
    object_content_database: DatabaseSessionManager, held: str
) -> None:
    """Mutants: block on a held row, or treat a skipped member as absent."""
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        root = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="held-root.txt"
        )
        child = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="held-child.txt",
            parent_file_id=root.id,
        )
        later = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="later.txt"
        )
        await _add_pending_reference(
            session,
            file_id=root.id,
            tenant_id=tenant_id,
            user_id=user_id,
            variant=FileContentVariant.ORIGINAL,
        )
        root_id, child_id, later_id = root.id, child.id, later.id

    async with object_content_database.session() as holder, holder.begin():
        lock = (
            sa.select(FileContentReferences).where(
                FileContentReferences.file_id == root_id
            )
            if held == "dependency"
            else sa.select(Files).where(
                Files.id == (root_id if held == "root" else child_id)
            )
        )
        await holder.execute(lock.with_for_update())
        async with object_content_database.session() as session, session.begin():
            await session.execute(sa.text("SET LOCAL lock_timeout = '200ms'"))
            usage = FileUsageRepository(session)
            blocked = await usage.delete_unused_root(
                root_id, max_rows=100, max_files=100, max_family_rows=100
            )
            assert blocked.reason is FileRetentionReason.LOCKED
            assert blocked.needs_rollback
            assert blocked.deleted_members == blocked.deleted_references == 0
            completed = await usage.delete_unused_root(
                later_id, max_rows=100, max_files=100, max_family_rows=100
            )
            assert completed.reason is FileRetentionReason.DELETED

    async with object_content_database.session() as session, session.begin():
        assert set(await session.scalars(sa.select(Files.id))) == {root_id, child_id}
        assert (
            await session.scalar(
                sa.select(sa.func.count()).select_from(FileContentReferences)
            )
            == 1
        )


@pytest.mark.asyncio
async def test_delete_first_prevents_a_late_attachment_without_losing_a_use(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        root = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="root.txt",
        )
        child = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="child.txt",
            parent_file_id=root.id,
        )
        grandchild = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="grandchild.txt",
            parent_file_id=child.id,
        )
        chat_session = Sessions(user_id=user_id, name="Concurrent attachment")
        session.add(chat_session)
        await session.flush()
        question = Questions(
            question="Attach concurrently",
            answer="",
            num_tokens_question=0,
            num_tokens_answer=0,
            tenant_id=tenant_id,
            session_id=chat_session.id,
        )
        session.add(question)
        await session.flush()
        root_id = root.id
        grandchild_id = grandchild.id
        question_id = question.id

    family_locked = asyncio.Event()
    allow_delete = asyncio.Event()
    attach_started = asyncio.Event()

    async def delete_family() -> None:
        async with object_content_database.session() as session, session.begin():
            usage = FileUsageRepository(session)
            family_ids = await usage.lock_family(
                root_file_id=root_id,
                tenant_id=tenant_id,
            )
            family_locked.set()
            await allow_delete.wait()
            assert await usage.count_product_usage(family_ids) == []
            await session.execute(sa.delete(Files).where(Files.id == root_id))

    async def attach_file() -> None:
        await family_locked.wait()
        async with object_content_database.session() as session, session.begin():
            session.add(
                QuestionsFiles(
                    question_id=question_id,
                    file_id=grandchild_id,
                    type="user",
                )
            )
            attach_started.set()
            await session.flush()

    delete_task = asyncio.create_task(delete_family())
    attach_task = asyncio.create_task(attach_file())
    await attach_started.wait()
    await asyncio.sleep(0.1)
    assert attach_task.done() is False
    allow_delete.set()

    await delete_task
    with pytest.raises(IntegrityError):
        await attach_task

    async with object_content_database.session() as session, session.begin():
        assert await session.get(Files, root_id) is None
        assert await session.get(QuestionsFiles, (question_id, grandchild_id)) is None


async def _add_version_naming(
    session, *, tenant_id: UUID, user_id: UUID, file_id: UUID
) -> tuple[UUID, int]:
    """A published flow version whose assistant attachment is ``file_id``."""
    space = await session.scalar(sa.select(Spaces).where(Spaces.user_id == user_id))
    if space is None:
        space = Spaces(name="Version file space", tenant_id=tenant_id, user_id=user_id)
        session.add(space)
        await session.flush()
    flow = Flows(
        name=f"Version file flow {uuid4().hex}", tenant_id=tenant_id, space_id=space.id
    )
    session.add(flow)
    await session.flush()
    await FlowVersionRepository(session).create(
        flow_id=flow.id,
        version=1,
        tenant_id=tenant_id,
        definition_json={
            "schema_version": 1,
            "steps": [
                {"assistant_snapshot": {"attachments": [{"file_id": str(file_id)}]}}
            ],
        },
    )
    return flow.id, 1


@pytest.mark.asyncio
async def test_file_named_by_a_flow_version_is_in_use_not_a_foreign_key_error(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="frozen.txt"
        )
        free = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="free.txt"
        )
        holder_flow_id, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=file.id
        )
        file_id, free_id = file.id, free.id

    async with object_content_database.session() as session, session.begin():
        service = _service(session=session, tenant_id=tenant_id, user_id=user_id)
        preview = await service.get_deletion_preview(file_id)
        assert preview.can_delete is False
        assert [(b.kind, b.count) for b in preview.blockers] == [
            (FileUsageKind.FLOW_VERSION, 1)
        ]
        assert preview.flow_versions == [
            FileFlowVersionHolder(flow_id=holder_flow_id, version=1)
        ]
        with pytest.raises(FileInUseError) as exc_info:
            await service.delete_file(file_id)
        assert exc_info.value.preview == preview
        assert "run-history purge do not release it" in str(exc_info.value)
        assert exc_info.value.details["flow_versions"] == [
            {"flow_id": str(holder_flow_id), "version": 1}
        ]
        # A file no version names stays deletable.
        assert (await service.get_deletion_preview(free_id)).can_delete is True

    async with object_content_database.session() as session, session.begin():
        assert await session.get(Files, file_id) is not None


@pytest.mark.asyncio
async def test_derived_file_named_by_a_flow_version_blocks_its_root(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        root = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="root.txt"
        )
        child = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="child.txt",
            parent_file_id=root.id,
        )
        await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=child.id
        )
        root_id = root.id

    async with object_content_database.session() as session, session.begin():
        service = _service(session=session, tenant_id=tenant_id, user_id=user_id)
        with pytest.raises(FileInUseError) as exc_info:
            await service.delete_file(root_id)
        assert [b.kind for b in exc_info.value.preview.blockers] == [
            FileUsageKind.FLOW_VERSION
        ]


@pytest.mark.asyncio
async def test_unused_family_cleanup_skips_a_child_locked_before_its_root(
    object_content_database: DatabaseSessionManager,
) -> None:
    # A publisher naming a root and its child key-share locks both in one
    # statement, in no fixed order. Holding the child while waiting for the
    # root must not deadlock cleanup that holds the root and reaches the child.
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        root = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="report.pdf"
        )
        child = await _add_file(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            name="page-1.png",
            parent_file_id=root.id,
        )
        root_id, child_id = root.id, child.id

    def key_share(file_id: UUID) -> sa.Select[tuple[UUID]]:
        return (
            sa.select(Files.id)
            .where(Files.id == file_id)
            .with_for_update(read=True, key_share=True, of=Files)
        )

    root_held = asyncio.Event()
    child_held = asyncio.Event()

    async def publisher() -> None:
        async with object_content_database.session() as session, session.begin():
            await root_held.wait()
            await session.execute(key_share(child_id))
            child_held.set()
            await session.execute(key_share(root_id))

    async def cleanup() -> frozenset[UUID]:
        async with object_content_database.session() as session, session.begin():
            await session.execute(
                sa.select(Files.id).where(Files.id == root_id).with_for_update(of=Files)
            )
            root_held.set()
            await child_held.wait()
            # Let the publisher block on the root before cleanup reaches the child.
            await asyncio.sleep(0.3)
            return await delete_unused_root_files(session, [root_id])

    publisher_task = asyncio.create_task(publisher())
    deleted = await asyncio.wait_for(cleanup(), timeout=20)
    await asyncio.wait_for(publisher_task, timeout=20)

    assert deleted == frozenset()
    async with object_content_database.session() as session, session.begin():
        assert await session.get(Files, root_id) is not None
        assert await session.get(Files, child_id) is not None
        # Nothing holds the child any more, so the next pass deletes the family.
        assert await delete_unused_root_files(session, [root_id]) == {root_id}
        assert await session.get(Files, child_id) is None


@pytest.mark.asyncio
async def test_flow_version_holders_are_bounded_and_the_blocker_counts_all(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="many.txt"
        )
        flow_id, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=file.id
        )
        repo = FlowVersionRepository(session)
        for version in range(2, 13):
            await repo.create(
                flow_id=flow_id,
                version=version,
                tenant_id=tenant_id,
                definition_json={
                    "schema_version": 1,
                    "steps": [
                        {
                            "assistant_snapshot": {
                                "attachments": [{"file_id": str(file.id)}]
                            }
                        }
                    ],
                },
            )
        file_id = file.id

    async with object_content_database.session() as session, session.begin():
        preview = await _service(
            session=session, tenant_id=tenant_id, user_id=user_id
        ).get_deletion_preview(file_id)
        assert [(b.kind, b.count) for b in preview.blockers] == [
            (FileUsageKind.FLOW_VERSION, 12)
        ]
        assert [h.version for h in preview.flow_versions] == list(range(1, 11))
        assert {h.flow_id for h in preview.flow_versions} == {flow_id}


@pytest.mark.asyncio
async def test_file_used_as_a_flow_template_is_in_use_not_a_foreign_key_error(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="template.docx"
        )
        space = Spaces(name="Template space", tenant_id=tenant_id, user_id=user_id)
        session.add(space)
        await session.flush()
        flow = Flows(name="Template flow", tenant_id=tenant_id, space_id=space.id)
        session.add(flow)
        await session.flush()
        session.add(
            FlowTemplateAssets(
                flow_id=flow.id,
                space_id=space.id,
                tenant_id=tenant_id,
                file_id=file.id,
                name="template.docx",
                checksum="sum",
                placeholders=[],
                status="ready",
                deleted_at=sa.func.now(),
            )
        )
        file_id = file.id

    async with object_content_database.session() as session, session.begin():
        service = _service(session=session, tenant_id=tenant_id, user_id=user_id)
        with pytest.raises(FileInUseError) as exc_info:
            await service.delete_file(file_id)
        assert [(b.kind, b.count) for b in exc_info.value.preview.blockers] == [
            (FileUsageKind.FLOW_TEMPLATE_ASSET, 1)
        ]


@pytest.mark.asyncio
async def test_a_delete_that_wins_the_race_makes_publish_skip_the_file(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    definition = {
        "schema_version": 1,
        "steps": [],
    }
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="racing.txt"
        )
        flow_id, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=uuid4()
        )
        file_id = file.id
    definition["steps"] = [
        {"assistant_snapshot": {"attachments": [{"file_id": str(file_id)}]}}
    ]

    file_locked = asyncio.Event()
    allow_commit = asyncio.Event()

    async def delete_file() -> None:
        async with object_content_database.session() as session, session.begin():
            await session.execute(
                sa.select(Files.id).where(Files.id == file_id).with_for_update()
            )
            file_locked.set()
            await allow_commit.wait()
            await session.execute(sa.delete(Files).where(Files.id == file_id))

    async def record() -> int:
        await file_locked.wait()
        async with object_content_database.session() as session, session.begin():
            return await FlowVersionRepository(session).record_file_references(
                flow_id=flow_id,
                version=1,
                tenant_id=tenant_id,
                definition_json=definition,
            )

    delete_task = asyncio.create_task(delete_file())
    record_task = asyncio.create_task(record())
    await file_locked.wait()
    await asyncio.sleep(0.3)
    assert record_task.done() is False
    allow_commit.set()
    await delete_task

    assert await record_task == 1
    async with object_content_database.session() as session, session.begin():
        assert (
            await session.scalar(
                sa.select(sa.func.count())
                .select_from(FlowVersionFileReferences)
                .where(FlowVersionFileReferences.file_id == file_id)
            )
        ) == 0


def _naming(file_id: UUID) -> dict[str, object]:
    return {
        "schema_version": 1,
        "steps": [{"assistant_snapshot": {"attachments": [{"file_id": str(file_id)}]}}],
    }


@pytest.mark.asyncio
async def test_publishers_retaining_one_file_do_not_block_each_other_and_fence_delete(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="shared.txt"
        )
        flow_a, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=uuid4()
        )
        flow_b, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=uuid4()
        )
        file_id = file.id

    a_recorded = asyncio.Event()
    release_a = asyncio.Event()

    async def publisher_a() -> None:
        async with object_content_database.session() as session, session.begin():
            await FlowVersionRepository(session).record_file_references(
                flow_id=flow_a,
                version=1,
                tenant_id=tenant_id,
                definition_json=_naming(file_id),
            )
            a_recorded.set()
            await release_a.wait()

    async def publisher_b() -> int:
        await a_recorded.wait()
        async with object_content_database.session() as session, session.begin():
            return await FlowVersionRepository(session).record_file_references(
                flow_id=flow_b,
                version=1,
                tenant_id=tenant_id,
                definition_json=_naming(file_id),
            )

    async def delete_file() -> None:
        await a_recorded.wait()
        async with object_content_database.session() as session, session.begin():
            await _service(
                session=session, tenant_id=tenant_id, user_id=user_id
            ).delete_file(file_id)

    task_a = asyncio.create_task(publisher_a())
    task_b = asyncio.create_task(publisher_b())
    task_delete = asyncio.create_task(delete_file())
    # A second publisher is not blocked by the first one's uncommitted lock.
    try:
        assert await asyncio.wait_for(task_b, timeout=10) == 0
    except BaseException:
        # Never leave the first publisher (and the delete) waiting on failure.
        release_a.set()
        raise
    # The delete started after the first publisher recorded waits for it.
    await asyncio.sleep(0.3)
    assert task_delete.done() is False
    release_a.set()
    await task_a
    with pytest.raises(FileInUseError) as exc_info:
        await task_delete
    assert {h.flow_id for h in exc_info.value.preview.flow_versions} == {
        flow_a,
        flow_b,
    }


@pytest.mark.asyncio
async def test_chat_deletion_keeps_a_generated_file_a_flow_version_names(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        kept = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="kept.png"
        )
        unused = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="unused.png"
        )
        await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=kept.id
        )
        chat = Sessions(user_id=user_id, name="Generating chat")
        session.add(chat)
        await session.flush()
        question = Questions(
            question="Draw",
            answer="",
            num_tokens_question=0,
            num_tokens_answer=0,
            tenant_id=tenant_id,
            session_id=chat.id,
        )
        session.add(question)
        await session.flush()
        session.add_all(
            [
                QuestionsFiles(question_id=question.id, file_id=f.id, type="assistant")
                for f in (kept, unused)
            ]
        )
        chat_id, kept_id, unused_id = chat.id, kept.id, unused.id

    async with object_content_database.session() as session, session.begin():
        await SessionRepository(session, include_user_uploads=False).delete(chat_id)

    async with object_content_database.session() as session, session.begin():
        assert await session.get(Sessions, chat_id) is None
        assert await session.get(Files, kept_id) is not None
        assert await session.get(Files, unused_id) is None


async def _chat_with_generated_file(
    session, *, tenant_id: UUID, user_id: UUID, file_id: UUID
) -> UUID:
    chat = Sessions(user_id=user_id, name=f"Generating chat {uuid4().hex}")
    session.add(chat)
    await session.flush()
    question = Questions(
        question="Draw",
        answer="",
        num_tokens_question=0,
        num_tokens_answer=0,
        tenant_id=tenant_id,
        session_id=chat.id,
    )
    session.add(question)
    await session.flush()
    session.add(
        QuestionsFiles(question_id=question.id, file_id=file_id, type="assistant")
    )
    await session.flush()
    return chat.id


@pytest.mark.asyncio
async def test_chat_deletion_waits_for_a_publisher_and_then_keeps_the_file(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="contested.png"
        )
        flow_id, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=uuid4()
        )
        chat_id = await _chat_with_generated_file(
            session, tenant_id=tenant_id, user_id=user_id, file_id=file.id
        )
        file_id = file.id

    recorded = asyncio.Event()
    commit = asyncio.Event()

    async def publisher() -> None:
        async with object_content_database.session() as session, session.begin():
            await FlowVersionRepository(session).record_file_references(
                flow_id=flow_id,
                version=1,
                tenant_id=tenant_id,
                definition_json=_naming(file_id),
            )
            recorded.set()
            await commit.wait()

    async def delete_chat() -> None:
        await recorded.wait()
        async with object_content_database.session() as session, session.begin():
            await SessionRepository(session, include_user_uploads=False).delete(chat_id)

    publisher_task = asyncio.create_task(publisher())
    chat_task = asyncio.create_task(delete_chat())
    await recorded.wait()
    await asyncio.sleep(0.3)
    try:
        # The cleanup waits for the publisher's lock instead of racing it.
        assert chat_task.done() is False
    finally:
        commit.set()
    await publisher_task
    await asyncio.wait_for(chat_task, timeout=20)

    async with object_content_database.session() as session, session.begin():
        assert await session.get(Sessions, chat_id) is None
        assert await session.get(Files, file_id) is not None
        assert (
            await session.scalar(
                sa.select(sa.func.count())
                .select_from(FlowVersionFileReferences)
                .where(FlowVersionFileReferences.file_id == file_id)
            )
        ) == 1


@pytest.mark.asyncio
async def test_a_publisher_after_chat_deletion_skips_the_deleted_generated_file(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="doomed.png"
        )
        flow_id, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=uuid4()
        )
        chat_id = await _chat_with_generated_file(
            session, tenant_id=tenant_id, user_id=user_id, file_id=file.id
        )
        file_id = file.id

    deleted = asyncio.Event()
    commit = asyncio.Event()

    async def delete_chat() -> None:
        async with object_content_database.session() as session, session.begin():
            await SessionRepository(session, include_user_uploads=False).delete(chat_id)
            deleted.set()
            await commit.wait()

    async def publisher() -> int:
        await deleted.wait()
        async with object_content_database.session() as session, session.begin():
            return await FlowVersionRepository(session).record_file_references(
                flow_id=flow_id,
                version=1,
                tenant_id=tenant_id,
                definition_json=_naming(file_id),
            )

    chat_task = asyncio.create_task(delete_chat())
    publisher_task = asyncio.create_task(publisher())
    await deleted.wait()
    await asyncio.sleep(0.3)
    try:
        assert publisher_task.done() is False
    finally:
        commit.set()
    await chat_task
    assert await asyncio.wait_for(publisher_task, timeout=20) == 1
    async with object_content_database.session() as session, session.begin():
        assert await session.get(Files, file_id) is None


@pytest.mark.asyncio
async def test_run_history_purge_waits_for_a_publisher_and_then_keeps_the_file(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="purge-candidate.txt"
        )
        flow_id, _ = await _add_version_naming(
            session, tenant_id=tenant_id, user_id=user_id, file_id=uuid4()
        )
        file_id = file.id

    recorded = asyncio.Event()
    commit = asyncio.Event()

    async def publisher() -> None:
        async with object_content_database.session() as session, session.begin():
            await FlowVersionRepository(session).record_file_references(
                flow_id=flow_id,
                version=1,
                tenant_id=tenant_id,
                definition_json=_naming(file_id),
            )
            recorded.set()
            await commit.wait()

    async def purge() -> set[UUID]:
        await recorded.wait()
        async with object_content_database.session() as session, session.begin():
            return await FlowRunHistoryPurgeRepository(
                session
            )._delete_unreferenced_files({file_id})

    publisher_task = asyncio.create_task(publisher())
    purge_task = asyncio.create_task(purge())
    await recorded.wait()
    await asyncio.sleep(0.3)
    try:
        assert purge_task.done() is False
    finally:
        commit.set()
    await publisher_task
    assert await asyncio.wait_for(purge_task, timeout=20) == set()
    async with object_content_database.session() as session, session.begin():
        assert await session.get(Files, file_id) is not None


@pytest.mark.asyncio
async def test_unused_sweep_preserves_runtime_uploads(
    object_content_database: DatabaseSessionManager,
) -> None:
    tenant_id, user_id = await _owner_ids(object_content_database)
    async with object_content_database.session() as session, session.begin():
        space = Spaces(name="Sweep protection", tenant_id=tenant_id, user_id=user_id)
        session.add(space)
        await session.flush()
        flow = Flows(name="Sweep protection", tenant_id=tenant_id, space_id=space.id)
        session.add(flow)
        await session.flush()
        runtime_file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="runtime.txt"
        )
        unused_file = await _add_file(
            session, tenant_id=tenant_id, user_id=user_id, name="unused.txt"
        )
        runtime_id, unused_id = runtime_file.id, unused_file.id
        session.add(
            FlowRuntimeUploadedFiles(
                file_id=runtime_id,
                flow_id=flow.id,
                tenant_id=tenant_id,
                uploaded_for_step_id=uuid4(),
                owner_type="user",
                owner_user_id=user_id,
            )
        )

    # Past the unused-upload grace, so both files are old enough to remove.
    later = datetime.now(timezone.utc) + timedelta(days=2)
    async with object_content_database.session() as session:
        await run_registered_retention(session, task_name="files.unused", now=later)

    async with object_content_database.session() as session, session.begin():
        assert await session.get(Files, unused_id) is None
        assert await session.get(Files, runtime_id) is not None
