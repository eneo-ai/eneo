import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import redis.asyncio as redis
import sqlalchemy as sa
from dependency_injector import providers
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from eneo.database.database import sessionmanager
from eneo.database.tables.model_providers_table import ModelProviders
from eneo.database.transaction_callbacks import after_outer_transaction
from eneo.integration.domain.entities.integration_knowledge import (
    SharePointSyncUserUnavailable,
    sharepoint_change_can_sync,
)
from eneo.integration.domain.task_params import (
    SharepointContentTaskParam,
    SharePointSyncRetry,
)
from eneo.integration.infrastructure.detached_tasks import run_detached
from eneo.integration.infrastructure.repo_impl.integration_knowledge_repo_impl import (
    fail_unstarted_sharepoint_imports,
    unstarted_sharepoint_imports,
)
from eneo.integration.infrastructure.sharepoint_sync_keys import (
    leave_marker,
    release_sync_queue_slot,
    sync_pending_retry_key,
)
from eneo.integration.infrastructure.sharepoint_sync_keys import (
    sync_lock_key as _lock_key,
)
from eneo.integration.infrastructure.sharepoint_sync_keys import (
    sync_pending_full_key as _pending_full_key,
)
from eneo.integration.infrastructure.sharepoint_sync_keys import (
    sync_pending_key as _pending_key,
)
from eneo.jobs.task_models import ResourceTaskParams, SharePointImport
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.main.models import ChannelType
from eneo.observability.error_log import log_error
from eneo.observability.error_text import user_visible_error
from eneo.redis.connection import build_redis_pool_kwargs, build_redis_url
from eneo.worker.redis import redis_lease
from eneo.worker.task_manager import JobStartDeferred
from eneo.worker.worker import Worker

if TYPE_CHECKING:
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )
    from eneo.integration.domain.task_params import (
        ConfluenceContentTaskParam,
    )
    from eneo.integration.infrastructure.content_service.sharepoint_content_service import (
        SharePointContentService,
    )

worker = Worker()
logger = get_logger(__name__)


class _SyncStartUnavailable(Exception):
    """The worker could neither start nor settle this attempt yet."""


class IntegrationSyncError(Exception):
    """A failed sync, raised in place of its cause.

    The job records only a failure code, which both apps explain to the
    person who started the sync, and logs name exception types and where
    they were raised. The message is the cause without URL queries,
    credentials or SQL, so a handler that still prints it shows no more.
    """

    def __init__(self, cause: Exception) -> None:
        super().__init__(user_visible_error(cause))


# Lock TTL is a crash-detection window, not a cap on sync duration: a watchdog
# in redis_lease keeps refreshing it while the sync runs (which can take longer
# under Graph throttling), and it only lapses if the worker dies.
SHAREPOINT_SYNC_LOCK_TTL_SECONDS = 300


async def _get_knowledge_with_retry(
    container: "Container",
    knowledge_id: Any,
    *,
    retries: int = 20,
    delay: float = 1.0,
):
    repo = container.integration_knowledge_repo()

    for attempt in range(1, retries + 1):
        try:
            return await repo.one(id=knowledge_id)
        except NotFoundException:
            if attempt == retries:
                raise

            logger.debug(
                "IntegrationKnowledge %s not yet visible (attempt %s/%s); retrying in %.1fs",
                knowledge_id,
                attempt,
                retries,
                delay,
            )
            await asyncio.sleep(delay)


async def _validate_embedding_provider(
    container: "Container", knowledge: "IntegrationKnowledge"
):
    provider_id = knowledge.embedding_model.provider_id
    if provider_id is None:
        return

    session = cast(AsyncSession, container.session())
    result = await session.execute(
        sa.select(ModelProviders.is_active).where(ModelProviders.id == provider_id)
    )
    row = result.one_or_none()

    if row is None or not row.is_active:
        raise ValueError(
            f"Embedding model provider (id={provider_id}) for knowledge '{knowledge.name}' "
            f"is not available. Please ensure the provider is configured and active "
            f"before syncing content."
        )


@worker.task(channel_type=ChannelType.PULL_CONFLUENCE_CONTENT)
async def pull_confluence_content(
    params: "ConfluenceContentTaskParam", container: "Container", **kw: Any
):
    try:
        knowledge = await _get_knowledge_with_retry(
            container, params.integration_knowledge_id
        )
        assert knowledge is not None
        await _validate_embedding_provider(container, knowledge)

        service = container.confluence_content_service()

        await service.pull_content(
            token_id=params.token_id,
            space_key=params.space_key,
            integration_knowledge_id=knowledge.id,
        )
    except Exception as exc:
        raise IntegrationSyncError(exc) from exc


