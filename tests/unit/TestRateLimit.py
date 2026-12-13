"""Fixed-window rate limiter behavior."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from Driftwatch.Http.Application import create_app
from Driftwatch.Http.RateLimit import RateLimiter
from tests.unit.TestHttpApplication import Controller, TokenValidator


def test_requests_inside_the_window_are_allowed() -> None:
    now = [0.0]
    limiter = RateLimiter(limit=2, window_seconds=10, clock=lambda: now[0])

    first = limiter.allow("caller")
    second = limiter.allow("caller")

    assert first.allowed is True
    assert first.remaining == 1
    assert second.allowed is True
    assert second.remaining == 0
    assert second.retry_after_seconds == 0


def test_the_next_request_is_rejected_until_the_window_resets() -> None:
    now = [3.0]
    limiter = RateLimiter(limit=1, window_seconds=10, clock=lambda: now[0])

    assert limiter.allow("caller").allowed is True
    denied = limiter.allow("caller")

    assert denied.allowed is False
    assert denied.remaining == 0
    assert denied.retry_after_seconds == 7

    now[0] = 10.0
    reset = limiter.allow("caller")
    assert reset.allowed is True
    assert reset.remaining == 0


def test_callers_have_independent_windows() -> None:
    limiter = RateLimiter(limit=1, window_seconds=10, clock=lambda: 0.0)

    assert limiter.allow("alice").allowed is True
    assert limiter.allow("bob").allowed is True
    assert limiter.allow("alice").allowed is False


def test_invalid_configuration_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        RateLimiter(limit=0, window_seconds=10)
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(limit=1, window_seconds=0)


def test_http_limit_returns_retry_after_and_spares_health_checks() -> None:
    client = TestClient(
        create_app(
            Controller(),
            TokenValidator(),
            rate_limiter=RateLimiter(limit=1, window_seconds=60),
        )
    )
    for _ in range(3):
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200

    first = client.get("/v1/dashboard/impact")
    blocked = client.get("/v1/dashboard/impact")
    other_caller = client.get(
        "/v1/dashboard/impact",
        headers={"Authorization": "Bearer someone-else"},
    )

    assert first.status_code == 401
    assert first.headers["x-ratelimit-limit"] == "1"
    assert first.headers["x-ratelimit-remaining"] == "0"
    assert blocked.status_code == 429
    assert blocked.json() == {"detail": "rate limit exceeded"}
    assert 1 <= int(blocked.headers["retry-after"]) <= 60
    assert other_caller.status_code == 401
