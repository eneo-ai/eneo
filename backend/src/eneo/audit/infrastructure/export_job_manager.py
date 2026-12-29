"""Redis-backed manager for tracking async audit log export jobs."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, cast
from uuid import UUID

import redis.asyncio as aioredis
from redis.asyncio.client import Pipeline

from eneo.audit.domain.export_job import (
    ExportJob,
    ExportJobRedisDict,
    ExportJobStatus,
)
from eneo.main.config import get_settings
from eneo.main.logging import get_logger

logger = get_logger(__name__)


class ExportJobManager:
    """Manages export job state in Redis.

    Key pattern: audit_export:{tenant_id}:{job_id}
    TTL: 24 hours (configurable via export_max_age_hours)

    The API and worker share a single job record. A cancellation is a terminal
    transition on that record, so it cannot expire independently of the job.
    """

    KEY_PREFIX = "audit_export"

    def __init__(self, redis: aioredis.Redis):
        super().__init__()
        self.redis = redis
        self._settings = get_settings()

    def _job_key(self, tenant_id: UUID, job_id: UUID) -> str:
        """Generate Redis key for a job."""
        return f"{self.KEY_PREFIX}:{tenant_id}:{job_id}"

    def _tenant_jobs_pattern(self, tenant_id: UUID) -> str:
        """Generate pattern to match all jobs for a tenant."""
        return f"{self.KEY_PREFIX}:{tenant_id}:*"

    def _calculate_ttl_seconds(self) -> int:
        """Calculate TTL in seconds from config."""
        return self._settings.export_max_age_hours * 3600

    async def create_job(
        self,
        job_id: UUID,
        tenant_id: UUID,
        format: str = "csv",
    ) -> ExportJob:
        """Create a new export job in pending state.

        Args:
            job_id: Unique job identifier
            tenant_id: Tenant for multi-tenant isolation
            format: Export format (csv or jsonl)

        Returns:
            Created ExportJob instance
        """
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=self._settings.export_max_age_hours)

        job = ExportJob(
            job_id=job_id,
            tenant_id=tenant_id,
            status=ExportJobStatus.PENDING,
            format=format,
            created_at=now,
            expires_at=expires_at,
        )

        key = self._job_key(tenant_id, job_id)
        ttl = self._calculate_ttl_seconds()

        await self.redis.setex(
            key,
            ttl,
            json.dumps(job.to_redis_dict()),
        )

        logger.info(
            "Created export job",
            extra={
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
                "format": format,
            },
        )

        return job

    async def get_job(self, tenant_id: UUID, job_id: UUID) -> Optional[ExportJob]:
        return await self._read_job(self._job_key(tenant_id, job_id))

    @staticmethod
    def _decode_job(data: str | bytes) -> ExportJob:
        job = ExportJob.from_redis_dict(cast(ExportJobRedisDict, json.loads(data)))
        # An earlier API could leave a queued job pending with only the flag set.
        if job.cancelled:
            job.status = ExportJobStatus.CANCELLED
        return job

    async def _read_job(self, key: str) -> Optional[ExportJob]:
        data = await self.redis.get(key)
        return self._decode_job(data) if data else None

    async def _update_active_job(
        self, tenant_id: UUID, job_id: UUID, change: Callable[[ExportJob], None]
    ) -> Optional[ExportJob]:
        """Return the winning state, even when another writer finished first.

        Redis watches the job and retries the read and change if it was modified
        before EXEC. A late writer cannot revive a cancelled or expired export.
        """
        key = self._job_key(tenant_id, job_id)

        async def update(pipe: Pipeline) -> Optional[ExportJob]:
            data = await pipe.get(key)
            if not data:
                return None
            job = self._decode_job(data)
            if job.is_terminal():
                return job

            change(job)
            value = json.dumps(job.to_redis_dict())
            pipe.multi()
            if job.status is ExportJobStatus.CANCELLED:
                pipe.set(key, value, keepttl=True)
            else:
                pipe.setex(key, self._calculate_ttl_seconds(), value)
            return job

        # With value_from_callable Redis returns the callback result, not the
        # list of replies from EXEC included in the client's return annotation.
        return cast(
            ExportJob | None,
            await self.redis.transaction(update, key, value_from_callable=True),
        )

    async def update_progress(
        self,
        tenant_id: UUID,
        job_id: UUID,
        processed_records: int,
        total_records: int,
    ) -> Optional[ExportJob]:
        """Update job progress.

        Called periodically by the worker (every export_progress_interval records).

        Args:
            tenant_id: Tenant ID
            job_id: Job ID
            processed_records: Number of records processed so far
            total_records: Total records to process

        Returns:
            Updated ExportJob if found, None otherwise
        """

        def report(job: ExportJob) -> None:
            job.processed_records = processed_records
            job.total_records = total_records

            # Calculate progress percentage
            if total_records > 0:
                job.progress = min(99, int((processed_records / total_records) * 100))
            else:
                job.progress = 0

            # Ensure job is in PROCESSING state
            if job.status == ExportJobStatus.PENDING:
                job.status = ExportJobStatus.PROCESSING
                job.started_at = datetime.now(timezone.utc)

        return await self._update_active_job(tenant_id, job_id, report)

    async def mark_processing(
        self,
        tenant_id: UUID,
        job_id: UUID,
    ) -> Optional[ExportJob]:
        """Mark job as processing (started).

        Args:
            tenant_id: Tenant ID
            job_id: Job ID

        Returns:
            Updated ExportJob if found, None otherwise
        """

        def start(job: ExportJob) -> None:
            job.status = ExportJobStatus.PROCESSING
            job.started_at = datetime.now(timezone.utc)

        return await self._update_active_job(tenant_id, job_id, start)

    async def complete_job(
        self,
        tenant_id: UUID,
        job_id: UUID,
        file_path: str,
        file_size_bytes: int,
        total_records: int,
    ) -> Optional[ExportJob]:
        """Mark job as completed with file info.

        Args:
            tenant_id: Tenant ID
            job_id: Job ID
            file_path: Path to generated export file
            file_size_bytes: Size of the file in bytes
            total_records: Total records exported

        Returns:
            Updated ExportJob if found, None otherwise
        """

        def complete(job: ExportJob) -> None:
            job.status = ExportJobStatus.COMPLETED
            job.progress = 100
            job.processed_records = total_records
            job.total_records = total_records
            job.file_path = file_path
            job.file_size_bytes = file_size_bytes
            job.completed_at = datetime.now(timezone.utc)

        return await self._update_active_job(tenant_id, job_id, complete)

    async def fail_job(
        self,
        tenant_id: UUID,
        job_id: UUID,
        error_message: str,
    ) -> Optional[ExportJob]:
        """Mark job as failed with error details.

        Args:
            tenant_id: Tenant ID
            job_id: Job ID
            error_message: Error description

        Returns:
            Updated ExportJob if found, None otherwise
        """

        def fail(job: ExportJob) -> None:
            job.status = ExportJobStatus.FAILED
            job.error_message = error_message
            job.completed_at = datetime.now(timezone.utc)

        return await self._update_active_job(tenant_id, job_id, fail)

    async def set_cancelled(
        self,
        tenant_id: UUID,
        job_id: UUID,
    ) -> bool:
        """Accept cancellation once and acknowledge a retry of the same request."""

        def cancel(job: ExportJob) -> None:
            job.status = ExportJobStatus.CANCELLED
            job.cancelled = True
            job.completed_at = datetime.now(timezone.utc)

        job = await self._update_active_job(tenant_id, job_id, cancel)
        if job is None or job.status is not ExportJobStatus.CANCELLED:
            return False
        logger.info(
            "Export cancellation accepted",
            extra={"job_id": str(job_id), "tenant_id": str(tenant_id)},
        )
        return True

    async def is_cancelled(
        self,
        tenant_id: UUID,
        job_id: UUID,
    ) -> bool:
        """Check if a job has been marked for cancellation.

        Called by the worker periodically during processing.

        Args:
            tenant_id: Tenant ID
            job_id: Job ID

        Returns:
            True if job should be cancelled, False otherwise
        """
        job = await self.get_job(tenant_id, job_id)
        return job is None or job.status is ExportJobStatus.CANCELLED

    async def count_active_jobs(self, tenant_id: UUID) -> int:
        """Count the export jobs of a tenant that wait or run.

        Used for concurrency limiting.

        Args:
            tenant_id: Tenant ID

        Returns:
            Number of pending or processing jobs, as `get_job` tells it
        """
        pattern = self._tenant_jobs_pattern(tenant_id)
        cursor = 0
        active_count = 0
        redis_client = cast(Any, self.redis)

        while True:
            cursor, keys = cast(
                tuple[int, list[str]],
                await redis_client.scan(cursor=cursor, match=pattern, count=100),
            )

            for key in keys:
                job = await self._read_job(key)
                if job and not job.is_terminal():
                    active_count += 1

            if cursor == 0:
                break

        return active_count

    async def delete_job(self, tenant_id: UUID, job_id: UUID) -> bool:
        """Delete a job from Redis.

        Used during cleanup of old jobs.

        Args:
            tenant_id: Tenant ID
            job_id: Job ID

        Returns:
            True if job was deleted, False if not found
        """
        key = self._job_key(tenant_id, job_id)
        result = await self.redis.delete(key)
        return result > 0

    async def get_expired_jobs(self) -> list[ExportJob]:
        """Get all expired jobs across all tenants.

        Used by the cleanup cron job.

        Returns:
            List of expired ExportJob instances
        """
        pattern = f"{self.KEY_PREFIX}:*"
        cursor = 0
        expired_jobs: list[ExportJob] = []
        now = datetime.now(timezone.utc)
        redis_client = cast(Any, self.redis)

        while True:
            cursor, keys = cast(
                tuple[int, list[str]],
                await redis_client.scan(cursor=cursor, match=pattern, count=100),
            )

            for key in keys:
                job = await self._read_job(key)
                if job and job.expires_at <= now:
                    expired_jobs.append(job)

            if cursor == 0:
                break

        return expired_jobs
