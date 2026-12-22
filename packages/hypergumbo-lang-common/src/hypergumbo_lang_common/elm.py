# SPDX-License-Identifier: AGPL-3.0-or-later
"""Elm analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse Elm files and extract:
- Module definitions (module_declaration)
- Function/value definitions (value_declaration)
- Type alias definitions (type_alias_declaration), kind ``type_alias``
- Custom type definitions (type_declaration)
- Port declarations (port_annotation)
- Import statements (import_clause)
- Function call relationships

If tree-sitter with Elm support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract modules, functions, types, ports
2. Pass 2: Detect calls and import statements using NameResolver

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Elm-specific
extraction logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for grammar (elm)
- Two-pass allows cross-file call resolution
- Same pattern as other tree-sitter analyzers for consistency

Elm-Specific Considerations
---------------------------
- Elm is a functional language for web frontends
- Functions are defined with type annotations and value declarations
- Custom types (union types) are like enums with associated data
- Type aliases provide named record types
- Ports enable JavaScript interop
- All functions are pure; side effects through Cmd messages

Identity (WI-tusad)
-------------------
Elm has no overloading and every top-level name is unique in a module, so the
name alone separates functions. Each function records its parameter patterns
in ``meta["parameters"]`` (one entry per pattern after the name, written as
the pattern's text; the empty list for a value) and, like ports, mints the
ADR-0035 producer stable_id through ``overload_arity.declared_arity_stable_id``
instead of riding the backstop floor key; so does a type alias, kind
``type_alias`` since stable-id scheme v21 (decision C8: Gleam's, PureScript's
and Rust's alias kind; it was ``type``). Modules and custom types keep their
table-formula ids.

Shapes (spec section 6 ``shape_id``, WI-gifak D8). The grammar gives a
function's type annotation and its ``value_declaration`` as siblings, so its
``shape_id`` is hashed from the run of the two (:func:`_elm_declaration_run`),
handed to the shared step through ``FileAnalysis.shape_from_for_symbol``.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    make_unresolved_edge,
    refused_tie,
    tie_candidates,
    AnalysisResult,
    FileAnalysis,
    ShapeSource,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    node_text,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, declared_arity_stable_id, parameter_entry,
)
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("elm")


def find_elm_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Elm files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _extract_elm_signature(
    decl_left: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a function_declaration_left node.

    Returns signature in format: (param1, param2)
    Elm function parameters follow the function name.
    """
    params: list[str] = []

    # Skip the first child (function name) and collect parameters
    found_name = False
    for child in decl_left.children:
        if child.type == "lower_case_identifier":
            if not found_name:
                found_name = True
                continue
            # Additional lower_case_identifiers are parameters
            params.append(node_text(child, source))  # pragma: no cover - params are lower_pattern
        elif child.type == "pattern":  # pragma: no cover - complex patterns
            # Pattern matching in parameters
            params.append(node_text(child, source))
        elif child.type == "lower_pattern":
            # Simple parameter pattern
            params.append(node_text(child, source))

    return f"({', '.join(params)})"