# Markers that keep arriving faster than passes complete are left for the
# follow-up job queued after the lease is released, rather than holding the
# lease indefinitely.
_PENDING_DRAIN_MAX_PASSES = 3


async def _open_redis() -> "redis.Redis":
    settings = get_settings()
    return await redis.from_url(  # pyright: ignore[reportUnknownMemberType]  # redis stubs incomplete
        build_redis_url(settings),
        encoding="utf8",
        **build_redis_pool_kwargs(settings, decode_responses=True),
    )


async def _queue_sync_job(knowledge_id: UUID, *, full: bool) -> None:
    """Queue a sync for the knowledge in a transaction of its own."""
    async with sessionmanager.session() as session, session.begin():
        container = Container(session=providers.Object(session))
        await container.sharepoint_webhook_service().queue_sync_for_knowledge(
            knowledge_id, full=full
        )


async def _leave_marker_or_fail(
    redis_client: "redis.Redis", knowledge_id_str: str, *, full: bool = False
) -> None:
    """Leave the marker for the follow-up queued once the lease is released.

    Unlike a webhook, a task leaves a marker only when it cannot serve the
    change itself (another sync holds the lease, or its own pending pass
    failed), so a marker it cannot leave fails its job rather than report
    the change as handled.
    """
    if not await leave_marker(redis_client, knowledge_id_str, full=full):
        if full:
            raise _SyncStartUnavailable("Could not defer the full sync")
        raise RuntimeError("Could not leave the pending sync marker")


async def _queue_follow_up(
    redis_client: "redis.Redis",
    knowledge_id: UUID,
    *,
    unserved_retry: SharePointSyncRetry | None = None,
) -> None:
    """Queue outstanding work after the lease is released.

    An explicit full sync takes precedence over an unserved retry. A retry
    has its own persistent deadline and never needs a manual marker.

    A marker is left here by a sync requested during the lease that the
    holder did not run: one set after its last pending pass, one put back
    by a failed pending pass or past the pass limit, one a pass without a
    delta token cannot serve, a manual full sync, or any marker when the
    holder's own sync failed. Whoever sets a marker checks the lease again
    afterwards, so one set after this check finds the lease free and is
    served by its setter.
    """
    knowledge_id_str = str(knowledge_id)
    full = bool(await redis_client.exists(_pending_full_key(knowledge_id_str)))
    if not full and unserved_retry is not None:
        # A change marker cannot deliver a scheduled retry when catch-up is
        # off. Recheck the exact attempt after releasing the old user's lease.
        async with sessionmanager.session() as session, session.begin():
            container = Container(session=providers.Object(session))
            service = container.sharepoint_webhook_service()
            if await service.requeue_org_retry(unserved_retry) is not None:
                return
    if not full and not await redis_client.exists(_pending_key(knowledge_id_str)):
        return
    logger.info(
        "Queuing a follow-up %s sync for knowledge %s requested during the lease",
        "full" if full else "delta",
        knowledge_id_str,
    )
    await _queue_sync_job(knowledge_id, full=full)


