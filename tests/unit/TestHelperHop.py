"""One-hop helper resolution. A second hop and disagreeing returns stay unresolved."""

from __future__ import annotations

from Driftwatch.Mapping.Model import SurfaceMap, SurfaceMapEntry
from Driftwatch.Match.Resolver import resolve_file as resolve_python
from Driftwatch.Match.TypescriptResolver import resolve_file as resolve_typescript

_SURFACE = "api:stripe/op:post_v1_charges"
_SYMBOL = "py:stripe.v1.charges.create"


def _python_map() -> SurfaceMap:
    return SurfaceMap(
        provider="stripe",
        language="python",
        sdk_package="stripe",
        sdk_version="test",
        entries=[SurfaceMapEntry(surface_ref=_SURFACE, symbol_ref=_SYMBOL)],
        op_params={_SURFACE: ["source"]},
        op_returns={_SURFACE: "charge"},
    )


def _script_map() -> SurfaceMap:
    return SurfaceMap(
        provider="stripe",
        language="python",
        sdk_package="stripe",
        sdk_version="test",
        entries=[
            SurfaceMapEntry(
                surface_ref=_SURFACE,
                symbol_ref="py:stripe.charges.create",
            )
        ],
        op_params={_SURFACE: ["source"]},
        op_returns={_SURFACE: "charge"},
    )


def test_python_factory_call_is_one_hop() -> None:
    source = b"""
import stripe

def get_client():
    return stripe.StripeClient("sk")

get_client().v1.charges.create(source="tok")
"""
    usages = resolve_python(source, "pay.py", _python_map())

    assert any(usage.match_kind == "operation_call" for usage in usages)
    params = [usage for usage in usages if usage.match_kind == "param_keyword"]
    assert params[0].surface_ref == f"{_SURFACE}/param:source"
    assert "via:helper" in params[0].evidence


def test_python_wrapper_arguments_follow_the_helper() -> None:
    source = b"""
import stripe
client = stripe.StripeClient("sk")

def pay(body):
    return client.v1.charges.create(body)

pay(source="tok")
"""
    usages = resolve_python(source, "pay.py", _python_map())
    params = [usage for usage in usages if usage.evidence and "via:helper" in usage.evidence]

    assert [usage.surface_ref for usage in params] == [f"{_SURFACE}/param:source"]
    assert params[0].resolution_confidence == 0.85


def test_python_result_field_follows_one_helper() -> None:
    source = b"""
import stripe
client = stripe.StripeClient("sk")

def load():
    return client.v1.charges.create(source="tok")

charge = load()
seen = charge.source
"""
    usages = resolve_python(source, "pay.py", _python_map())
    fields = [usage for usage in usages if usage.match_kind == "response_attribute"]

    assert [usage.surface_ref for usage in fields] == ["api:stripe/obj:charge/field:source"]


def test_python_stops_when_returns_disagree() -> None:
    source = b"""
import stripe
client = stripe.StripeClient("sk")

def pay(flag):
    if flag:
        return client.v1.charges.create(source="a")
    return client.v1.customers.create(email="a")

pay(source="tok")
"""
    usages = resolve_python(source, "pay.py", _python_map())

    assert not any(usage.evidence and "via:helper" in usage.evidence for usage in usages)


def test_python_stops_at_a_second_helper() -> None:
    source = b"""
import stripe
client = stripe.StripeClient("sk")

def inner(body):
    return client.v1.charges.create(body)

def outer(body):
    return inner(body)

outer(source="tok")
"""
    usages = resolve_python(source, "pay.py", _python_map())
    helper_params = [
        usage for usage in usages if usage.evidence and "helper:outer" in usage.evidence
    ]

    assert helper_params == []
    assert any(usage.match_kind == "operation_call" for usage in usages)


def test_typescript_wrapper_and_result_field_follow_one_helper() -> None:
    source = b"""
import Stripe from "stripe";
const stripe = new Stripe("sk_test");

function pay(body) {
  return stripe.charges.create(body);
}

const charge = pay({ source: token });
const seen = charge.source;
"""
    usages = resolve_typescript(source, "pay.ts", _script_map())
    params = [usage for usage in usages if usage.evidence[:1] == ("via:helper",)]
    fields = [usage for usage in usages if usage.match_kind == "response_attribute"]

    assert params[0].surface_ref == f"{_SURFACE}/param:source"
    assert params[0].resolution_confidence == 0.85
    assert fields[0].surface_ref == "api:stripe/obj:charge/field:source"


def test_typescript_stops_at_a_second_helper() -> None:
    source = b"""
import Stripe from "stripe";
const stripe = new Stripe("sk_test");

function inner(body) {
  return stripe.charges.create(body);
}

function outer(body) {
  return inner(body);
}

outer({ source: token });
"""
    usages = resolve_typescript(source, "pay.ts", _script_map())

    assert not any(
        usage.evidence[:1] == ("via:helper",) and usage.scope == "<module>" for usage in usages
    )
