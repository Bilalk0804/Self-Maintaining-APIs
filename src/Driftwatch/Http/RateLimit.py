"""Fixed-window rate limiting for the Driftwatch HTTP API."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, Response

logger = logging.getLogger(__name__)

_EXEMPT_PATHS = frozenset({"/healthz", "/readyz"})
_LIMIT_HEADER = "X-RateLimit-Limit"
_REMAINING_HEADER = "X-RateLimit-Remaining"
_DEFAULT_MAX_KEYS = 4096
_NO_PROXIES: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of one rate-limit check.

    Attributes:
        allowed: Whether the request may proceed.
        limit: Maximum requests allowed in the current window.
        remaining: Requests left in the window after this check.
        retry_after_seconds: Seconds until the window resets. Zero when allowed.
    """

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class RateLimiter:
    """Count requests per caller inside a fixed time window.

    Each caller gets ``limit`` requests. When the window ends, the count resets
    and every stored caller is dropped, so a key that never returns does not
    stay until the process exits. At most ``max_keys`` callers are tracked in
    one window. A caller who arrives after that cap is rejected until the
    window resets; callers already tracked keep their own counters. The clock
    is injectable so tests can move time without sleeping.

    Args:
        limit: Requests allowed per window. Must be at least 1.
        window_seconds: Window length. Must be positive.
        clock: Returns monotonic seconds. Defaults to ``time.monotonic``.
        max_keys: Distinct callers retained in the current window. Must be at least 1.

    Raises:
        ValueError: ``limit``, ``window_seconds``, or ``max_keys`` is not positive.
    """

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] | None = None,
        max_keys: int = _DEFAULT_MAX_KEYS,
    ) -> None:
        if limit < 1:
            raise ValueError("rate limit must be at least 1")
        if window_seconds <= 0:
            raise ValueError("rate limit window must be positive")
        if max_keys < 1:
            raise ValueError("rate limit key cap must be at least 1")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self.max_keys = max_keys
        self._clock = clock or _monotonic
        self._window_start: float | None = None
        self._windows: dict[str, int] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> RateLimitDecision:
        """Consume one request for ``key``.

        Args:
            key: Caller identity. Must be non-empty.

        Returns:
            The decision for this request, including how long to wait when denied.

        Raises:
            ValueError: ``key`` is empty.
        """
        if not key:
            raise ValueError("rate limit key must not be empty")
        with self._lock:
            now = self._clock()
            start = now - (now % self.window_seconds)
            if self._window_start != start:
                self._windows.clear()
                self._window_start = start
            count = self._windows.get(key)
            if count is None and len(self._windows) >= self.max_keys:
                retry_after = _retry_after(now, start, self.window_seconds)
                return RateLimitDecision(False, self.limit, 0, retry_after)
            count = 1 if count is None else count + 1
            self._windows[key] = count
            allowed = count <= self.limit
            remaining = max(0, self.limit - count)
            retry_after = 0 if allowed else _retry_after(now, start, self.window_seconds)
            return RateLimitDecision(allowed, self.limit, remaining, retry_after)


