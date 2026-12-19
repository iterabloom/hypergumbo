# SPDX-License-Identifier: AGPL-3.0-or-later
"""GDScript (Godot) analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse GDScript files and extract:
- Function definitions (_ready, _process, custom methods)
- Variable declarations: every ``var`` statement, so class members and
  function locals alike
- Signal declarations
- Class names and inner classes
- Function calls
- Preload/load imports

If tree-sitter with GDScript support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, variables, signals, and classes
2. Pass 2: Extract preload/load import edges and function call edges

Identity (WI-tusad): a function or signal is qualified by the inner classes
(and, for a lambda-held ``func``, the functions) enclosing it, ``A.run``, and
mints the ADR-0035 producer stable_id over that chain: functions through
``compute_stable_id`` (parameter count and flags from the ``parameters`` node),
signals through ``overload_arity.declared_arity_stable_id`` with no arity.
Before, neither computed a stable_id and rode the backstop floor key (kind,
file, bare name), which ``run`` in inner classes ``A`` and ``B`` share, so both
were null. Variables and inner classes keep the table formula, over the same
chain (``overload_arity.scoped_table_stable_id``; INV-fabih: ``class Inner``
and its ``var`` in inner classes ``A`` and ``B`` shared one bare-name table
key, so deleting ``A`` moved them); top-level ones keep their values. Names
stay bare.

Shape (spec §6 ``shape_id``, WI-gifak): a ``func`` and an inner ``class``
carry the shape of their whole declaration (name, parameters or ``extends``,
and body), computed by the shared shape step from the node handed to
``FileAnalysis.add_symbol`` as ``shape_from``. A declaration with no ``body``
would carry none. A ``class_name`` statement carries none: its node holds the
name alone, and the class it names is the whole script, which no node of this
analyzer stands for as a declaration.

For a call edge the caller is the enclosing ``function_definition``, found by
its position rather than its name, so same-named functions in two inner
classes are kept apart. Calls with no enclosing function (e.g. in a
class-level ``var`` initializer) are dropped, as are the logging builtins
``print``, ``push_error``, ``push_warning`` and ``printerr``. A callee the
resolver cannot find still gets an edge, via ``make_unresolved_edge``.

A ``preload`` / ``load`` is an ``imports`` edge from the script's file node.
Its path is looked up (``edge_target.in_tree_file_id``): ``res://x`` under the
Godot project root, which is the nearest directory at or above the script
that holds ``project.godot`` (the repository root when none does), and a
path with no scheme next to the script. A file found there that has a
language is that file's node. Anything else (a scene or texture, which no
analyzer gives a node, a ``user://`` path, a file that is not here) is the
``make_module_import_dst`` stand-in for the path as written.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the GDScript-specific
extraction logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates ~150 lines of boilerplate
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for GDScript grammar
- GDScript is essential for Godot game development
- Enables analysis of game code for refactoring and understanding

GDScript-Specific Considerations
--------------------------------
- Scripts typically extend a base class (Node2D, CharacterBody2D)
- class_name declares a global script name
- Signals are event-like declarations
- Functions starting with _ are lifecycle callbacks
- preload() is compile-time import, load() is runtime
"""
from __future__ import annotations

import posixpath
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    ancestor_labels,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.edge_target import in_tree_file_id
from hypergumbo_core.ir import Edge, Span, StableId, Symbol, make_pass_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import declared_arity_stable_id, scoped_table_stable_id

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("gdscript")


