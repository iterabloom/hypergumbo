# SPDX-License-Identifier: AGPL-3.0-or-later
"""Odin language analyzer using tree-sitter.

This module provides static analysis for Odin source code, extracting symbols
(procedures, structs, enums, unions) and edges (imports, calls).

Odin is a general-purpose systems programming language designed as an alternative
to C. It emphasizes simplicity, readability, and metaprogramming capabilities.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
- Pass 1: Collect symbols (procedures, structs, enums, unions)
- Pass 2: Extract edges (imports, calls) with cross-file resolution

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Odin-specific extraction
logic.

Odin grammar key patterns:
- procedure_declaration: name :: proc(...) { body }
- struct_declaration: Name :: struct { fields... }
- enum_declaration: Name :: enum { variants... }
- union_declaration: Name :: union { variants... }
- import_declaration: import "package:module"
- call_expression: func(args) or obj.method(args)
- member_expression: module.symbol

Identity: every stable_id hashes the procedures enclosing the symbol
(``_odin_scope``; INV-fabih), empty at top level.

Symbol kinds: a procedure is ``kind="function"``, a struct ``kind="struct"``,
an enum ``kind="enum"``, and a union ``kind="union"`` (its ``meta["is_union"]``
stays). Struct and union were ``kind="class"`` until stable-id scheme v19
(WI-lilab): ``struct`` and ``union`` are the registered kinds (ADR-0027)
for these constructs (the Go, Rust, C and Zig analyzers report ``struct``;
Zig and F# report ``union``), and an Odin union is a tagged sum type, which
the registry's ``union`` names. Every stable id
hashes the Symbol's kind; a procedure hashed the role word ``proc`` before
v19 (struct and union already hashed ``struct`` / ``union``, so only their
node ids moved).
A plain call resolves its callee through the shared lookup
(``NameResolver.lookup``, ADR-0064): one declaration of the name in the run
binds it (``resolved_by`` ``name``); several bind only the one in the
caller's own file (``same_file``), else the call is a refused tie. A refused
tie and a name nothing declares get an unresolved edge; a qualified
``module.func(...)`` call always gets an unresolved edge named
``module.func``. Calls outside a procedure are dropped.

The grammar nests the ``call_expression`` of ``obj.method(args)`` inside the
``member_expression``; only the member branch emits an edge for it, so the
call yields one ``module.func`` edge, not that plus a bare ``method`` one
(INV-ridat).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    SymbolsAt,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import nested_qualified_name
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("odin")


def find_odin_files(root: Path) -> Iterator[Path]:
    """Find all Odin files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier name from a declaration node."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_string_content(node: "tree_sitter.Node") -> Optional[str]:
    """Extract string content from a string node."""
    for child in node.children:
        if child.type == "string_content":
            return _get_node_text(child)
    return None  # pragma: no cover


def _extract_procedure_params(node: "tree_sitter.Node") -> list[str]:
    """Extract parameter names from a procedure node."""
    params = []
    for child in node.children:
        if child.type == "procedure":
            for proc_child in child.children:
                if proc_child.type == "parameters":
                    for param_child in proc_child.children:
                        if param_child.type == "parameter":
                            for param_part in param_child.children:
                                if param_part.type == "identifier":
                                    params.append(_get_node_text(param_part))
                                    break
    return params


def _extract_procedure_return_type(node: "tree_sitter.Node") -> Optional[str]:
    """Extract return type from a procedure node."""
    for child in node.children:
        if child.type == "procedure":
            saw_arrow = False
            for proc_child in child.children:
                if proc_child.type == "->":
                    saw_arrow = True
                elif saw_arrow and proc_child.type == "type":
                    # Get the type identifier
                    for type_child in proc_child.children:
                        if type_child.type == "identifier":
                            return _get_node_text(type_child)
                    return _get_node_text(proc_child)  # pragma: no cover
    return None


def _odin_scope(node: "tree_sitter.Node") -> list[str]:
    """The procedures enclosing ``node``, outermost first (INV-fabih): every
    Odin symbol hashed an empty qualified name, so ``inner :: proc`` nested in
    procedures ``a`` and ``b`` tied and deleting the first moved the second.
    ``overload_arity.nested_qualified_name`` over it is ``""`` at top level."""
    return ancestor_labels(
        node, lambda n: _get_identifier(n) if n.type == "procedure_declaration" else None,
    )


