# SPDX-License-Identifier: AGPL-3.0-or-later
"""Janet language analyzer using tree-sitter.

This module provides static analysis for Janet source code, extracting symbols
(functions, variables) and edges (calls).

Janet is a functional and imperative programming language with Lisp-like syntax,
designed for embedding and scripting. It features easy interop with C, a simple
build system, and first-class functions.

Implementation approach:
- Uses TreeSitterAnalyzer base class for two-pass orchestration
- Uses tree-sitter-language-pack for Janet grammar
- Handles Janet-specific constructs like defn, def, and tuple calls

Key constructs extracted:
- (defn name [args] body) - function definitions: the grammar's
  ``extra_defs`` node covers defn, defn-, defmacro and varfn, all emitted
  as kind ``function``
- (def name value) - variable definitions
- (name args) - function calls (tuples)

Call edges: the callee is looked up by its head text through the shared
lookup (``NameResolver.lookup``). One declaration of the name in the run
binds it (``resolved_by`` ``name``); several bind only the one in the
caller's own file (``same_file``), else the call is a refused tie (ADR-0064:
an unresolved call beats a guess). The analyzer reads no ``use`` / ``import``,
so a name two other files declare stays unresolved. A refused tie and a name
nothing declares both become an unresolved edge.

Identity (WI-lilab, stable-id scheme v19): the stable id hashes the kind the
Symbol reports (``function``, ``variable``), the word the node id's kind
slot carries; it hashed the role words ``fn`` and ``var`` before.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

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

PASS_ID = make_pass_id("janet")


def find_janet_files(root: Path) -> Iterator[Path]:
    """Find all Janet files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)



def _get_function_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from an extra_defs node."""
    for child in node.children:
        if child.type == "symbol":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_function_params(node: "tree_sitter.Node") -> list[str]:
    """Get parameters from an extra_defs node."""
    params = []
    for child in node.children:
        if child.type == "parameters":
            for param_child in child.children:
                if param_child.type == "symbol":
                    params.append(_get_node_text(param_child))
    return params


def _get_variable_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the variable name from a def node."""
    for child in node.children:
        if child.type == "symbol":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_call_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a tuple call."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if children and children[0].type == "symbol":
        return _get_node_text(children[0])
    return None  # pragma: no cover


# Janet special forms and builtins that should not generate call edges
_SPECIAL_FORMS = frozenset({
    "defn", "def", "var", "let", "if", "do", "fn", "quote",
    "quasiquote", "unquote", "splice", "while", "break",
    "set", "upscope", "try", "propagate", "cond", "case",
    "match", "label", "return", "defer", "for", "loop",
    "each", "eachk", "eachp", "comptime", "compwhen",
    "import", "use", "require", "short-fn", "seq", "generate",
})

_BUILTINS = frozenset({
    "+", "-", "*", "/", "%", "=", "<", ">", "<=", ">=",
    "not", "and", "or", "nil?", "true?", "false?",
    "number?", "string?", "symbol?", "keyword?", "function?",
    "array?", "tuple?", "table?", "struct?", "buffer?",
    "first", "last", "get", "put", "in", "length", "empty?",
    "keys", "values", "pairs", "map", "filter", "reduce",
    "apply", "partial", "identity", "comp", "juxt",
    "print", "pp", "printf", "string", "keyword", "symbol",
    "int", "float", "array", "tuple", "table", "struct",
    "error", "assert", "type", "describe", "doc",
})


def _find_enclosing_function(
    node: "tree_sitter.Node", functions_at: SymbolsAt,
) -> Optional[NodeId]:
    """The id of the enclosing function: the symbol its declaration node
    declares, found by POSITION (two functions of one name on one line are
    two symbols, ``@<column>`` on the later)."""
    current = node.parent
    while current is not None:
        if current.type == "extra_defs":
            name = _get_function_name(current)
            if name:
                sym = symbol_declared_by(current, functions_at)
                return sym.id if sym is not None else None
        current = current.parent
    return None  # pragma: no cover


class JanetAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Janet source files using TreeSitterAnalyzer base class."""

    lang = "janet"
    file_patterns: ClassVar[list[str]] = ["*.janet"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "janet"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract function and variable symbols from a Janet file."""
        analysis = FileAnalysis()
        repo_root = file_path.parent
        # Compute repo_root from file_path and rel_path
        rel_parts = Path(rel_path).parts
        repo_root = file_path
        for _ in rel_parts:
            repo_root = repo_root.parent

        # WI-bokab (v7): file-identity anchor for this file's symbols. ``rel_path``
        # is the repo-relative path (the named parameter threaded from analyze()), so
        # folding it into compute_stable_id's containing slot makes same-(kind, name,
        # qualified_name) symbols in different files hash distinctly — additive, since
        # tree-sitter producers carry no enclosing-scope containing today.
        file_stable_id = self._file_anchor(rel_path)
        self._extract_symbols_recursive(
            tree.root_node, file_path, repo_root, rel_path, run, analysis,
            file_stable_id,
        )
        return analysis

    def _extract_symbols_recursive(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        rel_path: str, run: "AnalysisRun", analysis: FileAnalysis,
        file_stable_id: str,
    ) -> None:
        """Extract symbols from a syntax tree node recursively."""
        if node.type == "extra_defs":
            name = _get_function_name(node)
            if name:
                params = _get_function_params(node)
                signature = f"(defn {name} [{' '.join(params)}] ...)"

                sym = Symbol(
                    id=make_symbol_id("janet", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "function"),
                    stable_id=self.compute_stable_id(
                        node, kind="function", name=name,
                        file_stable_id=file_stable_id,
                    ),
                    name=name,
                    kind="function",
                    language="janet",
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
                    meta={"param_count": len(params)},
                    # INV-loguk: homoiconic head-symbol CC (tuple-headed forms +
                    # dedicated if/while nodes); LOC from span.
                    cyclomatic_complexity=compute_cyclomatic_complexity(
                        node, "janet",
                    ),
                    line_span=node.end_point[0] - node.start_point[0] + 1,
                )
                analysis.add_symbol(sym, node)
                analysis.symbol_by_name[name] = sym
            return  # Don't process children of function definitions

        elif node.type == "def":
            name = _get_variable_name(node)
            if name:
                sym = Symbol(
                    id=make_symbol_id("janet", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "variable"),
                    stable_id=self.compute_stable_id(
                        node, kind="variable", name=name,
                        file_stable_id=file_stable_id,
                    ),
                    name=name,
                    kind="variable",
                    language="janet",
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
            return  # Don't process children of variable definitions

        # Recursively process children
        for child in node.children:
            self._extract_symbols_recursive(
                child, path, repo_root, rel_path, run, analysis,
                file_stable_id,
            )

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call edges from a Janet file."""
        edges: list[Edge] = []
        # Callers by declaration POSITION (:func:`symbols_at`), not a rebuilt id.
        functions_at = symbols_at([
            s for s in self.file_symbols(local_symbols) if s.kind in ("function",)
        ])
        self._extract_edges_recursive(
            tree.root_node, rel_path, resolver,
            run, edges,
            functions_at,
        )
        return edges

    def _extract_edges_recursive(
        self, node: "tree_sitter.Node", rel_path: str,
        resolver: "NameResolver", run: "AnalysisRun", edges: list[Edge],
        functions_at: SymbolsAt,
    ) -> None:
        """Extract edges from a syntax tree node recursively."""
        if node.type == "tuple":
            call_name = _get_call_name(node)
            if call_name:
                if call_name not in _SPECIAL_FORMS and call_name not in _BUILTINS:
                    caller_id = _find_enclosing_function(node, functions_at)
                    if caller_id:
                        # The shared lookup: a name several files declare
                        # binds only the caller's own (ADR-0064).
                        lookup = resolver.lookup(
                            call_name, allow_suffix=False, caller_path=rel_path,
                        )
                        if lookup.symbol is not None:
                            edge = Edge.create(
                                src=caller_id,
                                dst=lookup.symbol.id,
                                edge_type="calls",
                                line=node.start_point[0] + 1,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="ast_call_direct",
                                evidence_lang="janet",
                                resolved_by=lookup.resolved_by,
                            )
                        else:
                            edge = make_unresolved_edge(
                                "janet", caller_id, call_name,
                                node.start_point[0] + 1,
                                PASS_ID, run.execution_id,
                            )
                        edges.append(edge)

        # Recursively process children
        for child in node.children:
            self._extract_edges_recursive(
                child, rel_path, resolver, run, edges,
                functions_at,
            )


_analyzer = JanetAnalyzer()


def is_janet_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Janet support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("janet", language_state="no_taxonomy_spec")  # WI-futin
def analyze_janet(repo_root: Path) -> AnalysisResult:
    """Analyze Janet source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
