"""Deterministic codemods, each targeting one change type.

A codemod plans byte-range edits from a finding's own resolved location. It never searches
the file again, so it cannot drift onto a different occurrence than the one that was matched
and scored.
"""

from __future__ import annotations

import ast
import keyword
import re
from typing import Protocol

from Driftwatch import Tsutil as tsutil
from Driftwatch.Fix.Splice import Edit
from Driftwatch.Match.Scorer import Finding
from Driftwatch.Surfaces import SurfaceRef

_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_SAFE_VALUE_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_JS_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def language_for_path(path: str) -> tsutil.Lang:
    """Return the tree-sitter language that should parse ``path``."""
    if path.endswith((".tsx", ".jsx")):
        return "tsx"
    if path.endswith((".ts", ".mts", ".cts", ".js", ".mjs", ".cjs")):
        return "typescript"
    return "python"


def _camel(name: str) -> str:
    """Convert one snake_case identifier to camelCase."""
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest if part)


def _written_name(old_name: str, new_name: str, source_name: str) -> str:
    """Spell ``new_name`` the way the source already spells ``old_name``."""
    if source_name == old_name or "_" in source_name:
        return new_name
    return _camel(new_name)


def _is_valid_python_identifier(name: str) -> bool:
    """Return True only when ``name`` is a valid, non-keyword Python identifier."""
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


def _escape_string_content(value: str, quote: str) -> str | None:
    """Reject control characters and escape backslashes/quotes for safe string splicing."""
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        return None
    if not _SAFE_KEY_RE.fullmatch(value):
        return None
    escaped = value.replace("\\", "\\\\").replace(quote, f"\\{quote}")
    return f"{quote}{escaped}{quote}"


def _is_safe_keyword_addition(addition: str) -> bool:
    """Validate that ``name=value`` has a valid identifier name and a safe value token/literal."""
    if "=" not in addition or any(ch in addition for ch in ("\n", "\r", ";", "\x00")):
        return False
    name, value = addition.split("=", 1)
    name = name.strip()
    value = value.strip()
    if not _is_valid_python_identifier(name) or not value:
        return False
    if _SAFE_VALUE_TOKEN_RE.fullmatch(value):
        return True
    try:
        ast.literal_eval(value)
        return True
    except (ValueError, SyntaxError):
        return False


class Codemod(Protocol):
    """Plans edits for one class of change."""

    name: str
    change_types: frozenset[str]

    def plan(self, finding: Finding, src: bytes) -> list[Edit]:
        """Return the edits needed to migrate one finding, or an empty list if unsupported."""
        ...


class RenameKeywordArgument:
    """Rename a keyword argument at a resolved call site.

    Rewrites only the argument's name token, so the value expression -- however long or
    multi-line -- is preserved byte for byte.
    """

    name = "rename_keyword_argument"
    change_types = frozenset({"param_renamed"})

    def plan(self, finding: Finding, src: bytes) -> list[Edit]:
        """Plan a single edit renaming the keyword argument."""
        if finding.usage.match_kind != "param_keyword" or finding.renamed_to is None:
            return []
        old_name = SurfaceRef.parse(finding.surface_ref).subident
        new_name = SurfaceRef.parse(finding.renamed_to).subident
        if (
            not old_name
            or not new_name
            or not _is_valid_python_identifier(old_name)
            or not _is_valid_python_identifier(new_name)
        ):
            return []

        node = _node_at(
            src,
            finding.usage.start_byte,
            finding.usage.end_byte,
            "keyword_argument",
            language_for_path(finding.usage.file_path),
        )
        if node is None:
            return []
        name_node = node.child_by_field_name("name")
        if name_node is None or tsutil.text(name_node, src) != old_name:
            return []
        return [
            Edit(
                start_byte=name_node.start_byte,
                end_byte=name_node.end_byte,
                replacement=new_name.encode("utf-8"),
                rationale=f"rename keyword argument {old_name} -> {new_name}",
            )
        ]


class RenameDictKey:
    """Rename a string key in a dict literal passed to a raw HTTP call."""

    name = "rename_dict_key"
    change_types = frozenset({"param_renamed"})

    def plan(self, finding: Finding, src: bytes) -> list[Edit]:
        """Plan a single edit renaming the dict key, preserving its original quote style."""
        if finding.usage.match_kind != "param_dict_key" or finding.renamed_to is None:
            return []
        old_name = SurfaceRef.parse(finding.surface_ref).subident
        new_name = SurfaceRef.parse(finding.renamed_to).subident
        if not old_name or not new_name:
            return []
        source_name = finding.usage.evidence[0] if finding.usage.evidence else old_name
        written = _written_name(old_name, new_name, source_name)

        key_node = _key_token(
            src,
            finding.usage.start_byte,
            finding.usage.end_byte,
            language_for_path(finding.usage.file_path),
        )
        if key_node is None:
            return []
        shown = tsutil.string_value(key_node, src)
        if shown is None:
            shown = tsutil.text(key_node, src)
        if shown not in {old_name, source_name}:
            return []
        if key_node.type in {"property_identifier", "identifier", "shorthand_property_identifier"}:
            if _JS_IDENTIFIER_RE.fullmatch(written) is None:
                return []
            replacement = written.encode("utf-8")
        else:
            quote = tsutil.text(key_node, src)[:1]
            if quote not in ("'", '"'):
                return []
            safe_literal = _escape_string_content(written, quote)
            if safe_literal is None:
                return []
            replacement = safe_literal.encode("utf-8")
        return [
            Edit(
                start_byte=key_node.start_byte,
                end_byte=key_node.end_byte,
                replacement=replacement,
                rationale=f"rename dict key {shown} -> {written}",
            )
        ]


