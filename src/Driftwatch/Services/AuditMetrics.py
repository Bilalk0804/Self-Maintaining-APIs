"""Strict precision and recall calculation for independently reviewed audit labels."""

from __future__ import annotations

from collections.abc import Iterable
from math import sqrt
from typing import Any

_VERDICTS = frozenset({"true", "false", "unsure"})
_MISSED_FIELDS = frozenset({"surface_ref", "change_fingerprint", "file_path", "start_line"})


def evaluate_gold_labels(
    documents: Iterable[dict[str, Any]],
    *,
    matcher_author_id: str,
    gates: dict[str, int | float] | None = None,
) -> dict[str, Any]:
    """Calculate metrics only when all findings and missed-usage audits are reviewed."""
    author = matcher_author_id.strip().casefold()
    if not author:
        raise ValueError("matcher_author_id is required")
    true_count = false_count = unsure_count = finding_count = false_negatives = 0
    reviewer_ids: set[str] = set()
    repo_ids: set[str] = set()

    for document in documents:
        if document.get("schema_version") != 1:
            raise ValueError("label documents must use schema_version 1")
        reviewer = document.get("reviewer_id")
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ValueError("each label document requires reviewer_id")
        reviewer_key = reviewer.strip().casefold()
        if reviewer_key == author:
            raise ValueError("reviewer_id must differ from matcher_author_id")
        reviewer_ids.add(reviewer.strip())
        repo_id = document.get("repo_id")
        commit_sha = document.get("commit_sha")
        if not isinstance(repo_id, str) or not repo_id or not isinstance(commit_sha, str):
            raise ValueError("each label document requires repo_id and commit_sha")
        repo_ids.add(repo_id)

        findings = document.get("findings")
        if not isinstance(findings, list):
            raise ValueError(f"{repo_id}: findings must be a list")
        fingerprints: set[str] = set()
        for finding in findings:
            if not isinstance(finding, dict):
                raise ValueError(f"{repo_id}: finding labels must be objects")
            fingerprint = finding.get("fingerprint")
            if not isinstance(fingerprint, str) or not fingerprint or fingerprint in fingerprints:
                raise ValueError(
                    f"{repo_id}: finding fingerprints must be unique non-empty strings"
                )
            fingerprints.add(fingerprint)
            verdict = finding.get("verdict")
            if verdict not in _VERDICTS:
                raise ValueError(f"{repo_id}: every finding needs true/false/unsure label")
            if verdict == "true":
                true_count += 1
            elif verdict == "false":
                false_count += 1
            else:
                unsure_count += 1
            finding_count += 1

        if document.get("missed_usage_audit_complete") is not True:
            raise ValueError(f"{repo_id}: relevant missed usages have not been audited")
        missed = document.get("missed_usages")
        if not isinstance(missed, list):
            raise ValueError(f"{repo_id}: missed_usages must be a list")
        for usage in missed:
            if not isinstance(usage, dict) or not _MISSED_FIELDS.issubset(usage):
                raise ValueError(
                    f"{repo_id}: each missed usage needs surface_ref, change_fingerprint, "
                    "file_path, and start_line"
                )
            if not isinstance(usage["start_line"], int) or usage["start_line"] < 1:
                raise ValueError(f"{repo_id}: missed usage start_line must be a positive integer")
        false_negatives += len(missed)

    if not repo_ids:
        raise ValueError("at least one label document is required")
    precision_denominator = true_count + false_count
    recall_denominator = true_count + false_negatives
    precision = true_count / precision_denominator if precision_denominator else None
    recall = true_count / recall_denominator if recall_denominator else None
    required = {
        "minimum_public_repositories": 3,
        "minimum_labeled_findings": 20,
        "minimum_changed_surface_usages": 20,
        "minimum_precision": 0.8,
        "minimum_recall": 0.8,
    }
    if gates is not None:
        unknown = set(gates) - set(required)
        if unknown:
            raise ValueError(f"unknown evaluation gate(s): {', '.join(sorted(unknown))}")
        required.update(gates)
    if (
        required["minimum_public_repositories"] < 1
        or required["minimum_labeled_findings"] < 1
        or required["minimum_changed_surface_usages"] < 1
        or not 0 <= required["minimum_precision"] <= 1
        or not 0 <= required["minimum_recall"] <= 1
    ):
        raise ValueError("evaluation gates require positive sample minima and rates in [0, 1]")
    failures: list[str] = []
    if len(repo_ids) < required["minimum_public_repositories"]:
        failures.append("too few public repositories")
    if true_count + false_count < required["minimum_labeled_findings"]:
        failures.append("too few labeled findings")
    if true_count + false_negatives < required["minimum_changed_surface_usages"]:
        failures.append("too few independently confirmed changed-surface usages")
    if precision is None or precision < required["minimum_precision"]:
        failures.append("precision below threshold or undefined")
    if recall is None or recall < required["minimum_recall"]:
        failures.append("recall below threshold or undefined")
    complete = unsure_count == 0
    if not complete:
        failures.append("unsure findings remain")
    return {
        "repositories_reviewed": len(repo_ids),
        "reviewers": sorted(reviewer_ids),
        "findings_total": finding_count,
        "labeled_findings": true_count + false_count,
        "confirmed_changed_surface_usages": true_count + false_negatives,
        "true_positives": true_count,
        "false_positives": false_count,
        "unsure_findings": unsure_count,
        "false_negatives": false_negatives,
        "precision": round(precision, 4) if precision is not None else None,
        "precision_95_wilson": _wilson(true_count, precision_denominator),
        "recall": round(recall, 4) if recall is not None else None,
        "recall_95_wilson": _wilson(true_count, recall_denominator),
        "complete": complete,
        "gate_thresholds": required,
        "gate_failures": failures,
        "gate_passed": not failures,
    }


def _wilson(successes: int, total: int) -> list[float] | None:
    if total == 0:
        return None
    z = 1.96
    proportion = successes / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = z * sqrt(proportion * (1 - proportion) / total + z * z / (4 * total * total))
    lower = round(max(0, center - margin / denominator), 4)
    upper = round(min(1, center + margin / denominator), 4)
    return [lower, upper]
