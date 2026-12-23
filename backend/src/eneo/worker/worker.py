from __future__ import annotations

import asyncio
import inspect
import logging
import os
from collections.abc import Awaitable
from contextlib import AsyncExitStack
from functools import wraps
from typing import Any, Callable, cast
from uuid import UUID

import sqlalchemy as sa
from arq.cron import cron
from arq.worker import Function
from arq.worker import func as arq_func
from dependency_injector import providers
from opentelemetry import trace

from eneo.database.database import AsyncSession, sessionmanager
from eneo.jobs.job_models import (
    SHAREPOINT_SYNC_QUEUE_TIMEOUT,
    JobFailureCode,
    failure_code_for_exception,
)
from eneo.jobs.job_repo import JobRepository
from eneo.jobs.job_serialization import deserialize_job, serialize_job
from eneo.jobs.task_models import ResourceTaskParams, SharePointImport
from eneo.main.config import Settings, get_settings
from eneo.main.container.container import Container, SessionProxy
from eneo.main.container.container_overrides import override_user
from eneo.main.logging import get_logger
from eneo.main.models import Channel, ChannelType, RedisMessage, Status
from eneo.observability.error_log import log_error
from eneo.redis.connection import build_arq_redis_settings
from eneo.server.dependencies import lifespan
from eneo.worker.job_actor import JobActor, JobActorGoneError, load_job_user
from eneo.worker.task_manager import (
    JobCheckpointError,
    JobStartDeferred,
    TaskManager,
    WorkerConfig,
    publish_task_status,
)

logger = get_logger(__name__)

ARQContext = dict[str, object]


class _JobUserMissing(Exception):
    """The job outlived its user. No task may run under that identity."""


def _job_id_from_ctx(ctx: ARQContext) -> UUID | None:
    job_id = cast(UUID | str | None, ctx.get("job_id"))
    if job_id is None:
        return None
    if isinstance(job_id, UUID):
        return job_id
    try:
        return UUID(str(job_id))
    except ValueError:
        return None


_tracer = trace.get_tracer("eneo.worker")