def _elm_parameters(
    decl_left: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """``meta["parameters"]``: each named pattern after the function's name."""
    return [
        parameter_entry(node_text(child, source))
        for child in decl_left.named_children[1:]
    ]


def _elm_declaration_run(
    node: "tree_sitter.Node", name: str, source: bytes,
) -> list["tree_sitter.Node"]:
    """A function's type annotation, when it has one, and its declaration.

    Elm requires the annotation to sit right before the declaration it types
    (a comment may come between them).
    """
    previous = node.prev_named_sibling
    while previous is not None and previous.type in ("line_comment", "block_comment"):
        previous = previous.prev_named_sibling
    if previous is not None and previous.type == "type_annotation":
        annotated = find_child_by_type(previous, "lower_case_identifier")
        if annotated is not None and node_text(annotated, source) == name:
            return [previous, node]
    return [node]


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    shapes: dict[str, ShapeSource],
) -> tuple[list[Symbol], str]:
    """Extract all symbols from a parsed Elm file.

    Returns (symbols, module_name). ``shapes`` receives, per function id, what
    its ``shape_id`` is hashed from (:func:`_elm_declaration_run`).

    Detects:
    - module_declaration (module name)
    - value_declaration (functions/values)
    - type_alias_declaration (type aliases)
    - type_declaration (custom types)
    - port_annotation (ports)
    """
    symbols: list[Symbol] = []
    module_name = ""

    for node in tree.root_node.children:
        # Module declaration
        if node.type == "module_declaration":
            qid = find_child_by_type(node, "upper_case_qid")
            if qid:
                module_name = node_text(qid, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                sym_id = make_symbol_id("elm", file_path, start_line, end_line, module_name, "module")
                symbols.append(Symbol(
                    id=sym_id,
                    name=module_name,
                    kind="module",
                    language="elm",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Value/function declaration
        elif node.type == "value_declaration":
            decl_left = find_child_by_type(node, "function_declaration_left")
            if decl_left:
                name_node = find_child_by_type(decl_left, "lower_case_identifier")
                if name_node:
                    func_name = node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    span = Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    )
                    sym_id = make_symbol_id("elm", file_path, start_line, end_line, func_name, "function")
                    shapes[sym_id] = _elm_declaration_run(node, func_name, source)
                    meta: dict[str, object] = {
                        PARAMETERS_KEY: _elm_parameters(decl_left, source),
                    }
                    symbols.append(Symbol(
                        id=sym_id,
                        stable_id=declared_arity_stable_id(
                            kind="function", lang="elm", path=file_path,
                            name=func_name, qualified_name=func_name,
                            arity=declared_arity(meta),
                        ),
                        meta=meta,
                        name=func_name,
                        kind="function",
                        language="elm",
                        path=file_path,
                        span=span,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        signature=_extract_elm_signature(decl_left, source),
                        cyclomatic_complexity=compute_cyclomatic_complexity(node, "elm"),
                        line_span=end_line - start_line + 1,
                    ))

        # Type alias
        elif node.type == "type_alias_declaration":
            name_node = find_child_by_type(node, "upper_case_identifier")
            if name_node:
                type_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                # Kind ``type_alias``, as Gleam's, PureScript's and Rust's
                # alias (decision C8, WI-lorit); it was ``type``, the kind of
                # a custom type. The stable id hashes that kind, minted as a
                # port's is (the table formula is for kind ``type``).
                sym_id = make_symbol_id("elm", file_path, start_line, end_line, type_name, "type_alias")
                symbols.append(Symbol(
                    id=sym_id,
                    stable_id=declared_arity_stable_id(
                        kind="type_alias", lang="elm", path=file_path,
                        name=type_name, qualified_name=type_name, arity=None,
                    ),
                    name=type_name,
                    kind="type_alias",
                    language="elm",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Custom type (union type)
        elif node.type == "type_declaration":
            name_node = find_child_by_type(node, "upper_case_identifier")
            if name_node:
                type_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                sym_id = make_symbol_id("elm", file_path, start_line, end_line, type_name, "type")
                symbols.append(Symbol(
                    id=sym_id,
                    name=type_name,
                    kind="type",
                    language="elm",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Port declaration
        elif node.type == "port_annotation":
            name_node = find_child_by_type(node, "lower_case_identifier")
            if name_node:
                port_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                sym_id = make_symbol_id("elm", file_path, start_line, end_line, port_name, "port")
                symbols.append(Symbol(
                    id=sym_id,
                    stable_id=declared_arity_stable_id(
                        kind="port", lang="elm", path=file_path,
                        name=port_name, qualified_name=port_name, arity=None,
                    ),
                    name=port_name,
                    kind="port",
                    language="elm",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

    return symbols, module_name


def _get_enclosing_function(
    node: "tree_sitter.Node",
    source: bytes,
    local_symbols: dict[str, Symbol],
) -> Symbol | None:
    """Walk up parent chain to find enclosing function."""
    current = node.parent
    while current is not None:
        if current.type == "value_declaration":
            decl_left = find_child_by_type(current, "function_declaration_left")
            if decl_left:
                name_node = find_child_by_type(decl_left, "lower_case_identifier")
                if name_node:
                    func_name = node_text(name_node, source)
                    sym = local_symbols.get(func_name)
                    if sym:
                        return sym
        current = current.parent
    return None  # pragma: no cover - no enclosing function found


def _extract_import_aliases(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract import aliases for disambiguation.

    In Elm:
        import Dict as D -> D maps to Dict

    Returns a dict mapping alias names to full module names.
    """
    aliases: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "import_clause":
            continue

        # Get the module name from upper_case_qid
        qid = find_child_by_type(node, "upper_case_qid")
        if not qid:  # pragma: no cover - defensive
            continue

        module_name = node_text(qid, source)

        # Check for as_clause (import Dict as D)
        as_clause = find_child_by_type(node, "as_clause")
        if as_clause:
            # Get alias name from upper_case_identifier in as_clause
            alias_node = find_child_by_type(as_clause, "upper_case_identifier")
            if alias_node:
                alias_name = node_text(alias_node, source)
                aliases[alias_name] = module_name

    return aliases


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    resolver: "NameResolver",
    run_id: str,
    import_aliases: dict[str, str] | None = None,
) -> list[Edge]:
    """Extract call and import edges from a parsed Elm file.

    Args:
        import_aliases: Optional dict mapping module aliases to full names.

    Detects:
    - Function calls (function_call_expr, value_expr)
    - Import statements (import_clause)
    """
    if import_aliases is None:  # pragma: no cover - defensive default
        import_aliases = {}
    edges: list[Edge] = []
    file_id = make_file_id("elm", file_path)

    # Build local symbol map (name -> symbol)
    local_symbols = {s.name: s for s in file_symbols}

    for node in iter_tree(tree.root_node):
        if node.type == "import_clause":
            # import Module [exposing (...)]
            qid = find_child_by_type(node, "upper_case_qid")
            if qid:
                module_name = node_text(qid, source)
                module_id = f"elm:{module_name}:0-0:module:module"
                edge = Edge.create(
                    src=file_id,
                    dst=module_id,
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="import",
                )
                edges.append(edge)

        elif node.type == "function_call_expr":
            # Function application
            caller = _get_enclosing_function(node, source, local_symbols)
            if caller:
                # First child of function_call_expr is the function being called
                value_expr = find_child_by_type(node, "value_expr")
                if value_expr:
                    value_qid = find_child_by_type(value_expr, "value_qid")
                    if value_qid:
                        callee_name_node = find_child_by_type(value_qid, "lower_case_identifier")
                        if callee_name_node:
                            callee_name = node_text(callee_name_node, source)
                            path_hint: Optional[str] = None

                            # A qualified call (D.empty, Views.Status.update) names
                            # its module: the hint is that module's file, through
                            # an import alias when the qualifier is one, so a
                            # namesake in another file (the caller's own among
                            # them) is never taken for it.
                            qualifier = ".".join(
                                node_text(c, source) for c in value_qid.children
                                if c.type == "upper_case_identifier"
                            )
                            if qualifier:
                                module = import_aliases.get(qualifier, qualifier)
                                path_hint = module.replace(".", "/") + ".elm"

                            lookup_result = resolver.lookup(callee_name, path_hint=path_hint)
                            if lookup_result.found and lookup_result.symbol:
                                callee = lookup_result.symbol
                                edge = Edge.create(
                                    src=caller.id,
                                    dst=callee.id,
                                    edge_type="calls",
                                    line=node.start_point[0] + 1,
                                    origin=PASS_ID,
                                    origin_run_id=run_id,
                                    evidence_type="ast_call",
                                    resolution_score=lookup_result.confidence,
                                    meta={"call_construct": "function"},
                                    resolved_by=lookup_result.resolved_by,
                                )
                                edges.append(edge)
                            elif refused_tie(lookup_result):
                                edges.append(make_unresolved_edge(
                                    "elm", caller.id, callee_name,
                                    node.start_point[0] + 1, PASS_ID, run_id,
                                    candidates=tie_candidates(lookup_result),
                                ))

    return edges


class ElmAnalyzer(TreeSitterAnalyzer):
    """Elm language analyzer using tree-sitter-language-pack."""

    lang = "elm"
    file_patterns: ClassVar[list[str]] = ["*.elm"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "elm"
    create_file_symbols = True

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from an Elm file."""
        analysis = FileAnalysis()
        symbols, module_name = _extract_symbols_from_file(
            tree, source, rel_path, run.execution_id, analysis.shape_from_for_symbol,
        )
        analysis.symbols = symbols
        for sym in symbols:
            analysis.symbol_by_name[sym.name] = sym
        return analysis

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract import aliases for disambiguation."""
        return _extract_import_aliases(tree, source)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from an Elm file."""
        file_symbols = list(local_symbols.values())
        return _extract_edges_from_file(
            tree, source, rel_path,
            file_symbols, resolver,
            run.execution_id, import_aliases=import_aliases,
        )


_analyzer = ElmAnalyzer()


def is_elm_tree_sitter_available() -> bool:
    """Check if tree-sitter with Elm grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("elm")
def analyze_elm(repo_root: Path) -> AnalysisResult:
    """Analyze Elm files in a repository.

    Returns an AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-language-pack is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
