"""Scan one public GitHub checkout for the pinned Stripe spec diff.

The download is a source archive. Nothing in the repository is executed.
"""

from __future__ import annotations

import io
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import httpx2

from Driftwatch.Mapping.Model import SurfaceMap
from Driftwatch.Match.Engine import scan_repo
from Driftwatch.Match.Scorer import Finding
from Driftwatch.Watch.Differ import Delta, diff_indexes
from Driftwatch.Watch.OpenapiIndexer import build_index, load_openapi

_MAX_ARCHIVE_BYTES = 40 * 1024 * 1024
_SOURCE_SUFFIXES = {
    ".py",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
}
_MANIFESTS = frozenset({"package.json", "requirements.txt", "pyproject.toml", "Pipfile"})
_SKIP_PARTS = frozenset({".git", "node_modules", "dist", "build", "vendor"})


@dataclass(frozen=True, slots=True)
class TryFinding:
    """One finding shown for a pasted repository."""

    change_type: str
    severity: str
    confidence: float
    location: str
    snippet: str
    detail: str


@dataclass(frozen=True, slots=True)
class TryReport:
    """Result of scanning one GitHub repository."""

    owner: str
    repo: str
    files_parsed: int
    skipped_reason: str | None
    findings: tuple[TryFinding, ...]
    finding_count: int


def parse_github_repo_url(url: str) -> tuple[str, str]:
    """Return ``(owner, repo)`` for a public GitHub repository URL.

    Raises:
        ValueError: The URL is not ``https://github.com/owner/repo``.
    """
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("paste an https://github.com/owner/repo URL")
    if parsed.username or parsed.password or parsed.query:
        raise ValueError("the URL must not carry credentials or query parameters")
    parts = [part for part in parsed.path.split("/") if part]
    if parts and parts[-1].endswith(".git"):
        parts[-1] = parts[-1][: -len(".git")]
    if len(parts) != 2 or not all(parts):
        raise ValueError("paste an https://github.com/owner/repo URL")
    return parts[0], parts[1]


def scan_github_repo(url: str, *, cache_dir: Path = Path(".cache")) -> TryReport:
    """Download a public repository and scan it against the cached Stripe diff.

    Raises:
        ValueError: The URL is not a public GitHub repository, the archive is too
            large, or the Stripe fixtures are not cached.
        httpx2.HTTPError: GitHub rejected the download.
    """
    owner, repo = parse_github_repo_url(url)
    deltas, surface_map = _stripe_changes(cache_dir)
    with TemporaryDirectory(prefix="driftwatch-try-") as directory:
        root = Path(directory)
        _download_repo(owner, repo, root)
        return _scan_root(owner, repo, root, deltas, surface_map)


def _stripe_changes(cache_dir: Path) -> tuple[list[Delta], SurfaceMap]:
    surface = cache_dir / "surface_map.json"
    before = cache_dir / "spec_T0.json"
    after = cache_dir / "spec_T2.json"
    missing = [path.name for path in (surface, before, after) if not path.is_file()]
    if missing:
        names = ", ".join(missing)
        raise ValueError(f"missing Stripe fixtures ({names}); run ./scripts/fetchFixtures.sh")
    surface_map = SurfaceMap.load(surface)
    before_idx = build_index(load_openapi(before.read_bytes()), "stripe", "t0")
    after_idx = build_index(load_openapi(after.read_bytes()), "stripe", "t2")
    deltas = [
        delta for delta in diff_indexes(before_idx, after_idx) if delta.change_type != "doc_changed"
    ]
    return deltas, surface_map


def _download_repo(
    owner: str,
    repo: str,
    root: Path,
    *,
    commit_sha: str | None = None,
) -> None:
    if commit_sha is not None and not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise ValueError("repository revision must be a full lowercase commit SHA")
    archive_ref = commit_sha or "HEAD"
    archive_url = f"https://codeload.github.com/{owner}/{repo}/tar.gz/{archive_ref}"
    client = httpx2.Client(timeout=60, trust_env=False, follow_redirects=True)
    try:
        with client.stream(
            "GET", archive_url, headers={"User-Agent": "Driftwatch/0.1"}
        ) as response:
            response.raise_for_status()
            payload = _read_bounded(response.iter_bytes(65_536))
    finally:
        client.close()
    _extract_sources(payload, root)


def _read_bounded(chunks: object) -> bytes:
    pieces: list[bytes] = []
    total = 0
    for chunk in chunks:  # type: ignore[union-attr]
        if not isinstance(chunk, bytes):
            raise ValueError("GitHub archive was not bytes")
        total += len(chunk)
        if total > _MAX_ARCHIVE_BYTES:
            raise ValueError("repository archive is larger than 40 MB")
        pieces.append(chunk)
    if not pieces:
        raise ValueError("GitHub returned an empty archive")
    return b"".join(pieces)


def _extract_sources(archive: bytes, root: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
        for member in bundle.getmembers():
            if not member.isfile() or member.issym() or member.islnk():
                continue
            relative = _safe_member(member.name)
            if relative is None or not _keep_member(relative):
                continue
            if any(part in _SKIP_PARTS for part in relative.parts):
                continue
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = bundle.extractfile(member)
            if extracted is None:
                continue
            target.write_bytes(extracted.read())


def _keep_member(relative: Path) -> bool:
    """Keep source files and the manifests the dependency prefilter reads."""
    return relative.suffix in _SOURCE_SUFFIXES or relative.name in _MANIFESTS


def _safe_member(name: str) -> Path | None:
    pure = Path(name)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    parts = pure.parts[1:] if len(pure.parts) > 1 else pure.parts
    if not parts:
        return None
    return Path(*parts)


def _scan_root(
    owner: str,
    repo: str,
    root: Path,
    deltas: list[Delta],
    surface_map: SurfaceMap,
) -> TryReport:
    result = scan_repo(root, deltas, surface_map)
    shown = tuple(_finding(item) for item in result.findings[:40])
    return TryReport(
        owner=owner,
        repo=repo,
        files_parsed=result.files_parsed,
        skipped_reason=result.skipped_reason,
        findings=shown,
        finding_count=len(result.findings),
    )


def _finding(finding: Finding) -> TryFinding:
    usage = finding.usage
    return TryFinding(
        change_type=finding.change_type,
        severity=finding.severity,
        confidence=finding.confidence,
        location=f"{usage.file_path}:{usage.start_line}",
        snippet=usage.snippet,
        detail=finding.detail,
    )
