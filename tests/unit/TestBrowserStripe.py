"""Tests for static browser Stripe integration discovery."""

from __future__ import annotations

from pathlib import Path

from Driftwatch.Match.BrowserStripe import discover_browser_stripe_usage


def test_discovers_aliased_browser_imports_and_jsx(tmp_path: Path) -> None:
    (tmp_path / "Checkout.tsx").write_text(
        """
import { loadStripe as load } from "@stripe/stripe-js";
import { Elements as Root, PaymentElement } from "@stripe/react-stripe-js";
const stripePromise = load("pk_test");
export default () => <Root><PaymentElement /></Root>;
""",
        encoding="utf-8",
    )

    found = discover_browser_stripe_usage(tmp_path)

    assert {(item.package, item.symbol, item.usage_kind) for item in found} == {
        ("@stripe/stripe-js", "loadStripe", "call"),
        ("@stripe/react-stripe-js", "Elements", "jsx"),
        ("@stripe/react-stripe-js", "PaymentElement", "jsx"),
    }
    assert all(item.file_path == "Checkout.tsx" for item in found)


def test_does_not_treat_server_sdk_or_unimported_lookalikes_as_browser(
    tmp_path: Path,
) -> None:
    (tmp_path / "server.js").write_text(
        """
import Stripe from "stripe";
const stripe = new Stripe("secret");
stripe.paymentIntents.create({ amount: 100 });
const PaymentElement = () => null;
""",
        encoding="utf-8",
    )

    assert discover_browser_stripe_usage(tmp_path) == []


def test_parses_jsx_in_a_javascript_file(tmp_path: Path) -> None:
    (tmp_path / "Checkout.js").write_text(
        'import { PaymentElement } from "@stripe/react-stripe-js";\n'
        "export default function Checkout() { return <PaymentElement />; }\n",
        encoding="utf-8",
    )

    found = discover_browser_stripe_usage(tmp_path)

    assert len(found) == 1
    assert found[0].symbol == "PaymentElement"
