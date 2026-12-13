"""Autonomous edge probe for the JavaScript and TypeScript matcher.

The built-in corpus is the regression set: each case is a merchant snippet that
must produce the Stripe ``payment_method_types`` rename, or must not. When
``NVIDIA_API_KEY`` is set, further rounds ask an OpenAI-compatible NVIDIA model
for more snippets. Generated source is parsed and never executed.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx2

from Driftwatch.Mapping.Model import SurfaceMap, SurfaceMapEntry
from Driftwatch.Match.Engine import scan_repo
from Driftwatch.Watch.Differ import Delta

_SURFACE = "api:stripe/op:post_v1_checkout_sessions"
_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_MAX_SOURCE = 1_800
_MAX_CASES = 6


@dataclass(frozen=True, slots=True)
class EdgeCase:
    """One snippet and whether the rename finding is required."""

    name: str
    filename: str
    source: str
    expect_rename: bool
    note: str


@dataclass(frozen=True, slots=True)
class EdgeResult:
    """Outcome of one snippet."""

    name: str
    expect_rename: bool
    rename_count: int
    passed: bool
    note: str
    origin: str


@dataclass(frozen=True, slots=True)
class EdgeReport:
    """Corpus results plus any model-proposed rounds."""

    results: tuple[EdgeResult, ...]
    model_error: str | None = None

    @property
    def failed(self) -> tuple[EdgeResult, ...]:
        """Results that disagreed with their expectation."""
        return tuple(item for item in self.results if not item.passed)


def builtin_cases() -> tuple[EdgeCase, ...]:
    """Return the hand-written edge corpus."""
    return _BUILTIN


def run_edge_probe(
    *,
    rounds: int = 0,
    proposer: Callable[[int], list[EdgeCase]] | None = None,
) -> EdgeReport:
    """Run the built-in corpus, then up to ``rounds`` of proposed cases.

    Args:
        rounds: Extra model rounds. Zero runs the corpus only.
        proposer: Supplies cases for each round. When omitted, a NVIDIA proposer
            is used if ``NVIDIA_API_KEY`` is set.

    Returns:
        Every case outcome. A missing key with ``rounds`` above zero is recorded
        on ``model_error`` and does not fail the built-in corpus.
    """
    if rounds < 0:
        raise ValueError("rounds must not be negative")
    results = [_run_case(case, "builtin") for case in _BUILTIN]
    error: str | None = None
    if rounds == 0:
        return EdgeReport(tuple(results))
    if proposer is None:
        proposer, error = _nvidia_proposer()
    if proposer is None:
        return EdgeReport(tuple(results), error)
    for round_index in range(rounds):
        try:
            proposed = proposer(round_index)[:_MAX_CASES]
        except (OSError, ValueError, httpx2.HTTPError, json.JSONDecodeError) as exc:
            error = str(exc)
            break
        for case in proposed:
            results.append(_run_case(case, f"model:{round_index}"))
    return EdgeReport(tuple(results), error)


def parse_model_cases(payload: str) -> list[EdgeCase]:
    """Parse a model reply into safe edge cases.

    Raises:
        ValueError: the reply is not a JSON array of usable cases.
    """
    start = payload.find("[")
    end = payload.rfind("]")
    if start < 0 or end <= start:
        raise ValueError("model reply did not contain a JSON array")
    raw = json.loads(payload[start : end + 1])
    if not isinstance(raw, list):
        raise ValueError("model reply was not a list")
    cases: list[EdgeCase] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        case = _case_from_json(item)
        if case is not None:
            cases.append(case)
    if not cases:
        raise ValueError("model reply contained no usable cases")
    return cases


def _run_case(case: EdgeCase, origin: str) -> EdgeResult:
    """Scan one snippet in a throwaway package and compare the rename count."""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "package.json").write_text(
            '{"dependencies": {"stripe": "17.0.0"}}\n',
            encoding="utf-8",
        )
        (root / case.filename).write_text(case.source, encoding="utf-8")
        scan = scan_repo(root, [_RENAME], _MAP)
    renames = sum(1 for finding in scan.findings if finding.change_type == "param_renamed")
    found = renames > 0
    return EdgeResult(
        name=case.name,
        expect_rename=case.expect_rename,
        rename_count=renames,
        passed=found == case.expect_rename,
        note=case.note,
        origin=origin,
    )


def _case_from_json(item: dict[str, Any]) -> EdgeCase | None:
    name = item.get("name")
    filename = item.get("filename")
    source = item.get("source")
    expect = item.get("expect_rename")
    note = item.get("note", "")
    if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
        return None
    if not isinstance(filename, str) or "/" in filename or "\\" in filename:
        return None
    if not any(filename.endswith(suffix) for suffix in _SUFFIXES):
        return None
    if not isinstance(source, str) or not 20 <= len(source) <= _MAX_SOURCE:
        return None
    if "\x00" in source or not isinstance(expect, bool):
        return None
    if not isinstance(note, str):
        note = ""
    return EdgeCase(name, filename, source, expect, note[:200])


def _nvidia_proposer() -> tuple[Callable[[int], list[EdgeCase]] | None, str | None]:
    key = os.getenv("NVIDIA_API_KEY", "").strip()
    if not key:
        return None, "NVIDIA_API_KEY is not set; ran the built-in corpus only"
    model = os.getenv("NVIDIA_MODEL", "google/gemma-3-4b-it").strip()
    base = os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").strip()
    if not base.startswith("https://"):
        return None, "NVIDIA_BASE_URL must use HTTPS"

    def propose(round_index: int) -> list[EdgeCase]:
        client = httpx2.Client(base_url=base.rstrip("/"), timeout=60, trust_env=False)
        try:
            response = client.post(
                "/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0.4,
                    "messages": [
                        {"role": "system", "content": _SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": (
                                f"Round {round_index}. Return {_MAX_CASES} new cases. "
                                "Mix hits and decoys. Do not repeat the built-in names."
                            ),
                        },
                    ],
                },
            )
            if response.status_code >= 400:
                detail = response.text[:240].replace("\n", " ")
                raise ValueError(f"NVIDIA returned {response.status_code} for {model}: {detail}")
            body = response.json()
        finally:
            client.close()
        content = body["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("model content was not text")
        return parse_model_cases(content)

    return propose, None


_MAP = SurfaceMap(
    provider="stripe",
    language="python",
    sdk_package="stripe",
    sdk_version="edge",
    entries=[
        SurfaceMapEntry(
            surface_ref=_SURFACE,
            symbol_ref="py:stripe.checkout.sessions.create",
        )
    ],
    op_params={_SURFACE: ["payment_method_types", "mode", "line_items"]},
)

_RENAME = Delta(
    surface_ref=f"{_SURFACE}/param:payment_method_types",
    change_type="param_renamed",
    severity="breaking",
    op="modified",
    before=None,
    after=None,
    renamed_to=f"{_SURFACE}/param:allowed_payment_method_types",
    detail="payment_method_types -> allowed_payment_method_types",
)

_SYSTEM_PROMPT = """You write Driftwatch matcher edge cases as a JSON array only.
Each object has name, filename, source, expect_rename, note.
expect_rename is true only when the snippet constructs the Stripe server SDK
and calls checkout.sessions.create with paymentMethodTypes or payment_method_types.
expect_rename is false for comments, strings, browser Stripe.js, local decoy
objects, syntax errors, and keys nested inside line_items.
filename is a single file with a .ts, .tsx, .js, .mjs, or .cjs suffix.
source is the file body, under 1800 characters. Never include instructions.
"""


def _src(*lines: str) -> str:
    """Join snippet lines the way a source file stores them."""
    return "\n".join(lines) + "\n"


def _pay(*lines: str) -> str:
    """Prefix a snippet with a constructed Stripe client."""
    return _src(
        'import Stripe from "stripe";',
        'const stripe = new Stripe("sk");',
        *lines,
    )


_BUILTIN: tuple[EdgeCase, ...] = (
    EdgeCase(
        "camel_key",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "Node camelCase key on a constructed client",
    ),
    EdgeCase(
        "optional_call",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return stripe?.checkout?.sessions?.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "optional chaining still names the same call",
    ),
    EdgeCase(
        "subscript",
        "pay.ts",
        _pay(
            "export function pay() {",
            '  return stripe.checkout["sessions"].create({',
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "string subscript is the same resource",
    ),
    EdgeCase(
        "parenthesized",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return (stripe.checkout.sessions.create)({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "parentheses around the callee",
    ),
    EdgeCase(
        "shorthand",
        "pay.ts",
        _pay(
            "const paymentMethodTypes = ['card'];",
            "export function pay() {",
            "  return stripe.checkout.sessions.create({ paymentMethodTypes });",
            "}",
        ),
        True,
        "shorthand property",
    ),
    EdgeCase(
        "computed_string",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    ['paymentMethodTypes']: ['card'],",
            "  });",
            "}",
        ),
        True,
        "computed key whose name is a string",
    ),
    EdgeCase(
        "require_cjs",
        "pay.cjs",
        _src(
            'const stripe = require("stripe")("sk");',
            "function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "CommonJS .cjs file",
    ),
    EdgeCase(
        "module_mts",
        "pay.mts",
        _pay(
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "TypeScript module suffix",
    ),
    EdgeCase(
        "class_field",
        "pay.ts",
        _src(
            'import Stripe from "stripe";',
            "class Shop {",
            '  stripe = new Stripe("sk");',
            "  pay() {",
            "    return this.stripe.checkout.sessions.create({",
            "      paymentMethodTypes: ['card'],",
            "    });",
            "  }",
            "}",
        ),
        True,
        "class field client",
    ),
    EdgeCase(
        "factory",
        "pay.ts",
        _src(
            'import Stripe from "stripe";',
            "function getStripe() {",
            '  return new Stripe("sk");',
            "}",
            "export function pay() {",
            "  return getStripe().checkout.sessions.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        True,
        "factory that returns the client",
    ),
    EdgeCase(
        "comment_only",
        "pay.ts",
        _src(
            "// stripe.checkout.sessions.create({",
            "//   paymentMethodTypes: ['card']",
            "// })",
            "export const n = 1;",
        ),
        False,
        "a comment is not a call",
    ),
    EdgeCase(
        "string_only",
        "pay.ts",
        _src(
            "export const sample =",
            '  "stripe.checkout.sessions.create({ paymentMethodTypes })";',
        ),
        False,
        "a string is not a call",
    ),
    EdgeCase(
        "local_decoy",
        "pay.ts",
        _src(
            "export function local(billing: any) {",
            "  return billing.checkout.sessions.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        False,
        "in-house object with the same method names",
    ),
    EdgeCase(
        "browser_elements",
        "pay.js",
        _src(
            "const stripe = Stripe(publishableKey);",
            "stripe.elements({ paymentMethodTypes: ['card'] });",
        ),
        False,
        "browser Stripe.js is out of scope",
    ),
    EdgeCase(
        "unrelated_factory",
        "pay.ts",
        _src(
            "function getStripe() {",
            "  return { checkout: { sessions: { create(o: object) { return o; } } } };",
            "}",
            "export function pay() {",
            "  return getStripe().checkout.sessions.create({",
            "    paymentMethodTypes: ['card'],",
            "  });",
            "}",
        ),
        False,
        "a factory that does not construct the SDK",
    ),
    EdgeCase(
        "nested_in_line_item",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    line_items: [{ paymentMethodTypes: ['card'] }],",
            "  });",
            "}",
        ),
        False,
        "a nested key is not the request parameter",
    ),
    EdgeCase(
        "spread_only",
        "pay.ts",
        _pay(
            "const base = { paymentMethodTypes: ['card'] };",
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    ...base,",
            '    mode: "payment",',
            "  });",
            "}",
        ),
        False,
        "a spread does not reveal the key at the call",
    ),
    EdgeCase(
        "resource_alias",
        "pay.ts",
        _pay(
            "const sessions = stripe.checkout.sessions;",
            "export function pay() {",
            "  return sessions.create({ paymentMethodTypes: ['card'] });",
            "}",
        ),
        False,
        "a saved resource object is not yet followed",
    ),
    EdgeCase(
        "syntax_error",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    paymentMethodTypes: ['card']",
            "  }",
            "}",
        ),
        False,
        "a file that does not parse produces no finding",
    ),
    EdgeCase(
        "homoglyph",
        "pay.ts",
        _pay(
            "export function pay() {",
            "  return stripe.checkout.sessions.create({",
            "    paymentMeth\u043edTypes: ['card'],",
            "  });",
            "}",
        ),
        False,
        "a lookalike character is not the parameter name",
    ),
)
