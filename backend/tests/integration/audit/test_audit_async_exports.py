"""Integration tests for async audit log export endpoints."""

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from redis.asyncio.client import Pipeline

from eneo.audit.domain.export_job import ExportJobStatus
from eneo.audit.infrastructure.export_job_manager import ExportJobManager

pytestmark = pytest.mark.usefixtures("audit_access_session")


@pytest.mark.parametrize(
    ("export_format", "media_type", "content"),
    [
        ("csv", "text/csv", b"action,user\nlogin,fixture\n"),
        ("jsonl", "application/x-ndjson", b'{"action":"login"}\n{"action":"logout"}\n'),
    ],
)
async def test_completed_export_signed_download_is_independent_of_ambient_identity(
    client,
    auth_headers,
    audit_access_session,
    redis_client,
    db_container,
    tmp_path,
    export_format,
    media_type,
    content,
):
    from eneo.authentication import signed_urls

    async with db_container() as container:
        tenant_id = container.user().tenant_id
    job_id = uuid4()
    manager = ExportJobManager(redis_client)
    path = tmp_path / f"export.{export_format}"
    path.write_bytes(content)
    await manager.create_job(job_id, tenant_id, format=export_format)
    await manager.complete_job(tenant_id, job_id, str(path), len(content), 1)
    base = f"/api/v1/audit/logs/export/{job_id}"
    try:
        status = await client.get(f"{base}/status", headers=auth_headers)
        assert status.status_code == 200
        assert status.json()["download_url"] == f"{base}/download"
        url = status.json()["signed_download_url"]
        assert url.startswith(f"{base}/signed-download?token=")
        # No cookie, API key or bearer is required for this already-authorized file.
        client.cookies.delete("audit_session_id")
        response = await client.get(url)
        assert response.status_code == 200
        assert response.content == content
        assert response.headers["content-type"].split(";", 1)[0] == media_type
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["content-disposition"].startswith("attachment;")
        # Unrelated invalid credentials cannot select another tenant for the link.
        assert (
            await client.get(url, headers={"Authorization": "Bearer unrelated"})
        ).content == content
        assert (
            await client.get(url.replace(str(job_id), str(uuid4()), 1))
        ).status_code == 403
        now = int(time.time())
        # A token for another tenant cannot lean on this tenant's session.
        other_tenant = signed_urls.generate_audit_export_download_token(
            job_id,
            now + 60,
            uuid4(),
            access_session_id=audit_access_session,
            actor_id=None,
        )
        assert (
            await client.get(f"{base}/signed-download", params={"token": other_tenant})
        ).status_code == 401
        expired = signed_urls.generate_audit_export_download_token(
            job_id,
            now - 1,
            tenant_id,
            access_session_id=audit_access_session,
            actor_id=None,
            issued_at=now - 61,
        )
        assert (
            await client.get(f"{base}/signed-download", params={"token": expired})
        ).status_code == 401
        assert (
            await client.get(f"{base}/signed-download", params={"token": "invalid"})
        ).status_code == 401
        # The existing credential-authenticated API remains available.
        cookies = {"audit_session_id": audit_access_session}
        assert (
            await client.get(f"{base}/download", headers=auth_headers, cookies=cookies)
        ).content == content

        # Every download above left an entry that says why the log was opened.
        entries = (
            await client.get(
                "/api/v1/audit/logs",
                params={"actions": "audit_log_exported", "page_size": 1000},
                headers=auth_headers,
                cookies=cookies,
            )
        ).json()["logs"]
        downloads = [
            entry["metadata"]
            for entry in entries
            if entry["entity_id"] == str(job_id) and "download" in entry["metadata"]
        ]
        assert sorted(d["download"] for d in downloads) == [
            "session",
            "signed_link",
            "signed_link",
        ]
        assert all(
            d["access_justification"]["session_id"] == audit_access_session
            for d in downloads
        )

        path.unlink()
        assert (await client.get(url)).status_code == 404

        # The link does not outlive the session it was issued under.
        await redis_client.delete(f"audit_session:{audit_access_session}")
        ended = await client.get(url)
        assert ended.status_code == 401
        assert ended.headers["X-Error-Code"] == "AUDIT_SESSION_EXPIRED"
    finally:
        await redis_client.delete(f"audit_export:{tenant_id}:{job_id}")


