"""The access session every read of the audit log goes through.

An administrator states why they open the audit log before they read it
(``POST /audit/access-session``). The reason is kept server-side and the
browser holds only the session id, in an HTTP-only cookie. Every route that
hands out audit log data depends on :func:`require_audit_access`, which
refuses the request without a live session and gives the route the reason to
record with the access.
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response

from eneo.audit.infrastructure.audit_session_service import AuditSessionData
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.server.dependencies.container import get_container

AUDIT_SESSION_COOKIE = "audit_session_id"
AUDIT_SESSION_SECONDS = 3600

SESSION_REQUIRED_MESSAGE = (
    "Audit access requires justification. Please provide an access reason."
)
SESSION_EXPIRED_MESSAGE = (
    "Invalid or expired session. Please re-authenticate with justification."
)

# One callable for the routes and the session check, so a request resolves the
# caller once and both see the same container.
audit_container = get_container(with_user=True)


@dataclass(frozen=True)
class AuditAccess:
    """A live access session and the reason given for it."""

    session_id: str
    category: str
    description: str
    created_at: str

    @classmethod
    def of(cls, session_id: str, session: AuditSessionData) -> "AuditAccess":
        return cls(
            session_id=session_id,
            category=session["category"],
            description=session["description"],
            created_at=session["created_at"],
        )

    def justification(self) -> dict[str, object]:
        """The reason as it is recorded on an audit entry."""
        return {
            "category": self.category,
            "description": self.description,
            "timestamp": self.created_at,
            "session_id": self.session_id,
        }


def session_required() -> HTTPException:
    # 401 rather than 403: the clients ask for a reason and retry on it.
    return HTTPException(
        status_code=401,
        detail=SESSION_REQUIRED_MESSAGE,
        headers={"X-Error-Code": "AUDIT_SESSION_REQUIRED"},
    )


def session_expired() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=SESSION_EXPIRED_MESSAGE,
        headers={"X-Error-Code": "AUDIT_SESSION_EXPIRED"},
    )


async def require_audit_access(
    request: Request,
    response: Response,
    container: Annotated[Container, Depends(audit_container)],
) -> AuditAccess:
    """The caller's access session, kept alive for another hour.

    The caller is already an authenticated administrator when this runs. The
    session must be theirs and of their tenant. The browser gets the same hour,
    or it would forget a session that is in use. FastAPI leaves the cookie out
    when a route returns a response of its own, so such a route sets it itself.
    """
    session_id = request.cookies.get(AUDIT_SESSION_COOKIE)
    if not session_id:
        raise session_required()

    user = container.user()
    sessions = container.audit_session_service()
    session = await sessions.validate_session(session_id, user.id, user.tenant_id)
    if session is None:
        raise session_expired()

    await sessions.extend_session(session_id)
    set_session_cookie(response, session_id)
    return AuditAccess.of(session_id, session)


def set_session_cookie(response: Response, session_id: str) -> None:
    """Hand the browser the session id for another hour."""
    # Outside tests the cookie is cross-site capable and HTTPS only; a test
    # client talks plain HTTP to localhost.
    testing = get_settings().testing
    response.set_cookie(
        key=AUDIT_SESSION_COOKIE,
        value=session_id,
        httponly=True,
        secure=not testing,
        samesite="lax" if testing else "none",
        max_age=AUDIT_SESSION_SECONDS,
        path="/api/v1",
    )
