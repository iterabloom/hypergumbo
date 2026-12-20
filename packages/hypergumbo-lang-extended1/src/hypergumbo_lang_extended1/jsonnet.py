# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jsonnet configuration language analyzer.

This module analyzes Jsonnet files (.jsonnet, .libsonnet) using tree-sitter.
Jsonnet is a data templating language used for configuration management,
especially with Kubernetes (Ksonnet, Tanka), Grafana, and other systems.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
- Pass 1: Collect symbols (local functions, local variables, object methods,
  object fields)
- Pass 2: Extract edges (function calls, imports)

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Jsonnet-specific extraction
logic.

Symbol Types
------------
- function: Local function definitions (local add(a, b) = ...)
- variable: Local variable bindings (local x = ...)
- method: Object method definitions (greet():: "Hello")
- field: Object field definitions (name: "value")

Every stable_id hashes the object fields and local bindings enclosing the
symbol (``_jsonnet_scope_slot``; INV-fabih), empty for the root object's.

Edge Types
----------
- calls: Function/method invocations
- imports: Import relationships between files

Edge details
------------
- Every edge starts at the file-level pseudo-node
  ``jsonnet:<path>:1-1:file:file`` (``make_file_id``), not at the enclosing
  function or method.
- A call whose first dotted segment is in ``JSONNET_BUILTINS`` (``std``,
  ``self``, ``super``, ``$``, ...) emits no edge.
- The callee is looked up by the last dotted segment of its name
  (``obj.method`` -> ``method``) in a name -> id table built from
  ``global_symbols`` (confidence 1.0). An unmatched call gets the synthetic
  dst ``jsonnet:unresolved:0-0:<name>:unresolved`` at confidence 0.6.
- Call edges carry evidence type ``tree_sitter``; import edges point at
  ``jsonnet:<path>:0-0:module:module`` (``make_module_import_dst``) with
  evidence type ``import``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    ancestor_labels,
    FileAnalysis,
    find_child_by_type,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    TreeSitterAnalyzer,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import nested_qualified_name
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("jsonnet")

# Built-in Jsonnet functions to filter from edges
JSONNET_BUILTINS = frozenset({
    # Standard library functions
    "std", "self", "super", "$",
    # Type functions
    "type", "isArray", "isBoolean", "isFunction", "isNumber",
    "isObject", "isString", "length",
    # String functions
    "codepoint", "char", "substr", "findSubstr", "startsWith",
    "endsWith", "stripChars", "lstripChars", "rstripChars",
    "split", "splitLimit", "strReplace", "asciiUpper", "asciiLower",
    "stringChars", "format", "escapeStringBash", "escapeStringDollars",
    "escapeStringJson", "escapeStringPython", "escapeStringXml",
    # Numeric functions
    "abs", "sign", "max", "min", "pow", "exp", "log", "exponent",
    "mantissa", "floor", "ceil", "sqrt", "sin", "cos", "tan",
    "asin", "acos", "atan", "round", "mod", "clamp",
    # Array functions
    "makeArray", "count", "find", "map", "mapWithKey", "flatMap",
    "filter", "foldl", "foldr", "range", "repeat", "slice",
    "member", "sort", "uniq", "set", "setInter", "setUnion", "setDiff",
    "setMember", "all", "any", "sum", "avg", "contains", "remove",
    "removeAt", "reverse", "join", "lines", "deepJoin",
    # Object functions
    "get", "objectHas", "objectHasAll", "objectFields",
    "objectFieldsAll", "objectValues", "objectValuesAll",
    "objectKeysValues", "objectKeysValuesAll", "mapWithIndex",
    "prune", "equals", "mergePatch",
    # Encoding functions
    "manifestIni", "manifestPython", "manifestPythonVars",
    "manifestJsonEx", "manifestJson", "manifestYamlDoc",
    "manifestYamlStream", "manifestXmlJsonml", "manifestTomlEx",
    "parseJson", "parseYaml", "encodeUTF8", "decodeUTF8",
    "base64", "base64Decode", "base64DecodeBytes", "md5", "sha1",
    "sha256", "sha512", "sha3",
    # Other
    "assertEqual", "trace", "extVar", "native", "thisFile",
    "id", "objectHasEx",
    # Control
    "error", "assert",
})



