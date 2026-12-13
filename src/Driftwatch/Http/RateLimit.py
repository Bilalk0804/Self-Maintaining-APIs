"""Fixed-window rate limiting for the Driftwatch HTTP API."""

from __future__ import annotations

import hashlib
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

    Each caller gets ``limit`` requests. When the window ends, the count resets.
    The clock is injectable so tests can move time without sleeping.

    Args:
        limit: Requests allowed per window. Must be at least 1.
        window_seconds: Window length. Must be positive.
        clock: Returns monotonic seconds. Defaults to ``time.monotonic``.

    Raises:
        ValueError: ``limit`` or ``window_seconds`` is not positive.
    """

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if limit < 1:
            raise ValueError("rate limit must be at least 1")
        if window_seconds <= 0:
            raise ValueError("rate limit window must be positive")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self._clock = clock or _monotonic
        self._windows: dict[str, tuple[float, int]] = {}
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
            recorded = self._windows.get(key)
            count = 1 if recorded is None or recorded[0] != start else recorded[1] + 1
            self._windows[key] = (start, count)
            if len(self._windows) > 4096:
                self._windows = {
                    stored_key: record
                    for stored_key, record in self._windows.items()
                    if record[0] == start
                }
            allowed = count <= self.limit
            remaining = max(0, self.limit - count)
            retry_after = 0 if allowed else _retry_after(now, start, self.window_seconds)
            return RateLimitDecision(allowed, self.limit, remaining, retry_after)


def install_rate_limit(
    app: FastAPI,
    limiter: RateLimiter,
    *,
    exempt_paths: frozenset[str] = _EXEMPT_PATHS,
) -> None:
    """Reject callers who exceed ``limiter`` before the route runs.

    Liveness and readiness probes are exempt so orchestrators do not spend the
    caller budget. ``X-Forwarded-For`` is ignored: this process does not yet
    know which proxies to trust, and honoring that header would let a client
    choose a fresh bucket on every request.

    Args:
        app: Application that receives the middleware.
        limiter: Window counter shared by every limited route.
        exempt_paths: Exact paths that do not consume a budget.
    """

    @app.middleware("http")
    async def rate_limit(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if request.url.path in exempt_paths:
            return await call_next(request)
        decision = limiter.allow(_caller_key(request))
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


def _caller_key(request: Request) -> str:
    """Return a stable caller id that does not retain a raw credential.

    A bearer token is hashed so people behind one address keep separate
    budgets. Requests without a token share the immediate peer address.
    """
    authorization = request.headers.get("authorization")
    if authorization:
        digest = hashlib.sha256(authorization.encode()).hexdigest()[:16]
        return f"token:{digest}"
    if request.client is None:
        return "ip:unknown"
    return f"ip:{request.client.host}"


def _retry_after(now: float, window_start: float, window_seconds: float) -> int:
    remaining = window_seconds - (now - window_start)
    return max(1, math.ceil(remaining))


def _monotonic() -> float:
    return time.monotonic()
