"""Fixed-window rate limiter behavior."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from Driftwatch.Http.Application import create_app
from Driftwatch.Http.RateLimit import RateLimiter, trusted_proxy_set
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
    with pytest.raises(ValueError, match="key cap"):
        RateLimiter(limit=1, window_seconds=10, max_keys=0)


def test_idle_callers_are_forgotten_when_the_window_rolls() -> None:
    now = [0.0]
    limiter = RateLimiter(limit=5, window_seconds=10, max_keys=2, clock=lambda: now[0])

    assert limiter.allow("one").allowed is True
    assert limiter.allow("two").allowed is True
    blocked = limiter.allow("three")

    assert blocked.allowed is False
    assert blocked.retry_after_seconds == 10
    assert len(limiter._windows) == 2

    now[0] = 10.0
    fresh = limiter.allow("three")

    assert fresh.allowed is True
    assert fresh.remaining == 4
    assert list(limiter._windows) == ["three"]


def test_a_full_table_keeps_counting_callers_already_seen() -> None:
    limiter = RateLimiter(limit=3, window_seconds=10, max_keys=1, clock=lambda: 0.0)

    assert limiter.allow("known").remaining == 2
    assert limiter.allow("stranger").allowed is False
    assert limiter.allow("known").remaining == 1
    assert list(limiter._windows) == ["known"]


def test_trusted_proxy_config_accepts_only_ip_addresses() -> None:
    assert trusted_proxy_set(None) == frozenset()
    assert trusted_proxy_set("  ") == frozenset()
    assert trusted_proxy_set("10.0.0.1, 2001:0db8:0000:0000:0000:0000:0000:0001") == frozenset(
        {"10.0.0.1", "2001:db8::1"}
    )
    with pytest.raises(ValueError, match="IP address"):
        trusted_proxy_set("10.0.0.1, proxy.example")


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


def test_forwarded_for_is_ignored_unless_the_peer_is_trusted() -> None:
    client = _limited_client(trusted_proxies=frozenset({"10.0.0.8"}))

    first = client.get("/v1/dashboard/impact", headers={"X-Forwarded-For": "203.0.113.5"})
    second = client.get("/v1/dashboard/impact", headers={"X-Forwarded-For": "203.0.113.6"})

    assert first.status_code == 401
    assert second.status_code == 429


def test_a_trusted_proxy_uses_the_rightmost_forwarded_address() -> None:
    client = _limited_client(trusted_proxies=frozenset({"testclient"}))

    spoofed = client.get(
        "/v1/dashboard/impact",
        headers={"X-Forwarded-For": "198.51.100.9, 203.0.113.8"},
    )
    other = client.get(
        "/v1/dashboard/impact",
        headers={"X-Forwarded-For": "198.51.100.9"},
    )
    repeated = client.get(
        "/v1/dashboard/impact",
        headers={"X-Forwarded-For": "203.0.113.1, 203.0.113.8"},
    )

    assert spoofed.status_code == 401
    assert other.status_code == 401
    assert repeated.status_code == 429


def test_a_malformed_forwarded_address_uses_the_proxy_itself() -> None:
    client = _limited_client(trusted_proxies=frozenset({"testclient"}))

    first = client.get(
        "/v1/dashboard/impact",
        headers={"X-Forwarded-For": "203.0.113.5, not-an-ip"},
    )
    second = client.get(
        "/v1/dashboard/impact",
        headers={"X-Forwarded-For": "198.51.100.9, also-bad"},
    )

    assert first.status_code == 401
    assert second.status_code == 429


def test_an_equivalent_ipv6_proxy_address_is_trusted() -> None:
    app = create_app(
        Controller(),
        TokenValidator(),
        rate_limiter=RateLimiter(limit=1, window_seconds=60),
        trusted_proxies=frozenset({"2001:db8::1"}),
    )
    client = TestClient(app, client=("2001:0db8:0000:0000:0000:0000:0000:0001", 50000))

    first = client.get("/v1/dashboard/impact", headers={"X-Forwarded-For": "203.0.113.10"})
    second = client.get("/v1/dashboard/impact", headers={"X-Forwarded-For": "203.0.113.11"})

    assert first.status_code == 401
    assert second.status_code == 401


def _limited_client(*, trusted_proxies: frozenset[str]) -> TestClient:
    return TestClient(
        create_app(
            Controller(),
            TokenValidator(),
            rate_limiter=RateLimiter(limit=1, window_seconds=60),
            trusted_proxies=trusted_proxies,
        )
    )
