"""Tests for pinned benchmark input validation."""

from __future__ import annotations

import copy

import pytest

from scripts.runPinnedAudit import _validate_manifest


def _manifest() -> dict:
    return {
        "schema_version": 1,
        "specs": {
            "before": {"revision": "provider@abc"},
            "after": {"revision": "provider@def"},
        },
        "surface_map": {"path": ".cache/surface_map.json"},
        "evaluation_gates": {
            "minimum_public_repositories": 3,
            "minimum_labeled_findings": 20,
            "minimum_changed_surface_usages": 20,
            "minimum_precision": 0.8,
            "minimum_recall": 0.8,
        },
        "repositories": [
            {
                "id": "pinned-sample",
                "url": "https://github.com/example/sample",
                "commit_sha": "a" * 40,
                "role": "positive-control",
            }
        ],
    }


def test_manifest_requires_full_commit_pins() -> None:
    manifest = _manifest()
    _validate_manifest(manifest)

    unpinned = copy.deepcopy(manifest)
    unpinned["repositories"][0]["commit_sha"] = "HEAD"
    with pytest.raises(ValueError, match="full lowercase commit SHA"):
        _validate_manifest(unpinned)


def test_manifest_rejects_duplicate_repository_ids() -> None:
    manifest = _manifest()
    manifest["repositories"].append(copy.deepcopy(manifest["repositories"][0]))

    with pytest.raises(ValueError, match="duplicate repository id"):
        _validate_manifest(manifest)
