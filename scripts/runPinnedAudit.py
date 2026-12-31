#!/usr/bin/env python3
"""Run the pinned public Stripe benchmark without executing repository code.

Prepare cached Stripe inputs with ``scripts/fetchFixtures.sh`` and derive
``.cache/surface_map.json`` before running this script.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from Driftwatch.Match.BrowserStripe import discover_browser_stripe_usage  # noqa: E402
from Driftwatch.Match.Engine import scan_repo  # noqa: E402
from Driftwatch.Services.RepoTry import (  # noqa: E402
    _download_repo,
    _stripe_changes,
    parse_github_repo_url,
)

DEFAULT_MANIFEST = ROOT / "benchmarks" / "stripe-audit.json"
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PUBLISH_ENABLED = frozenset({"1", "true", "yes"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--reviews-dir", type=Path, default=ROOT / ".cache" / "reviews")
    parser.add_argument("--runs-dir", type=Path, default=ROOT / ".cache" / "benchmark-runs")
    args = parser.parse_args(argv)

    if os.getenv("DRIFTWATCH_ENABLE_PUBLISH", "").lower() in _PUBLISH_ENABLED:
        raise ValueError("disable DRIFTWATCH_ENABLE_PUBLISH before running the audit")
    manifest_path = _within_root(args.manifest)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _validate_manifest(manifest)
    input_hashes = _verify_inputs(manifest)
    deltas, surface_map = _stripe_changes(ROOT / ".cache")
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    reviews_dir = _within_root(args.reviews_dir)
    run_dir = _within_root(args.runs_dir) / run_id
    labels_dir = run_dir / "labels"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, object]] = []
    control_failures = 0
    repository_failures = 0
    for entry in manifest["repositories"]:
        repo_id = entry["id"]
        owner, repo = parse_github_repo_url(entry["url"])
        print(f"scanning {repo_id} at {entry['commit_sha'][:12]}", flush=True)
        started = time.perf_counter()
        try:
            with TemporaryDirectory(prefix=f"driftwatch-audit-{repo_id}-") as directory:
                root = Path(directory)
                _download_repo(owner, repo, root, commit_sha=entry["commit_sha"])
                server_result = scan_repo(root, deltas, surface_map)
                browser_usages = discover_browser_stripe_usage(root)
        except (httpx2.HTTPError, OSError, ValueError, tarfile.TarError) as error:
            repository_failures += 1
            result = {
                "repo_id": repo_id,
                "url": entry["url"],
                "commit_sha": entry["commit_sha"],
                "error": f"{type(error).__name__}: {error}",
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
            results.append(result)
            print(f"  FAILED: {result['error']}", flush=True)
            continue

        payload = [_finding_payload(finding) for finding in server_result.findings]
        report_path = reviews_dir / f"audit-{repo_id}-{entry['commit_sha'][:12]}.json"
        report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        controls = [
            {
                **control,
                "detected": any(
                    finding["change_type"] == control["change_type"]
                    and finding["surface_ref"] == control["surface_ref"]
                    and finding["usage"]["file_path"] == control["file_path"]
                    for finding in payload
                ),
            }
            for control in entry.get("positive_controls", [])
        ]
        browser_controls = [
            {
                **control,
                "detected": any(
                    item.file_path == control["file_path"] and item.symbol == control["symbol"]
                    for item in browser_usages
                ),
            }
            for control in entry.get("browser_controls", [])
        ]
        failed_controls = [item for item in (*controls, *browser_controls) if not item["detected"]]
        control_failures += len(failed_controls)

        labels_path = labels_dir / f"{repo_id}.labels.json"
        labels_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "repo_id": repo_id,
                    "commit_sha": entry["commit_sha"],
                    "reviewer_id": "",
                    "findings": [
                        {"fingerprint": item["fingerprint"], "verdict": None, "note": ""}
                        for item in payload
                    ],
                    "missed_usages": [],
                    "missed_usage_audit_complete": False,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        result = {
            "repo_id": repo_id,
            "url": entry["url"],
            "commit_sha": entry["commit_sha"],
            "role": entry["role"],
            "files_considered": server_result.files_considered,
            "files_parsed": server_result.files_parsed,
            "skipped_reason": server_result.skipped_reason,
            "finding_count": len(payload),
            "finding_report": report_path.relative_to(ROOT).as_posix(),
            "finding_report_sha256": _sha256(report_path),
            "label_template": labels_path.relative_to(ROOT).as_posix(),
            "positive_controls": controls,
            "browser_control_results": browser_controls,
            "browser_usage_count": len(browser_usages),
            "browser_usages": [asdict(item) for item in browser_usages],
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        results.append(result)
        print(
            f"  findings={len(payload)} browser_usages={len(browser_usages)} "
            f"parsed={server_result.files_parsed}/{server_result.files_considered}",
            flush=True,
        )

    metadata = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "manifest": manifest_path.relative_to(ROOT).as_posix(),
        "manifest_sha256": _sha256(manifest_path),
        "inputs_sha256": input_hashes,
        "scanner": {
            "git_commit": _git("rev-parse", "HEAD"),
            "working_tree_status": _git("status", "--short"),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "dependencies": {
                name: _package_version(name)
                for name in ("tree-sitter", "tree-sitter-typescript", "httpx2")
            },
        },
        "spec_change_count": len(deltas),
        "publisher_enabled": False,
        "positive_control_failures": control_failures,
        "repository_failures": repository_failures,
        "repositories": results,
    }
    metadata_path = run_dir / "run.json"
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"metadata: {metadata_path.relative_to(ROOT)}")
    if control_failures or repository_failures:
        print(
            f"FAILED: {control_failures} positive control(s) missed; "
            f"{repository_failures} repository scan(s) failed."
        )
        return 1
    return 0


def _validate_manifest(manifest: object) -> None:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("benchmark manifest must be an object with schema_version 1")
    specs = manifest.get("specs")
    if not isinstance(specs, dict) or not isinstance(manifest.get("surface_map"), dict):
        raise ValueError("benchmark manifest must pin specs and a surface map")
    for name in ("before", "after"):
        descriptor = specs.get(name)
        if not isinstance(descriptor, dict) or not isinstance(descriptor.get("revision"), str):
            raise ValueError(f"benchmark manifest must pin the {name} spec revision")
    repos = manifest.get("repositories")
    if not isinstance(repos, list) or not repos:
        raise ValueError("benchmark manifest must include pinned repositories")
    seen: set[str] = set()
    for entry in repos:
        if not isinstance(entry, dict):
            raise ValueError("repository entries must be objects")
        repo_id, url, sha = entry.get("id"), entry.get("url"), entry.get("commit_sha")
        if not isinstance(repo_id, str) or not _ID_RE.fullmatch(repo_id) or repo_id in seen:
            raise ValueError(f"invalid or duplicate repository id: {repo_id!r}")
        if not isinstance(url, str):
            raise ValueError(f"{repo_id} is missing a GitHub URL")
        parse_github_repo_url(url)
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            raise ValueError(f"{repo_id} must pin a full lowercase commit SHA")
        seen.add(repo_id)


def _verify_inputs(manifest: dict[str, object]) -> dict[str, str]:
    specs = manifest["specs"]
    hashes = {
        f"spec_{name}": _verify_file(specs[name])
        for name in ("before", "after")
    }
    hashes["surface_map"] = _verify_file(manifest["surface_map"])
    if Path(specs["before"]["path"]).name != "spec_T0.json":
        raise ValueError("the current diff pipeline requires the before input to be spec_T0.json")
    if Path(specs["after"]["path"]).name != "spec_T2.json":
        raise ValueError("the current diff pipeline requires the after input to be spec_T2.json")
    if Path(manifest["surface_map"]["path"]).name != "surface_map.json":
        raise ValueError("the current scan pipeline requires surface_map.json")
    return hashes


def _verify_file(descriptor: object) -> str:
    if not isinstance(descriptor, dict):
        raise ValueError("benchmark input descriptors must be objects")
    path_value, expected = descriptor.get("path"), descriptor.get("sha256")
    if not isinstance(path_value, str) or not isinstance(expected, str):
        raise ValueError("benchmark inputs require path and sha256")
    path = _within_root(ROOT / path_value)
    if not path.is_file():
        raise FileNotFoundError(f"benchmark input is missing: {path}")
    actual = _sha256(path)
    if actual.lower() != expected.lower():
        raise ValueError(f"SHA-256 mismatch for {path}: expected {expected}, got {actual}")
    return actual


def _finding_payload(finding: object) -> dict[str, object]:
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


def _within_root(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_relative_to(ROOT):
        raise ValueError(f"path must remain inside the repository: {path}")
    return resolved


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(*args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


if __name__ == "__main__":
    raise SystemExit(main())
