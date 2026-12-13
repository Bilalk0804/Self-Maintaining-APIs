from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Driftwatch.Http.WebLogin import create_login_app, mount_auth0_web_login

_ENV = {
    "AUTH0_DOMAIN": "driftwatch.us.auth0.com",
    "AUTH0_CLIENT_ID": "client-id",
    "AUTH0_CLIENT_SECRET": "client-secret",
    "AUTH0_SECRET": "a" * 64,
    "APP_BASE_URL": "http://127.0.0.1:8000",
}


def _route_paths(app: FastAPI) -> set[str | None]:
    paths: set[str | None] = set()
    for route in app.routes:
        paths.add(getattr(route, "path", None))
        original = getattr(route, "original_router", None)
        if original is not None:
            paths.update(getattr(item, "path", None) for item in original.routes)
    return paths


def _clear_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def test_web_login_stays_off_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_auth_env(monkeypatch)
    app = FastAPI()

    assert mount_auth0_web_login(app) is False
    assert "/auth/login" not in {getattr(route, "path", None) for route in app.routes}


def test_web_login_rejects_a_partial_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("AUTH0_DOMAIN", "driftwatch.us.auth0.com")

    with pytest.raises(RuntimeError, match="AUTH0_CLIENT_ID"):
        mount_auth0_web_login(FastAPI())


def test_login_app_shows_signup_and_login(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _ENV.items():
        monkeypatch.setenv(name, value)

    client = TestClient(create_login_app())
    response = client.get("/")

    assert response.status_code == 200
    assert 'href="/auth/login?screen_hint=signup"' in response.text
    assert 'href="/auth/login"' in response.text
    assert {"/auth/login", "/auth/callback", "/auth/logout"} <= _route_paths(client.app)
