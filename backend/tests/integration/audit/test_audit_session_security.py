"""Integration tests for audit session security improvements."""

import json
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import redis.exceptions

from eneo.audit.infrastructure.audit_session_service import AuditSessionService

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_environment_aware_cookies_in_development(
    client, auth_headers, monkeypatch
):
    """Test that cookies use relaxed settings in development/testing mode."""
    from eneo.main.config import get_settings

    # Enable testing mode for this test to verify dev-mode cookie settings
    settings = get_settings()
    original_testing = settings.testing
    monkeypatch.setattr(settings, "testing", True)

    try:
        # Create audit access session
        response = await client.post(
            "/api/v1/audit/access-session",
            json={
                "category": "security_incident",
                "description": "Testing cookie settings in dev environment",
            },
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert "audit_session_id" in response.cookies

        # Verify cookie settings from Set-Cookie header
        # httpx cookies object doesn't expose attributes, so inspect the raw header
        set_cookie_header = response.headers.get("set-cookie", "").lower()

        # In test mode:
        # - httponly should always be present
        # - path should be /api/v1
        assert "httponly" in set_cookie_header, "Cookie should be httponly"
        assert "path=/api/v1" in set_cookie_header, "Cookie path should be /api/v1"
        # In dev mode, samesite should be lax
        assert "samesite=lax" in set_cookie_header, (
            "Cookie should use samesite=lax in dev mode"
        )
        # In dev mode, secure should not be set (allows HTTP)
        assert "; secure" not in set_cookie_header, (
            "Cookie should not be secure in dev mode"
        )
    finally:
        # Restore original setting
        monkeypatch.setattr(settings, "testing", original_testing)


async def test_only_the_server_decides_when_the_session_ends(
    client, auth_headers, redis_client
):
    """A cookie with an end of its own would be forgotten in the middle of the
    work. The server's hour counts from the latest use."""
    created = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "compliance_audit",
            "description": "Testing how long the access lasts",
        },
        headers=auth_headers,
    )
    cookie = created.headers["set-cookie"].lower()
    assert "max-age" not in cookie
    assert "expires" not in cookie

    session_id = created.cookies["audit_session_id"]
    await redis_client.expire(f"audit_session:{session_id}", 60)
    listed = await client.get(
        "/api/v1/audit/logs",
        headers=auth_headers,
        cookies={"audit_session_id": session_id},
    )

    assert listed.status_code == 200
    assert await redis_client.ttl(f"audit_session:{session_id}") > 3500


@pytest.mark.asyncio
async def test_redis_error_handling_on_session_creation(client, auth_headers):
    """Test that Redis errors return 503 with helpful message."""
    with patch(
        "eneo.audit.infrastructure.audit_session_service.get_redis"
    ) as mock_redis:
        # Simulate Redis connection failure
        mock_redis_instance = AsyncMock()
        mock_redis_instance.setex.side_effect = redis.exceptions.ConnectionError(
            "Redis unavailable"
        )
        mock_redis.return_value = mock_redis_instance

        response = await client.post(
            "/api/v1/audit/access-session",
            json={
                "category": "compliance_audit",
                "description": "Testing Redis error handling for session creation",
            },
            headers=auth_headers,
        )

        assert response.status_code == 503
        assert "temporarily unavailable" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_redis_error_handling_on_session_validation(client, auth_headers):
    """Test that Redis errors during validation return 503."""
    # First create a session successfully
    create_response = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "investigation",
            "description": "Testing Redis error handling during validation",
        },
        headers=auth_headers,
    )
    assert create_response.status_code == 200
    # Extract cookie as dict to avoid domain/path matching issues
    cookies = {"audit_session_id": create_response.cookies.get("audit_session_id")}

    # Now simulate Redis failure on validation
    with patch(
        "eneo.audit.infrastructure.audit_session_service.get_redis"
    ) as mock_redis:
        mock_redis_instance = AsyncMock()
        mock_redis_instance.get.side_effect = redis.exceptions.TimeoutError(
            "Redis timeout"
        )
        mock_redis.return_value = mock_redis_instance

        response = await client.get(
            "/api/v1/audit/logs", headers=auth_headers, cookies=cookies
        )

        assert response.status_code == 503


