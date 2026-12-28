"""Redis-backed manager for tracking async audit log export jobs."""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, cast
from uuid import UUID

import redis.asyncio as aioredis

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

    A job is read and written back whole, so once it is created only its worker
    may write it. Whoever cancels it writes a key of its own instead: the two
    would otherwise undo what the other had just written.

    What the worker has written is therefore not all there is to know about a
    job. `get_job` tells how it stands.
    """

    KEY_PREFIX = "audit_export"
    CANCEL_KEY_PREFIX = "audit_export_cancelled"  # not found when looking for jobs
    # A worker writes its job every few thousand records. One that has been silent
    # for this long was killed, and its job will never be finished.
    LOST_AFTER_SECONDS = 15 * 60

    def __init__(self, redis: aioredis.Redis):
        super().__init__()
        self.redis = redis
        self._settings = get_settings()

    def _job_key(self, tenant_id: UUID, job_id: UUID) -> str:
        """Generate Redis key for a job."""
        return f"{self.KEY_PREFIX}:{tenant_id}:{job_id}"

    def _cancel_key(self, tenant_id: UUID, job_id: UUID) -> str:
        """Generate Redis key that exists once a job has been cancelled."""
        return f"{self.CANCEL_KEY_PREFIX}:{tenant_id}:{job_id}"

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
        """Get a job as it stands, for whoever asks about it.

        A job is cancelled as soon as a cancellation has been accepted, and failed
        when its worker is lost, although the worker has written neither.

        Args:
            tenant_id: Tenant ID (for key construction and validation)
            job_id: Job ID to retrieve

        Returns:
            ExportJob if found, None otherwise
        """
        job = await self._read_job(self._job_key(tenant_id, job_id))
        return await self._as_it_stands(job) if job else None

    async def _read_job(self, key: str) -> Optional[ExportJob]:
        """What the worker wrote last, which is what it writes back."""
        data = await self.redis.get(key)
        if not data:
            return None
        return ExportJob.from_redis_dict(cast(ExportJobRedisDict, json.loads(data)))

    async def _as_it_stands(self, job: ExportJob) -> ExportJob:
        # Only a job that has not ended can be cancelled. Its worker may still have
        # come to the end in the same moment, but whoever cancelled has been told so.
        if await self._has_been_cancelled(job):
            job.status = ExportJobStatus.CANCELLED
        elif job.status is ExportJobStatus.PROCESSING and await self._is_lost(job):
            job.status = ExportJobStatus.FAILED
        return job

    async def _has_been_cancelled(self, job: ExportJob) -> bool:
        # One that was cancelled just before an upgrade can still be in the queue.
        return job.cancelled or bool(
            await self.redis.exists(self._cancel_key(job.tenant_id, job.job_id))
        )

    async def _is_lost(self, job: ExportJob) -> bool:
        # Each write gives the key its full time to live again, so what is left of
        # it tells when the last one was, by one clock for every host.
        seconds_left = await self.redis.ttl(self._job_key(job.tenant_id, job.job_id))
        return self._calculate_ttl_seconds() - seconds_left > self.LOST_AFTER_SECONDS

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
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return None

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

        key = self._job_key(tenant_id, job_id)
        ttl = self._calculate_ttl_seconds()

        await self.redis.setex(
            key,
            ttl,
            json.dumps(job.to_redis_dict()),
        )

        return job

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
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return None

        job.status = ExportJobStatus.PROCESSING
        job.started_at = datetime.now(timezone.utc)

        key = self._job_key(tenant_id, job_id)
        ttl = self._calculate_ttl_seconds()

        await self.redis.setex(
            key,
            ttl,
            json.dumps(job.to_redis_dict()),
        )

        logger.info(
            "Export job started processing",
            extra={
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
            },
        )

        return job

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
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return None

        job.status = ExportJobStatus.COMPLETED
        job.progress = 100
        job.processed_records = total_records
        job.total_records = total_records
        job.file_path = file_path
        job.file_size_bytes = file_size_bytes
        job.completed_at = datetime.now(timezone.utc)

        key = self._job_key(tenant_id, job_id)
        ttl = self._calculate_ttl_seconds()

        await self.redis.setex(
            key,
            ttl,
            json.dumps(job.to_redis_dict()),
        )

        logger.info(
            "Export job completed",
            extra={
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
                "file_path": file_path,
                "file_size_bytes": file_size_bytes,
                "total_records": total_records,
            },
        )

        return job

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
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return None

        job.status = ExportJobStatus.FAILED
        job.error_message = error_message
        job.completed_at = datetime.now(timezone.utc)

        key = self._job_key(tenant_id, job_id)
        ttl = self._calculate_ttl_seconds()

        await self.redis.setex(
            key,
            ttl,
            json.dumps(job.to_redis_dict()),
        )

        logger.error(
            "Export job failed",
            extra={
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
                "error_message": error_message,
            },
        )

        return job

    async def set_cancelled(
        self,
        tenant_id: UUID,
        job_id: UUID,
    ) -> bool:
        """Signal a job to be cancelled.

        Leaves a note which the worker looks for periodically.
        The worker will then stop processing and mark the job as CANCELLED.

        Args:
            tenant_id: Tenant ID
            job_id: Job ID

        Returns:
            True if job was found and can be cancelled, False otherwise
        """
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return False

        if not job.can_be_cancelled():
            return False

        await self.redis.setex(
            self._cancel_key(tenant_id, job_id), self._calculate_ttl_seconds(), "1"
        )

        logger.info(
            "Export job cancellation requested",
            extra={
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
            },
        )

        return True

    async def mark_cancelled(
        self,
        tenant_id: UUID,
        job_id: UUID,
    ) -> Optional[ExportJob]:
        """Mark job as cancelled (called by worker when it stops).

        Args:
            tenant_id: Tenant ID
            job_id: Job ID

        Returns:
            Updated ExportJob if found, None otherwise
        """
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return None

        job.status = ExportJobStatus.CANCELLED
        job.completed_at = datetime.now(timezone.utc)

        key = self._job_key(tenant_id, job_id)
        ttl = self._calculate_ttl_seconds()

        await self.redis.setex(
            key,
            ttl,
            json.dumps(job.to_redis_dict()),
        )

        logger.info(
            "Export job cancelled",
            extra={
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
            },
        )

        return job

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
        job = await self._read_job(self._job_key(tenant_id, job_id))
        if not job:
            return True  # Job not found, treat as cancelled

        return await self._has_been_cancelled(job)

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
                if job and not (await self._as_it_stands(job)).is_terminal():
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
