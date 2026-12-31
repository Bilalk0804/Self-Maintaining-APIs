"""The repository scan reads JavaScript and TypeScript, not only Python."""

from __future__ import annotations

from pathlib import Path

from Driftwatch.Fix import Codemods as codemods_mod
from Driftwatch.Fix.Splice import apply_edits, diff_stats, unified_diff, verify_patch
from Driftwatch.Mapping.Model import SurfaceMap, SurfaceMapEntry
from Driftwatch.Match.Engine import scan_repo
from Driftwatch.Surfaces import SurfaceDescriptor
from Driftwatch.Watch.Differ import Delta
from tests.Deltas import REAL_RENAME


def test_scan_finds_a_typescript_checkout_call(tmp_path: Path) -> None:
    surface = "api:stripe/op:post_v1_checkout_sessions"
    surface_map = SurfaceMap(
        provider="stripe",
        language="python",
        sdk_package="stripe",
        sdk_version="test",
        entries=[
            SurfaceMapEntry(
                surface_ref=surface,
                symbol_ref="py:stripe.checkout.sessions.create",
            )
        ],
        op_params={surface: ["payment_method_types", "mode"]},
    )
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"stripe": "^17.0.0"}}',
        encoding="utf-8",
    )
    (tmp_path / "pay.ts").write_text(
        "\n".join(
            [
                'import Stripe from "stripe";',
                'const stripe = new Stripe("sk_test");',
                "export async function pay() {",
                "  return stripe.checkout.sessions.create({",
                "    mode: 'payment',",
                "    payment_method_types: ['card'],",
                "  });",
                "}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "decoy.ts").write_text(
        "export function local() {\n"
        "  return billing.checkout.sessions.create({ mode: 'payment' });\n"
        "}\n",
        encoding="utf-8",
    )

    result = scan_repo(tmp_path, [REAL_RENAME], surface_map)

    assert result.skipped_reason is None
    assert result.files_parsed >= 1
    assert {finding.usage.file_path for finding in result.findings} == {"pay.ts"}
    assert any(finding.change_type == "param_renamed" for finding in result.findings)


def test_scan_uses_changed_parameter_even_when_surface_map_lacks_it(tmp_path: Path) -> None:
    surface = "api:stripe/op:post_v1_checkout_sessions"
    surface_map = SurfaceMap(
        provider="stripe",
        language="python",
        sdk_package="stripe",
        sdk_version="test",
        entries=[
            SurfaceMapEntry(
                surface_ref=surface,
                symbol_ref="py:stripe.checkout.sessions.create",
            )
        ],
    )
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"stripe": "^17.0.0"}}',
        encoding="utf-8",
    )
    (tmp_path / "pay.ts").write_text(
        'import Stripe from "stripe";\n'
        'const stripe = new Stripe("sk_test");\n'
        "stripe.checkout.sessions.create({ payment_method_types: ['card'] });\n",
        encoding="utf-8",
    )

    result = scan_repo(tmp_path, [REAL_RENAME], surface_map)

    assert len(result.findings) == 1
    assert result.findings[0].change_type == "param_renamed"
    assert result.findings[0].usage.surface_ref.endswith("/param:payment_method_types")


def test_scan_renames_a_camel_case_typescript_key(tmp_path: Path) -> None:
    surface = "api:stripe/op:post_v1_checkout_sessions"
    surface_map = SurfaceMap(
        provider="stripe",
        language="python",
        sdk_package="stripe",
        sdk_version="test",
        entries=[
            SurfaceMapEntry(
                surface_ref=surface,
                symbol_ref="py:stripe.checkout.sessions.create",
            )
        ],
        op_params={surface: ["payment_method_types", "mode"]},
    )
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"stripe": "^17.0.0"}}',
        encoding="utf-8",
    )
    pay = tmp_path / "checkout.ts"
    pay.write_text(
        "\n".join(
            [
                'import Stripe from "stripe";',
                'const stripe = new Stripe("sk_test");',
                "export function pay() {",
                "  return stripe.checkout.sessions.create({",
                "    paymentMethodTypes: ['card', 'link'],",
                "  });",
                "}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "decoy.ts").write_text(
        "export function local(billing: { checkout: any }) {\n"
        "  return billing.checkout.sessions.create({ paymentMethodTypes: ['card'] });\n"
        "}\n",
        encoding="utf-8",
    )

    result = scan_repo(tmp_path, [REAL_RENAME], surface_map)
    renamed = [item for item in result.findings if item.change_type == "param_renamed"]
    assert {item.usage.file_path for item in renamed} == {"checkout.ts"}
    finding = renamed[0]
    assert finding.usage.evidence == ("paymentMethodTypes",)
    original = pay.read_bytes()
    _name, edits = codemods_mod.plan_edits(finding, original, codemods_mod.default_registry())
    patched = apply_edits(original, edits)
    diff = unified_diff(original, patched, finding.usage.file_path)
    assert diff_stats(diff) == (1, 1)
    assert b"allowedPaymentMethodTypes:" in patched
    assert b"paymentMethodTypes" not in patched
    verify_patch(patched, len(edits), "typescript")


def test_scan_opens_a_file_that_only_mentions_the_sdk_call(tmp_path: Path) -> None:
    surface = "api:stripe/op:post_v1_payment_intents"
    surface_map = SurfaceMap(
        provider="stripe",
        language="python",
        sdk_package="stripe",
        sdk_version="test",
        entries=[
            SurfaceMapEntry(
                surface_ref=surface,
                symbol_ref="py:stripe.payment_intents.create",
            )
        ],
        op_params={surface: ["amount", "currency"]},
    )
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"stripe": "^18.0.0"}}',
        encoding="utf-8",
    )
    sheet = tmp_path / "app" / "api" / "payment-sheet+api.ts"
    sheet.parent.mkdir(parents=True)
    sheet.write_text(
        "\n".join(
            [
                'import { stripe } from "@/stripe-server";',
                "export async function POST() {",
                '  return stripe.paymentIntents.create({ currency: "usd" });',
                "}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    delta = Delta(
        surface_ref=surface,
        change_type="operation_deprecated",
        severity="deprecating",
        op="modified",
        before=SurfaceDescriptor(kind="op", type_sig="post /v1/payment_intents"),
        after=SurfaceDescriptor(kind="op", type_sig="post /v1/payment_intents", deprecated=True),
        detail="payment intents deprecated",
    )

    result = scan_repo(tmp_path, [delta], surface_map)

    assert result.files_considered == 1
    assert {finding.usage.file_path for finding in result.findings} == {
        "app/api/payment-sheet+api.ts"
    }
    assert result.findings[0].usage.symbol_ref == "py:stripe.payment_intents.create"