@asynccontextmanager
async def _sync_lease(
    container: "Container",
    params: "SharePointImport | SharepointContentTaskParam | SharePointSyncRetry",
    *,
    user_unavailable: bool = False,
) -> AsyncGenerator[tuple["redis.Redis", bool]]:
    """Open Redis and take the knowledge's sync lease for the block.

    The worker commits the task's transaction only after the task has
    returned. A lease released when the block ends would let the next holder
    read this sync's rows before they are visible: its delta pass would start
    from the superseded delta token, and after a first full sync it would drop
    its pending marker because the token is not there yet. A lease that was
    acquired is therefore released, and the Redis client closed, once the
    task's transaction has ended, however it ends; a worker that dies first
    leaves it to the TTL. After the release, a job is queued for the markers
    left during the lease (``_queue_follow_up``).

    A task that starts clears the queued-sync marker first: from here on a
    new notification either finds the lease taken and leaves a marker, or
    queues a job of its own.
    """
    knowledge_id_str = str(params.integration_knowledge_id)
    lease = AsyncExitStack()
    redis_client = None
    try:
        redis_client = await _open_redis()
        # A first import never reserves the notification queue slot.
        if not isinstance(params, SharePointImport):
            await release_sync_queue_slot(redis_client, knowledge_id_str)
        acquired = await lease.enter_async_context(
            redis_lease(
                redis_client,
                _lock_key(knowledge_id_str),
                ttl_seconds=SHAREPOINT_SYNC_LOCK_TTL_SECONDS,
            )
        )
    except BaseException as exc:
        if redis_client is not None:
            await redis_client.aclose()
        if isinstance(exc, (RedisError, OSError)):
            raise _SyncStartUnavailable("Could not acquire the sync lease") from exc
        raise
    if not acquired:
        try:
            yield redis_client, False
        finally:
            await lease.aclose()
            await redis_client.aclose()
        return

    follow_up = True

    async def release() -> None:
        # The lease goes before the markers are read: a marker's setter checks
        # the lease after setting it and relies on this order.
        try:
            await lease.aclose()
        except Exception as exc:
            log_error(
                logger,
                logging.WARNING,
                "Could not release the sync lease of knowledge %s",
                knowledge_id_str,
                error=exc,
            )
        try:
            if follow_up:
                await _queue_follow_up(
                    redis_client,
                    params.integration_knowledge_id,
                    unserved_retry=params
                    if user_unavailable and isinstance(params, SharePointSyncRetry)
                    else None,
                )
        except Exception as exc:
            log_error(
                logger,
                logging.ERROR,
                "Could not queue the follow-up sync of knowledge %s",
                knowledge_id_str,
                error=exc,
            )
        finally:
            await redis_client.aclose()

    def release_detached() -> None:
        run_detached(release())

    try:
        if isinstance(params, SharePointSyncRetry):
            # Only the holder can settle this exact attempt. Consume its
            # notification even on a skip so it cannot queue itself forever.
            key = sync_pending_retry_key(
                params.integration_knowledge_id, params.id, params.expected_retry_at
            )
            try:
                await redis_client.delete(key)
            except (RedisError, OSError) as exc:
                raise _SyncStartUnavailable(
                    "Could not acknowledge the retry notification"
                ) from exc
        yield redis_client, True
    except SharePointSyncUserUnavailable:
        user_unavailable = True
        await _preserve_org_change(redis_client, params)
        raise
    except (_SyncStartUnavailable, JobStartDeferred):
        # A failed acknowledgement leaves its marker in place. Immediate
        # follow-ups would loop on it. Redelivery or catch-up will retry.
        follow_up = False
        raise
    finally:
        session = container.session()
        if isinstance(session, AsyncSession):
            try:
                after_outer_transaction(
                    session.sync_session,
                    on_commit=release,
                    on_rollback=release_detached,
                )
            except Exception:
                await release()
                raise
        else:
            # Tests hand the task a fake session with no transaction to wait for.
            await release()


async def _prepare_sharepoint_sync(
    container: "Container",
    params: "SharepointContentTaskParam",
    redis_client: "redis.Redis",
    *served_markers: str,
    trigger: str,
) -> "IntegrationKnowledge | None":
    knowledge = await _get_knowledge_with_retry(
        container, params.integration_knowledge_id
    )
    assert knowledge is not None
    container.user_integration_service().require_sharepoint_sync_access(
        knowledge, params
    )
    # The source may have lost its cursor since this change was queued.
    # Check before acknowledging any concurrent manual request or spending
    # another attempt on provider validation.
    if trigger == "webhook" and not sharepoint_change_can_sync(
        has_delta_token=bool(knowledge.delta_token),
        last_sync_status=knowledge.last_sync_status,
        full_sync_retry_at=knowledge.full_sync_retry_at,
    ):
        return None
    # A superseded worker leaves the request for the next eligible owner.
    # A valid attempt consumes it before validation, or a disabled provider
    # would immediately queue itself again on every lease release.
    if served_markers:
        try:
            await redis_client.delete(*served_markers)
        except (RedisError, OSError) as exc:
            raise _SyncStartUnavailable(
                "Could not acknowledge the sync request"
            ) from exc
    await _validate_embedding_provider(container, knowledge)
    await _link_subscription_if_missing(container, knowledge)
    return knowledge


