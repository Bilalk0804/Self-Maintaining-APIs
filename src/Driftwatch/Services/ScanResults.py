"""Persist scan runs, findings, and published GitHub artifacts."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

import orjson

from Driftwatch.Match.Scorer import Action, Finding
from Driftwatch.Services.GithubPublisher import PublishedArtifact


class ScanResultsConnection(Protocol):
    """Minimal SQL connection used by scan result persistence."""

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> Any:
        """Execute a parameterized statement."""

    def commit(self) -> None:
        """Commit the current transaction."""


@dataclass(frozen=True, slots=True)
class FindingDecision:
    """One scored finding plus the trust-ladder decision for this scan."""

    finding: Finding
    action: Action
    reason: str


@dataclass(frozen=True, slots=True)
class StoredFinding:
    """Database identity for one upserted finding."""

    id: UUID
    fingerprint: str
    action: Action
    reason: str
    finding: Finding


class ScanResultRepository:
    """Write ``repo_scan``, ``finding``, and ``published_artifact`` rows."""

    def __init__(self, connection: ScanResultsConnection) -> None:
        self._connection = connection

    def start_scan(
        self,
        *,
        job_id: UUID | None,
        account_id: str,
        repository_id: str,
        provider: str,
        commit_sha: str,
        trigger: str,
    ) -> UUID:
        """Insert a running scan row and return its id."""
        row = self._connection.execute(
            """
                INSERT INTO repo_scan (
                    job_id, account_id, repository_id, provider, commit_sha,
                    trigger, status, started_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'running', now())
                RETURNING id
            """,
            (job_id, account_id, repository_id, provider, commit_sha, trigger),
        ).fetchone()
        self._connection.commit()
        return row[0]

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
    ) -> None:
        """Mark a scan finished with summary counters."""
        self._connection.execute(
            """
                UPDATE repo_scan
                SET status = %s,
                    changes_considered = %s,
                    files_parsed = %s,
                    findings_count = %s,
                    skipped_reason = %s,
                    findings_path = %s,
                    error = %s,
                    finished_at = now()
                WHERE id = %s
            """,
            (
                status,
                changes_considered,
                files_parsed,
                findings_count,
                skipped_reason,
                findings_path,
                error[:2000] if error else None,
                scan_id,
            ),
        )
        self._connection.commit()

    def upsert_findings(
        self,
        scan_id: UUID,
        *,
        account_id: str,
        repository_id: str,
        decisions: list[FindingDecision],
    ) -> list[StoredFinding]:
        """Insert or refresh findings for this scan; return stored identities."""
        stored: list[StoredFinding] = []
        for decision in decisions:
            finding = decision.finding
            usage = finding.usage
            snippet = usage.snippet
            anchor = hashlib.sha256(
                re.sub(r"\s+", " ", snippet).strip().encode("utf-8")
            ).hexdigest()[:16]
            row = self._connection.execute(
                """
                    INSERT INTO finding (
                        scan_id, account_id, repository_id, change_fingerprint,
                        file_path, start_line, end_line, start_byte, end_byte,
                        match_kind, symbol_ref, snippet, anchor_hash,
                        change_type, severity, surface_ref, detail, renamed_to,
                        confidence, score_factors, decided_action, decision_reason,
                        fingerprint, first_seen_at, last_seen_at
                    )
                    VALUES (
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s::jsonb, %s, %s,
                        %s, now(), now()
                    )
                    ON CONFLICT (fingerprint) DO UPDATE SET
                        scan_id = EXCLUDED.scan_id,
                        confidence = EXCLUDED.confidence,
                        score_factors = EXCLUDED.score_factors,
                        decided_action = EXCLUDED.decided_action,
                        decision_reason = EXCLUDED.decision_reason,
                        snippet = EXCLUDED.snippet,
                        last_seen_at = now(),
                        status = CASE
                            WHEN finding.status IN ('dismissed', 'false_positive')
                            THEN finding.status
                            ELSE 'open'
                        END
                    RETURNING id
                """,
                (
                    scan_id,
                    account_id,
                    repository_id,
                    finding.change_fingerprint,
                    usage.file_path,
                    usage.start_line,
                    usage.end_line,
                    usage.start_byte,
                    usage.end_byte,
                    usage.match_kind,
                    usage.symbol_ref,
                    snippet,
                    anchor,
                    finding.change_type,
                    finding.severity,
                    finding.surface_ref,
                    finding.detail,
                    finding.renamed_to,
                    finding.confidence,
                    orjson.dumps(finding.score_factors).decode(),
                    decision.action,
                    decision.reason,
                    finding.fingerprint,
                ),
            ).fetchone()
            stored.append(
                StoredFinding(
                    id=row[0],
                    fingerprint=finding.fingerprint,
                    action=decision.action,
                    reason=decision.reason,
                    finding=finding,
                )
            )
        self._connection.commit()
        return stored

    def record_publish(
        self,
        finding_id: UUID,
        *,
        repository_id: str,
        change_fingerprint: str,
        github_repository: str,
        artifact: PublishedArtifact,
    ) -> None:
        """Upsert the GitHub issue or PR created for a finding."""
        state = "draft" if artifact.kind == "pull_request" else "open"
        branch = (
            f"driftwatch/{change_fingerprint[:16]}"
            if artifact.kind == "pull_request"
            else None
        )
        self._connection.execute(
            """
                INSERT INTO published_artifact (
                    finding_id, repository_id, change_fingerprint, github_repository,
                    kind, external_number, external_url, branch_name, state, is_draft,
                    created_at, updated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    now(), now()
                )
                ON CONFLICT (repository_id, change_fingerprint, kind) DO UPDATE SET
                    finding_id = EXCLUDED.finding_id,
                    external_number = EXCLUDED.external_number,
                    external_url = EXCLUDED.external_url,
                    branch_name = EXCLUDED.branch_name,
                    state = EXCLUDED.state,
                    is_draft = EXCLUDED.is_draft,
                    updated_at = now()
            """,
            (
                finding_id,
                repository_id,
                change_fingerprint,
                github_repository,
                artifact.kind,
                artifact.number,
                artifact.url,
                branch,
                state,
                artifact.kind == "pull_request",
            ),
        )
        self._connection.commit()