def find_gdscript_files(repo_root: Path) -> Iterator[Path]:
    """Yield all GDScript files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def is_gdscript_tree_sitter_available() -> bool:
    """Check if tree-sitter with GDScript grammar is available."""
    return _analyzer._check_grammar_available()


def _extract_function_signature(func_node: "tree_sitter.Node", source: bytes) -> str:
    """Extract function signature showing parameters and return type.

    GDScript function syntax:
        func name(param1: Type1, param2: Type2) -> ReturnType:

    Returns signature like "(amount: int, source: Node) -> int".
    """
    params_parts: list[str] = []
    return_type: Optional[str] = None

    params_node = find_child_by_type(func_node, "parameters")
    if params_node:
        for child in params_node.children:
            if child.type == "typed_parameter":
                ident = find_child_by_type(child, "identifier")
                type_node = find_child_by_type(child, "type")
                if ident:
                    param_str = node_text(ident, source).strip()
                    if type_node:
                        type_str = node_text(type_node, source).strip()
                        param_str = f"{param_str}: {type_str}"
                    params_parts.append(param_str)
            elif child.type == "identifier":
                params_parts.append(node_text(child, source).strip())

    found_arrow = False
    for child in func_node.children:
        if child.type == "->":
            found_arrow = True
        elif found_arrow and child.type == "type":
            return_type = node_text(child, source).strip()
            break

    sig = f"({', '.join(params_parts)})"
    if return_type:
        sig += f" -> {return_type}"
    return sig


def _get_enclosing_function_gdscript(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function whose definition contains ``node``.

    Keyed by the definition's POSITION, not its name (INV-midag, WI-mapor).
    Two inner classes of one script each declaring ``func run()`` share a
    name, and the name lookup credited both bodies' calls to the last one.
    """
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            sym = symbol_declared_by(current, decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None  # pragma: no cover - no enclosing function found


def _gd_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Every inner class and function enclosing ``node``, outermost first."""
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type not in ("class_definition", "function_definition"):
            return None
        name_node = find_child_by_type(n, "name")
        return node_text(name_node, source).strip() if name_node is not None else None
    return ancestor_labels(node, label)


def _scope_chain(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """``name`` qualified by :func:`_gd_scope` (``A.run``; WI-tusad)."""
    return ".".join((*_gd_scope(node, source), name))


def _shape_source(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """What a function's or inner class's ``shape_id`` is computed from: the
    whole declaration when it has a ``body`` (WI-gifak), else nothing (a
    declaration with no body gets no shape)."""
    return node if node.child_by_field_name("body") is not None else None


def _make_gd_symbol(
    node: "tree_sitter.Node",
    name: str,
    kind: str,
    file_path: str,
    run_id: str,
    signature: Optional[str] = None,
    complexity: bool = False,
    stable_id: Optional[StableId] = None,
) -> Symbol:
    """Create a Symbol from a tree-sitter node.

    ``complexity=True`` (callable kinds — function) populates
    cyclomatic_complexity + line_span per INV-loguk. Gated so non-callable
    kinds (variable/signal/class) that flow through this same helper don't
    aggregate their whole subtree.
    """
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    start_col = node.start_point[1]
    end_col = node.end_point[1]

    span = Span(
        start_line=start_line,
        end_line=end_line,
        start_col=start_col,
        end_col=end_col,
    )
    sym_id = make_symbol_id("gdscript", file_path, start_line, end_line, name, kind)
    return Symbol(
        id=sym_id,
        stable_id=stable_id,
        name=name,
        kind=kind,
        language="gdscript",
        path=file_path,
        span=span,
        origin=PASS_ID,
        origin_run_id=run_id,
        signature=signature,
        cyclomatic_complexity=(
            compute_cyclomatic_complexity(node, "gdscript") if complexity else None
        ),
        line_span=(end_line - start_line + 1) if complexity else None,
    )


# ---------------------------------------------------------------------------
# GDScriptAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


_RES_SCHEME = "res://"


def _godot_project_dir(file_path: Path, rel_path: str) -> str:
    """The repository-relative directory ``res://`` names for this script.

    The nearest directory at or above the script that holds ``project.godot``;
    the repository root (``""``) when none does.
    """
    directory, rel_dir = file_path.parent, posixpath.dirname(rel_path)
    while rel_dir:
        if (directory / "project.godot").is_file():
            return rel_dir
        directory, rel_dir = directory.parent, posixpath.dirname(rel_dir)
    return ""


def _resource_candidates(path_str: str, file_path: Path, rel_path: str) -> list[str]:
    """The repository-relative paths a ``preload`` / ``load`` path can name."""
    if path_str.startswith(_RES_SCHEME):
        return [posixpath.join(
            _godot_project_dir(file_path, rel_path), path_str[len(_RES_SCHEME):],
        )]
    if "://" in path_str:  # user://, uid://: not a path of the repository
        return []
    return [posixpath.join(posixpath.dirname(rel_path), path_str)]


class GDScriptAnalyzer(TreeSitterAnalyzer):
    """GDScript language analyzer using tree-sitter-language-pack."""

    lang = "gdscript"
    file_patterns: ClassVar[list[str]] = ["*.gd"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "gdscript"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract function, variable, signal, and class symbols from GDScript."""
        analysis = FileAnalysis()

        for node in iter_tree(tree.root_node):
            if node.type == "function_definition":
                name_node = find_child_by_type(node, "name")
                if name_node:
                    func_name = node_text(name_node, source).strip()
                    sig = _extract_function_signature(node, source)
                    stable_id = self.compute_stable_id(
                        node, "function", name=func_name,
                        qualified_name=_scope_chain(node, source, func_name),
                        file_stable_id=self._file_anchor(rel_path),
                    )
                    sym = _make_gd_symbol(
                        node, func_name, "function", rel_path, run.execution_id,
                        signature=sig, complexity=True, stable_id=stable_id,
                    )
                    analysis.add_symbol(sym, shape_from=_shape_source(node))
                    analysis.symbol_by_name[func_name] = sym

            elif node.type == "variable_statement":
                name_node = find_child_by_type(node, "name")
                if name_node:
                    var_name = node_text(name_node, source).strip()
                    analysis.add_symbol(_make_gd_symbol(
                        node, var_name, "variable", rel_path, run.execution_id,
                        stable_id=scoped_table_stable_id(
                            kind="variable", lang="gdscript", path=rel_path,
                            name=var_name, scope=_gd_scope(node, source),
                        ),
                    ))

            elif node.type == "signal_statement":
                name_node = find_child_by_type(node, "name")
                if name_node:
                    signal_name = node_text(name_node, source).strip()
                    analysis.add_symbol(_make_gd_symbol(
                        node, signal_name, "signal", rel_path, run.execution_id,
                        stable_id=declared_arity_stable_id(
                            kind="signal", lang="gdscript", path=rel_path,
                            name=signal_name,
                            qualified_name=_scope_chain(node, source, signal_name),
                            arity=None,
                        ),
                    ))

            elif node.type == "class_name_statement":
                name_node = find_child_by_type(node, "name")
                if name_node:
                    class_name = node_text(name_node, source).strip()
                    analysis.add_symbol(_make_gd_symbol(node, class_name, "class", rel_path, run.execution_id))

            elif node.type == "class_definition":
                name_node = find_child_by_type(node, "name")
                if name_node:
                    class_name = node_text(name_node, source).strip()
                    analysis.add_symbol(_make_gd_symbol(
                        node, class_name, "class", rel_path, run.execution_id,
                        stable_id=scoped_table_stable_id(
                            kind="class", lang="gdscript", path=rel_path,
                            name=class_name, scope=_gd_scope(node, source),
                        ),
                    ), shape_from=_shape_source(node))

        return analysis

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract import and call edges from GDScript."""
        edges: list[Edge] = []
        # Every declaration of this file, by position (INV-midag).
        decl_index = symbols_at(self.file_symbols(local_symbols))

        for node in iter_tree(tree.root_node):
            if node.type == "call":
                ident_node = find_child_by_type(node, "identifier")
                if ident_node:
                    called_name = node_text(ident_node, source).strip()

                    if called_name in ("preload", "load"):
                        args_node = find_child_by_type(node, "arguments")
                        if args_node:
                            for arg_child in args_node.children:
                                if arg_child.type == "string":
                                    path_str = node_text(arg_child, source).strip().strip('"\'')
                                    target = in_tree_file_id(
                                        file_path, rel_path,
                                        _resource_candidates(path_str, file_path, rel_path),
                                    )
                                    edges.append(Edge.create(
                                        src=make_file_id("gdscript", rel_path),
                                        dst=target or make_module_import_dst("gdscript", path_str),
                                        edge_type="imports",
                                        evidence_type="import",
                                        line=node.start_point[0] + 1,
                                        confidence=0.9,
                                        is_resolved=target is not None,
                                        origin=PASS_ID,
                                        origin_run_id=run.execution_id,
                                    ))
                                    break
                    else:
                        caller = _get_enclosing_function_gdscript(node, decl_index)
                        if caller:
                            if called_name not in ("print", "push_error", "push_warning", "printerr"):
                                result = resolver.lookup(called_name)
                                if result.symbol is not None:
                                    edges.append(Edge.create(
                                        src=caller.id,
                                        dst=result.symbol.id,
                                        edge_type="calls",
                                        evidence_type="ast_call",
                                        line=node.start_point[0] + 1,
                                        resolution_score=result.confidence,
                                        origin=PASS_ID,
                                        origin_run_id=run.execution_id,
                                        resolved_by=result.resolved_by,
                                    ))
                                else:
                                    edges.append(make_unresolved_edge(
                                        "gdscript", caller.id, called_name,
                                        node.start_point[0] + 1,
                                        PASS_ID, run.execution_id,
                                    ))

        return edges


_analyzer = GDScriptAnalyzer()


@register_analyzer("gdscript")
def analyze_gdscript(repo_root: Path) -> AnalysisResult:
    """Analyze all GDScript files in the repository."""
    return _analyzer.analyze(repo_root)
