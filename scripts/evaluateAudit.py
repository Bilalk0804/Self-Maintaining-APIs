#!/usr/bin/env python3
"""Calculate audit precision and recall from independent reviewer label files."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from Driftwatch.Services.AuditMetrics import evaluate_gold_labels  # noqa: E402

DEFAULT_MANIFEST = ROOT / "benchmarks" / "stripe-audit.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels-dir", required=True, type=Path)
    parser.add_argument("--matcher-author", required=True)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args(argv)
    labels_dir = args.labels_dir.expanduser().resolve()
    if not labels_dir.is_dir():
        raise ValueError(f"labels directory does not exist: {labels_dir}")
    paths = sorted(labels_dir.glob("*.labels.json"))
    if not paths:
        raise ValueError(f"no *.labels.json files found under {labels_dir}")
    documents = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    metrics = evaluate_gold_labels(
        documents,
        matcher_author_id=args.matcher_author,
        gates=manifest.get("evaluation_gates"),
    )
    print(json.dumps(metrics, indent=2))
    if not metrics["gate_passed"]:
        print("GATE FAILED: " + "; ".join(metrics["gate_failures"]))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
