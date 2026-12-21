#!/usr/bin/env python3
"""Scan public JS/TS Stripe sample repos and write finding lists for the review desk.

Output is a JSON *list* of findings per repo under ``.cache/reviews/`` so
``driftwatch review`` can label true/false/unsure before any GitHub publish is enabled.

Usage (from repo root)::

    uv run python scripts/scanAuditRepos.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from Driftwatch.Match.Engine import scan_repo  # noqa: E402
from Driftwatch.Services.RepoTry import (  # noqa: E402
    _download_repo,
    _stripe_changes,
    parse_github_repo_url,
)
from tempfile import TemporaryDirectory  # noqa: E402

# Public Stripe-oriented JS/TS checkouts used for the precision audit.
REPOS = (
    "https://github.com/stripe-samples/accept-a-payment",
    "https://github.com/stripe-samples/checkout-one-time-payments",
    "https://github.com/stripe-samples/subscription-use-cases",
    "https://github.com/vercel/nextjs-subscription-payments",
    "https://github.com/stripe-samples/checkout-single-subscription",
)


def main() -> int:
    cache = ROOT / ".cache"
    out_dir = cache / "reviews"
    out_dir.mkdir(parents=True, exist_ok=True)
    deltas, surface_map = _stripe_changes(cache)
    summary: list[tuple[str, int, str | None]] = []

    for url in REPOS:
        owner, repo = parse_github_repo_url(url)
        slug = f"{owner}--{repo}"
        print(f"scanning {owner}/{repo} …", flush=True)
        try:
            with TemporaryDirectory(prefix=f"driftwatch-audit-{slug}-") as directory:
                root = Path(directory)
                _download_repo(owner, repo, root)
                result = scan_repo(root, deltas, surface_map)
        except Exception as error:  # noqa: BLE001 — audit script must continue
            print(f"  FAILED: {error}", flush=True)
            summary.append((f"{owner}/{repo}", -1, str(error)))
            continue

        payload = [
            {
                "fingerprint": f.fingerprint,
                "change_type": f.change_type,
                "severity": f.severity,
                "surface_ref": f.surface_ref,
                "renamed_to": f.renamed_to,
                "confidence": f.confidence,
                "score_factors": f.score_factors,
                "detail": f.detail,
                "change_fingerprint": f.change_fingerprint,
                "auto_fixable": f.auto_fixable,
                "usage": asdict(f.usage),
            }
            for f in result.findings
        ]
        out_path = out_dir / f"audit-{slug}.json"
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        reason = result.skipped_reason
        print(
            f"  wrote {out_path.name}: {len(payload)} finding(s)"
            + (f" (skipped: {reason})" if reason else ""),
            flush=True,
        )
        summary.append((f"{owner}/{repo}", len(payload), reason))

    print("\n=== audit scan summary ===")
    for name, count, reason in summary:
        if count < 0:
            print(f"  {name}: ERROR {reason}")
        elif reason:
            print(f"  {name}: skipped ({reason})")
        else:
            print(f"  {name}: {count} finding(s)")
    print(
        "\nNext: uv run driftwatch review --root .cache/reviews\n"
        "Label true/false/unsure. Do not enable DRIFTWATCH_ENABLE_PUBLISH until precision ≥ ~0.8."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
