"""Organisation-level SharePoint access tokens with credential health recording.

Tenant-app (client credentials) and service-account (refresh token) tokens are
acquired through auth services that hold no session. This provider is
the one place that turns a token-endpoint outcome into persisted health on the
``TenantSharePointApp`` row, so every caller (sync, browsing, webhooks,
subscription maintenance, admin tests) reports the same way.
"""

from __future__ import annotations

import asyncio
import re
from copy import copy
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Awaitable, Callable, Optional, cast
from uuid import UUID
from weakref import WeakValueDictionary

import httpx

from eneo.integration.domain.entities.tenant_sharepoint_app import (
    AUTH_STATUS_ERROR,
    AUTH_STATUS_OK,
    TenantSharePointApp,
)
from eneo.main.exceptions import BadRequestException
from eneo.main.logging import get_logger
from eneo.observability.error_text import user_visible_error

if TYPE_CHECKING:
    from eneo.integration.domain.repositories.tenant_sharepoint_app_repo import (
        TenantSharePointAppRepository,
    )
    from eneo.integration.infrastructure.auth_service.service_account_auth_service import (
        ServiceAccountAuthService,
    )
    from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
        TenantAppAuthService,
    )

logger = get_logger(__name__)

AccessTokenProvider = Callable[[], Awaitable[str]]

# Cover the whole refresh, including the conditional database write. Neither
# a session nor a mutable app crosses job boundaries. Idle locks disappear.
_sign_in_locks: WeakValueDictionary[
    tuple[asyncio.AbstractEventLoop, UUID, UUID], asyncio.Lock
] = WeakValueDictionary()


class SharePointAuthUnavailableError(Exception):
    """The database could not confirm the credentials for this request."""

    def __init__(self) -> None:
        super().__init__("Could not verify the SharePoint sign-in. Please retry.")


class SharePointCredentialsChangedError(Exception):
    """The result belongs to a grant that has since been replaced."""

    def __init__(self) -> None:
        super().__init__("SharePoint credentials changed during sign-in. Please retry.")


CREDENTIALS_INVALID_MESSAGE = (
    "SharePoint credentials are invalid or expired; an administrator must "
    "reconnect the integration"
)

# Token endpoint error codes that mean the stored credentials themselves are
# refused. Anything else (5xx, timeouts, throttling) is transient and is not
# recorded as credential failure.
_CREDENTIAL_ERROR_CODES = frozenset(
    {
        "invalid_grant",
        "invalid_client",
        "interaction_required",
        "unauthorized_client",
        "invalid_scope",
        "invalid_resource",
    }
)
# ``invalid_request`` is usually a malformed call, except when Entra reports
# that the configured tenant (AADSTS90002) or application (AADSTS700016) does
# not exist: a mistyped tenant domain or client id fails every sync.
_CREDENTIAL_REQUEST_MARKERS = ("AADSTS90002", "AADSTS700016")

# A cached tenant-app token is reused for up to an hour; the success stamp is
# refreshed at most this often so browsing does not write the row per request.
_SUCCESS_PERSIST_INTERVAL = timedelta(minutes=15)


class SharePointCredentialsInvalidError(Exception):
    """The token endpoint refused the stored credentials; retrying cannot help.

    Served as a 400 with ``code`` below; ``detail`` is Microsoft's reason, which
    is recorded on the app for administrators and never put in the response.
    """

    code = "sharepoint_credentials_invalid"

    def __init__(self, detail: str) -> None:
        super().__init__(CREDENTIALS_INVALID_MESSAGE)
        self.detail = detail


class SharePointCredentialsRefusedError(BadRequestException):
    """A browse or preview refused because the organisation's credentials no
    longer work; served like ``SharePointCredentialsInvalidError``."""

    code = SharePointCredentialsInvalidError.code

    def __init__(self) -> None:
        super().__init__(CREDENTIALS_INVALID_MESSAGE)


def _error_body(exc: httpx.HTTPStatusError) -> dict[str, object]:
    try:
        body = cast(object, exc.response.json())
    except Exception:
        return {}
    return cast(dict[str, object], body) if isinstance(body, dict) else {}


# Microsoft appends these to a description, on new lines or on the same line.
_TRACE_SUFFIX = re.compile(r"\s*\b(?:Trace ID|Correlation ID|Timestamp):")
_AADSTS_CODE = re.compile(r"\bAADSTS\d+\b")
_OAUTH_ERROR = re.compile(r"^[a-z_]{1,64}$")