async def _link_subscription_if_missing(
    container: "Container", knowledge: "IntegrationKnowledge"
) -> None:
    """Point the knowledge at its site's subscription when nothing else could.

    Notifications reach a knowledge row only through this link. An import or
    resync skips writing it while a sync holds the row; this sync holds it
    now. A failure here never fails the sync.
    """
    if knowledge.sharepoint_subscription_id is not None:
        return
    # OneDrive subscriptions store the drive id as their site.
    resource_id = knowledge.site_id or knowledge.drive_id
    if not resource_id:
        return
    session = cast(AsyncSession, container.session())
    try:
        async with session.begin_nested():
            subscription = (
                await container.sharepoint_subscription_repo().get_by_user_and_site(
                    user_integration_id=knowledge.user_integration.id,
                    site_id=resource_id,
                )
            )
            if subscription is None:
                return
            if await container.integration_knowledge_repo().link_subscription(
                knowledge.id, subscription.id
            ):
                knowledge.sharepoint_subscription_id = subscription.id
                logger.info(
                    "Linked knowledge %s to SharePoint subscription %s",
                    knowledge.id,
                    subscription.subscription_id,
                )
    except Exception as exc:
        log_error(
            logger,
            logging.WARNING,
            "Could not link knowledge %s to its SharePoint subscription",
            knowledge.id,
            error=exc,
        )


async def _run_delta(
    service: "SharePointContentService",
    params: "SharepointContentTaskParam",
    knowledge: "IntegrationKnowledge",
    *,
    record_failure: bool = True,
) -> str:
    return await service.process_delta_changes(
        token_id=params.token_id,
        tenant_app_id=params.tenant_app_id,
        integration_knowledge_id=knowledge.id,
        site_id=params.site_id,
        drive_id=params.drive_id,
        resource_type=params.resource_type,
        record_failure=record_failure,
    )


async def _drain_pending_delta(
    redis_client: "redis.Redis",
    knowledge_id_str: str,
    container: "Container",
    service: "SharePointContentService",
    params: "SharepointContentTaskParam",
    *,
    owned: bool = True,
) -> str | None:
    """Run the delta passes skipped tasks asked for, while still holding the lease.

    The knowledge is re-read before each pass: the sync that owned the lease
    may have initialised the delta token. A full sync mints its baseline
    before it enumerates, so a delta pass from that token sees the change the
    marker stands for. A knowledge still without a token had a full sync that
    failed or could not mint one; a delta pass would start a second full sync
    inside this lease, so the marker is left for the follow-up job queued
    once the lease is released.

    ``owned`` is false for a task that took the lease only on its retry: no
    sync of its own ran, so its passes are ordinary ones whose failure is the
    knowledge's status and the job's outcome.
    """
    pending_key = _pending_key(knowledge_id_str)
    result: str | None = None
    for _ in range(_PENDING_DRAIN_MAX_PASSES):
        if not await redis_client.exists(pending_key):
            break
        knowledge = await container.integration_knowledge_repo().one(
            id=params.integration_knowledge_id
        )
        if not knowledge.delta_token:
            logger.info(
                "Leaving the pending marker of knowledge %s for a full sync after "
                "the lease: it has no delta token",
                knowledge_id_str,
            )
            break
        await redis_client.delete(pending_key)
        logger.info(
            "Running pending delta pass for knowledge %s requested while the sync "
            "lease was held",
            knowledge_id_str,
        )
        if not owned:
            result = await _run_delta(service, params, knowledge)
            continue
        try:
            result = await _run_delta(service, params, knowledge, record_failure=False)
        except Exception as exc:
            # The sync that owned the lease succeeded and its status stands; the
            # marker goes back for the follow-up job queued after the release.
            log_error(
                logger,
                logging.ERROR,
                "Pending delta pass failed for knowledge %s",
                knowledge_id_str,
                error=exc,
            )
            await _leave_marker_or_fail(redis_client, knowledge_id_str)
            break
    return result


DEFERRED_FULL_SYNC_RESULT = (
    "Deferred: another sync of this source is running; "
    "a full sync starts when it finishes"
)
SKIPPED_CHANGE_RESULT = "Skipped: changes will be included in the next full sync"
SKIPPED_DELTA_SYNC_RESULT = (
    "Skipped: another sync of this source is running and applies these changes"
)


async def _reject_initial_import(
    session: AsyncSession, request: SharePointImport
) -> None:
    """Only the untouched source may leave the waiting state on rejection."""
    waiting = await fail_unstarted_sharepoint_imports(
        session,
        [request],
        error=(
            "The first SharePoint import could not start. Check access "
            "and the connection, then choose Full Sync."
        ),
    )
    if waiting:
        # Keep the original deadline and revisit after the writer commits.
        raise JobStartDeferred()