@pytest.mark.asyncio
async def test_rate_limiting_enforces_5_sessions_per_hour(client, auth_headers):
    """Test that rate limiting blocks the 6th session creation attempt."""
    # Create 5 sessions (should all succeed)
    for i in range(5):
        response = await client.post(
            "/api/v1/audit/access-session",
            json={
                "category": f"test_category_{i}",
                "description": f"Testing rate limiting - attempt {i + 1}",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, f"Session {i + 1} should succeed"

    # 6th attempt should be rate limited
    response = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "test_category_6",
            "description": "Testing rate limiting - attempt 6 (should fail)",
        },
        headers=auth_headers,
    )

    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "rate_limit_exceeded"
    assert "5" in body["message"]
    # The deprecated copy keeps the string this route answered before.
    assert body["detail"] == body["message"]
    retry_after = int(response.headers["Retry-After"])
    assert 0 < retry_after <= 3600
    assert body["retry_after_seconds"] == retry_after


@pytest.mark.asyncio
async def test_session_creation_is_audit_logged(client, auth_headers):
    """Test that session creation events are logged to audit logs."""
    # Create audit access session
    response = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "security_incident",
            "description": "Testing that session creation is audit logged",
        },
        headers=auth_headers,
    )

    assert response.status_code == 200
    # Extract cookie as dict to avoid domain/path matching issues
    cookies = {"audit_session_id": response.cookies.get("audit_session_id")}

    # Query audit logs via API to verify the session creation was logged
    # (Using API ensures we see committed data within the same request context)
    logs_response = await client.get(
        "/api/v1/audit/logs?action=audit_session_created",
        headers=auth_headers,
        cookies=cookies,
    )

    assert logs_response.status_code == 200
    data = logs_response.json()

    assert data["total_count"] > 0, "Session creation should be audit logged"
    assert any(log["action"] == "audit_session_created" for log in data["logs"])

    # Verify metadata contains session details
    session_log = next(
        log for log in data["logs"] if log["action"] == "audit_session_created"
    )
    assert "session_id" in session_log["metadata"]
    assert session_log["metadata"]["justification"]["category"] == "security_incident"
    assert "rate_limit" in session_log["metadata"]


@pytest.mark.asyncio
async def test_session_extension_on_active_use(client, auth_headers):
    """Test that active users' sessions are extended automatically."""
    # Create audit access session
    create_response = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "compliance_audit",
            "description": "Testing session extension on active use",
        },
        headers=auth_headers,
    )

    assert create_response.status_code == 200
    # Extract cookie as dict to avoid domain/path matching issues
    cookies = {"audit_session_id": create_response.cookies.get("audit_session_id")}

    # Mock Redis to track extend_session calls
    with patch.object(AuditSessionService, "extend_session") as mock_extend:
        mock_extend.return_value = True

        # Access audit logs (should trigger session extension)
        response = await client.get(
            "/api/v1/audit/logs", headers=auth_headers, cookies=cookies
        )

        assert response.status_code == 200
        # Verify that extend_session was called
        mock_extend.assert_called_once()


