"""Inventory statically imported Stripe.js and React Stripe.js browser integrations."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tree_sitter import Node

from Driftwatch import Tsutil as tsutil
from Driftwatch.Match.Candidates import source_files

_PACKAGES = {
    "@stripe/stripe-js": frozenset({"loadStripe"}),
    "@stripe/react-stripe-js": frozenset(
        {
            "CardElement",
            "CardNumberElement",
            "CardExpiryElement",
            "CardCvcElement",
            "Elements",
            "ExpressCheckoutElement",
            "PaymentElement",
            "PaymentRequestButtonElement",
            "useElements",
            "useStripe",
        }
    ),
}
_SCRIPT_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})


@dataclass(frozen=True, slots=True)
class BrowserUsage:
    """One use of an explicitly imported Stripe.js browser symbol."""

    package: str
    symbol: str
    usage_kind: str
    file_path: str
    start_line: int
    snippet: str


def discover_browser_stripe_usage(repo_root: Path) -> list[BrowserUsage]:
    """Inventory imported browser Stripe symbols without matching server API changes.

    This is discovery evidence for a separate client-surface audit, not a drift finding.
    """
    root = repo_root.resolve()
    usages: list[BrowserUsage] = []
    for path in source_files(root):
        if path.suffix not in _SCRIPT_SUFFIXES:
            continue
        try:
            src = path.read_bytes()
        except OSError:
            continue
        lang: tsutil.Lang = (
            "tsx" if path.suffix in {".tsx", ".jsx", ".js"} else "typescript"
        )
        tree = tsutil.parse(src, lang)
        if tsutil.has_errors(tree):
            continue

        named, namespaces = _imports(tree.root_node, src)
        if not named and not namespaces:
            continue
        file_path = path.relative_to(root).as_posix()
        for node in _walk(tree.root_node):
            usage = _usage_for(node, src, named, namespaces, file_path)
            if usage is not None:
                usages.append(usage)

    unique = {
        (item.file_path, item.start_line, item.symbol, item.usage_kind): item for item in usages
    }
    return sorted(
        unique.values(),
        key=lambda item: (item.file_path, item.start_line, item.symbol, item.usage_kind),
    )


def _imports(
    root: Node, src: bytes
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    named: dict[str, tuple[str, str]] = {}
    namespaces: dict[str, str] = {}
    for node in _walk(root):
        if node.type != "import_statement":
            continue
        source = next((child for child in node.named_children if child.type == "string"), None)
        package = tsutil.string_value(source, src) if source is not None else None
        if package not in _PACKAGES:
            continue
        clause = next(
            (child for child in node.named_children if child.type == "import_clause"), None
        )
        if clause is None:
            continue
        for child in clause.named_children:
            if child.type == "named_imports":
                for specifier in child.named_children:
                    if specifier.type != "import_specifier":
                        continue
                    identifiers = [n for n in specifier.named_children if n.type == "identifier"]
                    if not identifiers:
                        continue
                    original = tsutil.text(identifiers[0], src)
                    local = tsutil.text(identifiers[-1], src)
                    if original in _PACKAGES[package]:
                        named[local] = (package, original)
            elif child.type == "namespace_import":
                identifier = next(
                    (n for n in child.named_children if n.type == "identifier"), None
                )
                if identifier is not None:
                    namespaces[tsutil.text(identifier, src)] = package
    return named, namespaces


def _usage_for(
    node: Node,
    src: bytes,
    named: dict[str, tuple[str, str]],
    namespaces: dict[str, str],
    file_path: str,
) -> BrowserUsage | None:
    if node.type == "call_expression":
        function = node.child_by_field_name("function")
        if function is None:
            return None
        if function.type == "identifier":
            imported = named.get(tsutil.text(function, src))
            if imported is not None:
                return _make_usage(node, src, file_path, imported, "call")
        member = tsutil.member_path(function, src)
        if member is not None:
            package, separator, symbol = member.partition(".")
            if separator and package in namespaces and symbol in _PACKAGES[namespaces[package]]:
                return _make_usage(
                    node, src, file_path, (namespaces[package], symbol), "namespace_call"
                )

    if node.type in {"jsx_opening_element", "jsx_self_closing_element"}:
        tag = next((child for child in node.named_children if child.type == "identifier"), None)
        if tag is not None:
            imported = named.get(tsutil.text(tag, src))
            ignored_jsx_symbols = {"loadStripe", "useElements", "useStripe"}
            if imported is not None and imported[1] not in ignored_jsx_symbols:
                return _make_usage(node, src, file_path, imported, "jsx")
    return None


def _make_usage(
    node: Node,
    src: bytes,
    file_path: str,
    imported: tuple[str, str],
    usage_kind: str,
) -> BrowserUsage:
    return BrowserUsage(
        package=imported[0],
        symbol=imported[1],
        usage_kind=usage_kind,
        file_path=file_path,
        start_line=node.start_point[0] + 1,
        snippet=tsutil.text(node, src)[:200],
    )


def _walk(root: Node):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))
