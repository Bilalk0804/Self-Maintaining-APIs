"""Auth0 regular-web login mounted with the official FastAPI SDK."""

from __future__ import annotations

import json
import os
from html import escape
from urllib.parse import urlparse

import uvicorn
from auth0_fastapi.auth.auth_client import AuthClient
from auth0_fastapi.config import Auth0Config
from auth0_fastapi.server.routes import register_auth_routes
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRouter

_REQUIRED_ENV = (
    "AUTH0_DOMAIN",
    "AUTH0_CLIENT_ID",
    "AUTH0_CLIENT_SECRET",
    "AUTH0_SECRET",
    "APP_BASE_URL",
)
_HIDDEN_CLAIMS = frozenset({"access_token", "refresh_token", "id_token"})


def mount_auth0_web_login(app: FastAPI) -> bool:
    """Mount Auth0 login, callback, logout, and a local home page.

    Returns:
        True when the web-login routes were added.

    Raises:
        RuntimeError: Some Auth0 web-login variables are set and others are missing.
    """
    settings = _web_login_settings()
    if settings is None:
        return False

    config = Auth0Config(
        domain=settings["AUTH0_DOMAIN"],
        client_id=settings["AUTH0_CLIENT_ID"],
        client_secret=settings["AUTH0_CLIENT_SECRET"],
        app_base_url=settings["APP_BASE_URL"],
        secret=settings["AUTH0_SECRET"],
        authorization_params={"scope": "openid profile email"},
    )
    auth_client = AuthClient(config)
    # The SDK always seeds audience. Omit it unless an API audience was configured,
    # so the authorize request stays a plain login.
    if auth_client.client._default_authorization_params.get("audience") is None:
        auth_client.client._default_authorization_params.pop("audience", None)

    app.state.config = config
    app.state.auth_client = auth_client
    auth_router = APIRouter(include_in_schema=False)
    register_auth_routes(auth_router, config)
    app.include_router(auth_router)
    _add_home(app, auth_client)
    return True


def create_login_app() -> FastAPI:
    """Build an application that only serves Auth0 login.

    Raises:
        RuntimeError: The Auth0 web-login variables are not all configured.
    """
    app = FastAPI(title="Radius", docs_url=None, redoc_url=None, openapi_url=None)
    if not mount_auth0_web_login(app):
        names = ", ".join(_REQUIRED_ENV)
        raise RuntimeError(f"{names} must be configured before starting login")
    return app


def main() -> None:
    """Serve the Auth0 login app on ``APP_BASE_URL``."""
    load_dotenv()
    app = create_login_app()
    base_url = os.environ["APP_BASE_URL"].strip()
    parsed = urlparse(base_url)
    uvicorn.run(app, host=parsed.hostname or "127.0.0.1", port=parsed.port or 8000)


def _web_login_settings() -> dict[str, str] | None:
    values = {name: os.getenv(name, "").strip() for name in _REQUIRED_ENV}
    if not any(values.values()):
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise RuntimeError("Auth0 web login is incomplete. Missing: " + ", ".join(missing))
    return values


def _add_home(app: FastAPI, auth_client: AuthClient) -> None:
    @app.get("/", include_in_schema=False)
    async def home(request: Request) -> HTMLResponse:
        """Show login links, or the signed-in profile."""
        response = Response()
        user = await auth_client.client.get_user(
            store_options={"request": request, "response": response}
        )
        page = HTMLResponse(_home_page(user if isinstance(user, dict) else None))
        for cookie in response.headers.getlist("set-cookie"):
            page.headers.append("set-cookie", cookie)
        return page


def _home_page(user: dict[str, object] | None) -> str:
    if not user:
        return (
            "<!DOCTYPE html><title>Radius</title>"
            "<h1>Radius</h1>"
            '<p><a href="/auth/login?screen_hint=signup">Signup</a> '
            '<a href="/auth/login">Login</a></p>'
        )
    visible = {key: value for key, value in user.items() if key not in _HIDDEN_CLAIMS}
    label = escape(str(user.get("email") or user.get("name") or user.get("sub") or "user"))
    profile = escape(json.dumps(visible, indent=2, default=str))
    return (
        "<!DOCTYPE html><title>Radius</title>"
        f"<p>Logged in as {label}</p>"
        f"<h1>User Profile</h1><pre>{profile}</pre>"
        '<p><a href="/auth/logout">Logout</a></p>'
    )


if __name__ == "__main__":
    main()
