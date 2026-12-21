"""Command-line entry points for the Driftwatch spike pipeline."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

import psycopg
import typer
from rich.console import Console
from rich.table import Table

from Driftwatch.Fix import Codemods as codemods_mod
from Driftwatch.Fix.Splice import apply_edits, diff_stats, unified_diff, verify_patch
from Driftwatch.Http.ReviewApp import serve_review
from Driftwatch.Http.TryApp import serve_try
from Driftwatch.Mapping.Model import SurfaceMap
from Driftwatch.Match.Scorer import decide
from Driftwatch.Services.EdgeProbe import run_edge_probe
from Driftwatch.Services.PayPalCheckout import (
    PayPalCheckout,
    PayPalCheckoutConfig,
    PayPalCheckoutError,
)
from Driftwatch.Services.PayPalDemo import run_paypal_demo
from Driftwatch.Services.PayPalShowcase import PayPalShowcaseReport, run_paypal_showcase
from Driftwatch.Services.Pipeline import PipelineService
from Driftwatch.Surfaces import SurfaceDescriptor
from Driftwatch.Views.Console import ConsoleView
from Driftwatch.Watch.Differ import Delta
from Driftwatch.Watch.OpenapiIndexer import build_index, load_openapi

app = typer.Typer(
    add_completion=False,
    help="Detect upstream API drift and patch the code it breaks.",
)
console = Console()
service = PipelineService()
view = ConsoleView(console)


@app.command("paypal-checkout")
def paypal_checkout(
    capture: str | None = typer.Option(
        None,
        "--capture",
        help="Capture this approved sandbox order id.",
    ),
    client_id: str | None = typer.Option(
        None,
        "--client-id",
        envvar="PAYPAL_SANDBOX_CLIENT_ID",
        help="PayPal sandbox REST app client id.",
    ),
    client_secret: str | None = typer.Option(
        None,
        "--client-secret",
        envvar="PAYPAL_SANDBOX_CLIENT_SECRET",
        help="PayPal sandbox REST app secret.",
    ),
) -> None:
    """Sell the Radius workspace plan in the PayPal sandbox."""
    if not client_id or not client_secret:
        raise typer.BadParameter("set PAYPAL_SANDBOX_CLIENT_ID and PAYPAL_SANDBOX_CLIENT_SECRET")
    checkout_client = PayPalCheckout(PayPalCheckoutConfig(client_id, client_secret))
    try:
        try:
            if capture:
                payment = checkout_client.capture(capture)
                console.print(
                    f"captured [bold]{payment.capture_id}[/] "
                    f"({payment.status}) {payment.amount} {payment.currency}"
                )
                return
            order = checkout_client.create_order()
        except (PayPalCheckoutError, ValueError) as error:
            console.print(f"[red]{error}[/]")
            if "invalid_client" in str(error):
                console.print(
                    "Use the Client ID and Secret from a REST app on "
                    "developer.paypal.com, under Apps & Credentials, with Sandbox selected."
                )
            raise typer.Exit(1) from None
    finally:
        checkout_client.close()
    console.print(f"plan [bold]{order.plan}[/] {order.amount} {order.currency}")
    console.print(f"order [bold]{order.order_id}[/]")
    console.print(f"approve: {order.approve_url}")
    console.print("After the sandbox buyer approves, capture with --capture ORDER_ID.")


@app.command("paypal-showcase")
def paypal_showcase(
    cache_dir: Path = typer.Option(
        Path(".cache"),
        "--cache-dir",
        help="Directory holding PayPal OpenAPI revisions and SDK source.",
    ),
    repo: Path = typer.Option(
        Path("tests/fixtures/paypalRepo"),
        "--repo",
        help="Merchant repository to scan for PayPal API drift.",
    ),
    reviews_dir: Path = typer.Option(
        Path(".cache/reviews"),
        "--reviews-dir",
        help="Review desk directory where findings JSON will be written.",
    ),
) -> None:
    """Run the zero-database PayPal AI Hackathon showcase (SDK + Diff + AI + Scan + Sandbox)."""
    try:
        report = run_paypal_showcase(
            cache_dir=cache_dir,
            repo_path=repo,
            reviews_dir=reviews_dir,
        )
    except FileNotFoundError as error:
        console.print(f"[red]{error}[/]")
        raise typer.Exit(1) from None
    _render_paypal_showcase(report)


@app.command("edge-probe")
def edge_probe(
    rounds: int = typer.Option(
        0,
        "--rounds",
        min=0,
        max=5,
        help="Extra rounds of NVIDIA-proposed snippets. Requires NVIDIA_API_KEY.",
    ),
) -> None:
    """Run the JavaScript and TypeScript edge corpus, then optional model rounds."""
    report = run_edge_probe(rounds=rounds)
    table = Table(title="Edge probe")
    table.add_column("origin")
    table.add_column("case")
    table.add_column("expect")
    table.add_column("renames", justify="right")
    table.add_column("result")
    for item in report.results:
        table.add_row(
            item.origin,
            item.name,
            "hit" if item.expect_rename else "miss",
            str(item.rename_count),
            "pass" if item.passed else "FAIL",
        )
    console.print(table)
    if report.model_error:
        console.print(f"[yellow]{report.model_error}[/]")
    failed = len(report.failed)
    console.print(f"{len(report.results) - failed} passed, {failed} failed")
    if failed:
        raise typer.Exit(1)


def _render_paypal_showcase(report: PayPalShowcaseReport) -> None:
    console.print(
        f"[bold]1. PayPal Python Server SDK Surface Map[/]: "
        f"{report.sdk_operations} operations ({report.sdk_bindings} symbol bindings)"
    )
    console.print(
        f"[bold]2. PayPal Orders v2 OpenAPI Diff[/]: "
        f"{report.spec_surfaces_before:,} -> {report.spec_surfaces_after:,} surfaces; "
        f"{report.total_deltas} total changes ({report.operation_deltas} operation-level)"
    )

    ai_table = Table(title=f"3. Evidence-Grounded AI Classifications ({report.ai_mode})")
    ai_table.add_column("severity")
    ai_table.add_column("type")
    ai_table.add_column("title", overflow="fold")
    ai_table.add_column("grounded quote", overflow="fold")
    ai_table.add_column("recipe")
    for item in report.classifications:
        ai_table.add_row(
            item.severity,
            item.change_type,
            item.title,
            item.cited_quote[:60],
            item.recipe_kind,
        )
    console.print(ai_table)

    scan_table = Table(title="4. PayPal Merchant Repository Findings")
    scan_table.add_column("conf", justify="right")
    scan_table.add_column("severity")
    scan_table.add_column("type")
    scan_table.add_column("location", overflow="fold")
    scan_table.add_column("snippet", overflow="fold")
    for finding in report.findings:
        scan_table.add_row(
            f"{finding.confidence:.3f}",
            finding.severity,
            finding.change_type,
            f"{finding.usage.file_path}:{finding.usage.start_line}",
            finding.usage.snippet[:70],
        )
    console.print(scan_table)
    console.print(
        f"findings written to [bold]{report.reviews_written_to}[/] for `driftwatch review`"
    )

    sb = report.sandbox_checkout
    console.print(
        f"[bold]5. PayPal Sandbox B2B Billing[/] ({sb.mode}): "
        f"{sb.plan} {sb.amount} {sb.currency} via {sb.endpoint}"
    )
    if sb.order_id and sb.approve_url:
        console.print(f"   order [bold]{sb.order_id}[/] -> approve: {sb.approve_url}")
    console.print(f"   {sb.note}")


@app.command("paypal-demo")
def paypal_demo(
    database_url: str | None = typer.Option(
        None,
        "--database-url",
        envvar="DRIFTWATCH_DATABASE_URL",
        help="PostgreSQL connection string.",
    ),
    force_refresh: bool = typer.Option(
        False,
        "--force-refresh",
        help="Clear PayPal watermarks and fetch fresh repository archives.",
    ),
) -> None:
    """Run the PayPal demo (uses PostgreSQL when configured, otherwise runs standalone showcase)."""
    configured_url = database_url or os.getenv("DRIFTWATCH_TEST_DATABASE_URL")
    if not configured_url:
        report = run_paypal_showcase()
        _render_paypal_showcase(report)
        return
    with psycopg.connect(configured_url) as connection:
        results = run_paypal_demo(connection, force_refresh=force_refresh)
    table = Table(title="PayPal pipeline demo")
    table.add_column("source")
    table.add_column("status")
    table.add_column("indexed operations", justify="right")
    table.add_column("detected changes", justify="right")
    for result in results:
        table.add_row(
            result.kind,
            result.status,
            str(result.indexed_entries),
            "baseline" if result.change_count is None else str(result.change_count),
        )
    console.print(table)


@app.command("derive-map")
def derive_map(
    sdk_root: Path = typer.Option(..., help="Checkout of the provider SDK."),
    provider: str = typer.Option("stripe"),
    out: Path = typer.Option(Path("surface_map.json")),
    spec: Path | None = typer.Option(None, help="Optional spec to cross-validate against."),
) -> None:
    """Derive a Surface Map from generated SDK source."""
    result = service.derive_map(sdk_root, provider=provider)
    smap = result.value
    smap.save(out)
    view.show_map_summary(smap, provider, result.elapsed_seconds)

    if spec is not None:
        index = build_index(load_openapi(spec.read_bytes()), provider, "validation")
        spec_ops = {r for r in index.entries if "/op:" in r and "/param:" not in r}
        map_ops = {e.surface_ref for e in smap.entries}
        hit = map_ops & spec_ops
        console.print(
            f"cross-validation: [bold]{100 * len(hit) / max(len(map_ops), 1):.1f}%[/] of derived "
            f"operations exist in the spec; "
            f"[bold]{100 * len(hit) / max(len(spec_ops), 1):.1f}%[/] of spec operations covered"
        )
    console.print(f"written to [bold]{out}[/]")


@app.command("diff-spec")
def diff_spec(
    before: Path = typer.Option(..., help="Earlier OpenAPI document."),
    after: Path = typer.Option(..., help="Later OpenAPI document."),
    provider: str = typer.Option("stripe"),
    out: Path = typer.Option(Path("deltas.json")),
    include_additive: bool = typer.Option(False, help="Keep purely additive changes."),
) -> None:
    """Diff two revisions of an OpenAPI document into classified changes."""
    result = service.diff_specs(
        before,
        after,
        provider=provider,
        include_additive=include_additive,
    )
    index_before, index_after, deltas = result.value
    console.print(
        f"indexed {len(index_before):,} -> {len(index_after):,} surfaces "
        f"in {result.elapsed_seconds:.2f}s; {len(deltas)} changes"
    )
    view.show_deltas(deltas, provider)

    out.write_text(json.dumps([_delta_to_json(d) for d in deltas], indent=1), encoding="utf-8")
    console.print(f"written to [bold]{out}[/]")


@app.command("scan")
def scan(
    repo: Path = typer.Option(..., help="Repository to scan."),
    changes: Path = typer.Option(..., help="Changes produced by diff-spec."),
    surface_map: Path = typer.Option(..., help="Surface Map produced by derive-map."),
    mode: str = typer.Option("pr_ready", help="Repository action ceiling."),
    out: Path = typer.Option(Path("findings.json")),
) -> None:
    """Scan a repository for code affected by a set of changes."""
    smap = SurfaceMap.load(surface_map)
    deltas = [_delta_from_json(d) for d in json.loads(changes.read_text(encoding="utf-8"))]
    scan_result = service.scan(repo, deltas, smap)
    result = scan_result.value

    if result.skipped_reason:
        console.print(f"[yellow]skipped:[/] {result.skipped_reason}")
        return

    console.print(
        f"parsed {result.files_parsed}/{result.files_considered} candidate files in "
        f"{scan_result.elapsed_seconds:.2f}s; test runner: {result.test_runner or 'none'}"
    )
    table = Table(title=f"Findings in {repo}")
    table.add_column("conf", justify="right")
    table.add_column("action")
    table.add_column("type")
    table.add_column("location", overflow="fold")
    table.add_column("match")
    for finding in result.findings:
        action, _why = decide(
            finding,
            repo_mode=mode,  # type: ignore[arg-type]
            has_tests=result.has_tests,
            tests_passed=True,
            patch_from_codemod=finding.auto_fixable,
            diff_lines=2,
            diff_files=1,
        )
        table.add_row(
            f"{finding.confidence:.3f}",
            action,
            finding.change_type,
            f"{finding.usage.file_path}:{finding.usage.start_line}",
            finding.usage.match_kind,
        )
    console.print(table)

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
            "usage": asdict(f.usage),
        }
        for f in result.findings
    ]
    out.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    console.print(f"written to [bold]{out}[/] ({len(payload)} findings)")


@app.command("try-repo")
def try_repo(
    host: str = typer.Option("127.0.0.1", help="Loopback address to bind."),
    port: int = typer.Option(8766, min=1, max=65535),
    cache_dir: Path = typer.Option(Path(".cache"), help="Stripe surface map and spec revisions."),
) -> None:
    """Open a page that scans one pasted GitHub URL for Stripe drift."""
    try:
        serve_try(cache_dir=cache_dir, host=host, port=port)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("review")
def review(
    root: Path = typer.Option(
        Path(".cache/reviews"),
        help="Directory of one findings JSON per repository.",
    ),
    host: str = typer.Option("127.0.0.1", help="Loopback address to bind."),
    port: int = typer.Option(8765, min=1, max=65535),
    database_url: str | None = typer.Option(
        None,
        "--database-url",
        envvar="DRIFTWATCH_DATABASE_URL",
        help="Postgres URL. When set, the page searches provider sources on their schedule.",
    ),
) -> None:
    """Open the desk and search provider sources without further input."""
    try:
        serve_review(root, host=host, port=port, database_url=database_url)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("publish-findings")
def publish_findings(
    findings: Path = typer.Option(..., help="Findings JSON from scan or scan worker."),
    repository: str = typer.Option(..., help="GitHub slug owner/repo."),
    token: str = typer.Option(
        ...,
        envvar="DRIFTWATCH_GITHUB_TOKEN",
        help="GitHub token with issues/contents/pull-requests scope.",
    ),
    base_branch: str = typer.Option("main", help="Base branch for draft PRs."),
    repo_mode: str = typer.Option("issue_with_diff", help="Trust-ladder ceiling."),
) -> None:
    """Publish gated findings as GitHub issues (or draft PRs when a patch is present)."""
    from Driftwatch.Match.Resolver import Usage
    from Driftwatch.Match.Scorer import Finding
    from Driftwatch.Services.GithubPublisher import GithubPublisher
    from Driftwatch.Services.ScanWorker import _publish_request

    raw = json.loads(findings.read_text(encoding="utf-8"))
    items = raw["findings"] if isinstance(raw, dict) and "findings" in raw else raw
    publisher = GithubPublisher(token)
    try:
        published = 0
        for item in items:
            finding = Finding(
                change_fingerprint=item["change_fingerprint"],
                change_type=item["change_type"],
                severity=item["severity"],
                surface_ref=item["surface_ref"],
                usage=Usage(**item["usage"]),
                confidence=item["confidence"],
                score_factors=item.get("score_factors") or {},
                renamed_to=item.get("renamed_to"),
                detail=item.get("detail", ""),
            )
            action = item.get("decided_action")
            reason = item.get("decision_reason") or "cli publish"
            if action is None:
                action, reason = decide(finding, repo_mode=repo_mode)  # type: ignore[arg-type]
            request = _publish_request(
                finding=finding,
                action=action,
                reason=reason,
                github_repository=repository,
                base_branch=base_branch,
                patch=None,
            )
            if request is None:
                continue
            artifact = publisher.publish(request)
            published += 1
            console.print(
                f"[green]{artifact.kind}[/] #{artifact.number} "
                f"({'created' if artifact.created else 'existing'}) {artifact.url}"
            )
        if published == 0:
            console.print("[yellow]no findings met the publish threshold[/]")
    finally:
        publisher.close()


@app.command("fix")
def fix(
    repo: Path = typer.Option(..., help="Repository the findings came from."),
    findings: Path = typer.Option(..., help="Findings produced by scan."),
    out: Path = typer.Option(Path("patch.diff")),
    replacement: list[str] = typer.Option([], help="Literal swap as old=new, repeatable."),
) -> None:
    """Generate a byte-splice patch for every auto-fixable finding."""
    from Driftwatch.Match.Resolver import Usage
    from Driftwatch.Match.Scorer import Finding

    replacements = dict(r.split("=", 1) for r in replacement if "=" in r)
    registry = codemods_mod.default_registry(replacements)

    raw = json.loads(findings.read_text(encoding="utf-8"))
    edits_by_file: dict[str, list] = {}
    applied: list[tuple[str, str, str]] = []

    repo_root = repo.resolve()
    for item in raw:
        finding = Finding(
            change_fingerprint=item["change_fingerprint"],
            change_type=item["change_type"],
            severity=item["severity"],
            surface_ref=item["surface_ref"],
            usage=Usage(**item["usage"]),
            confidence=item["confidence"],
            renamed_to=item.get("renamed_to"),
            detail=item.get("detail", ""),
        )
        candidate = repo / finding.usage.file_path
        if candidate.is_symlink():
            continue
        path = candidate.resolve()
        if not path.is_relative_to(repo_root) or not path.is_file():
            continue
        name, edits = codemods_mod.plan_edits(finding, path.read_bytes(), registry)
        if not edits:
            continue
        edits_by_file.setdefault(finding.usage.file_path, []).extend(edits)
        applied.append((finding.usage.file_path, name, edits[0].rationale))

    if not applied:
        console.print("[yellow]no codemod applied to any finding[/]")
        return

    diff_text = ""
    total_added = total_removed = 0
    for rel, edits in sorted(edits_by_file.items()):
        original = (repo / rel).read_bytes()
        patched = apply_edits(original, edits)
        verify_patch(patched, len(edits), codemods_mod.language_for_path(rel))
        file_diff = unified_diff(original, patched, rel)
        added, removed = diff_stats(file_diff)
        total_added += added
        total_removed += removed
        diff_text += file_diff

    table = Table(title="Applied codemods")
    table.add_column("file")
    table.add_column("codemod")
    table.add_column("rationale", overflow="fold")
    for rel, name, rationale in applied:
        table.add_row(rel, name, rationale)
    console.print(table)
    console.print(
        f"{len(edits_by_file)} file(s), [green]+{total_added}[/] / [red]-{total_removed}[/] lines; "
        "patched sources reparse cleanly"
    )
    out.write_text(diff_text, encoding="utf-8")
    console.print(f"written to [bold]{out}[/]")


def _delta_to_json(delta: Delta) -> dict:
    """Serialise a delta, including its computed fingerprint and probes."""
    return {
        "surface_ref": delta.surface_ref,
        "change_type": delta.change_type,
        "severity": delta.severity,
        "op": delta.op,
        "before": asdict(delta.before) if delta.before else None,
        "after": asdict(delta.after) if delta.after else None,
        "changed_attrs": list(delta.changed_attrs),
        "renamed_to": delta.renamed_to,
        "detail": delta.detail,
        "fingerprint": delta.fingerprint,
        "code_probes": delta.code_probes(),
    }


def _delta_from_json(raw: dict) -> Delta:
    """Rebuild a delta from its serialised form."""
    return Delta(
        surface_ref=raw["surface_ref"],
        change_type=raw["change_type"],
        severity=raw["severity"],
        op=raw["op"],
        before=SurfaceDescriptor(**raw["before"]) if raw.get("before") else None,
        after=SurfaceDescriptor(**raw["after"]) if raw.get("after") else None,
        changed_attrs=tuple(raw.get("changed_attrs") or ()),
        renamed_to=raw.get("renamed_to"),
        detail=raw.get("detail", ""),
    )


if __name__ == "__main__":
    app()
