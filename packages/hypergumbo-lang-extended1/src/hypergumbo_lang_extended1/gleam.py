# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gleam language analyzer using tree-sitter.

This module provides static analysis for Gleam source code, extracting symbols
(functions, types, type aliases) and edges (imports, calls).

Gleam is a type-safe functional programming language for the Erlang VM (BEAM)
and JavaScript. It emphasizes simplicity, correctness, and friendly error messages.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Collect all symbols (functions, types, type aliases)
2. Pass 2: Extract import edges and call edges

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Gleam-specific extraction
logic.

Key constructs extracted:
- function: Public and private function declarations
- type_definition: Custom types with constructors (similar to enums/ADTs),
  emitted as kind ``type``
- type_alias: Type aliases, emitted as kind ``type_alias``
- import: Module imports
- function_call: Direct and qualified function calls

Every symbol carries meta ``is_public`` (``pub`` present); custom types add
``constructor_count`` and type aliases add ``is_alias=True``. A bare call
``fn(x)`` goes through the shared lookup (``NameResolver.lookup``,
ADR-0064). Gleam makes a name callable unqualified only by declaring it in
the module or importing it by name (``import util.{helper}``), so a name the
file imports that way carries its module's file (``util.gleam``) as the
call site's ``path_hint``: among several declarations it binds the one in
that file (``resolved_by`` ``import``) and never the caller's own namesake.
Without one, a name one declaration in the run holds binds it (``name``);
several bind only the one in the caller's own file (``same_file``); else
the call is a refused tie. A refused tie and a name nothing declares both
become an unresolved edge. An import renamed with ``as`` gives no hint. A
qualified call ``mod.fn(x)`` is always emitted unresolved (via
``make_unresolved_edge``, target ``mod.fn``): the module qualifier is not
resolved against imports.

Kinds and identity (WI-lilab, stable-id scheme v19): a custom type is kind
``type`` and an alias ``type_alias``, the registered kinds (ADR-0027) the
sibling analyzers of the same construct report (Elm, PureScript and OCaml
emit ``type`` for a custom/data type; PureScript and Rust emit
``type_alias``). They were ``class`` and ``type``: a custom type is an
algebraic data type built by its constructors, with no methods and no
inheritance, and ``class`` also put it among ``type_like_kind_names``, where
Elm's equal construct is not. The stable id hashes the Symbol's kind; it hashed ``fn`` for a function
before v19 (the two type words it hashed were already ``type`` and
``type_alias``, so those stable ids did not move; their node ids did).
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    SymbolsAt,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("gleam")


def is_gleam_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Gleam support is available."""
    return _analyzer._check_grammar_available()


def find_gleam_files(root: Path) -> Iterator[Path]:
    """Find all Gleam files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier name from a node's children."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_type_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the type name from a type_definition node."""
    for child in node.children:
        if child.type == "type_name":
            for subchild in child.children:
                if subchild.type == "type_identifier":
                    return _get_node_text(subchild)
    return None  # pragma: no cover


def _is_public(node: "tree_sitter.Node") -> bool:
    """Check if a declaration is public (has visibility_modifier 'pub')."""
    for child in node.children:
        if child.type == "visibility_modifier":
            return _get_node_text(child) == "pub"
    return False


def _extract_function_params(node: "tree_sitter.Node") -> list[str]:
    """Extract parameter names from a function node."""
    params = []
    for child in node.children:
        if child.type == "function_parameters":
            for param_child in child.children:
                if param_child.type == "function_parameter":
                    for param_part in param_child.children:
                        if param_part.type == "identifier":
                            params.append(_get_node_text(param_part))
                            break
    return params


def _extract_return_type(node: "tree_sitter.Node") -> Optional[str]:
    """Extract return type from a function node."""
    saw_arrow = False
    for child in node.children:
        if child.type == "->":
            saw_arrow = True
        elif saw_arrow and child.type == "type":
            return _get_node_text(child).strip()
    return None


def _count_constructors(node: "tree_sitter.Node") -> int:
    """Count data constructors in a type_definition."""
    for child in node.children:
        if child.type == "data_constructors":
            return sum(1 for c in child.children if c.type == "data_constructor")
    return 0  # pragma: no cover


