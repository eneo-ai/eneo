# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


import ipaddress
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Optional
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.exc import SQLAlchemyError

from eneo.database.database import sessionmanager
from eneo.main.config import Settings, get_settings
from eneo.main.logging import get_logger
from eneo.observability.error_log import log_error
from eneo.redis.rate_limit import (
    RateLimitConfig,
    RateLimitServiceUnavailableError,
    check_rate_limit,
)
from eneo.widgets.domain.exceptions import (
    VisitorTokenInvalidError,
    WidgetBudgetExhaustedError,
    WidgetProtectionUnavailableError,
    WidgetRateLimitedError,
)
from eneo.widgets.domain.visitor import VisitorClaims
from eneo.widgets.domain.widget import Widget
from eneo.widgets.infrastructure.widget_repo_impl import WidgetRepoImpl
from eneo.widgets.infrastructure.widget_usage_repo_impl import WidgetUsageRepoImpl

logger = get_logger(__name__)

VISITOR_WINDOW_SECONDS = 600
IP_WINDOW_SECONDS = 3600
CHALLENGE_WINDOW_SECONDS = 60
# A conversation answers one question at a time; the hold outlives any stream
# only if the process holding it died.
TURN_HOLD_SECONDS = 15 * 60


def _widget_key(widget: Widget, *parts: str) -> str:
    return ":".join(["widget", str(widget.id), *parts])


def network_key(client_ip: Optional[str]) -> str:
    """The client network an IP limit counts against.

    One IPv6 subscriber holds a whole /64 and can send every request from a
    new address in it, so IPv6 counts per /64; IPv4 per address.
    """
    if not client_ip:
        return "unknown"
    try:
        address = ipaddress.ip_address(client_ip)
    except ValueError:
        return client_ip
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


