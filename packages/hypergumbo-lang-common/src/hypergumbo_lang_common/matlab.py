# SPDX-License-Identifier: AGPL-3.0-or-later
"""MATLAB language analyzer using tree-sitter.

This module provides static analysis for MATLAB source code, extracting symbols
(functions, classes, methods) plus a per-class property/method count, and edges (calls).

MATLAB is a high-level language and interactive environment for numerical
computation, visualization, and programming, commonly used in engineering
and scientific research.

Uses TreeSitterAnalyzer base class for grammar checking and parser creation.
The analyze() method is fully overridden because MATLAB requires:
- Custom .m file disambiguation (Objective-C vs Wolfram vs MATLAB)
- Stateful symbol registry for cross-file call resolution
- Recursive AST traversal with class context tracking

Key constructs extracted:
- function_definition: function output = name(args)
- class_definition: classdef Name
- properties: counted per class and recorded in the class symbol's meta (property_count), not emitted as separate symbols
- methods: Method definitions within a class
- function_call: Direct function calls

A function nested in another hashes the enclosing functions' names beside its
own (INV-fabih); methods and file-level functions keep ``Class.name`` / ``name``.

Pass 1 collects symbols from every file and fills their docstrings with
``populate_docstrings_from_tree``. Each file's symbols join a ``FileAnalysis``
through ``add_symbol`` (a second same-name declaration on one line gets its
``@<column>``, ADR-0036 Ruling 1), and the shared shape step
(``stamp_shape_ids``) runs once per file, since this ``analyze()`` replaces the
base loop. A function's or method's ``shape_id`` (spec §6, for
``repeat-finder``; WI-gifak) is the skeleton of its ``function_definition``
(output, name, arguments, block), a class's that of its
``class_definition``. A method declared without a body (in a ``methods
(Abstract)`` block, or one defined in its own file) parses as a
``function_signature``, which is not emitted, so no emitted function is
without a body. The registry built between passes is a
``HolderRegistry`` keyed by the bare symbol name (methods too, not
``Class.method``) across functions, methods and classes: it keeps every
declaration of a name, so same-named symbols in different files or classes
are a tie, not the one collected last.
Pass 2 emits a ``calls`` edge for each ``function_call`` inside a function, with
evidence ``ast_call_direct`` and no confidence of its own: confidence is derived
from the evidence (ADR-0039). The callee is chosen by the shared
``NameResolver.lookup`` with the caller's file (ADR-0064): the one declaration
of the name (``resolved_by`` name), else the one in the caller's own file
(``same_file``), else none. A name no file declares, and a name several files
declare with none of them the caller's, is an unresolved edge to an
``edge_target.external_target`` stand-in (ADR-0037) and gets the lower
unresolved base.
Calls outside any function are dropped.
"""

import time
import warnings
from pathlib import Path
from typing import ClassVar, Iterator, Optional, TYPE_CHECKING

from hypergumbo_core.discovery import classify_dot_m_file, find_files
from hypergumbo_core.ir import new_execution_id
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, _get_python_toolchain, make_pass_id
from hypergumbo_core.analyze.base import (
    skipping_failed_file,
    AnalysisResult, FileAnalysis, SymbolsAt, TreeSitterAnalyzer, ancestor_labels,
    make_symbol_id, enclosing_declared_symbol, file_outcome, files_in_workers,
    populate_docstrings_from_tree, stamp_shape_ids, symbols_at,
)

#: The declarations a MATLAB call is anchored on.
_FUNCTION_NODES = frozenset({"function_definition"})
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE
from hypergumbo_core.symbol_resolution import HolderRegistry, NameResolver

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("matlab")


def find_matlab_files(root: Path) -> Iterator[Path]:
    """Find MATLAB files, excluding .m files that belong to Objective-C or Wolfram.

    Uses content-based heuristics to disambiguate .m files shared by three
    languages. Only yields files classified as MATLAB.
    """
    for path in find_files(root, ["*.m"]):
        if path.is_file() and classify_dot_m_file(path) == "matlab":
            yield path



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier name from a node's children."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _extract_function_params(node: "tree_sitter.Node") -> list[str]:
    """Extract parameter names from a function definition."""
    params = []
    for child in node.children:
        if child.type == "function_arguments":
            for arg_child in child.children:
                if arg_child.type == "identifier":
                    params.append(_get_node_text(arg_child))
    return params


def _extract_function_output(node: "tree_sitter.Node") -> Optional[str]:
    """Extract output variable from a function definition."""
    for child in node.children:
        if child.type == "function_output":
            for out_child in child.children:
                if out_child.type == "identifier":
                    return _get_node_text(out_child)
    return None  # pragma: no cover