@pytest.mark.asyncio
async def test_tenant_isolation_in_sessions(
    client, auth_headers, test_user_2, test_tenant_2
):
    """Test that sessions are properly isolated by tenant."""
    # User 1 creates a session
    user1_response = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "investigation",
            "description": "Testing tenant isolation in sessions",
        },
        headers=auth_headers,
    )

    assert user1_response.status_code == 200
    # Extract cookie as dict to avoid domain/path matching issues
    user1_session_cookies = {
        "audit_session_id": user1_response.cookies.get("audit_session_id")
    }

    # User 2 (different tenant) tries to use user 1's session
    # This should fail due to tenant isolation validation
    auth_headers_user2 = {
        "X-API-Key": test_user_2.token  # Different tenant - using API key
    }

    response = await client.get(
        "/api/v1/audit/logs",
        headers=auth_headers_user2,
        cookies=user1_session_cookies,  # Using user 1's session cookie
    )

    # Should be rejected due to tenant mismatch
    assert response.status_code == 401
    assert "invalid or expired" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_session_expiration_returns_401(client, auth_headers):
    """Test that expired sessions return 401 error."""
    # Create session
    create_response = await client.post(
        "/api/v1/audit/access-session",
        json={
            "category": "compliance_audit",
            "description": "Testing session expiration behavior",
        },
        headers=auth_headers,
    )

    assert create_response.status_code == 200
    # Extract cookie as dict to avoid domain/path matching issues
    cookies = {"audit_session_id": create_response.cookies.get("audit_session_id")}

    # Simulate expired session by clearing Redis
    with patch.object(AuditSessionService, "validate_session") as mock_validate:
        mock_validate.return_value = None  # Session expired/not found

        response = await client.get(
            "/api/v1/audit/logs", headers=auth_headers, cookies=cookies
        )

        assert response.status_code == 401
        assert "invalid or expired" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_missing_session_cookie_returns_401(client, auth_headers):
    """Test that requests without session cookie are rejected."""
    response = await client.get(
        "/api/v1/audit/logs",
        headers=auth_headers,
        # No cookies provided
    )

    assert response.status_code == 401
    assert "requires justification" in response.json()["detail"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/audit/logs"),
        ("GET", "/api/v1/audit/logs/user/{id}"),
        ("GET", "/api/v1/audit/logs/export"),
        ("POST", "/api/v1/audit/logs/export/async"),
        ("GET", "/api/v1/audit/logs/export/{id}/status"),
        ("GET", "/api/v1/audit/logs/export/{id}/download"),
        ("POST", "/api/v1/audit/logs/export/{id}/cancel"),
    ],
)
async def test_every_audit_log_route_asks_for_a_reason_first(
    client, auth_headers, method, path
):
    """An administrator without an access session is asked for a reason on
    every route that reads or exports the audit log, not only on the list."""
    response = await client.request(
        method,
        path.format(id=uuid4()),
        headers=auth_headers,
        json={"format": "csv"} if method == "POST" else None,
    )

    assert response.status_code == 401
    assert response.headers["X-Error-Code"] == "AUDIT_SESSION_REQUIRED"


async def test_a_session_of_another_user_opens_no_audit_log_route(
    client, auth_headers, redis_client
):
    """The session must be the caller's own: an id that belongs to someone
    else is refused as an ended session."""
    session_id = str(uuid4())
    await redis_client.setex(
        f"audit_session:{session_id}",
        3600,
        json.dumps(
            {
                "user_id": str(uuid4()),
                "tenant_id": str(uuid4()),
                "category": "incident",
                "description": "Reviewing a reported incident.",
                "created_at": "2026-12-14T08:00:00+00:00",
            }
        ),
    )
    try:
        response = await client.get(
            "/api/v1/audit/logs/export",
            headers=auth_headers,
            cookies={"audit_session_id": session_id},
        )
    finally:
        await redis_client.delete(f"audit_session:{session_id}")

    assert response.status_code == 401
    assert response.headers["X-Error-Code"] == "AUDIT_SESSION_EXPIRED"


async def test_user_logs_and_exports_record_the_reason(
    client, auth_headers, audit_access_session, test_user
):
    """Reading one user's logs and exporting leave entries that carry the
    session's reason, as listing the log does."""
    cookies = {"audit_session_id": audit_access_session}
    assert (
        await client.get(f"/api/v1/audit/logs/user/{test_user}", headers=auth_headers)
    ).status_code == 200
    assert (
        await client.get("/api/v1/audit/logs/export", headers=auth_headers)
    ).status_code == 200

    async def reasons(action: str) -> list[dict]:
        listing = await client.get(
            "/api/v1/audit/logs",
            params={"actions": action, "page_size": 1000},
            headers=auth_headers,
            cookies=cookies,
        )
        return [
            entry["metadata"]["access_justification"]
            for entry in listing.json()["logs"]
            if "access_justification" in entry["metadata"]
        ]

    viewed = await reasons("audit_log_viewed")
    exported = await reasons("audit_log_exported")
    assert any(
        reason["session_id"] == audit_access_session
        and reason["category"] == "integration_test"
        for reason in viewed
    )
    assert [reason["session_id"] for reason in exported] == [audit_access_session]


async def test_dependency_injection_for_audit_session_service(container):
    """Test that AuditSessionService is properly injected via container."""
    # Verify service can be retrieved from container
    service = container.audit_session_service()

    assert service is not None
    assert isinstance(service, AuditSessionService)
    assert hasattr(service, "create_session")
    assert hasattr(service, "validate_session")
    assert hasattr(service, "extend_session")
    assert hasattr(service, "revoke_session")
