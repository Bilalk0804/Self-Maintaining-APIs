"""GitHub URL checks for the try page."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

from Driftwatch.Controllers.Auth import (
    Auth0Settings,
    AuthenticatedPrincipal,
    AuthenticationError,
)
from Driftwatch.Http.TryApp import create_try_app
from Driftwatch.Services.RepoTry import _download_repo, _extract_sources, parse_github_repo_url


def test_parse_github_repo_url_accepts_a_public_repository() -> None:
    assert parse_github_repo_url("https://github.com/stripe-samples/accept-a-payment/") == (
        "stripe-samples",
        "accept-a-payment",
    )
    assert parse_github_repo_url("https://github.com/acme/billing.git") == ("acme", "billing")


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/acme/billing",
        "https://github.com/acme/billing/tree/main",
        "https://user:token@github.com/acme/billing",
        "https://github.com/acme/billing?token=secret",
        "https://gitlab.com/acme/billing",
        "not a url",
    ],
)
def test_parse_github_repo_url_rejects_anything_else(url: str) -> None:
    with pytest.raises(ValueError):
        parse_github_repo_url(url)


def test_pinned_download_rejects_branch_names() -> None:
    with pytest.raises(ValueError, match="full lowercase commit SHA"):
        _download_repo("acme", "billing", Path("."), commit_sha="main")


def test_extract_sources_keeps_dependency_manifests() -> None:
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as bundle:
        _add(bundle, "repo-main/package.json", b'{"dependencies":{"stripe":"1.0.0"}}\n')
        _add(bundle, "repo-main/app/server.js", b"console.log(1)\n")
        _add(bundle, "repo-main/README.md", b"skip\n")
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _extract_sources(payload.getvalue(), root)
        assert (root / "package.json").read_text(encoding="utf-8").startswith("{")
        assert (root / "app" / "server.js").is_file()
        assert not (root / "README.md").exists()


def _add(bundle: tarfile.TarFile, name: str, content: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(content)
    bundle.addfile(info, io.BytesIO(content))


class _TokenValidator:
    def validate(self, token: str) -> AuthenticatedPrincipal:
        if token != "valid":
            raise AuthenticationError("invalid")
        return AuthenticatedPrincipal("auth0|user-1", "account-1", frozenset())


def test_try_page_exposes_auth0_spa_config(tmp_path: Path) -> None:
    settings = Auth0Settings(
        "https://tenant.auth0.com/",
        "https://api.driftwatch.example",
        "spa-client",
    )
    client = TestClient(
        create_try_app(cache_dir=tmp_path, auth0=settings, token_validator=_TokenValidator())
    )

    response = client.get("/api/auth/config")

    assert response.json() == {
        "enabled": True,
        "domain": "tenant.auth0.com",
        "clientId": "spa-client",
        "audience": "https://api.driftwatch.example",
    }


def test_try_page_scan_requires_auth0_when_configured(tmp_path: Path) -> None:
    settings = Auth0Settings(
        "https://tenant.auth0.com/",
        "https://api.driftwatch.example",
        "spa-client",
    )
    client = TestClient(
        create_try_app(cache_dir=tmp_path, auth0=settings, token_validator=_TokenValidator())
    )

    response = client.post("/api/scan", json={"url": "https://github.com/acme/billing"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