def _count_properties(node: "tree_sitter.Node") -> int:
    """Count properties in a class definition."""
    count = 0
    for child in node.children:
        if child.type == "properties":
            for prop_child in child.children:
                if prop_child.type == "property":
                    count += 1
    return count


def _count_methods(node: "tree_sitter.Node") -> int:
    """Count methods in a class definition."""
    count = 0
    for child in node.children:
        if child.type == "methods":
            for method_child in child.children:
                if method_child.type == "function_definition":
                    count += 1
    return count


def _extract_symbols_recursive(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    analysis: FileAnalysis,
    run_id: str,
    analyzer: "MatlabAnalyzer",
    class_name: Optional[str] = None,
) -> None:
    """Extract symbols from a syntax tree node recursively into ``analysis``,
    each with its node as the source of its shape."""
    if node.type == "function_definition":
        name = _get_identifier(node)
        if name:
            params = _extract_function_params(node)
            output = _extract_function_output(node)

            signature = f"function({', '.join(params)})"
            if output:
                signature = f"{output} = {signature}"

            rel_path = str(path.relative_to(repo_root))

            # Determine if this is a method (inside a class) or standalone function
            kind = "method" if class_name else "function"
            qualified_name = f"{class_name}.{name}" if class_name else name
            # INV-fabih: a nested function hashes the functions enclosing it
            # (``inner`` nested in ``a`` and in ``b`` tied); a method or a
            # file-level function has none and keeps its value.
            enclosing = ancestor_labels(
                node, lambda n: _get_identifier(n) if n.type == "function_definition" else None,
            )
            hashed_name = ".".join(
                (*((class_name,) if class_name else ()), *enclosing, name),
            )

            sym = Symbol(
                id=make_symbol_id(
                    "matlab", rel_path,
                    node.start_point[0] + 1, node.end_point[0] + 1,
                    qualified_name, kind,
                ),
                stable_id=analyzer.compute_stable_id(
                    node, kind=kind, name=name, qualified_name=hashed_name,
                    file_stable_id=analyzer._file_anchor(rel_path),
                ),
                name=name,
                kind=kind,
                language="matlab",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                signature=signature,
                meta={"class": class_name} if class_name else None,
                cyclomatic_complexity=compute_cyclomatic_complexity(node, "matlab"),
                line_span=node.end_point[0] - node.start_point[0] + 1,
            )
            analysis.add_symbol(sym, shape_from=node)

    elif node.type == "class_definition":
        name = _get_identifier(node)
        if name:
            property_count = _count_properties(node)
            method_count = _count_methods(node)
            rel_path = str(path.relative_to(repo_root))
            sym = Symbol(
                id=make_symbol_id(
                    "matlab", rel_path,
                    node.start_point[0] + 1, node.end_point[0] + 1,
                    name, "class",
                ),
                stable_id=analyzer.compute_stable_id(
                    node, kind="class", name=name,
                    file_stable_id=analyzer._file_anchor(rel_path),
                ),
                name=name,
                kind="class",
                language="matlab",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                meta={"property_count": property_count, "method_count": method_count},
            )
            analysis.add_symbol(sym, shape_from=node)

            # Extract methods within the class
            for child in node.children:
                if child.type == "methods":
                    for method_child in child.children:
                        if method_child.type == "function_definition":
                            _extract_symbols_recursive(
                                method_child, path, repo_root, analysis, run_id,
                                analyzer, class_name=name,
                            )
            return  # Don't recursively process class children again

    # Recursively process children
    for child in node.children:
        _extract_symbols_recursive(child, path, repo_root, analysis, run_id, analyzer, class_name)


def _extract_edges_recursive(
    node: "tree_sitter.Node",
    functions_at: SymbolsAt,
    edges: list[Edge],
    resolver: NameResolver,
    rel_path: str,
    run_id: str,
) -> None:
    """Extract edges from a syntax tree node recursively.

    A call's caller is the innermost enclosing function that has a symbol, found
    by the declaration's POSITION (``functions_at``, :func:`symbols_at` over the
    file's symbols), so two functions of one name on one line each anchor
    their own calls. The callee is the shared lookup's choice with the
    caller's file (``rel_path``, the form the symbols' paths take): a name
    several files declare, none of them the caller's, stays unresolved.
    """
    if node.type == "function_call":
        caller = enclosing_declared_symbol(node, functions_at, _FUNCTION_NODES)
        if caller is not None:
            caller_id = caller.id
            callee_name = _get_identifier(node)

            if callee_name:
                found = resolver.lookup(callee_name, allow_suffix=False, caller_path=rel_path)
                # ADR-0039: a bound call derives the ast_call_direct base; one the
                # lookup did not bind (no declaration, or a tie it refused) is
                # unresolved (ADR-0037), deriving the unresolved base.
                resolved = found.symbol is not None
                callee_id = (
                    found.symbol.id if found.symbol is not None
                    else external_target("matlab", callee_name)[0]
                )

                line = node.start_point[0] + 1
                edge = Edge.create(
                    src=caller_id,
                    dst=callee_id,
                    edge_type="calls",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="ast_call_direct",
                    is_resolved=resolved,
                    evidence_lang="matlab",
                    resolved_by=found.resolved_by if resolved else None,
                )
                edges.append(edge)

    # Recursively process children
    for child in node.children:
        _extract_edges_recursive(child, functions_at, edges, resolver, rel_path, run_id)