class ReplaceStringLiteral:
    """Swap a deprecated string-valued identifier, such as a retired model id."""

    name = "replace_string_literal"
    change_types = frozenset({"model_deprecated", "enum_value_removed"})

    def __init__(self, replacements: dict[str, str]) -> None:
        """Store the ``{old_value: new_value}`` mapping this codemod may apply."""
        self._replacements = replacements

    def plan(self, finding: Finding, src: bytes) -> list[Edit]:
        """Plan a single edit replacing the literal, preserving its quote style."""
        if finding.usage.match_kind != "string_literal":
            return []
        node = _node_at(
            src,
            finding.usage.start_byte,
            finding.usage.end_byte,
            "string",
            language_for_path(finding.usage.file_path),
        )
        if node is None:
            return []
        current = tsutil.string_value(node, src)
        if current is None:
            return []
        new_value = self._replacements.get(current)
        if new_value is None:
            return []
        quote = tsutil.text(node, src)[:1]
        if quote not in ("'", '"'):
            return []
        safe_literal = _escape_string_content(new_value, quote)
        if safe_literal is None:
            return []
        return [
            Edit(
                start_byte=node.start_byte,
                end_byte=node.end_byte,
                replacement=safe_literal.encode("utf-8"),
                rationale=f"replace {current!r} with {new_value!r}",
            )
        ]


class InsertRequiredKeywordArgument:
    """Insert a configured required keyword into a Python call."""

    name = "insert_required_keyword_argument"
    change_types = frozenset({"param_added_required", "param_became_required"})

    def __init__(self, parameters: dict[str, str] | None = None) -> None:
        """Store ``{surface_ref: "name=value"}`` additions approved by the caller."""
        self._parameters = parameters or {}

    def plan(self, finding: Finding, src: bytes) -> list[Edit]:
        """Plan an insertion only when the operation and value are explicitly configured."""
        if finding.usage.match_kind != "operation_call":
            return []
        addition = self._parameters.get(finding.surface_ref)
        if not addition or not _is_safe_keyword_addition(addition):
            return []
        node = _node_at(
            src,
            finding.usage.start_byte,
            finding.usage.end_byte,
            "call",
            language_for_path(finding.usage.file_path),
        )
        if node is None:
            return []
        args = node.child_by_field_name("arguments")
        parameter_name = addition.split("=", 1)[0].strip()
        if args is None or any(
            tsutil.text(child, src).startswith(parameter_name) for child in args.named_children
        ):
            return []
        insertion = addition.encode("utf-8")
        if args.named_children:
            insertion = b", " + insertion
        return [
            Edit(
                start_byte=args.end_byte - 1,
                end_byte=args.end_byte - 1,
                replacement=insertion,
                rationale=f"insert required argument {addition}",
            )
        ]


def default_registry(
    replacements: dict[str, str] | None = None,
    required_parameters: dict[str, str] | None = None,
) -> list[Codemod]:
    """Return the built-in codemods, highest precision first."""
    return [
        RenameKeywordArgument(),
        RenameDictKey(),
        ReplaceStringLiteral(replacements or {}),
        InsertRequiredKeywordArgument(required_parameters),
    ]


def plan_edits(finding: Finding, src: bytes, registry: list[Codemod]) -> tuple[str, list[Edit]]:
    """Find the first codemod that can migrate a finding.

    Returns:
        ``(codemod_name, edits)``, or ``("", [])`` when no codemod applies. An empty result is
        a normal outcome: the finding becomes an alert or an issue instead of a pull request.
    """
    for codemod in registry:
        if finding.change_type not in codemod.change_types:
            continue
        edits = codemod.plan(finding, src)
        if edits:
            return codemod.name, edits
    return "", []


def _key_token(src: bytes, start: int, end: int, lang: tsutil.Lang):
    """Return the token a dict-key rename should replace.

    A computed key replaces the string inside the brackets. A shorthand property
    is the identifier itself. An ordinary pair replaces its key.
    """
    pair = _node_at(src, start, end, "pair", lang)
    if pair is not None:
        key = pair.child_by_field_name("key")
        if key is not None and key.type == "computed_property_name":
            return next((child for child in key.named_children if child.type == "string"), None)
        return key
    tree = tsutil.parse(src, lang)
    direct = tree.root_node.descendant_for_byte_range(start, max(start, end - 1))
    while direct is not None and direct.type != "shorthand_property_identifier":
        direct = direct.parent
    return direct


def _node_at(
    src: bytes,
    start: int,
    end: int,
    node_type: str,
    lang: tsutil.Lang = "python",
):
    """Return the node of ``node_type`` covering a byte range, searching outwards.

    The scorer records the range of the matched node, but a codemod sometimes needs its
    parent (the ``pair`` around a dict key, say), so walk up until the type matches.
    """
    tree = tsutil.parse(src, lang)
    node = tree.root_node.descendant_for_byte_range(start, max(start, end - 1))
    while node is not None and node.type != node_type:
        node = node.parent
    return node
