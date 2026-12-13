"""Uvicorn entry point for the configured Driftwatch HTTP application."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv

from Driftwatch.Controllers.Auth import load_auth0_settings
from Driftwatch.Controllers.ScanController import (
    PostgresRepositoryAuthorizer,
    ScanController,
)
from Driftwatch.Http.Application import create_app
from Driftwatch.Http.RateLimit import RateLimiter, trusted_proxy_set
from Driftwatch.Http.WebLogin import mount_auth0_web_login
from Driftwatch.Services.Growth import DashboardService
from Driftwatch.Services.JobQueue import JobQueue
from Driftwatch.Services.PayPalCheckout import PayPalCheckout, PayPalCheckoutConfig

load_dotenv()


def build_runtime_app() -> Any:
    """Construct the application from required runtime configuration."""
    database_url = _required_env("DRIFTWATCH_DATABASE_URL")
    auth0 = load_auth0_settings()
    workspace_root = Path(_required_env("DRIFTWATCH_WORKSPACE_ROOT")).resolve()
    connection = psycopg.connect(database_url)
    queue = JobQueue(connection)
    dashboard = DashboardService(connection)
    repositories = PostgresRepositoryAuthorizer(connection, workspace_root)

    def readiness_check() -> bool:
        try:
            connection.execute("SELECT 1").fetchone()
        except psycopg.Error:
            return False
        return True

    app = create_app(
        ScanController(queue, dashboard, repositories),
        auth0.validator(),
        readiness_check=readiness_check,
        shutdown=connection.close,
        enable_api_docs=_env_bool("DRIFTWATCH_ENABLE_API_DOCS", default=False),
        checkout=_paypal_checkout(),
        rate_limiter=RateLimiter(
            limit=_env_int("DRIFTWATCH_RATE_LIMIT", default=60),
            window_seconds=_env_int("DRIFTWATCH_RATE_LIMIT_WINDOW_SECONDS", default=60),
        ),
        trusted_proxies=_trusted_proxies(),
    )
    mount_auth0_web_login(app)
    return app


def _paypal_checkout() -> PayPalCheckout | None:
    client_id = os.getenv("PAYPAL_SANDBOX_CLIENT_ID", "").strip()
    client_secret = os.getenv("PAYPAL_SANDBOX_CLIENT_SECRET", "").strip()
    if not client_id and not client_secret:
        return None
    if not client_id or not client_secret:
        raise RuntimeError(
            "PAYPAL_SANDBOX_CLIENT_ID and PAYPAL_SANDBOX_CLIENT_SECRET must both be set"
        )
    return PayPalCheckout(PayPalCheckoutConfig(client_id, client_secret))


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value or not value.strip():
        raise RuntimeError(f"{name} must be configured before starting the API")
    return value


def _env_int(name: str, *, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError as error:
        raise RuntimeError(f"{name} must be a positive integer") from error
    if parsed < 1:
        raise RuntimeError(f"{name} must be a positive integer")
    return parsed


def _trusted_proxies() -> frozenset[str]:
    try:
        return trusted_proxy_set(os.getenv("DRIFTWATCH_TRUSTED_PROXIES"))
    except ValueError as error:
        raise RuntimeError(str(error)) from error


def _env_bool(name: str, *, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise RuntimeError(f"{name} must be true or false")
    return normalized == "true"


app = build_runtime_app()