class TestAsyncExportAuthentication:
    """Tests for async export endpoint authentication."""

    async def test_request_async_export_requires_authentication(self, client):
        """Verify POST /logs/export/async requires authentication."""
        response = await client.post(
            "/api/v1/audit/logs/export/async",
            json={"format": "csv"},
        )
        assert response.status_code == 401

    async def test_export_status_requires_authentication(self, client):
        """Verify GET /logs/export/{job_id}/status requires authentication."""
        job_id = str(uuid4())
        response = await client.get(f"/api/v1/audit/logs/export/{job_id}/status")
        assert response.status_code == 401

    async def test_export_download_requires_authentication(self, client):
        """Verify GET /logs/export/{job_id}/download requires authentication."""
        job_id = str(uuid4())
        response = await client.get(f"/api/v1/audit/logs/export/{job_id}/download")
        assert response.status_code == 401

    async def test_export_cancel_requires_authentication(self, client):
        """Verify POST /logs/export/{job_id}/cancel requires authentication."""
        job_id = str(uuid4())
        response = await client.post(f"/api/v1/audit/logs/export/{job_id}/cancel")
        assert response.status_code == 401


class TestAsyncExportJobCreation:
    """Tests for async export job creation."""

    async def test_request_export_returns_job_id(
        self, client, auth_headers, sample_audit_logs, redis_client
    ):
        """Verify async export request returns job_id immediately."""
        response = await client.post(
            "/api/v1/audit/logs/export/async",
            json={"format": "csv"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()

        assert "job_id" in data
        assert data["status"] == "pending"
        assert "message" in data

        # Clean up Redis
        # Find and delete the job key
        keys = []
        cursor = 0
        while True:
            cursor, batch = await redis_client.scan(
                cursor, match="audit_export:*", count=100
            )
            keys.extend(batch)
            if cursor == 0:
                break
        for key in keys:
            await redis_client.delete(key)

    @pytest.mark.parametrize(
        ("filters", "stated"),
        [
            pytest.param(
                {"actions": ["user_created", "user_deleted"]},
                {"action_types": ["user_created", "user_deleted"]},
                id="actions",
            ),
            pytest.param(
                {"search": "AUDIT log 1"}, {"search": "AUDIT log 1"}, id="search"
            ),
            pytest.param(
                {"actions": ["user_created", "space_created"], "search": "log 1"},
                {
                    "action_types": ["user_created", "space_created"],
                    "search": "log 1",
                },
                id="actions-and-search",
            ),
            pytest.param(
                {"action": "file_uploaded"}, {"action_type": "file_uploaded"}, id="one"
            ),
        ],
    )
    async def test_an_export_holds_what_the_list_shows_for_the_same_filters(
        self,
        client,
        auth_headers,
        sample_audit_logs,
        redis_client,
        db_session,
        tmp_path,
        monkeypatch,
        filters,
        stated,
    ):
        from eneo.audit.application import export_worker_task
        from eneo.audit.application.audit_task_params import AuditExportTaskParams
        from eneo.jobs.job_manager import job_manager
        from eneo.jobs.job_models import Task
        from eneo.main.config import get_settings

        queued = {}

        async def queue(task, job_id, params):
            queued[task] = (job_id, params)

        monkeypatch.setattr(job_manager, "enqueue", queue)
        settings = get_settings().model_copy(update={"export_dir": tmp_path})
        monkeypatch.setattr(export_worker_task, "get_settings", lambda: settings)

        listed = await client.get(
            "/api/v1/audit/logs",
            params={**filters, "page_size": 1000},
            headers=auth_headers,
        )
        requested = await client.post(
            "/api/v1/audit/logs/export/async",
            json={**filters, "format": "jsonl"},
            headers=auth_headers,
        )
        assert requested.status_code == 200, requested.text

        job_id, params = queued[Task.EXPORT_AUDIT_LOGS]
        params = AuditExportTaskParams.model_validate(params)
        try:
            async with db_session() as session:
                result = await export_worker_task.export_audit_logs_task(
                    job_id=job_id, params=params, session=session, redis=redis_client
                )
            exported = [
                json.loads(line)["id"]
                for line in Path(result["file_path"]).read_text().splitlines()
            ]
            job = await ExportJobManager(redis_client).get_job(params.tenant_id, job_id)
        finally:
            await redis_client.delete(f"audit_export:{params.tenant_id}:{job_id}")

        assert exported == [log["id"] for log in listed.json()["logs"]]
        assert 0 < len(exported) < len(sample_audit_logs)
        assert job.total_records == len(exported)

        _, entry = queued[Task.LOG_AUDIT_EVENT]
        assert entry["metadata"]["filters_applied"] == stated

    async def test_completion_survives_a_lost_redis_reply(
        self, sample_audit_logs, redis_client, db_session, tmp_path, monkeypatch
    ):
        from eneo.audit.application import export_worker_task
        from eneo.audit.application.audit_task_params import AuditExportTaskParams
        from eneo.main.config import get_settings

        settings = get_settings().model_copy(update={"export_dir": tmp_path})
        monkeypatch.setattr(export_worker_task, "get_settings", lambda: settings)
        complete = ExportJobManager.complete_job

        async def lose_reply(self, **result):
            await complete(self, **result)
            raise ConnectionError("Lost reply after EXEC")

        monkeypatch.setattr(ExportJobManager, "complete_job", lose_reply)
        manager = ExportJobManager(redis_client)
        tenant_id, job_id = sample_audit_logs[0].tenant_id, uuid4()
        await manager.create_job(job_id, tenant_id)
        try:
            async with db_session() as session:
                result = await export_worker_task.export_audit_logs_task(
                    job_id=job_id,
                    params=AuditExportTaskParams(tenant_id=tenant_id, format="csv"),
                    session=session,
                    redis=redis_client,
                )
            job = await manager.get_job(tenant_id, job_id)
            assert result["status"] == job.status.value == "completed"
            assert result["file_path"] == job.file_path
            assert Path(job.file_path).stat().st_size == job.file_size_bytes > 0
        finally:
            await manager.delete_job(tenant_id, job_id)

    @pytest.mark.parametrize("when", ["queued", "counting", "running", "completing"])
    async def test_the_worker_stops_at_a_cancellation(
        self, sample_audit_logs, redis_client, db_session, tmp_path, monkeypatch, when
    ):
        from eneo.audit.application import audit_export_service, export_worker_task
        from eneo.audit.application.audit_task_params import AuditExportTaskParams
        from eneo.audit.infrastructure.audit_log_repo_impl import (
            AuditLogRepositoryImpl,
        )
        from eneo.main.config import get_settings

        settings = get_settings().model_copy(
            update={"export_dir": tmp_path, "export_progress_interval": 1}
        )
        for module in (export_worker_task, audit_export_service):
            monkeypatch.setattr(module, "get_settings", lambda: settings)
        manager = ExportJobManager(redis_client)
        job = (sample_audit_logs[0].tenant_id, uuid4())
        await manager.create_job(job[1], job[0], format="jsonl")
        original_count = AuditLogRepositoryImpl.count_logs

        async def count(repository, **filters):
            if when == "counting":
                assert await manager.set_cancelled(*job)
            return await original_count(repository, **filters)

        count_logs = AsyncMock(side_effect=count)
        stream = Mock(side_effect=AuditLogRepositoryImpl.stream_logs_raw)
        monkeypatch.setattr(
            AuditLogRepositoryImpl,
            "count_logs",
            lambda self, **filters: count_logs(self, **filters),
        )
        monkeypatch.setattr(
            AuditLogRepositoryImpl,
            "stream_logs_raw",
            lambda self, **filters: stream(self, **filters),
        )
        noted = []
        if when == "queued":
            assert await manager.set_cancelled(*job)
        elif when == "completing":
            complete = ExportJobManager.complete_job

            async def cancel_before_completion(self, **result):
                assert await manager.set_cancelled(*job)
                return await complete(self, **result)

            monkeypatch.setattr(
                ExportJobManager, "complete_job", cancel_before_completion
            )
        elif when == "running":
            update_progress = ExportJobManager.update_progress

            async def cancelled_meanwhile(self, **progress):
                noted.append(progress["processed_records"])
                await update_progress(self, **progress)
                await self.set_cancelled(*job)

            monkeypatch.setattr(
                ExportJobManager, "update_progress", cancelled_meanwhile
            )

        try:
            async with db_session() as session:
                result = await export_worker_task.export_audit_logs_task(
                    job_id=job[1],
                    params=AuditExportTaskParams(tenant_id=job[0], format="jsonl"),
                    session=session,
                    redis=redis_client,
                )
            stored = json.loads(
                await redis_client.get(f"audit_export:{job[0]}:{job[1]}")
            )
        finally:
            await manager.delete_job(*job)

        assert noted == ([0] if when == "running" else [])
        assert stream.call_count == (0 if when in ("queued", "counting") else 1)
        # Its place was free at once, so the next one may already be waiting.
        assert count_logs.await_count == (0 if when == "queued" else 1)
        assert result["status"] == stored["status"] == "cancelled"
        assert [path for path in tmp_path.rglob("*") if path.is_file()] == []

    async def test_only_the_cancelled_job_releases_its_slot_during_a_slow_count(
        self, client, auth_headers, sample_audit_logs, redis_client, monkeypatch
    ):
        from eneo.jobs.job_manager import job_manager

        monkeypatch.setattr(job_manager, "enqueue", AsyncMock())
        exports = "/api/v1/audit/logs/export"

        async def start():
            return await client.post(
                f"{exports}/async", json={"format": "csv"}, headers=auth_headers
            )

        async def status(job_id):
            answer = await client.get(
                f"{exports}/{job_id}/status", headers=auth_headers
            )
            return answer.json()["status"], answer.json()["error_message"]

        tenant_id = sample_audit_logs[0].tenant_id
        manager = ExportJobManager(redis_client)
        started = [(await start()).json()["job_id"] for _ in range(2)]
        try:
            for job_id in started:
                await manager.mark_processing(tenant_id, UUID(job_id))
            assert (await start()).status_code == 429

            cancelled, slow = started
            await client.post(f"{exports}/{cancelled}/cancel", headers=auth_headers)
            key = f"audit_export:{tenant_id}:{slow}"
            await redis_client.expire(key, await redis_client.ttl(key) - 16 * 60)

            assert await status(cancelled) == ("cancelled", None)
            assert await status(slow) == ("processing", None)
            replacement = await start()
            assert replacement.status_code == 200
            started.append(replacement.json()["job_id"])
            assert (await start()).status_code == 429

            await manager.update_progress(tenant_id, UUID(slow), 50, 100)
            await manager.complete_job(tenant_id, UUID(slow), "/exports/a.csv", 9, 100)
            assert await status(slow) == ("completed", None)
            assert await manager.count_active_jobs(tenant_id) == 1
        finally:
            for job_id in started:
                await manager.delete_job(tenant_id, UUID(job_id))

    @pytest.mark.parametrize("route", ["direct", "async"])
    async def test_a_persons_export_states_only_the_filters_it_follows(
        self, client, auth_headers, sample_audit_logs, redis_client, monkeypatch, route
    ):
        """An export of one person's data holds every action by or about them."""
        from eneo.jobs.job_manager import job_manager
        from eneo.jobs.job_models import Task

        queued = {}

        async def queue(task, job_id, params):
            queued[task] = params

        monkeypatch.setattr(job_manager, "enqueue", queue)
        person = str(uuid4())
        followed = {"user_id": person, "from_date": "2026-01-01T00:00:00+00:00"}
        asked = {**followed, "actor_id": str(uuid4()), "action": "user_created"}
        if route == "direct":
            response = await client.get(
                "/api/v1/audit/logs/export", params=asked, headers=auth_headers
            )
            listed = await client.get(
                "/api/v1/audit/logs",
                params={"action": "audit_log_exported"},
                headers=auth_headers,
            )
            stated = listed.json()["logs"][0]["metadata"]
        else:
            response = await client.post(
                "/api/v1/audit/logs/export/async",
                json={**asked, "actions": ["user_deleted"], "search": "log 1"},
                headers=auth_headers,
            )
            params = queued[Task.EXPORT_AUDIT_LOGS]
            job = response.json()["job_id"]
            await redis_client.delete(f"audit_export:{params['tenant_id']}:{job}")
            stated = queued[Task.LOG_AUDIT_EVENT]["metadata"]

        assert response.status_code == 200, response.text
        assert stated["export_type"] == "GDPR_EXPORT"
        assert stated["filters_applied"] == followed

    async def test_request_export_rejects_invalid_format(self, client, auth_headers):
        """Verify invalid format is rejected."""
        response = await client.post(
            "/api/v1/audit/logs/export/async",
            json={"format": "xml"},  # Invalid format
            headers=auth_headers,
        )

        assert response.status_code == 422


async def test_no_answer_puts_an_earlier_reason_back(
    client,
    auth_headers,
    audit_access_session,
    sample_audit_logs,
    test_user,
    redis_client,
):
    """The answer to an export can come after a new reason has been given. If it
    handed the browser its own session, what is read next would be logged with
    the earlier reason."""
    exports = "/api/v1/audit/logs/export"
    started = await client.post(
        f"{exports}/async", json={"format": "csv"}, headers=auth_headers
    )
    job_id = started.json()["job_id"]
    try:
        answers = {
            "list": await client.get("/api/v1/audit/logs", headers=auth_headers),
            "one user": await client.get(
                f"/api/v1/audit/logs/user/{test_user}", headers=auth_headers
            ),
            "export at once": await client.get(exports, headers=auth_headers),
            "export started": started,
            "status": await client.get(
                f"{exports}/{job_id}/status", headers=auth_headers
            ),
            "cancelled": await client.post(
                f"{exports}/{job_id}/cancel", headers=auth_headers
            ),
        }

        assert {answer.status_code for answer in answers.values()} == {200}
        assert [
            name
            for name, answer in answers.items()
            if "audit_session_id" in answer.cookies
        ] == []
    finally:
        await redis_client.delete(
            f"audit_export:{sample_audit_logs[0].tenant_id}:{job_id}"
        )


class TestAsyncExportJobStatus:
    """Tests for export job status endpoint."""

    async def test_status_returns_404_for_unknown_job(self, client, auth_headers):
        """Verify 404 for non-existent job ID."""
        fake_job_id = str(uuid4())

        response = await client.get(
            f"/api/v1/audit/logs/export/{fake_job_id}/status",
            headers=auth_headers,
        )

        assert response.status_code == 404

    async def test_status_returns_job_details(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify status endpoint returns job details."""
        # Create a job directly in Redis
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "processing",
            "progress": 50,
            "total_records": 1000,
            "processed_records": 500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": None,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/status",
                headers=auth_headers,
            )

            assert response.status_code == 200
            data = response.json()

            assert data["job_id"] == str(job_id)
            assert data["status"] == "processing"
            assert data["progress"] == 50
            assert data["processed_records"] == 500
            assert data["total_records"] == 1000
        finally:
            await redis_client.delete(key)

    async def test_status_returns_download_url_when_complete(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify download_url is included when job is complete."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "completed",
            "progress": 100,
            "total_records": 1000,
            "processed_records": 1000,
            "format": "csv",
            "file_path": f"/app/exports/{tenant_id}/{job_id}.csv",
            "file_size_bytes": 102400,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": now.isoformat(),
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/status",
                headers=auth_headers,
            )

            assert response.status_code == 200
            data = response.json()

            assert data["status"] == "completed"
            assert data["download_url"] is not None
            assert str(job_id) in data["download_url"]
        finally:
            await redis_client.delete(key)


class TestAsyncExportJobCancellation:
    """Tests for export job cancellation."""

    async def test_cancel_returns_404_for_unknown_job(self, client, auth_headers):
        """Verify 404 for non-existent job ID."""
        fake_job_id = str(uuid4())

        response = await client.post(
            f"/api/v1/audit/logs/export/{fake_job_id}/cancel",
            headers=auth_headers,
        )

        assert response.status_code == 404

    async def test_cancel_survives_shorter_retention_and_late_writes(
        self, redis_client, monkeypatch
    ):
        from eneo.audit.infrastructure import export_job_manager
        from eneo.main.config import get_settings

        settings = get_settings().model_copy(update={"export_max_age_hours": 24})
        monkeypatch.setattr(export_job_manager, "get_settings", lambda: settings)
        job = (uuid4(), uuid4())
        key = f"audit_export:{job[0]}:{job[1]}"
        await ExportJobManager(redis_client).create_job(job[1], job[0])
        try:
            settings = settings.model_copy(update={"export_max_age_hours": 1})
            manager = ExportJobManager(redis_client)
            assert await manager.count_active_jobs(job[0]) == 1
            assert await manager.set_cancelled(*job)
            assert await manager.set_cancelled(*job)
            assert await manager.count_active_jobs(job[0]) == 0
            # The decision must still be in the job after the first hour.
            assert await redis_client.ttl(key) > 23 * 3600
            assert json.loads(await redis_client.get(key))["status"] == "cancelled"
            await redis_client.expire(key, 22 * 3600)
            assert (
                await manager.mark_processing(*job)
            ).status is ExportJobStatus.CANCELLED
            await manager.update_progress(*job, 10, 100)
            await manager.complete_job(*job, "/exports/a.csv", 9, 100)
            await manager.fail_job(*job, "late error")
            stored = json.loads(await redis_client.get(key))
            assert stored["status"] == "cancelled"
            assert stored["file_path"] is None
            assert await redis_client.ttl(key) > 3600
            assert await manager.count_active_jobs(job[0]) == 0
        finally:
            await redis_client.delete(key)

    async def test_queued_cancellation_from_before_upgrade(self, redis_client):
        manager = ExportJobManager(redis_client)
        tenant_id, job_id = uuid4(), uuid4()
        job = await manager.create_job(job_id, tenant_id)
        key = f"audit_export:{tenant_id}:{job_id}"
        try:
            job.cancelled = True
            await redis_client.setex(key, 3600, json.dumps(job.to_redis_dict()))
            assert await manager.is_cancelled(tenant_id, job_id)
            assert (
                await manager.mark_processing(tenant_id, job_id)
            ).status is ExportJobStatus.CANCELLED
            assert await manager.count_active_jobs(tenant_id) == 0
        finally:
            await redis_client.delete(key)

    @pytest.mark.parametrize("operation", ["progress", "complete", "cancel", "expire"])
    async def test_concurrent_change_before_commit(
        self, redis_client, monkeypatch, operation
    ):
        """Force a second client to win between the watched read and EXEC."""
        manager = ExportJobManager(redis_client)
        job = (uuid4(), uuid4())
        await manager.create_job(job[1], job[0])
        await manager.mark_processing(*job)
        execute = Pipeline.execute

        async def finish_first(pipe):
            monkeypatch.setattr(Pipeline, "execute", execute)
            if operation == "cancel":
                await manager.complete_job(*job, "/exports/a.csv", 9, 100)
            elif operation == "expire":
                await manager.delete_job(*job)
            else:
                assert await manager.set_cancelled(*job)
            return await execute(pipe)

        try:
            monkeypatch.setattr(Pipeline, "execute", finish_first)
            if operation == "progress":
                await manager.update_progress(*job, 50, 100)
            elif operation == "cancel":
                assert not await manager.set_cancelled(*job)
            else:
                await manager.complete_job(*job, "/exports/b.csv", 10, 101)

            result = await manager.get_job(*job)
            if operation == "cancel":
                assert result.status is ExportJobStatus.COMPLETED
                assert result.file_path == "/exports/a.csv"
            elif operation == "expire":
                assert result is None
            else:
                assert result.status is ExportJobStatus.CANCELLED
                assert result.file_path is None
                assert await manager.is_cancelled(*job)
            assert await manager.count_active_jobs(job[0]) == 0
        finally:
            await manager.delete_job(*job)

    async def test_cancel_processing_job(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify cancellation of processing job."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "processing",
            "progress": 25,
            "total_records": 10000,
            "processed_records": 2500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": None,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.post(
                f"/api/v1/audit/logs/export/{job_id}/cancel",
                headers=auth_headers,
            )

            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "cancellation_requested"

            manager = ExportJobManager(redis_client)
            assert await manager.is_cancelled(tenant_id, job_id)
            stored = json.loads(await redis_client.get(key))
            assert stored["status"] == "cancelled"
            assert stored["cancelled"] is True
            assert stored["processed_records"] == 2500
        finally:
            await redis_client.delete(key)

    async def test_cancel_completed_job_fails(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify completed jobs cannot be cancelled."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "completed",
            "progress": 100,
            "total_records": 1000,
            "processed_records": 1000,
            "format": "csv",
            "file_path": f"/app/exports/{tenant_id}/{job_id}.csv",
            "file_size_bytes": 102400,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": now.isoformat(),
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.post(
                f"/api/v1/audit/logs/export/{job_id}/cancel",
                headers=auth_headers,
            )

            assert response.status_code == 400
            assert "cannot be cancelled" in response.json()["detail"].lower()
        finally:
            await redis_client.delete(key)


class TestAsyncExportDownload:
    """Tests for export file download."""

    async def test_download_returns_404_for_unknown_job(self, client, auth_headers):
        """Verify 404 for non-existent job ID."""
        fake_job_id = str(uuid4())

        response = await client.get(
            f"/api/v1/audit/logs/export/{fake_job_id}/download",
            headers=auth_headers,
        )

        assert response.status_code == 404

    async def test_download_fails_for_incomplete_job(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify download fails for non-completed jobs."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "processing",
            "progress": 50,
            "total_records": 1000,
            "processed_records": 500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": None,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/download",
                headers=auth_headers,
            )

            assert response.status_code == 400
            assert "not completed" in response.json()["detail"].lower()
        finally:
            await redis_client.delete(key)

    async def test_download_fails_for_missing_file(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify download fails when file doesn't exist."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        # Job is complete but file path doesn't exist
        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "completed",
            "progress": 100,
            "total_records": 1000,
            "processed_records": 1000,
            "format": "csv",
            "file_path": f"/nonexistent/path/{job_id}.csv",
            "file_size_bytes": 102400,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": now.isoformat(),
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/download",
                headers=auth_headers,
            )

            assert response.status_code == 404
            assert "not found" in response.json()["detail"].lower()
        finally:
            await redis_client.delete(key)


class TestAsyncExportConcurrencyLimit:
    """Tests for concurrent export limiting."""

    async def test_concurrent_export_limit_enforcement(
        self, client, auth_headers, redis_client, db_container, sample_audit_logs
    ):
        """Verify concurrent export limit is enforced."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        now = datetime.now(timezone.utc)

        # Create 2 active jobs in Redis (max allowed)
        active_job_ids = []
        for i in range(2):
            job_id = uuid4()
            active_job_ids.append(job_id)
            job_data = {
                "job_id": str(job_id),
                "tenant_id": str(tenant_id),
                "status": "processing",
                "progress": 25 * (i + 1),
                "total_records": 10000,
                "processed_records": 2500 * (i + 1),
                "format": "csv",
                "file_path": None,
                "file_size_bytes": None,
                "error_message": None,
                "created_at": now.isoformat(),
                "started_at": now.isoformat(),
                "completed_at": None,
                "expires_at": (now + timedelta(hours=24)).isoformat(),
            }
            key = f"audit_export:{tenant_id}:{job_id}"
            await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            # Try to create a 3rd export - should fail
            response = await client.post(
                "/api/v1/audit/logs/export/async",
                json={"format": "csv"},
                headers=auth_headers,
            )

            assert response.status_code == 429
            assert "concurrent" in response.json()["detail"].lower()
        finally:
            # Clean up
            for job_id in active_job_ids:
                await redis_client.delete(f"audit_export:{tenant_id}:{job_id}")


class TestAsyncExportMultiTenantIsolation:
    """Tests for multi-tenant isolation in async exports."""

    async def test_cannot_access_other_tenant_job_status(
        self, client, auth_headers, redis_client, test_user_2
    ):
        """Verify tenant cannot access another tenant's job status."""
        # Create a job for tenant 2
        other_tenant_id = test_user_2.tenant_id
        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": other_tenant_id,  # Different tenant
            "status": "processing",
            "progress": 50,
            "total_records": 1000,
            "processed_records": 500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": None,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{other_tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            # Try to access with tenant 1's auth
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/status",
                headers=auth_headers,  # Tenant 1's auth
            )

            # Should return 404 (job not found for this tenant)
            assert response.status_code == 404
        finally:
            await redis_client.delete(key)

    async def test_cannot_cancel_other_tenant_job(
        self, client, auth_headers, redis_client, test_user_2
    ):
        """Verify tenant cannot cancel another tenant's job."""
        other_tenant_id = test_user_2.tenant_id
        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": other_tenant_id,
            "status": "processing",
            "progress": 25,
            "total_records": 10000,
            "processed_records": 2500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": None,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{other_tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.post(
                f"/api/v1/audit/logs/export/{job_id}/cancel",
                headers=auth_headers,  # Tenant 1's auth
            )

            # Should return 404
            assert response.status_code == 404
        finally:
            await redis_client.delete(key)


class TestAsyncExportErrorStates:
    """Tests for export error handling."""

    async def test_status_shows_error_for_failed_job(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify failed job shows error message in status."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "failed",
            "progress": 45,
            "total_records": 10000,
            "processed_records": 4500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": "Database connection lost during export",
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": now.isoformat(),
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/status",
                headers=auth_headers,
            )

            assert response.status_code == 200
            data = response.json()

            assert data["status"] == "failed"
            assert data["error_message"] == "Database connection lost during export"
            assert data["download_url"] is None
        finally:
            await redis_client.delete(key)

    async def test_download_fails_for_failed_job(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify download endpoint rejects failed jobs."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "failed",
            "progress": 45,
            "total_records": 10000,
            "processed_records": 4500,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": "Database connection lost",
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": now.isoformat(),
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/download",
                headers=auth_headers,
            )

            assert response.status_code == 400
            assert "not completed" in response.json()["detail"].lower()
        finally:
            await redis_client.delete(key)


class TestAsyncExportProgressTracking:
    """Tests for progress tracking accuracy."""

    async def test_progress_percentage_calculation(
        self, client, auth_headers, redis_client, db_container
    ):
        """Verify progress percentage is calculated correctly."""
        async with db_container() as container:
            user = container.user()
            tenant_id = user.tenant_id

        job_id = uuid4()
        now = datetime.now(timezone.utc)

        # Create job with specific progress
        job_data = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "status": "processing",
            "progress": 33,  # 3333 / 10000 = 33.33%
            "total_records": 10000,
            "processed_records": 3333,
            "format": "csv",
            "file_path": None,
            "file_size_bytes": None,
            "error_message": None,
            "created_at": now.isoformat(),
            "started_at": now.isoformat(),
            "completed_at": None,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
        }

        key = f"audit_export:{tenant_id}:{job_id}"
        await redis_client.setex(key, 86400, json.dumps(job_data))

        try:
            response = await client.get(
                f"/api/v1/audit/logs/export/{job_id}/status",
                headers=auth_headers,
            )

            assert response.status_code == 200
            data = response.json()

            assert data["progress"] == 33
            assert data["processed_records"] == 3333
            assert data["total_records"] == 10000
        finally:
            await redis_client.delete(key)