def summarize_token_endpoint_error(exc: httpx.HTTPStatusError) -> str:
    """Operator-facing reason without Microsoft's trace and correlation ids.

    The description can name accounts and directories, so it is stored for
    administrators but never logged; log ``loggable_token_reason`` instead.
    """
    body = _error_body(exc)
    description = body.get("error_description")
    if isinstance(description, str) and description.strip():
        first_line = description.strip().splitlines()[0]
        return _TRACE_SUFFIX.split(first_line, maxsplit=1)[0].strip()
    code = body.get("error")
    if isinstance(code, str) and code:
        return code
    return f"HTTP {exc.response.status_code}"


def token_endpoint_error(exc: httpx.HTTPStatusError) -> str | None:
    """The OAuth ``error`` the token endpoint answered with, if any."""
    code = _error_body(exc).get("error")
    return code if isinstance(code, str) and _OAUTH_ERROR.match(code) else None


def aadsts_code(exc: httpx.HTTPStatusError) -> str | None:
    """Microsoft's AADSTS reference in the description, if any."""
    description = _error_body(exc).get("error_description")
    if not isinstance(description, str):
        return None
    match = _AADSTS_CODE.search(description)
    return match.group(0) if match else None


def loggable_token_reason(reason: "httpx.HTTPStatusError | str") -> str:
    """A token-endpoint refusal named by its codes only, for logs.

    Microsoft's descriptions can carry user names and directory ids.
    """
    if isinstance(reason, httpx.HTTPStatusError):
        parts = [
            part for part in (token_endpoint_error(reason), aadsts_code(reason)) if part
        ]
        return " ".join(parts) or f"HTTP {reason.response.status_code}"
    codes = _AADSTS_CODE.findall(reason)
    if codes:
        return " ".join(codes)
    if _OAUTH_ERROR.match(reason) or re.fullmatch(r"HTTP \d{3}", reason):
        return reason
    return "unrecognized reason"


def describe_credential_failure(exc: BaseException) -> Optional[str]:
    """Reason when ``exc`` is a token-endpoint refusal of the credentials, else None."""
    if isinstance(exc, SharePointCredentialsInvalidError):
        return exc.detail
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    body = _error_body(exc)
    code = body.get("error")
    if exc.response.status_code == 401 or code in _CREDENTIAL_ERROR_CODES:
        return summarize_token_endpoint_error(exc)
    if code == "invalid_request":
        description = body.get("error_description")
        if isinstance(description, str) and any(
            marker in description for marker in _CREDENTIAL_REQUEST_MARKERS
        ):
            return summarize_token_endpoint_error(exc)
    return None