class WidgetLimiter:
    """Request-count limits on the anonymous widget surface.

    Keys are per widget so one widget cannot starve another; the atomic
    INCR+EXPIRE primitive is shared with API-key rate limiting.
    """

    def __init__(self, redis_client: Any, settings: Optional[Settings] = None) -> None:
        self.redis = redis_client
        self.settings = settings or get_settings()

    async def check_challenge(self, widget: Widget, client_ip: Optional[str]) -> None:
        await self._check(
            _widget_key(widget, "challenge", network_key(client_ip)),
            max_requests=self.settings.widget_challenge_rate_limit_per_minute,
            window_seconds=CHALLENGE_WINDOW_SECONDS,
            code="rate_limited_challenge",
            message="Too many challenge requests. Try again shortly.",
        )

    async def check_mint(self, widget: Widget, client_ip: Optional[str]) -> None:
        await self._check(
            _widget_key(widget, "mint", network_key(client_ip)),
            max_requests=self.settings.widget_challenge_rate_limit_per_minute,
            window_seconds=CHALLENGE_WINDOW_SECONDS,
            code="rate_limited_mint",
            message="Too many session requests. Try again shortly.",
        )

    # Delete the hold only while it is still the caller's own: a request that
    # outlived TURN_HOLD_SECONDS must not release the next holder's turn.
    _RELEASE = """
    if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
    return 0
    """

    async def hold_turn(self, widget: Widget, session_id: UUID) -> Optional[str]:
        """Admit one follow-up at a time per conversation.

        The turn cap is read and the question stored in separate transactions,
        so two follow-ups arriving together could both see one slot left. The
        second waits for the first answer instead. Callers check that the
        visitor owns the conversation first: the key is the session id, which
        another visitor could otherwise hold against its owner.

        Returns the hold's owner marker for ``release_turn``, or None when
        Redis was unavailable and the limiter is set to fail open.
        """
        key = _widget_key(widget, "session", str(session_id), "turn")
        owner = uuid4().hex
        try:
            fresh = await self.redis.set(
                key, owner.encode(), nx=True, ex=TURN_HOLD_SECONDS
            )
        except Exception as exc:
            if self.settings.widget_rate_limit_fail_open:
                log_error(
                    logger,
                    logging.WARNING,
                    "Widget turn hold skipped: Redis unavailable",
                    error=exc,
                    extra={"key": key},
                )
                return None
            raise WidgetProtectionUnavailableError() from exc
        if not fresh:
            raise WidgetRateLimitedError(
                "rate_limited_session",
                retry_after=3,
                message="An answer is still being written in this conversation.",
            )
        return owner

    async def release_turn(
        self, widget: Widget, session_id: UUID, owner: Optional[str]
    ) -> None:
        """Release the hold ``hold_turn`` returned ``owner`` for; a hold that
        was never taken (None) or has since passed to another turn is left."""
        if owner is None:
            return
        key = _widget_key(widget, "session", str(session_id), "turn")
        try:
            await self.redis.eval(self._RELEASE, 1, key, owner)
        except Exception as exc:
            # The hold expires on its own; the next follow-up only waits longer.
            log_error(
                logger,
                logging.WARNING,
                "Widget turn hold not released: Redis unavailable",
                error=exc,
                extra={"key": key},
            )

    async def check_message(
        self, widget: Widget, visitor_id: UUID, client_ip: Optional[str]
    ) -> None:
        await self._check(
            _widget_key(widget, "visitor", str(visitor_id)),
            max_requests=widget.limits.messages_per_visitor_10min,
            window_seconds=VISITOR_WINDOW_SECONDS,
            code="rate_limited_visitor",
            message="You are sending messages too quickly. Please wait a moment.",
        )
        # IP limits are a backstop only: CGNAT and campus networks share IPs.
        if client_ip:
            await self._check(
                _widget_key(widget, "ip", network_key(client_ip)),
                max_requests=widget.limits.messages_per_ip_hour,
                window_seconds=IP_WINDOW_SECONDS,
                code="rate_limited_ip",
                message="Too many messages from this network. Please try again later.",
            )

    async def _check(
        self,
        key: str,
        *,
        max_requests: int,
        window_seconds: int,
        code: str,
        message: str,
    ) -> None:
        config = RateLimitConfig(
            max_requests=max_requests,
            window_seconds=window_seconds,
            key_prefix="widget",
        )
        try:
            result = await check_rate_limit(self.redis, key, config)
        except RateLimitServiceUnavailableError as exc:
            if self.settings.widget_rate_limit_fail_open:
                log_error(
                    logger,
                    logging.WARNING,
                    "Widget rate limit skipped: Redis unavailable",
                    error=exc,
                    extra={"key": key},
                )
                return
            raise WidgetProtectionUnavailableError() from exc
        if not result.allowed:
            raise WidgetRateLimitedError(
                code, retry_after=result.retry_after_seconds, message=message
            )


class VisitorTokenRevocations:
    """Tokens a rotation has replaced, by ``jti``, until they could no longer
    be used anyway.

    Visitor tokens are stateless; this is the one piece of state behind them,
    so that a token a visitor has already exchanged cannot keep serving a
    second holder for the rest of its lifetime and grace window. Redis loss
    follows the limiter's fail policy: closed unless the operator opted out.
    """

    # Judge the deadline and expire the marker on the same Redis clock. A
    # slower API worker cannot reuse a predecessor after its marker expires.
    _CONSUME = """
    if tonumber(redis.call('TIME')[1]) >= tonumber(ARGV[1]) then return 0 end
    if redis.call('SET', KEYS[1], '1', 'NX', 'EXAT', ARGV[1]) then return 1 end
    return 0
    """

    def __init__(self, redis_client: Any, settings: Optional[Settings] = None) -> None:
        self.redis = redis_client
        self.settings = settings or get_settings()

    @staticmethod
    def _key(widget: Widget, jti: str) -> str:
        return _widget_key(widget, "revoked", jti)

    async def consume_for_rotation(
        self, widget: Widget, claims: VisitorClaims, *, grace_seconds: int
    ) -> None:
        """Retire ``claims`` for as long as a rotation could still accept it."""
        if not claims.jti:
            raise VisitorTokenInvalidError()
        deadline = claims.expires_at + timedelta(seconds=grace_seconds)
        try:
            fresh = await self.redis.eval(
                self._CONSUME,
                1,
                self._key(widget, claims.jti),
                int(deadline.timestamp()),
            )
        except Exception as exc:
            if self.settings.widget_rate_limit_fail_open:
                await self.ensure_current(widget, claims)
                log_error(
                    logger,
                    logging.WARNING,
                    "Visitor token revocation skipped: Redis unavailable",
                    error=exc,
                    extra={"widget_id": str(widget.id)},
                )
                return
            raise WidgetProtectionUnavailableError() from exc
        if not fresh:
            raise VisitorTokenInvalidError()

    async def ensure_current(self, widget: Widget, claims: VisitorClaims) -> None:
        """Refuse a token that a rotation has already replaced."""
        if not claims.jti:
            # Every minted token carries a jti; one without never came from here.
            raise VisitorTokenInvalidError()
        try:
            revoked = await self.redis.exists(self._key(widget, claims.jti))
        except Exception as exc:
            if self.settings.widget_rate_limit_fail_open:
                log_error(
                    logger,
                    logging.WARNING,
                    "Visitor token revocation check skipped: Redis unavailable",
                    error=exc,
                    extra={"widget_id": str(widget.id)},
                )
                return
            raise WidgetProtectionUnavailableError() from exc
        if revoked:
            raise VisitorTokenInvalidError("Visitor token has been replaced.")


