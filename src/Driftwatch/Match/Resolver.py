"""Stage 2: resolve code to API surfaces with tree-sitter.

The job is to turn ``client.charges.create(source=tok)`` into
``api:stripe/op:post_v1_charges/param:source``, and to *refuse* to do so for
``billing.charges.create(source=tok)`` where ``billing`` is an in-house class. Text search
cannot tell those apart; that distinction is the entire value of this stage.

Resolution proceeds in four passes over each candidate file:

1. **Imports** build an alias table (``import stripe as pay`` -> ``pay`` means ``stripe``).
2. **Client bindings** extend it (``client = stripe.StripeClient(k)`` -> ``client`` is rooted
   at ``stripe``), including bindings created from a ``from stripe import StripeClient``.
3. **Call sites** flatten their attribute chain, rewrite the root through the alias table, and
   look the result up in the Surface Map. Keyword arguments become parameter usages.
4. **Response reads** use assignment tracking: a variable assigned from a matched call is
   bound to that operation's response object, so ``charge.source`` resolves to a field.

Pass 4 is intra-procedural and assignment-only. One extra hop follows a helper in the same
file when every return is the same client or the same SDK call. A second helper, two
disagreeing returns, or a dict built around the value stops the hop: a silent false positive
costs far more trust than a known blind spot.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal

from Driftwatch import Tsutil as tsutil
from Driftwatch.Mapping.Model import SurfaceMap

MatchKind = Literal[
    "operation_call",
    "param_keyword",
    "param_dict_key",
    "response_attribute",
    "response_subscript",
    "string_literal",
    "raw_http_path",
    "version_pin",
]

#: Constructors that produce a provider client, mapped to the SDK root they bind to.
_CLIENT_CONSTRUCTORS: dict[str, str] = {
    "stripe.StripeClient": "stripe",
    "StripeClient": "stripe",
    "openai.OpenAI": "openai",
    "OpenAI": "openai",
    "openai.AsyncOpenAI": "openai",
    "AsyncOpenAI": "openai",
    "razorpay.Client": "razorpay",
    "Client": "razorpay",
    "paypalserversdk.PaypalServersdkClient": "paypalserversdk",
    "paypalserversdk.paypal_serversdk_client.PaypalServersdkClient": "paypalserversdk",
    "PaypalServersdkClient": "paypalserversdk",
}

_IMPORT_Q = """
[
  (import_statement name: (dotted_name) @plain)
  (import_statement (aliased_import name: (dotted_name) @aliased alias: (identifier) @alias))
  (import_from_statement module_name: (dotted_name) @from_module (dotted_name) @from_name)
  (import_from_statement
    module_name: (dotted_name) @from_module
    (aliased_import name: (dotted_name) @from_name alias: (identifier) @from_alias))
]
"""

_ASSIGN_CALL_Q = """
(assignment left: (identifier) @target right: (call function: (_) @callee) @call) @asg
"""

_CALL_Q = "(call function: (_) @callee arguments: (argument_list) @args) @call"

_ATTRIBUTE_READ_Q = "(attribute object: (identifier) @base attribute: (identifier) @attr) @node"
_SUBSCRIPT_READ_Q = """
(subscript value: (identifier) @base subscript: (string) @key) @node
"""
_STRING_Q = "(string) @s"
_PIN_Q = """
(assignment left: (attribute attribute: (identifier) @attr) right: (string) @value) @asg
"""


@dataclass(frozen=True, slots=True)
class Usage:
    """One resolved reference from code to an API surface."""

    surface_ref: str
    match_kind: MatchKind
    file_path: str
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int
    symbol_ref: str | None
    snippet: str
    #: How certain the resolution itself is, before change-specific scoring.
    resolution_confidence: float
    #: Enclosing function name, or ``"<module>"``. Part of a finding's identity because it is
    #: stable under reformatting, unlike a line number, yet still distinguishes two identical
    #: snippets in different functions.
    scope: str = "<module>"
    #: Index of this usage among identical snippets in the same scope, for the same reason.
    occurrence: int = 0
    #: Number of surfaces the resolved symbol could refer to. Greater than one means the
    #: symbol is genuinely ambiguous in user code, not that the map is wrong.
    candidate_count: int = 1
    evidence: tuple[str, ...] = ()


@dataclass(slots=True)
class _Scope:
    """Alias and binding tables accumulated for one file."""

    #: Local name -> SDK root module (``pay`` -> ``stripe``).
    roots: dict[str, str] = field(default_factory=dict)
    #: Local name -> fully qualified imported symbol (``StripeClient`` -> ``stripe.StripeClient``).
    imported: dict[str, str] = field(default_factory=dict)
    #: Variable -> SDK root, for client instances.
    clients: dict[str, str] = field(default_factory=dict)
    #: Variable -> operation surface ref, for values returned by a matched call.
    responses: dict[str, str] = field(default_factory=dict)
    #: Function -> SDK root, when every return constructs or names that client.
    factories: dict[str, str] = field(default_factory=dict)
    #: Function -> ``(surface, symbol)``, when every return is that one SDK call.
    helpers: dict[str, tuple[str, str]] = field(default_factory=dict)


def resolve_file(
    src: bytes,
    file_path: str,
    smap: SurfaceMap,
    *,
    literal_probes: dict[str, str] | None = None,
) -> list[Usage]:
    """Resolve every API surface usage in one Python file.

    Args:
        src: File contents.
        file_path: Repository-relative path, recorded on each usage.
        smap: Surface Map for the provider being matched.
        literal_probes: Optional ``{literal_value: surface_ref}`` for string-valued surfaces
            such as deprecated model identifiers.

    Returns:
        Resolved usages, which the scorer then weighs against a specific change.
    """
    tree = tsutil.parse(src, "python")
    if tsutil.has_errors(tree):
        # A file we cannot parse cleanly gets text-only treatment elsewhere; guessing at a
        # broken parse tree produces wrong line numbers and wrong patches.
        return []

    scope = _Scope()
    _collect_imports(tree.root_node, src, scope)
    _collect_clients(tree.root_node, src, scope)

    by_symbol = smap.by_symbol()
    _collect_one_hop(tree.root_node, src, scope, by_symbol)
    _bind_one_hop(tree.root_node, src, scope)
    usages: list[Usage] = []
    usages.extend(_resolve_calls(tree.root_node, src, file_path, scope, smap, by_symbol))
    usages.extend(_resolve_helper_params(tree.root_node, src, file_path, scope, smap))
    usages.extend(_resolve_response_reads(tree.root_node, src, file_path, scope, smap))
    usages.extend(_resolve_raw_http(tree.root_node, src, file_path, smap))
    if literal_probes:
        usages.extend(_resolve_literals(tree.root_node, src, file_path, literal_probes))
    usages.extend(_resolve_version_pins(tree.root_node, src, file_path, scope))
    return _number_occurrences(usages)


def _number_occurrences(usages: list[Usage]) -> list[Usage]:
    """Assign an occurrence index to usages that are otherwise indistinguishable."""
    counts: dict[tuple[str, str, str, str], int] = {}
    out: list[Usage] = []
    for usage in usages:
        key = (usage.file_path, usage.scope, usage.surface_ref, " ".join(usage.snippet.split()))
        index = counts.get(key, 0)
        counts[key] = index + 1
        out.append(replace(usage, occurrence=index) if index else usage)
    return out


def _collect_imports(root: object, src: bytes, scope: _Scope) -> None:
    """Populate alias tables from import statements."""
    for m in tsutil.matches(root, _IMPORT_Q, "python"):  # type: ignore[arg-type]
        for node in m.get("plain") or []:
            name = tsutil.text(node, src)
            scope.roots[name.split(".")[0]] = name.split(".")[0]
        aliased = m.get("aliased") or []
        alias = m.get("alias") or []
        if aliased and alias:
            scope.roots[tsutil.text(alias[0], src)] = tsutil.text(aliased[0], src).split(".")[0]
        module_nodes = m.get("from_module") or []
        name_nodes = m.get("from_name") or []
        alias_nodes = m.get("from_alias") or []
        if module_nodes and name_nodes:
            module = tsutil.text(module_nodes[0], src)
            imported = tsutil.text(name_nodes[0], src)
            local = tsutil.text(alias_nodes[0], src) if alias_nodes else imported
            scope.imported[local] = f"{module}.{imported}"


def _collect_clients(root: object, src: bytes, scope: _Scope) -> None:
    """Bind variables assigned from a provider client constructor to that SDK root."""
    imported_roots = set(scope.roots.values()) | {
        val.split(".", 1)[0] for val in scope.imported.values()
    }
    for m in tsutil.matches(root, _ASSIGN_CALL_Q, "python"):  # type: ignore[arg-type]
        targets = m.get("target") or []
        callees = m.get("callee") or []
        if not targets or not callees:
            continue
        callee = callees[0]
        path = (
            tsutil.attribute_path(callee, src)
            if callee.type in ("attribute", "identifier")
            else None
        )
        if path is None:
            continue
        resolved = _rewrite_root(path, scope)
        root_module = _CLIENT_CONSTRUCTORS.get(resolved) or _CLIENT_CONSTRUCTORS.get(path)
        if root_module is None:
            # Resolve `from stripe import StripeClient` style constructors too.
            qualified = scope.imported.get(path)
            if qualified:
                root_module = _CLIENT_CONSTRUCTORS.get(qualified)
        if root_module is not None and root_module in imported_roots:
            scope.clients[tsutil.text(targets[0], src)] = root_module


def _collect_one_hop(
    root: object,
    src: bytes,
    scope: _Scope,
    by_symbol: dict[str, list],
) -> None:
    """Record same-file helpers whose returns all name one client or one SDK call.

    A function that returns two different values, or that returns another helper, is left
    unrecorded. That is the hard stop for the hop.
    """
    for node in _walk(root):
        if getattr(node, "type", None) != "function_definition":
            continue
        name_node = node.child_by_field_name("name")
        if name_node is None:
            continue
        returns = _function_returns(node)
        if not returns:
            continue
        name = tsutil.text(name_node, src)
        client_roots = {_client_root(expr, src, scope) for expr in returns}
        if None not in client_roots and len(client_roots) == 1:
            scope.factories[name] = client_roots.pop()
            continue
        operations = {_operation_binding(expr, src, scope, by_symbol) for expr in returns}
        if None not in operations and len(operations) == 1:
            scope.helpers[name] = operations.pop()  # type: ignore[assignment]


def _bind_one_hop(root: object, src: bytes, scope: _Scope) -> None:
    """Bind ``client = get_client()`` and ``charge = load_charge()`` for one hop."""
    for match in tsutil.matches(root, _ASSIGN_CALL_Q, "python"):  # type: ignore[arg-type]
        targets = match.get("target") or []
        callees = match.get("callee") or []
        if not targets or not callees or callees[0].type != "identifier":
            continue
        helper = tsutil.text(callees[0], src)
        target = tsutil.text(targets[0], src)
        if helper in scope.factories:
            scope.clients[target] = scope.factories[helper]
        elif helper in scope.helpers:
            scope.responses[target] = scope.helpers[helper][0]


def _function_returns(function: object) -> list[object]:
    """Return expressions of one function, ignoring returns in a nested function."""
    body = function.child_by_field_name("body")  # type: ignore[attr-defined]
    if body is None:
        return []
    found: list[object] = []
    stack = list(body.named_children)
    while stack:
        current = stack.pop()
        if current.type == "function_definition":
            continue
        if current.type == "return_statement" and current.named_children:
            found.append(_unwrap_python(current.named_children[0]))
            continue
        stack.extend(current.named_children)
    return found


def _unwrap_python(node: object) -> object:
    """Peel parentheses off a Python expression."""
    current = node
    while getattr(current, "type", None) == "parenthesized_expression" and current.named_children:  # type: ignore[attr-defined]
        current = current.named_children[0]  # type: ignore[attr-defined]
    return current


def _client_root(expr: object, src: bytes, scope: _Scope) -> str | None:
    """Return the SDK root a return expression produces, when it is a direct client."""
    expr = _unwrap_python(expr)
    if getattr(expr, "type", None) == "identifier":
        name = tsutil.text(expr, src)  # type: ignore[arg-type]
        return scope.clients.get(name) or scope.roots.get(name)
    if getattr(expr, "type", None) != "call":
        return None
    function = expr.child_by_field_name("function")  # type: ignore[attr-defined]
    dotted = tsutil.attribute_path(function, src) if function is not None else None
    if dotted is None or not _rooted(dotted, scope):
        return None
    resolved = _rewrite_root(dotted, scope)
    return _CLIENT_CONSTRUCTORS.get(resolved) or _CLIENT_CONSTRUCTORS.get(
        scope.imported.get(dotted, "")
    )


def _operation_binding(
    expr: object,
    src: bytes,
    scope: _Scope,
    by_symbol: dict[str, list],
) -> tuple[str, str] | None:
    """Return the single SDK operation a return expression calls, when the root is direct."""
    expr = _unwrap_python(expr)
    if getattr(expr, "type", None) != "call":
        return None
    function = expr.child_by_field_name("function")  # type: ignore[attr-defined]
    dotted = tsutil.attribute_path(function, src) if function is not None else None
    if dotted is None or not _rooted(dotted, scope):
        return None
    symbol = f"py:{_rewrite_root(dotted, scope)}"
    surfaces = sorted({entry.surface_ref for entry in by_symbol.get(symbol, ())})
    if len(surfaces) != 1:
        return None
    return surfaces[0], symbol


def _rooted(dotted: str, scope: _Scope) -> bool:
    """Return whether a dotted path starts at an import or a client, not another helper."""
    head = dotted.split(".")[0]
    return head in scope.roots or head in scope.clients or head in scope.imported


def _factory_chain(callee: object, src: bytes, scope: _Scope) -> str | None:
    """Rewrite ``get_client().v1.charges.create`` to ``stripe.v1.charges.create``."""
    parts: list[str] = []
    current: object | None = callee
    while getattr(current, "type", None) == "attribute":
        attr = current.child_by_field_name("attribute")  # type: ignore[attr-defined]
        obj = current.child_by_field_name("object")  # type: ignore[attr-defined]
        if attr is None or obj is None:
            return None
        parts.append(tsutil.text(attr, src))
        current = _unwrap_python(obj)
    if getattr(current, "type", None) != "call":
        return None
    function = current.child_by_field_name("function")  # type: ignore[attr-defined]
    if function is None or function.type != "identifier":
        return None
    root = scope.factories.get(tsutil.text(function, src))
    if root is None or not parts:
        return None
    return ".".join([root, *reversed(parts)])


def _walk(node: object) -> list[object]:
    """Return a node and its named descendants."""
    found = [node]
    for child in getattr(node, "named_children", ()):
        found.extend(_walk(child))
    return found


def _rewrite_root(dotted: str, scope: _Scope) -> str:
    """Rewrite the first segment of a dotted path through the alias and client tables."""
    head, _, tail = dotted.partition(".")
    if head in scope.clients:
        base = scope.clients[head]
    elif head in scope.roots:
        base = scope.roots[head]
    elif head in scope.imported:
        base = scope.imported[head]
    else:
        return dotted
    return f"{base}.{tail}" if tail else base


def _resolve_calls(
    root: object,
    src: bytes,
    file_path: str,
    scope: _Scope,
    smap: SurfaceMap,
    by_symbol: dict[str, list],
) -> list[Usage]:
    """Resolve call sites to operations, and their keyword arguments to parameters."""
    out: list[Usage] = []
    for m in tsutil.matches(root, _CALL_Q, "python"):  # type: ignore[arg-type]
        callees, args = m.get("callee") or [], m.get("args") or []
        calls = m.get("call") or []
        if not callees or not args or not calls:
            continue
        callee = callees[0]
        if callee.type not in ("attribute", "identifier"):
            continue
        dotted = tsutil.attribute_path(callee, src)
        via_helper = False
        if dotted is None:
            dotted = _factory_chain(callee, src, scope)
            via_helper = dotted is not None
        if dotted is None:
            continue
        # The root must resolve through an import or a client binding. This single check is
        # what rejects `billing.charges.create(...)` on an in-house class. A factory chain
        # already proved that root.
        head = dotted.split(".")[0]
        if not via_helper and not _rooted(dotted, scope):
            continue
        resolved = dotted if via_helper else _rewrite_root(dotted, scope)
        symbol = f"py:{resolved}"
        entries = by_symbol.get(symbol)
        if not entries:
            continue

        surfaces = sorted({e.surface_ref for e in entries})
        ambiguous = len(surfaces) > 1
        # A bare class-qualified symbol such as `SessionService.create` really is ambiguous in
        # user code; report every candidate but mark the resolution as weaker. A helper hop
        # is one step removed from the SDK, so it stays below a direct call.
        if via_helper:
            confidence = 0.85
        else:
            confidence = 0.6 if ambiguous else 1.0
        if via_helper:
            rooted_via = "helper"
        elif head in scope.clients:
            rooted_via = "client_binding"
        else:
            rooted_via = "import_alias"

        for surface in surfaces:
            out.append(
                _usage(
                    surface,
                    "operation_call",
                    file_path,
                    calls[0],
                    src,
                    symbol,
                    confidence,
                    len(surfaces),
                    (f"root:{head}", f"via:{rooted_via}"),
                )
            )
            known_params = smap.params_for(surface)
            hop = ("via:helper",) if via_helper else ()
            for kw_name, kw_node in _keyword_args(args[0], src):
                # Membership in the SDK's parameter list is a confidence signal, never a
                # filter. A parameter that upstream renamed or removed is precisely the one
                # missing from a newer SDK, so filtering on it would discard every finding
                # for the change types most worth reporting.
                known = not known_params or kw_name in known_params
                out.append(
                    _usage(
                        f"{surface}/param:{kw_name}",
                        "param_keyword",
                        file_path,
                        kw_node,
                        src,
                        symbol,
                        confidence if known else confidence * 0.9,
                        len(surfaces),
                        (f"kwarg:{kw_name}", "in_sdk_params" if known else "absent_from_sdk", *hop),
                    )
                )
            for key_name, key_node in _dict_keys(args[0], src):
                known = not known_params or key_name in known_params
                out.append(
                    _usage(
                        f"{surface}/param:{key_name}",
                        "param_dict_key",
                        file_path,
                        key_node,
                        src,
                        symbol,
                        confidence if known else confidence * 0.9,
                        len(surfaces),
                        (
                            f"dict_key:{key_name}",
                            "in_sdk_params" if known else "absent_from_sdk",
                            *hop,
                        ),
                    )
                )
    return out


def _resolve_helper_params(
    root: object,
    src: bytes,
    file_path: str,
    scope: _Scope,
    smap: SurfaceMap,
) -> list[Usage]:
    """Bind arguments of ``pay(source=tok)`` when ``pay`` returns one SDK call.

    The call inside the helper is already a finding. This hop adds the arguments the
    caller passed, which is where a wrapped rename has to be edited.
    """
    out: list[Usage] = []
    for match in tsutil.matches(root, _CALL_Q, "python"):  # type: ignore[arg-type]
        callees = match.get("callee") or []
        args = match.get("args") or []
        calls = match.get("call") or []
        if not callees or not args or not calls or callees[0].type != "identifier":
            continue
        binding = scope.helpers.get(tsutil.text(callees[0], src))
        if binding is None:
            continue
        surface, symbol = binding
        known_params = smap.params_for(surface)
        evidence = ("via:helper", f"helper:{tsutil.text(callees[0], src)}")
        for name, node in _keyword_args(args[0], src):
            known = not known_params or name in known_params
            out.append(
                _usage(
                    f"{surface}/param:{name}",
                    "param_keyword",
                    file_path,
                    node,
                    src,
                    symbol,
                    0.85 if known else 0.76,
                    1,
                    (*evidence, "in_sdk_params" if known else "absent_from_sdk"),
                )
            )
        for name, node in _dict_keys(args[0], src):
            known = not known_params or name in known_params
            out.append(
                _usage(
                    f"{surface}/param:{name}",
                    "param_dict_key",
                    file_path,
                    node,
                    src,
                    symbol,
                    0.85 if known else 0.76,
                    1,
                    (*evidence, "in_sdk_params" if known else "absent_from_sdk"),
                )
            )
    return out


def _keyword_args(args: object, src: bytes) -> list[tuple[str, object]]:
    """Return ``(name, node)`` for each keyword argument of a call."""
    out: list[tuple[str, object]] = []
    for child in args.named_children:  # type: ignore[attr-defined]
        if child.type != "keyword_argument":
            continue
        name_node = child.child_by_field_name("name")
        if name_node is not None:
            out.append((tsutil.text(name_node, src), child))
    return out


def _resolve_response_reads(
    root: object, src: bytes, file_path: str, scope: _Scope, smap: SurfaceMap
) -> list[Usage]:
    """Resolve attribute and subscript reads on values returned by matched calls."""
    by_symbol = smap.by_symbol()
    for m in tsutil.matches(root, _ASSIGN_CALL_Q, "python"):  # type: ignore[arg-type]
        targets, callees = m.get("target") or [], m.get("callee") or []
        if not targets or not callees or callees[0].type not in ("attribute", "identifier"):
            continue
        dotted = tsutil.attribute_path(callees[0], src)
        if dotted is None:
            continue
        head = dotted.split(".")[0]
        if head not in scope.roots and head not in scope.clients and head not in scope.imported:
            continue
        entries = by_symbol.get(f"py:{_rewrite_root(dotted, scope)}")
        if entries and len({e.surface_ref for e in entries}) == 1:
            scope.responses[tsutil.text(targets[0], src)] = entries[0].surface_ref

    out: list[Usage] = []
    read_queries = (
        (_ATTRIBUTE_READ_Q, "response_attribute"),
        (_SUBSCRIPT_READ_Q, "response_subscript"),
    )
    for query, kind in read_queries:
        for m in tsutil.matches(root, query, "python"):  # type: ignore[arg-type]
            bases = m.get("base") or []
            nodes = m.get("node") or []
            if not bases or not nodes:
                continue
            var = tsutil.text(bases[0], src)
            op_surface = scope.responses.get(var)
            if op_surface is None:
                continue
            object_name = smap.returns_for(op_surface)
            if object_name is None:
                continue
            if kind == "response_attribute":
                member = tsutil.text((m.get("attr") or [None])[0], src)
            else:
                member = tsutil.string_value((m.get("key") or [None])[0], src)
            if not member:
                continue
            out.append(
                _usage(
                    f"api:{smap.provider}/obj:{object_name}/field:{member}",
                    kind,  # type: ignore[arg-type]
                    file_path,
                    nodes[0],
                    src,
                    None,
                    0.9,
                    1,
                    (f"response_of:{op_surface}", f"var:{var}"),
                )
            )
    return out


def _resolve_raw_http(root: object, src: bytes, file_path: str, smap: SurfaceMap) -> list[Usage]:
    """Resolve provider endpoints called over raw HTTP via a URL string literal."""
    from Driftwatch.Match.Prefilter import PROVIDER_PACKAGES
    from Driftwatch.Surfaces import op_ref

    hosts = PROVIDER_PACKAGES.get(smap.provider, (frozenset(), frozenset(), frozenset()))[2] or {
        f"api.{smap.provider}.com",
        f"api-m.{smap.provider}.com",
        f"api-m.sandbox.{smap.provider}.com",
    }
    hosts = set(hosts) | {f"api-m.sandbox.{smap.provider}.com"}
    known_ops = {e.surface_ref for e in smap.entries}
    out: list[Usage] = []
    for m in tsutil.matches(root, _CALL_Q, "python"):  # type: ignore[arg-type]
        callees, args = m.get("callee") or [], m.get("args") or []
        if not callees or not args:
            continue
        dotted = tsutil.attribute_path(callees[0], src) or ""
        verb = dotted.rsplit(".", 1)[-1].lower()
        if verb not in ("get", "post", "put", "patch", "delete"):
            continue
        for child in args[0].named_children:
            url = tsutil.string_value(child, src)
            if not url:
                continue
            matched_host = next((h for h in hosts if h in url), None)
            if matched_host is None:
                continue
            path = url.split(matched_host, 1)[1].split("?")[0].rstrip("/")
            surface = op_ref(smap.provider, verb, path)
            if surface not in known_ops:
                continue
            out.append(
                _usage(
                    surface,
                    "raw_http_path",
                    file_path,
                    child,
                    src,
                    None,
                    0.85,
                    1,
                    (f"url:{url}",),
                )
            )
            for key, node in _dict_keys(args[0], src):
                out.append(
                    _usage(
                        f"{surface}/param:{key}",
                        "param_dict_key",
                        file_path,
                        node,
                        src,
                        None,
                        0.8,
                        1,
                        (f"dict_key:{key}",),
                    )
                )
    return out


def _dict_keys(args: object, src: bytes) -> list[tuple[str, object]]:
    """Return ``(key, node)`` for string keys of dict literals passed to a call."""
    out: list[tuple[str, object]] = []
    for child in args.named_children:  # type: ignore[attr-defined]
        value = child.child_by_field_name("value") if child.type == "keyword_argument" else child
        if value is not None:
            _collect_dict_pairs(value, src, out)
    return out


def _collect_dict_pairs(node: object, src: bytes, out: list[tuple[str, object]]) -> None:
    """Recursively collect string keys from dictionary literals."""
    if node.type != "dictionary":  # type: ignore[attr-defined]
        return
    for pair in node.named_children:  # type: ignore[attr-defined]
        if pair.type != "pair":
            continue
        key_node = pair.child_by_field_name("key")
        key = tsutil.string_value(key_node, src) if key_node is not None else None
        if key:
            out.append((key, pair))
        val_node = pair.child_by_field_name("value")
        if val_node is not None and val_node.type == "dictionary":
            _collect_dict_pairs(val_node, src, out)


def _resolve_literals(
    root: object, src: bytes, file_path: str, probes: dict[str, str]
) -> list[Usage]:
    """Match string-valued surfaces such as model identifiers.

    Only string *nodes* are considered, so the same identifier sitting in a comment is
    correctly ignored.
    """
    out: list[Usage] = []
    for m in tsutil.matches(root, _STRING_Q, "python"):  # type: ignore[arg-type]
        for node in m.get("s") or []:
            value = tsutil.string_value(node, src)
            surface = probes.get(value) if value else None
            if surface is None:
                continue
            out.append(_usage(surface, "string_literal", file_path, node, src, None, 0.95, 1, ()))
    return out


def _resolve_version_pins(root: object, src: bytes, file_path: str, scope: _Scope) -> list[Usage]:
    """Find pinned API version assignments such as ``stripe.api_version = "2024-06-20"``."""
    out: list[Usage] = []
    for m in tsutil.matches(root, _PIN_Q, "python"):  # type: ignore[arg-type]
        attrs, values, asgs = m.get("attr") or [], m.get("value") or [], m.get("asg") or []
        if not attrs or not values or not asgs:
            continue
        if tsutil.text(attrs[0], src) != "api_version":
            continue
        pinned = tsutil.string_value(values[0], src)
        if not pinned:
            continue
        root_name = next(iter(scope.roots.values()), "unknown")
        out.append(
            _usage(
                f"api:{root_name}/version:{pinned}",
                "version_pin",
                file_path,
                asgs[0],
                src,
                None,
                1.0,
                1,
                (f"pinned:{pinned}",),
            )
        )
    return out


def _usage(
    surface_ref: str,
    kind: MatchKind,
    file_path: str,
    node: object,
    src: bytes,
    symbol: str | None,
    confidence: float,
    candidates: int,
    evidence: tuple[str, ...],
) -> Usage:
    """Build a :class:`Usage` from a matched node."""
    return Usage(
        surface_ref=surface_ref,
        match_kind=kind,
        file_path=file_path,
        start_line=node.start_point[0] + 1,  # type: ignore[attr-defined]
        end_line=node.end_point[0] + 1,  # type: ignore[attr-defined]
        start_byte=node.start_byte,  # type: ignore[attr-defined]
        end_byte=node.end_byte,  # type: ignore[attr-defined]
        symbol_ref=symbol,
        snippet=tsutil.text(node, src)[:200],  # type: ignore[arg-type]
        resolution_confidence=confidence,
        scope=_scope_name(node, src),
        candidate_count=candidates,
        evidence=evidence,
    )


def _scope_name(node: object, src: bytes) -> str:
    """Return the name of the function enclosing a node, or ``"<module>"``."""
    fn = tsutil.enclosing_function(node)  # type: ignore[arg-type]
    if fn is None:
        return "<module>"
    name_node = fn.child_by_field_name("name")
    return tsutil.text(name_node, src) if name_node is not None else "<lambda>"