def _find_enclosing_function(
    node: "tree_sitter.Node", functions_at: SymbolsAt,
) -> Optional[NodeId]:
    """The id of the enclosing function: the symbol its declaration node
    declares, found by POSITION (two functions of one name on one line are
    two symbols, ``@<column>`` on the later)."""
    current = node.parent
    while current is not None:
        if current.type == "function":
            name = _get_identifier(current)
            if name:
                sym = symbol_declared_by(current, functions_at)
                return sym.id if sym is not None else None
        current = current.parent
    return None  # pragma: no cover


def _unqualified_import_hints(root: "tree_sitter.Node") -> dict[str, str]:
    """Each name a file imports unqualified -> its module's file, as a path hint.

    ``import util.{helper}`` makes ``helper`` callable bare and says it is
    ``util``'s: the hint is ``util.gleam`` (``gleam/io`` -> ``gleam/io.gleam``),
    matched as a substring of a declaration's path. A plain ``import util``
    makes no name callable bare, a ``type`` import is no function, and a name
    renamed with ``as`` is called by a name nothing declares, so none of
    those gives a hint.
    """
    hints: dict[str, str] = {}
    for node in root.children:
        if node.type != "import":
            continue
        module = next((c for c in node.children if c.type == "module"), None)
        lists = [c for c in node.children if c.type == "unqualified_imports"]
        if module is None or not lists:
            continue
        hint = _get_node_text(module) + ".gleam"
        for item in lists[0].children:
            parts = [c.type for c in item.children]
            if item.type == "unqualified_import" and parts == ["identifier"]:
                hints[_get_node_text(item.children[0])] = hint
    return hints


# ---------------------------------------------------------------------------
# GleamAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


