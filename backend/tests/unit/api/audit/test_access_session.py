"""Every read of the audit log goes through an access session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from fastapi.dependencies.models import Dependant

from eneo.api.audit.access_session import AUDIT_SESSION_COOKIE, require_audit_access
from eneo.server.endpoint_routes import endpoint_routes
from eneo.server.main import get_application

SESSION_ID = "5a3f0f0e-6f43-4a8e-9a57-3f1c2b7d9e10"
SESSION = {
    "user_id": "user",
    "tenant_id": "tenant",
    "category": "incident",
    "description": "Reviewing a reported incident.",
    "created_at": "2026-12-14T08:00:00+00:00",
}


@pytest.fixture
def sessions() -> AsyncMock:
    service = AsyncMock()
    service.validate_session.return_value = SESSION
    return service


@pytest.fixture
def container(sessions: AsyncMock) -> SimpleNamespace:
    admin = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    return SimpleNamespace(user=lambda: admin, audit_session_service=lambda: sessions)


def _request(cookies: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(cookies=cookies)


async def test_a_live_session_gives_its_reason_and_is_kept_alive(container, sessions):
    response = Response()
    access = await require_audit_access(
        _request({AUDIT_SESSION_COOKIE: SESSION_ID}), response, container
    )

    admin = container.user()
    sessions.validate_session.assert_awaited_once_with(
        SESSION_ID, admin.id, admin.tenant_id
    )
    sessions.extend_session.assert_awaited_once_with(SESSION_ID)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{AUDIT_SESSION_COOKIE}={SESSION_ID};")
    assert "Max-Age=3600" in cookie
    assert access.justification() == {
        "category": "incident",
        "description": "Reviewing a reported incident.",
        "timestamp": "2026-12-14T08:00:00+00:00",
        "session_id": SESSION_ID,
    }


async def test_a_request_without_a_session_is_asked_for_a_reason(container, sessions):
    with pytest.raises(HTTPException) as refused:
        await require_audit_access(_request({}), Response(), container)

    assert refused.value.status_code == 401
    assert refused.value.headers == {"X-Error-Code": "AUDIT_SESSION_REQUIRED"}
    sessions.validate_session.assert_not_awaited()


async def test_a_session_that_has_ended_or_is_someone_elses_is_refused(
    container, sessions
):
    """``validate_session`` answers nothing for a session that has expired or
    belongs to another user or tenant."""
    sessions.validate_session.return_value = None

    with pytest.raises(HTTPException) as refused:
        await require_audit_access(
            _request({AUDIT_SESSION_COOKIE: SESSION_ID}), Response(), container
        )

    assert refused.value.status_code == 401
    assert refused.value.headers == {"X-Error-Code": "AUDIT_SESSION_EXPIRED"}
    sessions.extend_session.assert_not_awaited()


def _depends_on_the_access_session(dependant: Dependant) -> bool:
    return any(
        dependency.call is require_audit_access
        or _depends_on_the_access_session(dependency)
        for dependency in dependant.dependencies
    )


def test_every_audit_log_route_depends_on_the_access_session():
    """A route added under ``/audit/logs`` hands out audit log data or steers
    an export of it, so it must ask for the session too. The signed download
    carries no cookie; it checks the session named in its token instead."""
    routes = [
        route
        for route in endpoint_routes(get_application().routes)
        if route.path.startswith("/api/v1/audit/logs")
        and not route.path.endswith("/signed-download")
    ]

    assert len(routes) >= 7
    without = [
        f"{sorted(route.methods or [])} {route.path}"
        for route in routes
        if route.dependant is None
        or not _depends_on_the_access_session(route.dependant)
    ]
    assert without == []