def _traced_job(kind: str, wrapper_fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an ARQ job coroutine in a root span.

    All log lines and auto-instrumented child spans produced while the job runs
    inherit the span's trace_id, so a job's output is correlatable in a log
    aggregation system. v1 decision: jobs start their OWN root trace, with no
    link to the HTTP request that enqueued them (ARQ has no metadata envelope
    separate from job kwargs). ``kind`` is "job" for queued jobs and "cron" for
    scheduled ones, yielding span names "arq.job <name>" / "arq.cron <name>".

    Applied at registration so it preserves the wrapped function's __name__ /
    __qualname__ — ARQ identifies jobs by name, so this must not change them.
    """
    job_name = getattr(wrapper_fn, "__name__", kind)

    @wraps(wrapper_fn)
    async def traced(ctx: ARQContext, *args: Any, **kwargs: Any) -> Any:
        job_id = _job_id_from_ctx(ctx)
        attrs: dict[str, str] = {"arq.job_name": job_name}
        if job_id is not None:
            attrs["arq.job_id"] = str(job_id)
        with _tracer.start_as_current_span(f"arq.{kind} {job_name}", attributes=attrs):
            return await wrapper_fn(ctx, *args, **kwargs)

    return traced


def _log_startup_diagnostics(settings: Settings) -> None:
    """Log effective worker settings and detect common env var typos.

    Why: Prevents config drift and helps diagnose issues caused by
    typos in environment variable names (e.g., TRESHOLD vs THRESHOLD).
    """
    # Common env var typos and naming mismatches to detect
    typo_checks = [
        ("CRAWL_HEARBEAT_INTERVAL_SECONDS", "CRAWL_HEARTBEAT_INTERVAL_SECONDS"),
        ("WORKER_MAX_CONCURRENT_JOBS", "WORKER_MAX_JOBS"),  # naming mismatch
    ]

    # Check for typos in environment
    typos_found: list[str] = []
    for typo, correct in typo_checks:
        if typo in os.environ:
            typos_found.append(f"{typo} (should be {correct})")

    if typos_found:
        logger.warning(
            "Detected possible env var typos (these are ignored)",
            extra={"typos": typos_found},
        )

    # Log effective worker/crawler settings
    logger.info(
        "Worker startup diagnostics - effective settings",
        extra={
            # Redis settings (connection resilience)
            "redis_host": settings.redis_host,
            "redis_port": settings.redis_port,
            "redis_conn_timeout": settings.redis_conn_timeout,
            "redis_conn_retries": settings.redis_conn_retries,
            "redis_conn_retry_delay": settings.redis_conn_retry_delay,
            "redis_retry_on_timeout": settings.redis_retry_on_timeout,
            "redis_socket_keepalive": settings.redis_socket_keepalive,
            "redis_health_check_interval": settings.redis_health_check_interval,
            "redis_max_connections": settings.redis_max_connections,
            # Concurrency settings
            "worker_max_jobs": settings.worker_max_jobs,
            "crawl_job_concurrency_limit": (
                settings.effective_crawl_job_concurrency_limit
            ),
            # Crawl settings
            "crawl_max_length": settings.crawl_max_length,
            "crawl_heartbeat_interval_seconds": settings.crawl_heartbeat_interval_seconds,
            "crawl_heartbeat_max_failures": settings.crawl_heartbeat_max_failures,
        },
    )


class Worker:
    """
    Worker class responsible for managing and executing functions, tasks, and cron jobs.

    Attributes:
        functions (list): List of registered functions.
        cron_jobs (list): List of registered cron jobs.
        redis_settings (RedisSettings): Redis settings for the worker.
        on_startup (callable): Function to call on startup.
        on_shutdown (callable): Function to call on shutdown.
        retry_jobs (bool): Flag to indicate if jobs should be retried.
        job_timeout (int): Timeout for jobs in seconds.
        max_jobs (int): Maximum number of jobs.
        expires_extra_ms (int): Extra expiration time in milliseconds.

    Methods:
        _create_container(session: AsyncSession) -> Container:
            Creates a dependency injection container with the given session.

        _override_user_if_required(container: Container, user_id: UUID):
            Overrides the user in the container if required.

        startup(ctx):
            Starts up the worker and sets up necessary configurations.

        shutdown(ctx):
            Shuts down the worker and performs cleanup.

        function(with_user: bool = True):
            Decorator to register a function with optional user context.

        task(with_user: bool = True):
            Decorator to register a task with optional user context.

        cron_job(**decorator_kwargs):
            Decorator to register a cron job with additional arguments.

        include_subworker(sub_worker: Worker):
            Includes functions and cron jobs from a sub-worker.
    """

    def __init__(self):
        super().__init__()
        settings = get_settings()
        self.functions: list[Callable[..., Any] | Function] = []
        self.cron_jobs: list[Any] = []
        self.redis_settings = build_arq_redis_settings(settings)
        self.on_startup = self.startup
        self.on_shutdown = self.shutdown
        self.retry_jobs = False
        self.job_serializer = serialize_job
        self.job_deserializer = deserialize_job
        # Job timeout is a safety net - uses global env default as upper bound.
        # Per-tenant crawl timeouts are enforced by the async Python crawl engine.
        self.job_timeout = (
            settings.crawl_max_length + 60 * 60
        )  # crawl window + 1h buffer
        self.max_jobs = settings.worker_max_jobs
        self.expires_extra_ms = 604800000  # 1 week

        # ARQ v0.26+ features for improved job management
        # allow_abort_jobs: Enables job.abort() to cancel running/queued jobs
        # Why: Allows preemption of stale jobs without complex Compare-and-Swap SQL
        self.allow_abort_jobs = True

        # health_check_interval: How often to update worker health key in Redis
        self.health_check_interval = 60  # seconds (default is 3600)

        # job_completion_wait: Time to wait for jobs to complete on shutdown
        # Give in-process async crawl tasks time to cancel and close HTTP responses.
        self.job_completion_wait = 60  # seconds

        # ARQ lifecycle hooks for job observability
        # NOTE: on_job_start removed - conflicts with mark_job_started() CAS check
        # after_job_end is safe - runs AFTER job completes, no CAS conflict
        self.after_job_end = self._after_job_end

    async def _after_job_end(self, ctx: ARQContext) -> None:
        """Log completion; ARQ does not provide the job result in this context."""
        job_id = _job_id_from_ctx(ctx)
        if not job_id:
            return

        logger.debug(
            "Job ended (ARQ hook)",
            extra={
                "job_id": str(job_id),
                "job_try": ctx.get("job_try", 1),
            },
        )

    async def _create_container(
        self,
        session: AsyncSession,
        actor: "JobActor | None" = None,
    ) -> Container:
        container = Container(session=providers.Object(session))
        if actor is not None and actor.present:
            await self._override_user(container=container, actor=actor)
        return container

    async def _override_user(self, container: Container, actor: "JobActor"):
        """Run the job as whoever queued it: the person, or the service key's
        made-up user, signed in again from the key. A caller whose access has
        ended since (a removed person, a revoked key, a disabled principal)
        is not found, and no task runs under that identity."""
        user = await load_job_user(container, actor)
        if user is None:
            raise _JobUserMissing()
        override_user(container=container, user=user)

    def _get_kwargs(
        self,
        func: Callable[..., Any],
        task_manager: TaskManager,
        checkpoint: Callable[[], Awaitable[None]],
    ) -> dict[str, Any]:
        sig = inspect.signature(func)
        parameters = {k for k in sig.parameters if k not in {"params", "container"}}
        kwargs: dict[str, Any] = {}

        if "worker_config" in parameters:
            kwargs["worker_config"] = WorkerConfig(task_manager=task_manager)
        if "checkpoint" in parameters:
            kwargs["checkpoint"] = checkpoint

        return kwargs

    async def startup(self, ctx: ARQContext) -> None:
        # OTEL must be initialised before lifespan.startup() so that
        # SQLAlchemy, Redis, and aiohttp auto-instrumentation patches are
        # active before those engines/pools are created.
        from eneo.main.observability import init_observability

        init_observability()

        await lifespan.startup()
        # Log effective settings at startup for observability
        settings = get_settings()
        _log_startup_diagnostics(settings)

    async def shutdown(self, ctx: ARQContext) -> None:
        del ctx
        await lifespan.shutdown()

    def function(
        self,
        with_user: bool = True,
        *,
        keep_result: int | None = None,
        raise_on_false: bool = False,
    ):
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(func)
            async def wrapper(ctx: ARQContext, params: object) -> Any:
                # A job's parameters can carry text that retention removes,
                # such as a file's name in an audit event: name the job only.
                logger.debug(
                    f"Executing {func.__name__}",
                    extra={"job_id": str(ctx.get("job_id"))},
                )

                async with sessionmanager.session() as session, session.begin():
                    actor = JobActor.of(params) if with_user else None
                    container = await self._create_container(session, actor=actor)
                    job_id = _job_id_from_ctx(ctx)
                    assert job_id is not None
                    result = await func(job_id, params, container=container)

                # ARQ counts every normal return as a success. Only opt-in jobs
                # use False for failure, and their partial work and FAILED row
                # must commit before we signal that failure to ARQ.
                if raise_on_false and result is False:
                    raise RuntimeError(f"{func.__name__} failed")
                return result

            traced = _traced_job("job", wrapper)
            self.functions.append(
                arq_func(traced, keep_result=keep_result)
                if keep_result is not None
                else traced
            )
            return wrapper

        return decorator

    def long_running_function(
        self, with_user: bool = True, *, keep_result: int | None = None
    ):
        """Decorator for long-running tasks (crawls, batch jobs).

        Unlike function(), this does NOT hold a database session for the entire
        task duration. Instead:

        1. BOOTSTRAP PHASE (~50ms): Short-lived session to look up user
        2. EXECUTION PHASE: Task runs with sessionless container
        3. DB OPERATIONS: Task uses Container.session_scope() for each DB op

        This prevents DB pool exhaustion for tasks that run minutes to hours.
        The task is responsible for managing its own DB sessions via session_scope().

        Example:
            @worker.long_running_function()
            async def crawl(job_id, params, container):
                # NO session held here - use session_scope for DB ops:
                async with Container.session_scope() as session:
                    repo = container.some_repo(session=session)
                    await repo.update(...)
                # Session returned to pool immediately
        """

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(func)
            async def wrapper(ctx: ARQContext, params: object) -> Any:
                logger.debug(
                    f"Executing long-running {func.__name__} with context {ctx}"
                )

                # PHASE 1: Bootstrap - short-lived session for user lookup only
                # Pattern: Query ORM → Convert to Pydantic INSIDE session → Return pure Python data
                # Why: Pydantic model is session-independent, safe to use after session closes
                user = None
                # Whether the job names someone to run as. When it does and
                # they cannot be signed in, the task is not started at all.
                signs_in = False
                params_user_id = cast(UUID | None, getattr(params, "user_id", None))
                if with_user and params_user_id:
                    signs_in = True
                    async with sessionmanager.session() as session:
                        async with session.begin():
                            # Import here to avoid circular imports at module level
                            from sqlalchemy.orm import selectinload

                            from eneo.database.tables.tenant_table import Tenants
                            from eneo.database.tables.users_table import Users
                            from eneo.users.user import UserInDB

                            # Query with ALL selectinload options (exact match with UsersRepository._get_options())
                            # CRITICAL: Every relationship field in UserInDB must be loaded here.
                            # Missing any relationship causes MissingGreenlet/DetachedInstanceError
                            # when Pydantic tries to validate (triggers lazy load in async context).
                            stmt = (
                                sa.select(Users)
                                .where(Users.id == params_user_id)
                                .where(Users.deleted_at.is_(None))  # Soft-delete safety
                                .options(
                                    selectinload(Users.roles),
                                    selectinload(Users.tenant).selectinload(
                                        Tenants.modules
                                    ),
                                    selectinload(Users.user_groups),
                                )
                            )
                            result = await session.execute(stmt)
                            user_row = result.scalar_one_or_none()
                            if user_row:
                                # Convert ORM → Pydantic INSIDE session (while relationships accessible)
                                # This creates a pure Python object with no ORM bindings.
                                # No expunge() needed - we're not using the ORM object after this.
                                user = UserInDB.model_validate(user_row)
                elif with_user and JobActor.of(params).is_service_key:
                    signs_in = True
                    # A job a service key queued: sign the key's made-up user
                    # in again. It is built in memory, so it is as free of the
                    # session as the validated person above.
                    async with sessionmanager.session() as session:
                        async with session.begin():
                            user = await load_job_user(
                                Container(session=providers.Object(session)),
                                JobActor.of(params),
                            )
                    # Session returned to pool HERE (~50ms total)
                    # `user` is now a Pydantic model - pure Python data, session-independent

                job_id = _job_id_from_ctx(ctx)
                assert job_id is not None
                if signs_in and user is None:
                    # A removed person, a revoked or expired key, a disabled
                    # principal. Started without them the task would take the
                    # job and then stop before it could say why, leaving it
                    # in progress until the stale-job cleanup. It fails here
                    # instead, and only while it is still queued: a job that
                    # is already running belongs to another delivery.
                    logger.warning(
                        f"Not running {func.__name__}: whoever queued it no "
                        "longer has access",
                        extra={"job_id": str(job_id)},
                    )
                    await self._record_job_failure(
                        job_id, JobActorGoneError(), only_if_queued=True
                    )
                    return None

                # PHASE 2: Create sessionless container with SessionProxy
                # Inject SessionProxy() instead of None. This allows dependencies (like JobRepo)
                # to be instantiated without failing type validation. The proxy delegates to
                # the ContextVar set by session_scope(), raising a clear error if accessed
                # outside a scope instead of cryptic "None is not AsyncSession" during DI.
                container = Container(session=providers.Object(SessionProxy()))

                # Override user if found during bootstrap
                if user is not None:
                    from eneo.main.container.container_overrides import override_user

                    override_user(container=container, user=user)

                # PHASE 3: Execute task - NO session held
                # Task uses Container.session_scope() for DB operations
                logger.debug(
                    f"Starting long-running task {func.__name__} (sessionless)",
                    extra={"job_id": str(job_id)},
                )
                return await func(job_id, params, container=container)

            traced = _traced_job("job", wrapper)
            self.functions.append(
                arq_func(traced, keep_result=keep_result)
                if keep_result is not None
                else traced
            )
            return wrapper

        return decorator

    def task(
        self,
        with_user: bool = True,
        channel_type: ChannelType | None = None,
        *,
        keep_result: int | None = None,
        max_tries: int | None = None,
        claim_before_run: Callable[[JobRepository, UUID], Awaitable[bool]]
        | None = None,
        function_alias: str | None = None,
        on_missing_user: Callable[[Container, ResourceTaskParams], Awaitable[None]]
        | None = None,
    ):
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            if (
                "checkpoint" in inspect.signature(func).parameters
                and claim_before_run is None
            ):
                raise ValueError("Job checkpoints require a committed start")

            @wraps(func)
            async def wrapper(ctx: ARQContext, params: ResourceTaskParams) -> Any:
                # A job's parameters can carry text that retention removes:
                # name the job only.
                logger.debug(
                    f"Executing {func.__name__}",
                    extra={"job_id": str(ctx.get("job_id"))},
                )

                job_id = _job_id_from_ctx(ctx)
                assert job_id is not None
                actor = JobActor.of(params) if with_user else None
                user_id = actor.user_id if actor is not None else None

                task_manager: TaskManager | None = None
                claim_pending = claim_before_run is not None
                initial_import = isinstance(params, SharePointImport)
                try:
                    if claim_before_run is not None:
                        async with sessionmanager.session() as start, start.begin():
                            if not await claim_before_run(JobRepository(start), job_id):
                                return False
                        # Only a confirmed commit lets this delivery fail a running job.
                        claim_pending = False

                    async with (
                        sessionmanager.session() as session,
                        AsyncExitStack() as transactions,
                    ):
                        await transactions.enter_async_context(session.begin())
                        try:
                            container = await self._create_container(
                                session, actor=actor
                            )
                        except _JobUserMissing:
                            # Only the delivery that settled this job may
                            # recover its work, without an acting user.
                            container = await self._create_container(session)
                            failed = await container.job_repo().fail_job(
                                job_id,
                                failure_code=JobFailureCode.RESOURCES_MISSING,
                                only_if_queued=claim_before_run is None,
                            )
                            if failed is not None and on_missing_user is not None:
                                await on_missing_user(container, params)
                            return False
                        # Hold the row through completion so recovery skips live work.
                        repo = container.job_repo()
                        if claim_before_run is not None:
                            started = await repo.touch_job(job_id)
                        elif initial_import:
                            # Do not let a late delivery beat the next cleanup run.
                            started = await repo.mark_job_started(
                                job_id, durable_queue_age=SHAREPOINT_SYNC_QUEUE_TIMEOUT
                            )
                        else:
                            started = await repo.mark_job_started(job_id)
                        if not started:
                            return False
                        task_manager = container.task_manager(
                            job_id=job_id,
                            resource_id=params.id,
                            channel_type=channel_type,
                        )

                        async def checkpoint() -> None:
                            # Commit the finished file before another provider call. Reacquire
                            # the job on the same session so even a one-slot pool can progress.
                            try:
                                # A long provider call can outlive the grace period.
                                # Refresh with wall-clock time before releasing the lock.
                                await repo.touch_job(job_id)
                                await transactions.aclose()
                                await transactions.enter_async_context(session.begin())
                                if await repo.touch_job(job_id):
                                    return
                            except Exception as exc:
                                raise JobCheckpointError(
                                    "Could not save app progress"
                                ) from exc
                            raise JobCheckpointError("App job is no longer running")

                        optional_kwargs = self._get_kwargs(
                            func, task_manager, checkpoint
                        )

                        async with task_manager.set_status_on_exception(
                            status_already_set=True, transactional=True
                        ):
                            await task_manager.publish_status(Status.IN_PROGRESS)
                            task_manager.result_location = await func(
                                params, container=container, **optional_kwargs
                            )

                        success = task_manager.successful()
                except (Exception, asyncio.CancelledError) as exc:
                    if initial_import and isinstance(exc, asyncio.CancelledError):
                        # The first import claims the job and saves the sync in one
                        # transaction. Rollback restores the queued job, its delivery
                        # instructions and deadline. A separate failure write would
                        # discard them. Let ARQ observe the cancellation.
                        raise
                    if (
                        isinstance(exc, JobStartDeferred)
                        and claim_before_run is None
                        and keep_result == 0
                    ):
                        # The transaction rolled back the QUEUED -> IN_PROGRESS
                        # claim, including its timestamp. A retained ARQ result
                        # would block redelivery under this same job id.
                        logger.warning(
                            "Job %s deferred before start for durable redelivery",
                            job_id,
                        )
                        if task_manager is not None:
                            await task_manager.publish_status(Status.QUEUED)
                        return False
                    if await self._record_job_failure(
                        job_id, exc, only_if_queued=claim_pending
                    ):
                        if task_manager is not None:
                            await task_manager.publish_status(Status.FAILED)
                        elif channel_type is not None and user_id is not None:
                            await publish_task_status(
                                Channel(type=channel_type, user_id=user_id),
                                RedisMessage(id=params.id, status=Status.FAILED),
                            )
                    raise

                assert success is not None
                await task_manager.publish_status(
                    Status.COMPLETE if success else Status.FAILED
                )
                return success

            traced = _traced_job("job", wrapper)
            self.functions.append(
                arq_func(traced, keep_result=keep_result, max_tries=max_tries)
                if keep_result is not None or max_tries is not None
                else traced
            )
            if function_alias is not None:
                self.functions.append(
                    arq_func(
                        traced,
                        name=function_alias,
                        keep_result=keep_result,
                        max_tries=max_tries,
                    )
                )
            return wrapper

        return decorator

    async def _record_job_failure(
        self,
        job_id: UUID,
        exc: BaseException,
        *,
        only_if_queued: bool = False,
    ) -> bool:
        """Record the failure in a fresh session so the job is not left pending
        until the reaper finds it.

        Like a task's own failure it is stored as its code: a commit error
        carries SQL with bound values.

        Nobody is signed in for it. The job may have failed because whoever
        queued it cannot be signed in any more (a revoked key, a disabled
        principal, a removed person), and that must not keep the failure
        from being written.
        """
        code = failure_code_for_exception(exc)
        try:
            async with sessionmanager.session() as session, session.begin():
                container = await self._create_container(session)
                failed = await container.job_repo().fail_job(
                    job_id, failure_code=code, only_if_queued=only_if_queued
                )
            return failed is not None
        except Exception as error:
            log_error(
                logger,
                logging.ERROR,
                "Could not record job failure after task rollback",
                error=error,
                extra={"job_id": str(job_id), "failure_code": code.value},
            )
            return False

    def cron_job(self, *, manages_own_session: bool = False, **decorator_kwargs: Any):
        """Register a cron job.

        By default the wrapper opens one session and one transaction around
        the job — fine for short jobs that mutate a few rows. Long-running
        jobs that need many small transactions (e.g. cleanup loops that
        delete or migrate one row at a time so locks don't pile up) should
        set ``manages_own_session=True``: the wrapper then provides the
        session for container DI but does not open a transaction, leaving
        the job to call ``async with session.begin():`` per batch. The old
        workaround for this — opening a second session and overriding the
        container's session provider with a ``cast(Any, ...)`` — was easy
        to copy wrong and left the outer transaction doing nothing.
        """

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(func)
            async def wrapper(ctx: ARQContext) -> Any:
                logger.debug(f"Executing {func.__name__}")

                if manages_own_session:
                    async with sessionmanager.session() as session:
                        container = await self._create_container(session)
                        return await func(container=container)
                else:
                    async with sessionmanager.session() as session, session.begin():
                        container = await self._create_container(session)
                        return await func(container=container)

            self.cron_jobs.append(
                cron(_traced_job("cron", wrapper), **decorator_kwargs)
            )
            return wrapper

        return decorator

    def include_subworker(self, sub_worker: "Worker") -> None:
        self.functions.extend(sub_worker.functions)
        self.cron_jobs.extend(sub_worker.cron_jobs)

        logger.debug(
            "Including functions from subworker: %s",
            [
                registered.name
                if isinstance(registered, Function)
                else registered.__name__
                for registered in sub_worker.functions
            ],
        )
        logger.debug(
            "Including cron jobs from subworker: %s",
            sub_worker.cron_jobs,
        )