def _extract_symbols_recursive(
    node: "tree_sitter.Node", rel_path: str, analysis: FileAnalysis,
    analyzer: "OdinAnalyzer", file_stable_id: str,
) -> None:
    """Extract symbols from a syntax tree node.

    ``file_stable_id`` is the WI-bokab (v7) file-identity anchor
    (``analyzer._file_anchor(rel_path)``), threaded so it is computed once per
    file and folded into every ``compute_stable_id`` call's
    ``containing_stable_id`` slot. This makes two symbols sharing
    ``(kind, name, qualified_name)`` in different files hash distinctly,
    closing the cross-file stable_id collision (the tree-sitter producers carry
    scope only in ``qualified_name`` and pass no enclosing-scope containing).
    """
    if node.type == "procedure_declaration":
        name = _get_identifier(node)
        if name:
            params = _extract_procedure_params(node)
            return_type = _extract_procedure_return_type(node)
            signature = f"proc({', '.join(params)})"
            if return_type:
                signature += f" -> {return_type}"

            sym = Symbol(
                id=make_symbol_id("odin", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "function"),
                stable_id=analyzer.compute_stable_id(
                    node, kind="function", name=name,
                    qualified_name=nested_qualified_name(_odin_scope(node), name),
                    file_stable_id=file_stable_id,
                ),
                name=name,
                kind="function",
                language="odin",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                signature=signature,
                cyclomatic_complexity=compute_cyclomatic_complexity(node, "odin"),
                line_span=node.end_point[0] - node.start_point[0] + 1,
            )
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[sym.name] = sym

    elif node.type == "struct_declaration":
        name = _get_identifier(node)
        if name:
            # Count fields
            field_count = sum(1 for c in node.children if c.type == "field")

            sym = Symbol(
                id=make_symbol_id("odin", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "struct"),
                stable_id=analyzer.compute_stable_id(
                    node, kind="struct", name=name,
                    qualified_name=nested_qualified_name(_odin_scope(node), name),
                    file_stable_id=file_stable_id,
                ),
                name=name,
                kind="struct",
                language="odin",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                meta={"field_count": field_count},
            )
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[sym.name] = sym

    elif node.type == "enum_declaration":
        name = _get_identifier(node)
        if name:
            sym = Symbol(
                id=make_symbol_id("odin", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "enum"),
                stable_id=analyzer.compute_stable_id(
                    node, kind="enum", name=name,
                    qualified_name=nested_qualified_name(_odin_scope(node), name),
                    file_stable_id=file_stable_id,
                ),
                name=name,
                kind="enum",
                language="odin",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
            )
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[sym.name] = sym

    elif node.type == "union_declaration":
        name = _get_identifier(node)
        if name:
            sym = Symbol(
                id=make_symbol_id("odin", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "union"),
                stable_id=analyzer.compute_stable_id(
                    node, kind="union", name=name,
                    qualified_name=nested_qualified_name(_odin_scope(node), name),
                    file_stable_id=file_stable_id,
                ),
                name=name,
                kind="union",
                language="odin",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                meta={"is_union": True},
            )
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[sym.name] = sym

    # Recursively process children
    for child in node.children:
        _extract_symbols_recursive(
            child, rel_path, analysis, analyzer, file_stable_id,
        )


def _find_enclosing_function(
    node: "tree_sitter.Node", functions_at: SymbolsAt,
) -> Optional[NodeId]:
    """The id of the enclosing function: the symbol its declaration node
    declares, found by POSITION (two functions of one name on one line are
    two symbols, ``@<column>`` on the later)."""
    current = node.parent
    while current is not None:
        if current.type == "procedure_declaration":
            name = _get_identifier(current)
            if name:
                sym = symbol_declared_by(current, functions_at)
                return sym.id if sym is not None else None
        current = current.parent
    return None  # pragma: no cover