class OrgTokenProvider:
    """Acquire organisation tokens and record the outcome on the tenant app."""

    def __init__(
        self,
        tenant_app_repo: TenantSharePointAppRepository,
        tenant_app_auth_service: "TenantAppAuthService",
        service_account_auth_service: "ServiceAccountAuthService",
    ) -> None:
        super().__init__()
        self.tenant_app_repo = tenant_app_repo
        self.tenant_app_auth_service = tenant_app_auth_service
        self.service_account_auth_service = service_account_auth_service

    async def get_access_token(
        self, app: TenantSharePointApp, *, force_refresh: bool = False
    ) -> str:
        """An access token for ``app``, persisting rotation and health.

        Raises:
            SharePointCredentialsInvalidError: the token endpoint refused the
                credentials; the failure has been recorded on the app.
        """
        if not app.is_active:
            raise SharePointCredentialsChangedError()
        if not app.is_service_account():
            return await self._acquire(app, force_refresh=force_refresh)

        key = (asyncio.get_running_loop(), app.id, app.credential_revision)
        lock = _sign_in_locks.setdefault(key, asyncio.Lock())
        service = self.service_account_auth_service
        seen = service.cached(app.id)
        waiting = lock.locked()
        async with lock:
            # A job can read the original version before the holder finishes
            # yet reach this method after the lock has already been released.
            if waiting or (
                seen is not None
                and seen.credential_revision == app.credential_revision
                and seen.auth_version > app.auth_version
            ):
                current = await self._same_sign_in(app)
                if (
                    current.auth_version > app.auth_version
                    and current.auth_status != AUTH_STATUS_OK
                ):
                    raise SharePointCredentialsChangedError()
                app.apply_auth_outcome(current)
                # Concurrent 401s may share a newly accepted response even
                # without grant rotation. A cache hit never replaces the entry.
                if waiting and service.cached(app.id) is not seen:
                    force_refresh = False
            return await self._acquire_service_account(app, force_refresh=force_refresh)

    async def _acquire_service_account(
        self, app: TenantSharePointApp, *, force_refresh: bool
    ) -> str:
        version = app.auth_version
        try:
            return await self._acquire(app, force_refresh=force_refresh)
        except SharePointCredentialsChangedError:
            # Another worker may have rotated this very grant. Discard our
            # result and try once against the winner, never a new sign-in.
            current = await self._same_sign_in(app)
            if current.auth_status != AUTH_STATUS_OK or current.auth_version <= version:
                raise
            token = await self._acquire(current, force_refresh=False)
            app.apply_auth_outcome(current)
            return token

    async def _same_sign_in(self, app: TenantSharePointApp) -> TenantSharePointApp:
        try:
            current = await self.tenant_app_repo.get_by_id(app.id)
        except Exception as exc:
            raise SharePointAuthUnavailableError() from exc
        if (
            current is None
            or not current.is_active
            or current.credential_revision != app.credential_revision
        ):
            raise SharePointCredentialsChangedError()
        return current

    async def _acquire(
        self, source: TenantSharePointApp, *, force_refresh: bool
    ) -> str:
        # Keep the version used for the request even if overlapping Graph
        # callbacks share the source object. Publish only accepted outcomes.
        app = copy(source)
        force_refresh = force_refresh or app.auth_status == AUTH_STATUS_ERROR
        rotated = False
        token_data = None
        try:
            if app.is_service_account():
                token_data = (
                    await self.service_account_auth_service.refresh_access_token(
                        app, force_refresh=force_refresh
                    )
                )
                access_token = token_data["access_token"]
                new_refresh_token = token_data.get("refresh_token")
                if (
                    new_refresh_token
                    and new_refresh_token != app.service_account_refresh_token
                ):
                    app.update_refresh_token(new_refresh_token)
                    rotated = True
            else:
                access_token = await self.tenant_app_auth_service.get_access_token(
                    app, force_refresh=force_refresh
                )
        except Exception as exc:
            detail = describe_credential_failure(exc)
            if detail is None:
                raise
            await self._record_failure(app, detail)
            source.apply_auth_outcome(app)
            raise SharePointCredentialsInvalidError(detail) from exc
        if self._mark_success(app) or rotated:
            await self._persist(app, rotated=rotated)
        elif not await self._is_current(app):
            # A recent success skips the health write, but a response for
            # credentials replaced in the meantime must still be rejected.
            raise SharePointCredentialsChangedError()
        source.apply_auth_outcome(app)
        if token_data is not None:
            self.service_account_auth_service.cache_accepted_token(app, token_data)
        return access_token

    async def _is_current(self, app: TenantSharePointApp) -> bool:
        try:
            return await self.tenant_app_repo.is_current(app)
        except Exception as exc:
            raise SharePointAuthUnavailableError() from exc

    def access_token_provider(self, app: TenantSharePointApp) -> AccessTokenProvider:
        """A callback that re-acquires a fresh token, for Graph clients on 401."""

        async def provide() -> str:
            current = await self._same_sign_in(app) if app.is_service_account() else app
            return await self.get_access_token(current, force_refresh=True)

        return provide

    async def test_connection(
        self, app: TenantSharePointApp
    ) -> tuple[bool, Optional[str]]:
        """A full token round trip for a stored app, recording the outcome."""
        try:
            await self.get_access_token(app, force_refresh=True)
        except SharePointCredentialsInvalidError as exc:
            return False, exc.detail
        except httpx.HTTPStatusError as exc:
            return False, summarize_token_endpoint_error(exc)
        except Exception as exc:
            return False, user_visible_error(exc)
        return True, None

    @staticmethod
    def _mark_success(app: TenantSharePointApp) -> bool:
        """Stamp the success in memory; True when the row should be written."""
        now = datetime.now(timezone.utc)
        last = app.last_auth_success_at
        stale = (
            not isinstance(last, datetime) or now - last >= _SUCCESS_PERSIST_INTERVAL
        )
        changed = app.auth_status != AUTH_STATUS_OK
        app.mark_auth_success(now)
        return stale or changed

    async def _persist(self, app: TenantSharePointApp, *, rotated: bool) -> None:
        try:
            saved = await self.tenant_app_repo.record_auth_outcome(app, rotated=rotated)
        except Exception as exc:
            # A failed health stamp can be skipped. A lost rotation or an
            # unverified sign-in cannot. Never log SQL parameters.
            logger.warning(
                "Could not record SharePoint credential outcome for app %s (%s)",
                app.id,
                type(exc).__name__,
            )
            if app.auth_status == AUTH_STATUS_ERROR:
                return
            if not await self._is_current(app):
                raise SharePointCredentialsChangedError() from exc
            if rotated:
                raise SharePointAuthUnavailableError() from exc
            return
        if not saved:
            raise SharePointCredentialsChangedError()
        if rotated or app.auth_status == AUTH_STATUS_ERROR:
            app.auth_version += 1

    async def _record_failure(self, app: TenantSharePointApp, detail: str) -> None:
        app.mark_auth_failure(detail, datetime.now(timezone.utc))
        logger.warning(
            "SharePoint credentials refused for tenant app %s (%s): %s",
            app.id,
            app.auth_method,
            loggable_token_reason(detail),
        )
        await self._persist(app, rotated=False)