class MatlabAnalyzer(TreeSitterAnalyzer):
    """MATLAB language analyzer using tree-sitter-language-pack.

    Overrides analyze() entirely because MATLAB requires:
    - Custom .m file disambiguation via classify_dot_m_file
    - Stateful symbol registry for cross-file call resolution
    - Empty result (no run) when no MATLAB files found
    """

    lang = "matlab"
    file_patterns: ClassVar[list[str]] = ["*.m"]
    language_pack_name = "matlab"
    # Both passes of analyze() run per file in forked workers (files_in_workers).
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files=None) -> AnalysisResult:
        """Analyze all MATLAB files in the repository."""
        if not self._check_grammar_available():
            warnings.warn(
                "MATLAB analysis skipped: tree-sitter-language-pack not available",
                UserWarning,
                stacklevel=2,
            )
            return AnalysisResult(
                skipped=True,
                skip_reason="tree-sitter-language-pack not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        start_time = time.time()
        run_id = new_execution_id()

        parser = self._create_parser()
        matlab_files = list(find_matlab_files(repo_root))

        if not matlab_files:
            return AnalysisResult()

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        # Every declaration of each name, so a name two files declare is a
        # tie the lookup sees rather than the one collected last (ADR-0064).
        symbol_registry: dict[str, Symbol] = HolderRegistry()

        # The run exists before the files are read, so a file whose reading
        # raises is recorded on it (``skipping_failed_file``).
        run = AnalysisRun(
            execution_id=run_id,
            run_signature="",
            pass_id=PASS_ID,
            version=PASS_VERSION,
            toolchain=_get_python_toolchain(),
        )
        # Pass 1: Collect all symbols. Each file's symbols read only the file,
        # so forked workers may share the files out (``files_in_workers``);
        # what each file gives is added here in file order.
        def symbols_of(path: Path) -> list[Symbol]:
            analysis = FileAnalysis()
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols"):
                content = path.read_bytes()
                tree = parser.parse(content)
                _extract_symbols_recursive(tree.root_node, path, repo_root, analysis, run_id, self)
                # This analyze() replaces the base loop: run its shape step here.
                stamp_shape_ids(analysis)
                populate_docstrings_from_tree(tree.root_node, content, analysis.symbols)
            # Outside the guard: a file whose walk raised part-way keeps the
            # symbols made before the error.
            return analysis.symbols

        symbol_outcomes = files_in_workers(matlab_files, symbols_of, run)
        for index, path in enumerate(matlab_files):
            symbols.extend(file_outcome(symbol_outcomes, index, path, symbols_of, run))

        # Build symbol registry
        for sym in symbols:
            symbol_registry[sym.name] = sym
        resolver = NameResolver(symbol_registry)
        # Each file's symbols, in the order of ``symbols``: what
        # ``symbols_at(symbols, rel_path)`` reads, gathered in one sweep.
        symbols_by_path: dict[str, list[Symbol]] = {}
        for sym in symbols:
            symbols_by_path.setdefault(sym.path, []).append(sym)

        # Pass 2: Extract edges. Each file's edges read the file and the
        # run's registry and change nothing else, so forked workers may share
        # the files out; the edges are added in file order.
        def edges_of(path: Path) -> list[Edge]:
            file_edges: list[Edge] = []
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "edges"):
                content = path.read_bytes()
                tree = parser.parse(content)
                rel_path = str(path.relative_to(repo_root))
                _extract_edges_recursive(
                    tree.root_node, symbols_at(symbols_by_path.get(rel_path, [])),
                    file_edges, resolver, rel_path, run_id,
                )
            # A file whose walk raised part-way keeps the edges made before
            # the error.
            return file_edges

        edge_outcomes = files_in_workers(matlab_files, edges_of, run)
        for index, path in enumerate(matlab_files):
            edges.extend(file_outcome(edge_outcomes, index, path, edges_of, run))

        elapsed = time.time() - start_time

        run.duration_ms = int(elapsed * 1000)

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = MatlabAnalyzer()


def is_matlab_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with MATLAB support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("matlab", language_state="no_taxonomy_spec")  # WI-futin
def analyze_matlab(repo_root: Path) -> AnalysisResult:
    """Analyze MATLAB source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