def _extract_edges_recursive(
    node: "tree_sitter.Node", rel_path: str,
    resolver: "NameResolver", run_id: str, edges: list[Edge],
    functions_at: SymbolsAt,
) -> None:
    """Extract edges from a syntax tree node."""
    if node.type == "import_declaration":
        # Extract import path
        for child in node.children:
            if child.type == "string":
                import_path = _get_string_content(child)
                if import_path:
                    # Create import edge
                    line = node.start_point[0] + 1
                    edge = Edge.create(
                        # The file's node -> the module's stand-in (it was
                        # ``file:<path>`` -> ``odin:import:<module>``, no
                        # id at either end, WI-tatop).
                        src=make_file_id("odin", rel_path),
                        dst=make_module_import_dst("odin", import_path),
                        edge_type="imports",
                        line=line,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        evidence_type="ast_import",
                        evidence_lang="odin",
                    )
                    edges.append(edge)

    elif node.type == "call_expression":
        # ``obj.method(args)`` nests this node inside a ``member_expression``,
        # whose branch below emits the one ``module.func`` edge for it; a
        # second, bare ``method`` edge from here was INV-ridat.
        parent = node.parent
        if parent is not None and parent.type == "member_expression":
            caller_id = None
        else:
            caller_id = _find_enclosing_function(node, functions_at)
        if caller_id:
            # Get the callee name
            callee_name = None
            for child in node.children:
                if child.type == "identifier":
                    callee_name = _get_node_text(child)
                    break

            if callee_name:
                # The shared lookup: a name several files declare binds
                # only the caller's own (ADR-0064).
                lookup = resolver.lookup(
                    callee_name, allow_suffix=False, caller_path=rel_path,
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
                        evidence_lang="odin",
                        resolved_by=lookup.resolved_by,
                    )
                else:
                    edge = make_unresolved_edge(
                        "odin", caller_id, callee_name,
                        node.start_point[0] + 1,
                        PASS_ID, run_id,
                    )
                edges.append(edge)

    elif node.type == "member_expression":
        # Handle qualified calls like fmt.println
        parent = node.parent
        if parent and parent.type == "member_expression":
            pass  # pragma: no cover
        else:
            call_child = None
            for child in node.children:
                if child.type == "call_expression":
                    call_child = child
                    break

            if call_child:
                caller_id = _find_enclosing_function(node, functions_at)
                if caller_id:
                    # Get module and function name
                    module_name = None
                    func_name = None
                    for child in node.children:
                        if child.type == "identifier":
                            if module_name is None:
                                module_name = _get_node_text(child)
                            else:
                                func_name = _get_node_text(child)  # pragma: no cover
                    for child in call_child.children:
                        if child.type == "identifier":
                            func_name = _get_node_text(child)
                            break

                    if module_name and func_name:
                        qualified_name = f"{module_name}.{func_name}"
                        edges.append(make_unresolved_edge(
                            "odin", caller_id, qualified_name,
                            node.start_point[0] + 1,
                            PASS_ID, run_id,
                        ))

    # Recursively process children
    for child in node.children:
        _extract_edges_recursive(child, rel_path, resolver, run_id, edges, functions_at)


# ---------------------------------------------------------------------------
# OdinAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


class OdinAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Odin source files using TreeSitterAnalyzer base class."""

    lang = "odin"
    file_patterns: ClassVar[list[str]] = ["*.odin"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    grammar_module = "tree_sitter_odin"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from a single Odin file."""
        analysis = FileAnalysis()
        # WI-bokab (v7): compute the file-identity anchor once per file. ``rel_path``
        # is the repo-relative path (base-class contract for
        # ``extract_symbols_from_file``), so this is location-independent.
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
        """Extract import and call edges from a single Odin file."""
        edges: list[Edge] = []

        # Callers by declaration POSITION (:func:`symbols_at`), not a rebuilt id.
        functions_at = symbols_at([
            s for s in self.file_symbols(local_symbols) if s.kind in ("function",)
        ])
        _extract_edges_recursive(
            tree.root_node, rel_path, resolver, run.execution_id, edges,
            functions_at,
        )
        return edges


_analyzer = OdinAnalyzer()


def is_odin_tree_sitter_available() -> bool:
    """Check if tree-sitter and tree-sitter-odin are available."""
    return _analyzer._check_grammar_available()


@register_analyzer("odin", language_state="no_taxonomy_spec")  # WI-futin
def analyze_odin(repo_root: Path) -> AnalysisResult:
    """Analyze Odin source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
