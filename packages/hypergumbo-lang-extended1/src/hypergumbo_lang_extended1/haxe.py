# SPDX-License-Identifier: AGPL-3.0-or-later
"""Haxe language analyzer using tree-sitter.

This module provides static analysis for Haxe source code, extracting symbols
(classes, interfaces, functions) and call edges.

Haxe is a high-level, cross-platform programming language and compiler that
can compile to many target platforms including JavaScript, C++, C#, Java,
Python, Lua, PHP, Flash, and HashLink bytecode.

Implementation approach:
- Uses TreeSitterAnalyzer base class for two-pass orchestration
- Uses tree-sitter-language-pack for Haxe grammar
- Handles classes, interfaces, functions, and method calls
- Filters a built-in/stdlib name set (`_BUILTINS`: trace/Math/Std/Array/String
  builtins) so those calls do not generate edges
- Emits unresolved-external call edges (confidence 0.50) for callees not
  resolvable to a project symbol; abstract classes are flagged via
  `meta['is_abstract']`

Key constructs extracted:
- class Name { ... } - class definitions
- interface Name { ... } - interface definitions
- function name(args): Type - function definitions
- name(args) - function calls
- obj.method(args) - method calls

Identity (WI-lilab, stable-id scheme v19): every stable id hashes the kind
its Symbol reports. A function hashed the role word ``fn``; it hashes
``function`` now. Classes and interfaces already hashed their own kind.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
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

PASS_ID = make_pass_id("haxe")


def find_haxe_files(root: Path) -> Iterator[Path]:
    """Find all Haxe files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier child of a node."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_function_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a function_declaration node."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
        elif child.type == "new":
            return "new"
    return None  # pragma: no cover


def _get_function_params(node: "tree_sitter.Node") -> list[str]:
    """Get parameter names from a function_declaration node."""
    params = []
    for child in node.children:
        if child.type == "function_arg":
            for arg_child in child.children:
                if arg_child.type == "identifier":
                    params.append(_get_node_text(arg_child))
                    break
    return params


def _get_return_type(node: "tree_sitter.Node") -> Optional[str]:
    """Get the return type from a function_declaration node."""
    found_paren = False
    for child in node.children:
        if child.type == ")":
            found_paren = True
        elif found_paren and child.type == "type":
            for type_child in child.children:
                if type_child.type == "identifier":
                    return _get_node_text(type_child)
            return _get_node_text(child)  # pragma: no cover
    return None


def _is_public(node: "tree_sitter.Node") -> bool:
    """Check if a node has public visibility."""
    for child in node.children:
        if child.type == "public":
            return True
    return False


def _is_static(node: "tree_sitter.Node") -> bool:
    """Check if a function is static."""
    for child in node.children:
        if child.type == "static":
            return True
    return False


def _get_call_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a call_expression node."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
        elif child.type == "member_expression":
            for member_child in reversed(child.children):
                if member_child.type == "identifier":
                    return _get_node_text(member_child)
    return None  # pragma: no cover


# Haxe built-in functions that should not generate call edges
_BUILTINS = frozenset({
    "trace", "haxe", "Type",
    "Math", "abs", "floor", "ceil", "round", "sqrt",
    "sin", "cos", "tan", "min", "max", "pow", "log",
    "String", "charAt", "charCodeAt", "indexOf",
    "lastIndexOf", "split", "substr", "substring",
    "toLowerCase", "toUpperCase", "toString",
    "Array", "push", "pop", "shift", "unshift",
    "concat", "join", "slice", "splice", "sort",
    "reverse", "filter", "map", "length",
    "Std", "int", "parseFloat", "parseInt", "is",
    "string", "random",
    "Lambda", "array", "exists", "find",
})


def _find_enclosing_context(
    node: "tree_sitter.Node", functions_at: SymbolsAt,
) -> tuple[Optional[NodeId], Optional[str]]:
    """Find the enclosing function and class for a node.

    Returns:
        Tuple of (function_id, class_name). function_id is the stable ID
        of the enclosing function (the symbol its declaration node declares,
        found by POSITION: two functions of one name on one line are two
        symbols), class_name is the name of the enclosing class (if any).
    """
    current = node.parent
    func_name = None
    func_node = None
    class_name = None

    while current is not None:
        if current.type == "function_declaration":
            if func_name is None:
                func_name = _get_function_name(current)
                func_node = current
        elif current.type in ("class_declaration", "interface_declaration"):
            if class_name is None:
                class_name = _get_identifier(current)
        current = current.parent

    if func_name and func_node is not None:
        sym = symbol_declared_by(func_node, functions_at)
        return (sym.id if sym is not None else None), class_name
    return None, class_name  # pragma: no cover


class HaxeAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Haxe source files using TreeSitterAnalyzer base class."""

    lang = "haxe"
    file_patterns: ClassVar[list[str]] = ["*.hx"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "haxe"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract class, interface, and function symbols from a Haxe file."""
        analysis = FileAnalysis()
        rel_parts = Path(rel_path).parts
        repo_root = file_path
        for _ in rel_parts:
            repo_root = repo_root.parent

        # WI-bokab (v7): file-identity anchor for this file's symbols. ``rel_path`` is
        # the repo-relative path threaded into extract_symbols_from_file. Folded into
        # compute_stable_id's containing slot so same-name classes/interfaces/functions
        # in different files hash distinctly. Computed once and reused across the
        # recursive walk (every symbol in this file shares the same anchor).
        file_stable_id = self._file_anchor(rel_path)

        self._extract_symbols_recursive(
            tree.root_node, file_path, repo_root, rel_path, run, analysis, None,
            file_stable_id,
        )
        return analysis

    def _extract_symbols_recursive(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        rel_path: str, run: "AnalysisRun", analysis: FileAnalysis,
        current_class: Optional[str], file_stable_id: str,
    ) -> None:
        """Extract symbols from a syntax tree node recursively."""
        if node.type == "class_declaration":
            name = _get_identifier(node)
            if name:
                is_abstract = any(c.type == "abstract" for c in node.children)

                sym = Symbol(
                    id=make_symbol_id("haxe", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "class"),
                    stable_id=self.compute_stable_id(node, kind="class", name=name, file_stable_id=file_stable_id),
                    name=name,
                    kind="class",
                    language="haxe",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"is_abstract": is_abstract},
                )
                analysis.add_symbol(sym, node)

                for child in node.children:
                    self._extract_symbols_recursive(
                        child, path, repo_root, rel_path, run, analysis, name,
                        file_stable_id,
                    )
                return

        elif node.type == "interface_declaration":
            name = _get_identifier(node)
            if name:
                sym = Symbol(
                    id=make_symbol_id("haxe", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "interface"),
                    stable_id=self.compute_stable_id(node, kind="interface", name=name, file_stable_id=file_stable_id),
                    name=name,
                    kind="interface",
                    language="haxe",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                )
                analysis.add_symbol(sym, node)

                for child in node.children:
                    self._extract_symbols_recursive(
                        child, path, repo_root, rel_path, run, analysis, name,
                        file_stable_id,
                    )
                return

        elif node.type == "function_declaration":
            name = _get_function_name(node)
            if name:
                params = _get_function_params(node)
                return_type = _get_return_type(node)
                is_pub = _is_public(node)
                is_stat = _is_static(node)

                qualified_name = f"{current_class}.{name}" if current_class else name

                type_str = return_type if return_type else "Void"
                signature = f"function {name}({', '.join(params)}): {type_str}"

                sym = Symbol(
                    id=make_symbol_id("haxe", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, qualified_name, "function"),
                    stable_id=self.compute_stable_id(node, kind="function", name=qualified_name, file_stable_id=file_stable_id),
                    name=qualified_name,
                    kind="function",
                    language="haxe",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=signature,
                    meta={
                        "param_count": len(params),
                        "is_public": is_pub,
                        "is_static": is_stat,
                        "class": current_class,
                    },
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "haxe"),
                    line_span=node.end_point[0] - node.start_point[0] + 1,
                )
                analysis.add_symbol(sym, node)
                analysis.symbol_by_name[qualified_name] = sym
            return  # Don't recurse into function bodies for symbol extraction

        # Recursively process children
        for child in node.children:
            self._extract_symbols_recursive(
                child, path, repo_root, rel_path, run, analysis, current_class,
                file_stable_id,
            )

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call edges from a Haxe file."""
        edges: list[Edge] = []
        rel_parts = Path(rel_path).parts
        repo_root = file_path
        for _ in rel_parts:
            repo_root = repo_root.parent

        # Callers by declaration POSITION (:func:`symbols_at`), not a rebuilt id.
        functions_at = symbols_at([
            s for s in self.file_symbols(local_symbols) if s.kind == "function"
        ])
        self._extract_edges_recursive(
            tree.root_node, file_path, repo_root, global_symbols, run, edges,
            functions_at,
        )
        return edges

    def _extract_edges_recursive(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        global_symbols: dict[str, Symbol], run: "AnalysisRun", edges: list[Edge],
        functions_at: SymbolsAt,
    ) -> None:
        """Extract edges from a syntax tree node recursively."""
        if node.type == "call_expression":
            has_new = any(c.type == "new" for c in node.children)
            if not has_new:
                call_name = _get_call_name(node)
                if call_name and call_name not in _BUILTINS:
                    caller_id, enclosing_class = _find_enclosing_context(
                        node, functions_at,
                    )
                    if caller_id:
                        callee_id = None
                        # A hit on ``Class.name``: the key is built from the
                        # enclosing class (the receiver, if any, is not read).
                        _by = resolved_by.OWN_TYPE
                        if enclosing_class:
                            qualified_name = f"{enclosing_class}.{call_name}"
                            callee_sym = global_symbols.get(qualified_name)
                            callee_id = callee_sym.id if callee_sym else None

                        if callee_id is None:
                            callee_sym = global_symbols.get(call_name)
                            callee_id = callee_sym.id if callee_sym else None
                            _by = resolved_by.NAME

                        if callee_id is not None:
                            edge = Edge.create(
                                src=caller_id,
                                dst=callee_id,
                                edge_type="calls",
                                line=node.start_point[0] + 1,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="ast_call_direct",
                                evidence_lang="haxe",
                                resolved_by=_by,
                            )
                        else:
                            edge = make_unresolved_edge(
                                "haxe", caller_id, call_name,
                                node.start_point[0] + 1,
                                PASS_ID, run.execution_id,
                            )
                        edges.append(edge)

        # Recursively process children
        for child in node.children:
            self._extract_edges_recursive(
                child, path, repo_root, global_symbols, run, edges, functions_at,
            )


_analyzer = HaxeAnalyzer()


def is_haxe_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Haxe support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("haxe", language_state="no_taxonomy_spec")  # WI-futin
def analyze_haxe(repo_root: Path) -> AnalysisResult:
    """Analyze Haxe source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