@dataclass(frozen=True)
class BudgetReservation:
    id: UUID
    widget_id: UUID
    day: date
    reserved_tokens: int
    preview: bool


class WidgetBudget:
    """Durable admission and exactly-once settlement, independent of Redis.

    Each operation commits separately from the streamed chat transaction. An
    interrupted process leaves its reservation charged for the admission day;
    unknown usage must never be silently refunded. Receipts contain no content.
    """

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def today(self) -> date:
        return datetime.now(ZoneInfo(self.settings.widget_budget_timezone)).date()

    def reservation_size(self, limit: int) -> int:
        return min(self.settings.widget_budget_reservation_tokens, limit)

    def allows_question(self, limit: int, used: int) -> bool:
        """Informational snapshot. The database decides admission at reservation time."""
        return used + self.reservation_size(limit) <= limit

    async def reserve(self, widget: Widget, *, preview: bool) -> BudgetReservation:
        assert widget.id is not None
        zone = ZoneInfo(self.settings.widget_budget_timezone)
        now = datetime.now(zone)
        midnight = datetime.combine(
            now.date() + timedelta(days=1), time.min, tzinfo=zone
        )
        try:
            async with sessionmanager.session() as session, session.begin():
                # Capped by the tenant policy as it stands now, whatever copy
                # of the widget the caller holds.
                policy = await WidgetRepoImpl(session).policy_for(widget.tenant_id)
                limit = policy.daily_token_budget_for(widget)
                # A budget below the estimate still admits its first answer;
                # the settled usage then closes the day.
                reservation = BudgetReservation(
                    uuid4(),
                    widget.id,
                    now.date(),
                    self.reservation_size(limit),
                    preview,
                )
                admitted = await WidgetUsageRepoImpl(session).reserve(
                    reservation.id,
                    widget.id,
                    reservation.day,
                    tokens=reservation.reserved_tokens,
                    limit=limit,
                )
                if not admitted:
                    raise WidgetBudgetExhaustedError(
                        retry_after=max(1, int(midnight.timestamp() - now.timestamp()))
                    )
        except SQLAlchemyError as exc:
            raise WidgetProtectionUnavailableError() from exc
        return reservation

    async def release(self, reservation: BudgetReservation) -> None:
        async with sessionmanager.session() as session, session.begin():
            await WidgetUsageRepoImpl(session).finish_reservation(
                reservation.id,
                input_tokens=0,
                output_tokens=0,
                released=True,
            )

    async def settle(
        self,
        reservation: BudgetReservation,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        async with sessionmanager.session() as session, session.begin():
            await WidgetUsageRepoImpl(session).finish_reservation(
                reservation.id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                preview=reservation.preview,
            )

    async def used_today(self, widget: Widget) -> int:
        assert widget.id is not None
        async with sessionmanager.session() as session, session.begin():
            return await WidgetUsageRepoImpl(session).budget_used(
                widget.id, self.today()
            )