class GleamAnalyzer(TreeSitterAnalyzer):
    """Gleam language analyzer using tree-sitter-language-pack."""

    lang = "gleam"
    file_patterns: ClassVar[list[str]] = ["*.gleam"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "gleam"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract function, type, and type alias symbols from Gleam."""
        analysis = FileAnalysis()
        # WI-bokab (v7): file-identity anchor for this file's symbols. ``rel_path`` is the
        # repo-relative path (the base-class extract signature). Folded into
        # compute_stable_id's containing slot so same-name functions/types/aliases in
        # different files hash distinctly. Computed once and threaded through the recursion.
        file_anchor = self._file_anchor(rel_path)
        self._extract_symbols_recursive(
            tree.root_node, rel_path, run.execution_id, analysis, file_anchor,
        )
        return analysis

    def _extract_symbols_recursive(
        self, node: "tree_sitter.Node", rel_path: str, run_id: str,
        analysis: FileAnalysis, file_anchor: str,
    ) -> None:
        """Recursively extract symbols from Gleam AST."""
        if node.type == "function":
            name = _get_identifier(node)
            if name:
                params = _extract_function_params(node)
                return_type = _extract_return_type(node)
                is_pub = _is_public(node)

                signature = f"fn({', '.join(params)})"
                if return_type:
                    signature += f" -> {return_type}"

                sym = Symbol(
                    id=make_symbol_id("gleam", rel_path, node.start_point[0]+1, node.end_point[0]+1, name, "function"),
                    stable_id=self.compute_stable_id(node, kind="function", name=name, file_stable_id=file_anchor),
                    name=name,
                    kind="function",
                    language="gleam",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    signature=signature,
                    meta={"is_public": is_pub},
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "gleam"),
                    line_span=node.end_point[0] - node.start_point[0] + 1,
                )
                analysis.add_symbol(sym, node)
                analysis.symbol_by_name[name] = sym

        elif node.type == "type_definition":
            name = _get_type_name(node)
            if name:
                constructor_count = _count_constructors(node)
                is_pub = _is_public(node)
                sym = Symbol(
                    id=make_symbol_id("gleam", rel_path, node.start_point[0]+1, node.end_point[0]+1, name, "type"),
                    stable_id=self.compute_stable_id(node, kind="type", name=name, file_stable_id=file_anchor),
                    name=name,
                    kind="type",
                    language="gleam",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    meta={"is_public": is_pub, "constructor_count": constructor_count},
                )
                analysis.add_symbol(sym, node)

        elif node.type == "type_alias":
            name = _get_type_name(node)
            if name:
                is_pub = _is_public(node)
                sym = Symbol(
                    id=make_symbol_id("gleam", rel_path, node.start_point[0]+1, node.end_point[0]+1, name, "type_alias"),
                    stable_id=self.compute_stable_id(node, kind="type_alias", name=name, file_stable_id=file_anchor),
                    name=name,
                    kind="type_alias",
                    language="gleam",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    meta={"is_public": is_pub, "is_alias": True},
                )
                analysis.add_symbol(sym, node)

        # Recursively process children
        for child in node.children:
            self._extract_symbols_recursive(child, rel_path, run_id, analysis, file_anchor)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract import and call edges from Gleam."""
        edges: list[Edge] = []
        # Callers by declaration POSITION (:func:`symbols_at`), not a rebuilt id.
        functions_at = symbols_at([
            s for s in self.file_symbols(local_symbols) if s.kind in ("function",)
        ])
        self._extract_edges_recursive(
            tree.root_node, rel_path, run.execution_id, resolver, edges,
            functions_at, _unqualified_import_hints(tree.root_node),
        )
        return edges

    def _extract_edges_recursive(
        self, node: "tree_sitter.Node", rel_path: str, run_id: str,
        resolver: "NameResolver", edges: list[Edge],
        functions_at: SymbolsAt, import_hints: dict[str, str],
    ) -> None:
        """Recursively extract edges from Gleam AST."""
        if node.type == "import":
            for child in node.children:
                if child.type == "module":
                    import_path = _get_node_text(child)
                    line = node.start_point[0] + 1
                    edge = Edge.create(
                        # The file's node -> the module's stand-in (it was
                        # ``file:<path>`` -> ``gleam:import:<module>``, no
                        # id at either end, WI-tatop).
                        src=make_file_id("gleam", rel_path),
                        dst=make_module_import_dst("gleam", import_path),
                        edge_type="imports",
                        line=line,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        evidence_type="ast_import",
                        evidence_lang="gleam",
                    )
                    edges.append(edge)

        elif node.type == "function_call":
            caller_id = _find_enclosing_function(node, functions_at)
            if caller_id:
                callee_name = None
                is_qualified = False

                for child in node.children:
                    if child.type == "identifier":
                        callee_name = _get_node_text(child)
                        break
                    elif child.type == "field_access":
                        is_qualified = True
                        parts = []
                        for subchild in child.children:
                            if subchild.type == "identifier":
                                parts.append(_get_node_text(subchild))
                            elif subchild.type == "label":
                                parts.append(_get_node_text(subchild))
                        if parts:
                            callee_name = ".".join(parts)
                        break

                if callee_name:
                    if is_qualified:
                        edge = make_unresolved_edge(
                            "gleam", caller_id, callee_name,
                            node.start_point[0] + 1,
                            PASS_ID, run_id,
                        )
                    else:
                        # The shared lookup (ADR-0064); a name the file
                        # imports unqualified names its module's file.
                        lookup = resolver.lookup(
                            callee_name, allow_suffix=False,
                            path_hint=import_hints.get(callee_name),
                            caller_path=rel_path,
                        )
                        if lookup.symbol is not None:
                            edge = Edge.create(
                                src=caller_id,
                                dst=lookup.symbol.id,
                                edge_type="calls",
                                line=node.start_point[0] + 1,
                                origin=PASS_ID,
                                origin_run_id=run_id,
                                evidence_type="ast_call_direct",
                                evidence_lang="gleam",
                                resolved_by=lookup.resolved_by,
                            )
                        else:
                            edge = make_unresolved_edge(
                                "gleam", caller_id, callee_name,
                                node.start_point[0] + 1,
                                PASS_ID, run_id,
                            )
                    edges.append(edge)

        # Recursively process children
        for child in node.children:
            self._extract_edges_recursive(
                child, rel_path, run_id, resolver, edges, functions_at, import_hints,
            )


_analyzer = GleamAnalyzer()


@register_analyzer("gleam", language_state="no_taxonomy_spec")  # WI-futin
def analyze_gleam(repo_root: Path) -> AnalysisResult:
    """Analyze Gleam source files in a repository."""
    return _analyzer.analyze(repo_root)