async def _preserve_org_change(
    client: "redis.Redis",
    params: SharePointImport | SharepointContentTaskParam | SharePointSyncRetry,
) -> None:
    # A directly queued notification can be the only copy of a change.
    # Never turn it or a conditional retry into a manual full sync.
    if (
        isinstance(params, SharepointContentTaskParam)
        and params.tenant_app_id is not None
        and getattr(params, "sync_trigger", None) == "webhook"
    ):
        await _leave_marker_or_fail(client, str(params.integration_knowledge_id))


async def _recover_missing_owner(
    container: "Container", params: ResourceTaskParams
) -> None:
    """Never borrow another identity for an import or personal connection."""
    if isinstance(params, SharePointImport):
        await _reject_initial_import(cast(AsyncSession, container.session()), params)
        return
    if not isinstance(params, (SharepointContentTaskParam, SharePointSyncRetry)):
        return

    # Release the queue slot and let normal follow-up selection check the
    # binding, current admins and retry schedule after commit.
    async with _sync_lease(container, params, user_unavailable=True) as (client, _):
        await _preserve_org_change(client, params)


async def _resolve_initial_import(
    container: "Container", request: SharePointImport
) -> "SharepointContentTaskParam | None":
    session = cast(AsyncSession, container.session())
    try:
        resolved = (
            await container.integration_knowledge_service().resolve_sharepoint_import(
                request
            )
        )
    except (BadRequestException, NotFoundException, UnauthorizedException):
        await _reject_initial_import(session, request)
        raise
    # A different job may already have established a cursor, stopped, or
    # scheduled a retry. The job id alone cannot establish that work is due.
    if await session.scalar(unstarted_sharepoint_imports([request])) is None:
        return None
    return resolved


async def _run_full_sync(
    redis_client: "redis.Redis",
    knowledge_id_str: str,
    container: "Container",
    params: "SharepointContentTaskParam",
    *,
    trigger: str = "manual",
) -> str:
    logger.info(f"Acquired sync lock for knowledge {knowledge_id_str}")
    service = container.sharepoint_content_service()
    started_at = datetime.now(timezone.utc)
    try:
        knowledge = await _prepare_sharepoint_sync(
            container,
            params,
            redis_client,
            _pending_full_key(knowledge_id_str),
            _pending_key(knowledge_id_str),
            trigger=trigger,
        )
        if knowledge is None:
            return SKIPPED_CHANGE_RESULT
    except (UnauthorizedException, _SyncStartUnavailable):
        # No attempt was accepted. Leave any existing retry schedule intact.
        raise
    except Exception as exc:
        # Only the preparation belongs here. Once pull_content starts it
        # records its own outcome, including any partial indexing.
        await service.record_full_sync_failure(
            params.integration_knowledge_id, exc, started_at=started_at, trigger=trigger
        )
        raise

    result = await service.pull_content(
        sync_trigger=trigger,
        token_id=params.token_id,
        tenant_app_id=params.tenant_app_id,
        integration_knowledge_id=knowledge.id,
        site_id=params.site_id,
        drive_id=params.drive_id,
        folder_id=params.folder_id,
        folder_path=params.folder_path,
        resource_type=params.resource_type,
    )

    logger.info(f"Completed full sync for knowledge {knowledge_id_str}")
    await _drain_pending_delta(
        redis_client, knowledge_id_str, container, service, params
    )
    return result