def find_jsonnet_files(repo_root: Path) -> list[Path]:
    """Find all Jsonnet files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    return sorted(_analyzer._find_source_files(repo_root))


def _is_builtin(name: str) -> bool:
    """Check if a name is a built-in function."""
    base_name = name.split(".")[0]
    return base_name in JSONNET_BUILTINS


def _jsonnet_scope_slot(node: "tree_sitter.Node", name: str) -> str:
    """The qualified-name slot a Jsonnet stable_id hashes: the object fields and
    local bindings enclosing ``node`` (INV-fabih). Every symbol hashed an empty
    one, so ``inner`` in objects ``a: {...}`` and ``b: {...}`` tied and
    deleting ``a`` moved ``b.inner``; ``""`` for a symbol of the root object or
    a top-level local, which keeps its value."""
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type == "field":
            fieldname = find_child_by_type(n, "fieldname")
            ident = find_child_by_type(fieldname, "id") if fieldname is not None else None
        elif n.type == "bind":
            ident = find_child_by_type(n, "id")
        else:
            return None
        return _get_node_text(ident) if ident is not None else None
    return nested_qualified_name(ancestor_labels(node, label), name)


def _extract_symbols_recursive(
    node: "tree_sitter.Node", rel_path: str, analysis: FileAnalysis,
    analyzer: "JsonnetAnalyzer", file_stable_id: str,
) -> None:
    """Recursively extract symbols from a syntax tree.

    ``file_stable_id`` is the WI-bokab (v7) file-identity anchor
    (``analyzer._file_anchor(rel_path)``), computed once per file and threaded
    through the recursion so each symbol's stable_id folds in its declaring
    file — same-``(kind, name, qualified_name)`` symbols in different files
    then hash distinctly (the tree-sitter cross-file collision class).
    """
    if node.type == "bind":
        name = None
        is_function = False
        param_count = 0

        for child in node.children:
            if child.type == "id" and name is None:
                name = _get_node_text(child)
            elif child.type == "(":
                is_function = True
            elif child.type == "params":
                param_count = len([c for c in child.children if c.type == "param"])

        if name:
            kind = "function" if is_function else "variable"

            sym = Symbol(
                id=make_symbol_id("jsonnet", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, kind),
                stable_id=analyzer.compute_stable_id(
                    node, kind=kind, name=name,
                    qualified_name=_jsonnet_scope_slot(node, name),
                    file_stable_id=file_stable_id,
                ),
                name=name,
                kind=kind,
                language="jsonnet",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                meta={"param_count": param_count} if is_function else {},
                cyclomatic_complexity=(
                    compute_cyclomatic_complexity(node, "jsonnet")
                    if kind == "function" else None
                ),
                line_span=(
                    node.end_point[0] - node.start_point[0] + 1
                    if kind == "function" else None
                ),
            )
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[sym.name] = sym

    elif node.type == "field":
        field_name = None
        has_params = False
        param_count = 0
        is_hidden = False

        for child in node.children:
            if child.type == "fieldname":
                for subchild in child.children:
                    if subchild.type == "id":
                        field_name = _get_node_text(subchild)
                        break
            elif child.type == "params":
                has_params = True
                param_count = len([c for c in child.children if c.type == "param"])
            elif child.type == "::":
                is_hidden = True

        if field_name:
            kind = "method" if has_params else "field"

            sym = Symbol(
                id=make_symbol_id("jsonnet", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, field_name, kind),
                stable_id=analyzer.compute_stable_id(
                    node, kind=kind, name=field_name,
                    qualified_name=_jsonnet_scope_slot(node, field_name),
                    file_stable_id=file_stable_id,
                ),
                name=field_name,
                kind=kind,
                language="jsonnet",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                meta={
                    "hidden": is_hidden,
                    **({"param_count": param_count} if has_params else {}),
                },
                cyclomatic_complexity=(
                    compute_cyclomatic_complexity(node, "jsonnet")
                    if kind == "method" else None
                ),
                line_span=(
                    node.end_point[0] - node.start_point[0] + 1
                    if kind == "method" else None
                ),
            )
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[sym.name] = sym

    elif node.type == "import":
        # Cluster E sub-case (b) FOLD-clean-drop per audit-findings 0010:
        # the per-import Symbol was redundant with the imports Edge emitted
        # by ``_extract_edges_recursive`` (src=the file node, dst=the
        # canonical module-import id — both endpoints are independent
        # of any dropped Symbol id). Producer now emits only the Edge.
        pass

    for child in node.children:
        _extract_symbols_recursive(
            child, rel_path, analysis, analyzer, file_stable_id,
        )


def _extract_edges_recursive(
    node: "tree_sitter.Node", rel_path: str,
    symbol_registry: dict[str, str], run_id: str, edges: list[Edge],
) -> None:
    """Recursively extract edges from a syntax tree."""
    if node.type == "functioncall":
        call_name = None
        line = node.start_point[0] + 1

        for child in node.children:
            if child.type == "id":
                call_name = _get_node_text(child)
                break
            elif child.type == "fieldaccess":
                call_name = _get_node_text(child)
                break

        if call_name and not _is_builtin(call_name):
            base_name = call_name.split(".")[-1] if "." in call_name else call_name
            callee_id = symbol_registry.get(base_name)

            if callee_id:
                confidence = 1.0
                dst = callee_id
            else:
                confidence = 0.6
                # WI-bagon: well-formed 5-part dst (matches mainstream
                # convention); avoids the language='unresolved' sentinel
                # leak observed on alertmanager — 39 boundary nodes had
                # language='unresolved' from this 2-part shape.
                dst = f"jsonnet:unresolved:0-0:{call_name}:unresolved"

            edge = Edge.create(
                src=make_file_id("jsonnet", rel_path),
                dst=dst,
                edge_type="calls",
                line=line,
                origin=PASS_ID,
                origin_run_id=run_id,
                evidence_type="tree_sitter",
                confidence=confidence,
                evidence_lang="jsonnet",
                # The run-wide table, by the last segment of the name.
                resolved_by=resolved_by.NAME if callee_id else None,
            )
            edges.append(edge)

    elif node.type == "import":
        import_path = None
        for child in node.children:
            if child.type == "string":
                for subchild in child.children:
                    if subchild.type == "string_content":
                        import_path = _get_node_text(subchild)
                        break

        if import_path:
            # WI-bufar-pokam: both endpoints were 3-slot ids that fell to
            # finalize's ``<unknown>`` fallback; the file node and the
            # canonical module-import shape now.
            edge = Edge.create(
                src=make_file_id("jsonnet", rel_path),
                dst=make_module_import_dst("jsonnet", import_path),
                edge_type="imports",
                line=node.start_point[0] + 1,
                origin=PASS_ID,
                origin_run_id=run_id,
                # WI-radim: a jsonnet `import` statement is the "import" inference
                # pathway (already seeded 0.95), not the generic mechanism-label
                # "tree_sitter"; dropping confidence= derives the in-band value
                # (confidence_source=evidence_derived) instead of reserved 1.0.
                evidence_type="import",
                evidence_lang="jsonnet",
            )
            edges.append(edge)

    for child in node.children:
        _extract_edges_recursive(child, rel_path, symbol_registry, run_id, edges)


# ---------------------------------------------------------------------------
# JsonnetAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


class JsonnetAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Jsonnet configuration files using TreeSitterAnalyzer base class."""

    lang = "jsonnet"
    file_patterns: ClassVar[list[str]] = ["*.jsonnet", "*.libsonnet"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "jsonnet"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from a single Jsonnet file."""
        analysis = FileAnalysis()
        # WI-bokab (v7): compute the file-identity anchor once per file from the
        # repo-relative ``rel_path`` (the base helper normalizes + folds it).
        file_stable_id = self._file_anchor(rel_path)
        _extract_symbols_recursive(
            tree.root_node, rel_path, analysis, self, file_stable_id,
        )
        return analysis

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from a single Jsonnet file."""
        edges: list[Edge] = []

        # Build symbol registry (name -> id) from global symbols
        symbol_registry: dict[str, str] = {}
        for sym_name, sym in global_symbols.items():
            symbol_registry[sym_name] = sym.id

        _extract_edges_recursive(
            tree.root_node, rel_path, symbol_registry, run.execution_id, edges,
        )
        return edges


_analyzer = JsonnetAnalyzer()


def is_jsonnet_tree_sitter_available() -> bool:
    """Check if tree-sitter-jsonnet is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("jsonnet")
def analyze_jsonnet(repo_root: Path) -> AnalysisResult:
    """Analyze Jsonnet files in the repository.

    Args:
        repo_root: Root path of the repository to analyze

    Returns:
        AnalysisResult containing symbols and edges
    """
    return _analyzer.analyze(repo_root)