def install_rate_limit(
    app: FastAPI,
    limiter: RateLimiter,
    *,
    exempt_paths: frozenset[str] = _EXEMPT_PATHS,
    trusted_proxies: frozenset[str] = _NO_PROXIES,
) -> None:
    """Reject callers who exceed ``limiter`` before the route runs.

    Liveness and readiness probes are exempt so orchestrators do not spend the
    caller budget. ``X-Forwarded-For`` is ignored unless the immediate peer is
    in ``trusted_proxies``. In that case the client address is the rightmost
    entry, the one that proxy appended. Entries to the left are ignored, so a
    client cannot choose a fresh bucket by writing the header itself.

    Args:
        app: Application that receives the middleware.
        limiter: Window counter shared by every limited route.
        exempt_paths: Exact paths that do not consume a budget.
        trusted_proxies: Immediate peer addresses allowed to supply a client IP.
    """

    proxies = _normalize_proxies(trusted_proxies)

    @app.middleware("http")
    async def rate_limit(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if request.url.path in exempt_paths:
            return await call_next(request)
        decision = limiter.allow(_caller_key(request, proxies))
        if not decision.allowed:
            logger.info(
                "rate limit rejected path=%s retry_after=%s",
                request.url.path,
                decision.retry_after_seconds,
            )
            return JSONResponse(
                status_code=429,
                content={"detail": "rate limit exceeded"},
                headers={
                    "Retry-After": str(decision.retry_after_seconds),
                    _LIMIT_HEADER: str(decision.limit),
                    _REMAINING_HEADER: "0",
                },
            )
        response = await call_next(request)
        response.headers[_LIMIT_HEADER] = str(decision.limit)
        response.headers[_REMAINING_HEADER] = str(decision.remaining)
        return response


def trusted_proxy_set(raw: str | None) -> frozenset[str]:
    """Parse a comma-separated list of trusted proxy addresses.

    Args:
        raw: Environment value. ``None`` or blank means no proxy is trusted.

    Returns:
        Compressed IP addresses. Empty when ``raw`` names no proxy.

    Raises:
        ValueError: An entry is not an IP address.
    """
    if raw is None or not raw.strip():
        return frozenset()
    proxies: set[str] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            proxies.add(str(ipaddress.ip_address(token)))
        except ValueError as error:
            raise ValueError(f"trusted proxy must be an IP address: {token}") from error
    return frozenset(proxies)


def _caller_key(request: Request, trusted_proxies: frozenset[str]) -> str:
    """Return a stable caller id that does not retain a raw credential.

    A bearer token is hashed so people behind one address keep separate
    budgets. Requests without a token use the client address from
    ``_client_host``.
    """
    authorization = request.headers.get("authorization")
    if authorization:
        digest = hashlib.sha256(authorization.encode()).hexdigest()[:16]
        return f"token:{digest}"
    return f"ip:{_client_host(request, trusted_proxies)}"


def _client_host(request: Request, trusted_proxies: frozenset[str]) -> str:
    """Return the address that shares an unauthenticated budget.

    The direct peer is used unless that peer is a trusted proxy with a valid
    rightmost ``X-Forwarded-For`` address.
    """
    peer = request.client.host if request.client is not None else None
    if peer is None:
        return "unknown"
    if not _is_trusted_proxy(peer, trusted_proxies):
        return peer
    forwarded = _rightmost_forwarded_ip(request)
    if forwarded is None:
        return peer
    return forwarded


def _is_trusted_proxy(peer: str, trusted_proxies: frozenset[str]) -> bool:
    if peer in trusted_proxies:
        return True
    if not trusted_proxies:
        return False
    try:
        return str(ipaddress.ip_address(peer)) in trusted_proxies
    except ValueError:
        return False


def _rightmost_forwarded_ip(request: Request) -> str | None:
    """Return the address appended by the nearest proxy.

    Only the rightmost entry is the peer that proxy observed. Walking left
    would accept a value the original client supplied.
    """
    values = request.headers.getlist("x-forwarded-for")
    parts = [part.strip() for value in values for part in value.split(",")]
    parts = [part for part in parts if part]
    if not parts:
        return None
    try:
        return str(ipaddress.ip_address(parts[-1]))
    except ValueError:
        return None


def _normalize_proxies(proxies: frozenset[str]) -> frozenset[str]:
    normalized: set[str] = set()
    for proxy in proxies:
        try:
            normalized.add(str(ipaddress.ip_address(proxy)))
        except ValueError:
            normalized.add(proxy)
    return frozenset(normalized)


def _retry_after(now: float, window_start: float, window_seconds: float) -> int:
    remaining = window_seconds - (now - window_start)
    return max(1, math.ceil(remaining))


def _monotonic() -> float:
    return time.monotonic()
