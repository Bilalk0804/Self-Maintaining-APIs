"""Consume ``scan_repository`` jobs enqueued by the HTTP scan controller.

Runs the matcher, persists ``repo_scan`` / ``finding`` rows when a store is configured,
gates each finding, and optionally publishes GitHub issues or draft PRs.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from Driftwatch.Fix import Codemods as codemods_mod
from Driftwatch.Fix.Splice import apply_edits, diff_stats, unified_diff
from Driftwatch.Mapping.Model import SurfaceMap
from Driftwatch.Match.Engine import ScanResult, scan_repo
from Driftwatch.Match.Scorer import Action, Finding, decide
from Driftwatch.Services.GithubPublisher import (
    GithubPublisher,
    PublishedArtifact,
    PublishRequest,
)
from Driftwatch.Services.JobQueue import JobClaim, JobQueue
from Driftwatch.Services.ScanResults import FindingDecision, StoredFinding
from Driftwatch.Watch.Differ import Delta, diff_indexes
from Driftwatch.Watch.OpenapiIndexer import build_index, load_openapi

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ALLOWED_MODES = frozenset({"off", "alert_only", "issue_with_diff", "pr_draft", "pr_ready"})


class ScanArtifactError(ValueError):
    """Provider scan artifacts are missing or invalid."""


@dataclass(frozen=True, slots=True)
class PublishOutcome:
    """One GitHub artifact produced (or reused) for a finding."""

    fingerprint: str
    kind: str
    number: int
    url: str
    created: bool


@dataclass(frozen=True, slots=True)
class ScanJobResult:
    """Summary written after a scan job finishes."""

    job_id: str
    account_id: str
    repository_id: str
    provider: str
    commit_sha: str
    trigger: str
    status: str
    skipped_reason: str | None
    files_considered: int
    files_parsed: int
    findings_count: int
    findings_path: str
    scan_id: str | None = None
    published: tuple[PublishOutcome, ...] = ()


class ArtifactLoader(Protocol):
    """Load deltas and a surface map for one provider."""

    def load(self, provider: str) -> tuple[list[Delta], SurfaceMap]:
        """Return classified changes and the matching surface map."""


class ScanStore(Protocol):
    """Persistence boundary used by the scan worker."""

    def start_scan(
        self,
        *,
        job_id: UUID | None,
        account_id: str,
        repository_id: str,
        provider: str,
        commit_sha: str,
        trigger: str,
    ) -> UUID: ...

    def finish_scan(
        self,
        scan_id: UUID,
        *,
        status: str,
        changes_considered: int,
        files_parsed: int,
        findings_count: int,
        skipped_reason: str | None,
        findings_path: str | None,
        error: str | None = None,
    ) -> None: ...

    def upsert_findings(
        self,
        scan_id: UUID,
        *,
        account_id: str,
        repository_id: str,
        decisions: list[FindingDecision],
    ) -> list[StoredFinding]: ...

    def record_publish(
        self,
        finding_id: UUID,
        *,
        repository_id: str,
        change_fingerprint: str,
        github_repository: str,
        artifact: PublishedArtifact,
    ) -> None: ...


class ArtifactPublisher(Protocol):
    """Publish gated findings to GitHub."""

    def publish(self, request: PublishRequest) -> PublishedArtifact: ...


class CacheArtifactLoader:
    """Load Stripe/PayPal fixtures from a local artifact directory (usually ``.cache``)."""

    def __init__(self, artifact_root: Path) -> None:
        self._root = artifact_root

    def load(self, provider: str) -> tuple[list[Delta], SurfaceMap]:
        """Load provider fixtures from the configured artifact root."""
        key = provider.strip().lower()
        if key == "stripe":
            return self._stripe()
        if key == "paypal":
            return self._paypal()
        raise ScanArtifactError(
            f"scan artifacts are not configured for provider {provider!r}; "
            "supported providers for the worker are stripe and paypal"
        )

    def _stripe(self) -> tuple[list[Delta], SurfaceMap]:
        surface = self._root / "surface_map.json"
        before = self._root / "spec_T0.json"
        after = self._root / "spec_T2.json"
        self._require(surface, before, after, label="Stripe")
        surface_map = SurfaceMap.load(surface)
        before_idx = build_index(load_openapi(before.read_bytes()), "stripe", "t0")
        after_idx = build_index(load_openapi(after.read_bytes()), "stripe", "t2")
        deltas = [
            delta
            for delta in diff_indexes(before_idx, after_idx)
            if delta.change_type != "doc_changed"
        ]
        return deltas, surface_map

    def _paypal(self) -> tuple[list[Delta], SurfaceMap]:
        surface = self._root / "surface_map_paypal.json"
        before = self._root / "paypal_before.json"
        after = self._root / "paypal_after.json"
        if not surface.is_file():
            fallback = self._root / "surface_map.json"
            if fallback.is_file():
                candidate = SurfaceMap.load(fallback)
                if candidate.provider == "paypal":
                    surface = fallback
        self._require(surface, before, after, label="PayPal")
        surface_map = SurfaceMap.load(surface)
        if surface_map.provider != "paypal":
            raise ScanArtifactError("PayPal surface map provider field must be 'paypal'")
        before_idx = build_index(load_openapi(before.read_bytes()), "paypal", "before")
        after_idx = build_index(load_openapi(after.read_bytes()), "paypal", "after")
        deltas = [
            delta
            for delta in diff_indexes(before_idx, after_idx)
            if delta.change_type != "doc_changed"
        ]
        return deltas, surface_map

    @staticmethod
    def _require(*paths: Path, label: str) -> None:
        missing = [path.name for path in paths if not path.is_file()]
        if missing:
            names = ", ".join(missing)
            raise ScanArtifactError(
                f"missing {label} fixtures ({names}); run ./scripts/fetchFixtures.sh "
                "or set DRIFTWATCH_ARTIFACT_ROOT"
            )


@dataclass
class _PatchPlan:
    file_path: str
    patched_content: bytes
    diff_lines: int
    diff_files: int = 1
    from_codemod: bool = True


class ScanRepositoryWorker:
    """Process durable ``scan_repository`` jobs without running work in the HTTP handler."""

    def __init__(
        self,
        queue: JobQueue,
        artifacts: ArtifactLoader,
        *,
        worker_id: str,
        workspace_root: Path | None = None,
        store: ScanStore | None = None,
        publisher: ArtifactPublisher | None = None,
    ) -> None:
        if not worker_id.strip():
            raise ValueError("worker_id must not be empty")
        self._queue = queue
        self._artifacts = artifacts
        self._worker_id = worker_id
        self._workspace_root = workspace_root.resolve() if workspace_root else None
        self._store = store
        self._publisher = publisher

    def process(self, claim: JobClaim) -> ScanJobResult:
        """Run one claimed scan job and mark the queue row succeeded or failed."""
        if claim.kind != "scan_repository":
            raise ValueError(f"unsupported scan job kind: {claim.kind}")
        try:
            result = self._execute(claim)
        except (KeyError, TypeError, ValueError, OSError, ScanArtifactError) as error:
            self._queue.fail(claim.id, str(error))
            raise
        except Exception as error:
            self._queue.fail(claim.id, "unexpected scan repository failure")
            raise RuntimeError("unexpected scan repository failure") from error
        self._queue.succeed(claim.id)
        return result

    def _execute(self, claim: JobClaim) -> ScanJobResult:
        payload = _validated_payload(claim.payload)
        workspace = self._resolve_workspace(Path(payload["repository_path"]))
        deltas, surface_map = self._artifacts.load(payload["provider"])
        if surface_map.provider != payload["provider"]:
            raise ScanArtifactError(
                f"surface map provider {surface_map.provider!r} does not match "
                f"job provider {payload['provider']!r}"
            )

        scan_id: UUID | None = None
        if self._store is not None:
            scan_id = self._store.start_scan(
                job_id=claim.id,
                account_id=payload["account_id"],
                repository_id=payload["repository_id"],
                provider=payload["provider"],
                commit_sha=payload["commit_sha"],
                trigger=payload["trigger"],
            )

        try:
            scan = scan_repo(workspace, deltas, surface_map)
            status = "skipped_no_dependency" if scan.skipped_reason else "succeeded"
            decisions = _decide_all(scan, repo_mode=payload["repo_mode"])  # type: ignore[arg-type]
            findings_path = self._write_findings(
                workspace, claim.id, payload, scan, status, decisions
            )
            stored: list[StoredFinding] = []
            if self._store is not None and scan_id is not None:
                stored = self._store.upsert_findings(
                    scan_id,
                    account_id=payload["account_id"],
                    repository_id=payload["repository_id"],
                    decisions=decisions,
                )
                self._store.finish_scan(
                    scan_id,
                    status=status,
                    changes_considered=len(deltas),
                    files_parsed=scan.files_parsed,
                    findings_count=len(scan.findings),
                    skipped_reason=scan.skipped_reason,
                    findings_path=str(findings_path),
                )
            published = self._publish(
                workspace=workspace,
                payload=payload,
                scan=scan,
                decisions=decisions,
                stored=stored,
            )
        except Exception as error:
            if self._store is not None and scan_id is not None:
                self._store.finish_scan(
                    scan_id,
                    status="failed",
                    changes_considered=0,
                    files_parsed=0,
                    findings_count=0,
                    skipped_reason=None,
                    findings_path=None,
                    error=str(error),
                )
            raise

        return ScanJobResult(
            job_id=str(claim.id),
            account_id=payload["account_id"],
            repository_id=payload["repository_id"],
            provider=payload["provider"],
            commit_sha=payload["commit_sha"],
            trigger=payload["trigger"],
            status=status,
            skipped_reason=scan.skipped_reason,
            files_considered=scan.files_considered,
            files_parsed=scan.files_parsed,
            findings_count=len(scan.findings),
            findings_path=str(findings_path),
            scan_id=str(scan_id) if scan_id else None,
            published=tuple(published),
        )

    def _publish(
        self,
        *,
        workspace: Path,
        payload: dict[str, str],
        scan: ScanResult,
        decisions: list[FindingDecision],
        stored: list[StoredFinding],
    ) -> list[PublishOutcome]:
        github_repository = payload.get("github_repository") or ""
        if self._publisher is None or not github_repository:
            return []
        by_fingerprint = {item.fingerprint: item for item in stored}
        registry = codemods_mod.default_registry()
        outcomes: list[PublishOutcome] = []
        for decision in decisions:
            finding = decision.finding
            action = decision.action
            if action in {"off", "alert_only"}:
                continue
            patch = _plan_patch(workspace, finding, registry) if finding.auto_fixable else None
            if patch is not None and action in {"pr_draft", "pr_ready", "issue_with_diff"}:
                action, reason = decide(
                    finding,
                    repo_mode=payload["repo_mode"],  # type: ignore[arg-type]
                    has_tests=scan.has_tests,
                    tests_passed=True,
                    patch_from_codemod=True,
                    diff_lines=patch.diff_lines,
                    diff_files=patch.diff_files,
                )
                decision = FindingDecision(finding, action, reason)
            request = _publish_request(
                finding=finding,
                action=action,
                reason=decision.reason,
                github_repository=github_repository,
                base_branch=payload["base_branch"],
                patch=patch,
            )
            if request is None:
                continue
            artifact = self._publisher.publish(request)
            outcomes.append(
                PublishOutcome(
                    fingerprint=finding.fingerprint,
                    kind=artifact.kind,
                    number=artifact.number,
                    url=artifact.url,
                    created=artifact.created,
                )
            )
            stored_row = by_fingerprint.get(finding.fingerprint)
            if self._store is not None and stored_row is not None:
                self._store.record_publish(
                    stored_row.id,
                    repository_id=payload["repository_id"],
                    change_fingerprint=finding.change_fingerprint,
                    github_repository=github_repository,
                    artifact=artifact,
                )
        return outcomes

    def _resolve_workspace(self, workspace: Path) -> Path:
        resolved = workspace.expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"repository workspace does not exist: {resolved}")
        if self._workspace_root is not None:
            try:
                resolved.relative_to(self._workspace_root)
            except ValueError as error:
                raise ValueError("repository workspace escapes workspace root") from error
        return resolved

    def _write_findings(
        self,
        workspace: Path,
        job_id: UUID,
        payload: dict[str, str],
        scan: ScanResult,
        status: str,
        decisions: list[FindingDecision],
    ) -> Path:
        out_dir = workspace / ".driftwatch"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"scan-{job_id}.json"
        body = {
            "job_id": str(job_id),
            "account_id": payload["account_id"],
            "repository_id": payload["repository_id"],
            "provider": payload["provider"],
            "commit_sha": payload["commit_sha"],
            "trigger": payload["trigger"],
            "github_repository": payload.get("github_repository") or None,
            "repo_mode": payload["repo_mode"],
            "status": status,
            "skipped_reason": scan.skipped_reason,
            "files_considered": scan.files_considered,
            "files_parsed": scan.files_parsed,
            "findings_count": len(scan.findings),
            "findings": [
                {
                    **_finding_to_json(item.finding),
                    "decided_action": item.action,
                    "decision_reason": item.reason,
                }
                for item in decisions
            ],
        }
        out_path.write_text(json.dumps(body, indent=2), encoding="utf-8")
        return out_path


def build_github_publisher(token: str | None) -> GithubPublisher | None:
    """Return a live publisher when a token is configured."""
    if token is None or not token.strip():
        return None
    return GithubPublisher(token.strip())


def _decide_all(scan: ScanResult, *, repo_mode: Action) -> list[FindingDecision]:
    decisions: list[FindingDecision] = []
    for finding in scan.findings:
        action, reason = decide(
            finding,
            repo_mode=repo_mode,
            has_tests=scan.has_tests,
            tests_passed=True,
            patch_from_codemod=False,
        )
        decisions.append(FindingDecision(finding, action, reason))
    return decisions


def _plan_patch(
    workspace: Path,
    finding: Finding,
    registry: list[codemods_mod.Codemod],
) -> _PatchPlan | None:
    relative = finding.usage.file_path
    candidate = workspace / relative
    if candidate.is_symlink():
        return None
    path = candidate.resolve()
    if not path.is_relative_to(workspace.resolve()) or not path.is_file():
        return None
    original = path.read_bytes()
    try:
        name, edits = codemods_mod.plan_edits(finding, original, registry)
    except (ValueError, KeyError, TypeError):
        return None
    if not name or not edits:
        return None
    try:
        patched = apply_edits(original, edits)
    except (ValueError, IndexError):
        return None
    file_diff = unified_diff(original, patched, relative)
    added, removed = diff_stats(file_diff)
    return _PatchPlan(
        file_path=relative,
        patched_content=patched,
        diff_lines=added + removed,
        diff_files=1,
        from_codemod=True,
    )


def _publish_request(
    *,
    finding: Finding,
    action: Action,
    reason: str,
    github_repository: str,
    base_branch: str,
    patch: _PatchPlan | None,
) -> PublishRequest | None:
    title = f"Radius: {finding.change_type} on {finding.surface_ref}"
    body = (
        f"**Change:** `{finding.change_type}` (`{finding.severity}`)\n"
        f"**Surface:** `{finding.surface_ref}`\n"
        f"**Location:** `{finding.usage.file_path}:{finding.usage.start_line}`\n"
        f"**Confidence:** {finding.confidence:.3f}\n"
        f"**Decision:** `{action}` — {reason}\n\n"
        f"```\n{finding.usage.snippet}\n```\n"
    )
    if action in {"pr_draft", "pr_ready"} and patch is not None:
        return PublishRequest(
            repository=github_repository,
            change_fingerprint=finding.change_fingerprint,
            kind="pull_request",
            title=title,
            body=body,
            base_branch=base_branch,
            file_path=patch.file_path,
            patched_content=patch.patched_content,
        )
    if action in {"issue_with_diff", "pr_draft", "pr_ready"}:
        return PublishRequest(
            repository=github_repository,
            change_fingerprint=finding.change_fingerprint,
            kind="issue",
            title=title,
            body=body,
            base_branch=base_branch,
        )
    return None


def _validated_payload(payload: dict[str, Any]) -> dict[str, str]:
    required = (
        "account_id",
        "repository_id",
        "provider",
        "repository_path",
        "commit_sha",
        "trigger",
    )
    missing = [key for key in required if key not in payload or payload[key] in (None, "")]
    if missing:
        raise ValueError(f"scan_repository payload missing fields: {', '.join(missing)}")
    normalized = {key: str(payload[key]).strip() for key in required}
    repo_mode = str(payload.get("repo_mode") or "issue_with_diff").strip()
    if repo_mode not in _ALLOWED_MODES:
        raise ValueError(f"unsupported repo_mode {repo_mode!r}")
    normalized["repo_mode"] = repo_mode
    base_branch = str(payload.get("base_branch") or "main").strip() or "main"
    normalized["base_branch"] = base_branch
    github_repository = str(payload.get("github_repository") or "").strip()
    if github_repository:
        if not _REPO_SLUG_RE.fullmatch(github_repository) or ".." in github_repository:
            raise ValueError(f"invalid github_repository: {github_repository!r}")
        normalized["github_repository"] = github_repository
    else:
        normalized["github_repository"] = ""
    return normalized


def _finding_to_json(finding: Finding) -> dict[str, Any]:
    return {
        "fingerprint": finding.fingerprint,
        "change_type": finding.change_type,
        "severity": finding.severity,
        "surface_ref": finding.surface_ref,
        "renamed_to": finding.renamed_to,
        "confidence": finding.confidence,
        "score_factors": finding.score_factors,
        "detail": finding.detail,
        "change_fingerprint": finding.change_fingerprint,
        "auto_fixable": finding.auto_fixable,
        "usage": asdict(finding.usage),
    }