@worker.task(
    channel_type=ChannelType.PULL_SHAREPOINT_CONTENT,
    keep_result=0,
    on_missing_user=_recover_missing_owner,
)
async def pull_sharepoint_content(
    params: "SharePointImport | SharepointContentTaskParam | SharePointSyncRetry",
    container: "Container",
    **kw: object,
):
    """Run a full sync, or leave it for after the sync holding the lease.

    A full sync asked for while another sync runs (typically a manual one
    during a webhook's delta) leaves the full-sync marker; the holder queues
    the full sync once it releases the lease, and this job reports that.
    """
    knowledge_id_str = str(params.integration_knowledge_id)

    initial_import = isinstance(params, SharePointImport)
    try:
        # Jobs serialized before triggers were recorded have no such field.
        trigger = "manual"
        if isinstance(params, SharePointSyncRetry):
            trigger = "retry"
        elif getattr(params, "sync_trigger", None) == "webhook":
            trigger = "webhook"
        async with _sync_lease(container, params) as (redis_client, acquired):
            if isinstance(params, SharePointImport):
                if not acquired:
                    # Preserve the durable job and its deadline. A manual
                    # marker would override the current holder's retry plan.
                    raise _SyncStartUnavailable("Another sync holds the source")
                current = await _resolve_initial_import(container, params)
                if current is None:
                    return "Skipped: another job already attempted this import"
                params = current
            elif isinstance(params, SharePointSyncRetry):
                if not acquired:
                    # The schedule survives until the holder records its outcome.
                    return "Skipped: another sync of this source is running"
                current = (
                    await container.sharepoint_webhook_service().resolve_sync_retry(
                        params, container.user()
                    )
                )
                if current is None:
                    return "Skipped: this SharePoint retry is no longer applicable"
                params = current
            if acquired:
                return await _run_full_sync(
                    redis_client, knowledge_id_str, container, params, trigger=trigger
                )
            # A change queued without a cursor is still a change. Promoting it
            # to a manual marker here would bypass the holder's retry plan.
            await _leave_marker_or_fail(
                redis_client, knowledge_id_str, full=trigger != "webhook"
            )
        # The holder reads the markers after releasing the lease; one that
        # released before the marker was set is caught by taking it here.
        async with _sync_lease(container, params) as (redis_client, acquired):
            if trigger == "webhook":
                # If we acquired the lease, its release re-evaluates the
                # marker against the new cursor and retry schedule.
                return SKIPPED_DELTA_SYNC_RESULT
            if acquired:
                return await _run_full_sync(
                    redis_client, knowledge_id_str, container, params, trigger=trigger
                )
        logger.info(
            "Sync lease for knowledge %s is held by another sync; the full sync "
            "is queued after it",
            knowledge_id_str,
        )
        return DEFERRED_FULL_SYNC_RESULT

    except JobStartDeferred:
        raise
    except Exception as exc:
        if initial_import and isinstance(exc, _SyncStartUnavailable):
            # Only first imports have durable delivery instructions. The
            # original deadline still applies while a dependency is unavailable.
            raise JobStartDeferred() from exc
        log_error(
            logger,
            logging.ERROR,
            "Full sync failed for knowledge %s",
            knowledge_id_str,
            error=exc,
        )
        raise IntegrationSyncError(exc) from exc


@worker.task(
    channel_type=ChannelType.SYNC_SHAREPOINT_DELTA,
    on_missing_user=_recover_missing_owner,
)
async def sync_sharepoint_delta(
    params: "SharepointContentTaskParam", container: "Container", **kw: Any
):
    """
    Process incremental SharePoint changes using delta query.
    This is called by webhooks to efficiently sync only changed items.
    """
    knowledge_id_str = str(params.integration_knowledge_id)
    pending_key = _pending_key(knowledge_id_str)

    try:
        async with _sync_lease(container, params) as (redis_client, acquired):
            if acquired:
                logger.info(f"Acquired sync lock for knowledge {knowledge_id_str}")
                knowledge = await _prepare_sharepoint_sync(
                    container, params, redis_client, pending_key, trigger="webhook"
                )
                if knowledge is None:
                    return SKIPPED_CHANGE_RESULT
                service = container.sharepoint_content_service()
                result = await _run_delta(service, params, knowledge)
                await _drain_pending_delta(
                    redis_client, knowledge_id_str, container, service, params
                )
                return result

            logger.info(
                f"Sync lease for knowledge {knowledge_id_str} is held by another "
                "sync; leaving a pending marker for the lease holder"
            )
            await _leave_marker_or_fail(redis_client, knowledge_id_str)
        # The holder reads the markers after releasing the lease; one that
        # released before the marker was set is caught by taking it here.
        async with _sync_lease(container, params) as (redis_client, acquired):
            # The marker is checked first: when someone else served it there
            # is nothing to do, and preparing a sync (embedding validation)
            # must not be what fails this job.
            if acquired and await redis_client.exists(pending_key):
                knowledge = await _prepare_sharepoint_sync(
                    container, params, redis_client, trigger="webhook"
                )
                if knowledge is None:
                    return SKIPPED_CHANGE_RESULT
                service = container.sharepoint_content_service()
                drained = await _drain_pending_delta(
                    redis_client,
                    knowledge_id_str,
                    container,
                    service,
                    params,
                    owned=False,
                )
                if drained is not None:
                    return drained
        return SKIPPED_DELTA_SYNC_RESULT

    except Exception as exc:
        log_error(
            logger,
            logging.ERROR,
            "Delta sync failed for knowledge %s",
            knowledge_id_str,
            error=exc,
        )
        raise IntegrationSyncError(exc) from exc
