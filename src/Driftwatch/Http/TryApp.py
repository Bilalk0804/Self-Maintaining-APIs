"""Loopback page for scanning one pasted GitHub repository."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import httpx2
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from Driftwatch.Controllers.Auth import (
    Auth0Settings,
    Auth0TokenValidator,
    AuthenticatedPrincipal,
    AuthenticationError,
    optional_auth0_settings,
)
from Driftwatch.Services.RepoTry import scan_github_repo

_PAGE_DIR = Path(__file__).resolve().parent / "tryout"
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class ScanBody(BaseModel):
    """A public GitHub repository URL from the try page."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=300)


def create_try_app(
    *,
    cache_dir: Path,
    auth0: Auth0Settings | None = None,
    token_validator: Auth0TokenValidator | None = None,
) -> FastAPI:
    """Build the local try page.

    Args:
        cache_dir: Directory holding the Stripe surface map and spec revisions.
        auth0: When set, the page exposes Auth0 SPA config and requires login.
        token_validator: Override for tests. Defaults to ``auth0.validator()``.

    Returns:
        An application that accepts one GitHub URL and returns scan findings.
    """
    app = FastAPI(title="Driftwatch try", docs_url=None, redoc_url=None, openapi_url=None)
    if token_validator is None and auth0 is not None:
        token_validator = auth0.validator()

    def require_principal(
        authorization: Annotated[str | None, Header()] = None,
    ) -> AuthenticatedPrincipal | None:
        if token_validator is None:
            return None
        token = _bearer_token(authorization)
        try:
            return token_validator.validate(token)
        except AuthenticationError as error:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            ) from error

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(_PAGE_DIR / "index.html")

    @app.get("/api/auth/config")
    def auth_config() -> dict[str, object]:
        if auth0 is None or auth0.client_id is None:
            return {"enabled": False}
        return {
            "enabled": True,
            "domain": auth0.domain,
            "clientId": auth0.client_id,
            "audience": auth0.audience,
        }

    @app.post("/api/scan")
    def scan(
        body: ScanBody,
        principal: AuthenticatedPrincipal | None = Depends(require_principal),  # noqa: B008
    ) -> dict[str, object]:
        del principal
        return _run_scan(body.url, cache_dir)

    app.mount("/assets", StaticFiles(directory=_PAGE_DIR), name="try-assets")
    return app


def serve_try(*, cache_dir: Path, host: str, port: int) -> None:
    """Serve the try page on loopback.

    Raises:
        ValueError: The host is not a loopback address.
    """
    if host not in _LOOPBACK:
        raise ValueError("try page binds to loopback only")
    uvicorn.run(
        create_try_app(cache_dir=cache_dir, auth0=optional_auth0_settings()),
        host=host,
        port=port,
        log_level="info",
    )


def _run_scan(url: str, cache_dir: Path) -> dict[str, object]:
    try:
        report = scan_github_repo(url, cache_dir=cache_dir)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except httpx2.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="GitHub did not return that repository",
        ) from exc
    return asdict(report)


def _bearer_token(authorization: str | None) -> str:
    if authorization is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token.strip()
