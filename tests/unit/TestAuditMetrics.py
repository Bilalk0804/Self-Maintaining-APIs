"""Tests for independent-audit label validation and metrics."""

from __future__ import annotations

import pytest

from Driftwatch.Services.AuditMetrics import evaluate_gold_labels


def _labels() -> dict:
    return {
        "schema_version": 1,
        "repo_id": "sample",
        "commit_sha": "a" * 40,
        "reviewer_id": "reviewer-2",
        "findings": [
            {"fingerprint": "tp", "verdict": "true"},
            {"fingerprint": "fp", "verdict": "false"},
        ],
        "missed_usages": [
            {
                "surface_ref": "api:stripe/op:post_v1_charges/param:source",
                "change_fingerprint": "change-1",
                "file_path": "src/payments.ts",
                "start_line": 14,
            }
        ],
        "missed_usage_audit_complete": True,
    }


def test_precision_and_recall_include_reviewed_misses() -> None:
    result = evaluate_gold_labels([_labels()], matcher_author_id="matcher-1")

    assert result["true_positives"] == 1
    assert result["false_positives"] == 1
    assert result["false_negatives"] == 1
    assert result["precision"] == 0.5
    assert result["recall"] == 0.5
    assert result["precision_95_wilson"] is not None


def test_metrics_require_independent_review_and_complete_missed_usage_search() -> None:
    labels = _labels()
    labels["reviewer_id"] = "matcher-1"
    with pytest.raises(ValueError, match="differ"):
        evaluate_gold_labels([labels], matcher_author_id="matcher-1")

    labels["reviewer_id"] = "reviewer-2"
    labels["missed_usage_audit_complete"] = False
    with pytest.raises(ValueError, match="missed usages"):
        evaluate_gold_labels([labels], matcher_author_id="matcher-1")
