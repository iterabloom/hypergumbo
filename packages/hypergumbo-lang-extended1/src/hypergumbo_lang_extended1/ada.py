# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ada analysis pass using tree-sitter.

Detects:
- Package specifications and bodies
- Function and procedure declarations/implementations
- Type definitions (records, enums, arrays; all emitted as kind ``type``)
- Constants and variables
- With clauses (imports)

Ada is a strongly-typed, safety-critical language used in aerospace,
defense, medical devices, and embedded systems where reliability is paramount.
The tree-sitter-ada parser handles .ads (spec), .adb (body), and .ada files.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract all symbols from all files
2. Pass 2: Extract edges: calls resolved with NameResolver (a
   ``package X renames Y`` alias is passed as a path hint), and one
   ``imports`` edge per unit a ``with`` clause names, from the file's node
   (``make_file_id``). Its dst is the ``package`` symbol the run-wide registry
   holds under that name, compared without case as Ada compares names (the
   registry keeps one symbol per name, so of a spec and its body it is the
   one registered last), else the ``make_module_import_dst`` stand-in
   ``ada:<Unit.Name>:0-0:module:module`` (``Ada.Text_IO``, or a unit that is
   a subprogram and not a package)

A call whose callee the resolver cannot find still gets an edge, built by
``make_unresolved_edge`` (e.g. ``Ada.Text_IO.Put_Line``). The caller is the
enclosing ``subprogram_body``, looked up by its position among the file's
symbols, so each overload anchors its own calls; calls outside any
subprogram body are dropped.

Known gap: ``symbol_by_name`` (and the repo-wide registry) is keyed by bare
name, last writer wins, so overloaded subprograms collapse into one symbol
for callee resolution.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Ada-specific extraction
logic.

Functions and procedures record their parameters in ``meta["parameters"]``,
typed by subtype mark (``_ada_parameters``), and their stable_id hashes them
(``overload_arity.node_declared_arity_stable_id``, WI-tusad): ``Run`` and
``Run (X : Integer)`` tied on ``param_count 0``. A function's stable_id also
hashes its result subtype (``_ada_result_type``; the typed tier over
``(T1,...)->R``), which is part of Ada's overload profile: ``function F
return Integer`` and ``function F return Float`` tied on everything else.
Every stable_id hashes the packages and subprograms enclosing the symbol,
minus a library-level package (``_ada_scope``; INV-fabih): ``procedure Inner``
nested in two procedures tied. A library-level subprogram is not dropped, so
a declaration nested in library-level ``procedure Main`` hashes the chain
``[Main]``. A library-level declaration's own chain is empty, so the scope
moved only nested declarations' ids, and the result type only functions'.

Why This Design
---------------
- TreeSitterAnalyzer eliminates ~150 lines of boilerplate
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for Ada grammar
- Ada is essential for safety-critical systems (aerospace, defense, medical)
- Supports both specification (.ads) and body (.adb) files
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    SymbolsAt,
    enclosing_declared_symbol,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, nested_qualified_name, node_declared_arity_stable_id,
    parameter_entry,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("ada")


def find_ada_files(repo_root: Path) -> Iterator[Path]:
    """Find all Ada files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _extract_formal_part(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract parameters from formal_part node."""
    formal_part = find_child_by_type(node, "formal_part")
    if formal_part:
        return node_text(formal_part, source)
    return None


def _ada_parameters(spec: "tree_sitter.Node", source: bytes) -> list[dict[str, Any]]:
    """``meta["parameters"]`` of a subprogram spec (WI-tusad).

    One ``parameter_specification`` may name several parameters of one
    subtype (``Y, Z : in out Float := 1.0``); each is an entry typed by its
    subtype mark (the mode is not part of Ada's overload profile), defaulted
    when the specification has ``:=``. No ``formal_part`` is ``[]``.
    """
    entries: list[dict[str, Any]] = []
    formal = find_child_by_type(spec, "formal_part")
    for param in formal.children if formal is not None else ():
        if param.type != "parameter_specification":
            continue
        mark = param.child_by_field_name("subtype_mark")
        type_text = " ".join(node_text(mark, source).split()) if mark is not None else None
        default = any(c.type == ":=" for c in param.children)
        for child in param.children:
            if child.type == ":":
                break
            if child.type == "identifier":
                entries.append(parameter_entry(node_text(child, source), type_text, default=default))
    return entries


#: The spec nodes a subprogram symbol is anchored on; its scope is read from
#: the enclosing ``subprogram_body`` / ``subprogram_declaration``, which is the
#: subprogram itself and not a scope of it.
_ADA_SPEC_NODES = frozenset({"function_specification", "procedure_specification"})


def _ada_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The packages and subprograms enclosing ``node``, outermost first, minus
    the library-level package (INV-fabih).

    Every Ada symbol hashed an empty qualified name, so ``procedure Inner``
    nested in procedures ``A`` and ``B`` (or a type in two nested packages)
    tied and deleting the first moved the second. The library-level unit (a
    package directly under ``compilation_unit``) encloses the whole file and
    is not in the chain, so a library-level declaration keeps its value
    (``overload_arity.nested_qualified_name`` is ``""`` for it).
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type == "subprogram_body":
            spec = next((c for c in n.children if c.type in _ADA_SPEC_NODES), None)
            name_node = find_child_by_type(spec, "identifier") if spec is not None else None
        elif n.type in ("package_body", "package_declaration") and (
            n.parent is None or n.parent.type != "compilation_unit"
        ):
            name_node = find_child_by_type(n, "identifier")
        else:
            return None
        return node_text(name_node, source) if name_node is not None else None
    start = node.parent if node.type in _ADA_SPEC_NODES and node.parent is not None else node
    return ancestor_labels(start, label)


def _ada_result_type(spec: "tree_sitter.Node", source: bytes) -> str:
    """The result subtype of a function spec (``return Integer`` -> ``Integer``),
    whitespace-normalized: part of Ada's overload profile, so a function's
    stable_id hashes it (``F return Integer`` / ``F return Float``)."""
    result = find_child_by_type(spec, "result_profile")
    if result is None:  # pragma: no cover - a function_specification always has one
        return ""
    return " ".join(
        " ".join(node_text(c, source).split()) for c in result.children if c.type != "return"
    )


def _make_symbol(analyzer: "AdaAnalyzer", rel_path: str, run_id: str, node: "tree_sitter.Node", name: str, kind: str,
                 source: bytes, signature: Optional[str] = None, meta: Optional[dict[str, Any]] = None,
                 cc_node: "Optional[tree_sitter.Node]" = None, result_type: str = "") -> Symbol:
    """Create a Symbol with consistent formatting.

    INV-loguk: ``cc_node`` is the subtree to compute cyclomatic_complexity +
    line_span from — the subprogram BODY for callables (the ``node`` used
    for the id/span is the spec, which is a single line and carries no body).
    Only callable body paths pass it; non-callable kinds (package/type/
    variable) leave it None and keep CC/LOC None.
    """
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    sym_id = make_symbol_id("ada", rel_path, start_line, end_line, name, kind)
    span = Span(
        start_line=start_line,
        start_col=node.start_point[1],
        end_line=end_line,
        end_col=node.end_point[1],
    )
    return Symbol(
        id=sym_id,
        name=name,
        kind=kind,
        language="ada",
        path=rel_path,
        span=span,
        origin=PASS_ID,
        origin_run_id=run_id,
        # WI-tusad: the arity (with subtype marks) comes from
        # meta["parameters"], so the overloads Run / Run (X) stop tying.
        stable_id=node_declared_arity_stable_id(
            analyzer, node, kind=kind, name=name, meta=meta,
            # INV-fabih: nested packages/subprograms; a function's result type.
            qualified_name=nested_qualified_name(_ada_scope(node, source), name),
            result_type=result_type,
            # WI-bokab (v7): fold the declaring file's identity so two symbols
            # with the same (kind, name) in different files hash distinctly.
            # ``rel_path`` is the repo-relative path threaded down from
            # extract_symbols_from_file; the base helper byte-matches the file
            # Symbol's own stable_id.
            file_stable_id=analyzer._file_anchor(rel_path),
        ),
        signature=signature,
        meta=meta,
        cyclomatic_complexity=(
            compute_cyclomatic_complexity(cc_node, "ada") if cc_node is not None else None
        ),
        line_span=(
            cc_node.end_point[0] - cc_node.start_point[0] + 1
            if cc_node is not None else None
        ),
    )


def _process_package_declaration(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node") -> Optional[Symbol]:
    """Process a package declaration (spec)."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return None  # pragma: no cover - defensive

    pkg_name = node_text(name_node, source)
    return _make_symbol(analyzer, rel_path, run_id, node, pkg_name, "package", source)


def _process_package_body(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node") -> Optional[Symbol]:
    """Process a package body."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return None  # pragma: no cover - defensive

    pkg_name = node_text(name_node, source)
    return _make_symbol(analyzer, rel_path, run_id, node, pkg_name, "package", source)


def _process_subprogram_declaration(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node") -> Optional[Symbol]:
    """Process a function or procedure declaration."""
    func_spec = find_child_by_type(node, "function_specification")
    proc_spec = find_child_by_type(node, "procedure_specification")

    if func_spec:
        return _process_function_spec(analyzer, source, rel_path, run_id, func_spec)
    elif proc_spec:
        return _process_procedure_spec(analyzer, source, rel_path, run_id, proc_spec)
    return None  # pragma: no cover - defensive


def _process_subprogram_body(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node") -> Optional[Symbol]:
    """Process a function or procedure body (implementation)."""
    func_spec = find_child_by_type(node, "function_specification")
    proc_spec = find_child_by_type(node, "procedure_specification")

    # INV-loguk: the spec node carries no body, so CC/LOC must be computed from
    # the enclosing subprogram_body subtree (passed as cc_node).
    if func_spec:
        return _process_function_spec(analyzer, source, rel_path, run_id, func_spec, cc_node=node)
    elif proc_spec:
        return _process_procedure_spec(analyzer, source, rel_path, run_id, proc_spec, cc_node=node)
    return None  # pragma: no cover - defensive


def _process_function_spec(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node", cc_node: "Optional[tree_sitter.Node]" = None) -> Optional[Symbol]:
    """Process a function specification."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return None  # pragma: no cover - defensive

    func_name = node_text(name_node, source)

    # Build signature from formal_part and result_profile
    signature_parts = []
    formal_part = _extract_formal_part(node, source)
    if formal_part:
        signature_parts.append(formal_part)

    result = find_child_by_type(node, "result_profile")
    if result:
        signature_parts.append(node_text(result, source))

    signature = " ".join(signature_parts) if signature_parts else None
    meta = {PARAMETERS_KEY: _ada_parameters(node, source)}
    return _make_symbol(
        analyzer, rel_path, run_id, node, func_name, "function", source,
        signature=signature, meta=meta, cc_node=cc_node,
        result_type=_ada_result_type(node, source),
    )


def _process_procedure_spec(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node", cc_node: "Optional[tree_sitter.Node]" = None) -> Optional[Symbol]:
    """Process a procedure specification."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return None  # pragma: no cover - defensive

    proc_name = node_text(name_node, source)
    signature = _extract_formal_part(node, source)
    meta = {PARAMETERS_KEY: _ada_parameters(node, source)}
    return _make_symbol(analyzer, rel_path, run_id, node, proc_name, "procedure", source, signature=signature, meta=meta, cc_node=cc_node)


def _process_type_declaration(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node") -> Optional[Symbol]:
    """Process a type declaration (record, enum, etc.)."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return None  # pragma: no cover - defensive

    type_name = node_text(name_node, source)
    return _make_symbol(analyzer, rel_path, run_id, node, type_name, "type", source)


def _process_object_declaration(analyzer: "AdaAnalyzer", source: bytes, rel_path: str, run_id: str, node: "tree_sitter.Node") -> Optional[Symbol]:
    """Process an object declaration (constant or variable)."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return None  # pragma: no cover - defensive

    obj_name = node_text(name_node, source)

    # Check if it's a constant
    is_constant = find_child_by_type(node, "constant") is not None
    kind = "constant" if is_constant else "variable"

    return _make_symbol(analyzer, rel_path, run_id, node, obj_name, kind, source)


def _extract_package_renames(
    tree: "tree_sitter.Tree", source: bytes
) -> dict[str, str]:
    """Extract package renaming declarations for disambiguation.

    In Ada:
        package TIO renames Ada.Text_IO;

    Returns a dict mapping alias names to full package paths.
    """
    renames: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "package_renaming_declaration":
            continue

        alias_name: Optional[str] = None
        full_path: Optional[str] = None

        for child in node.children:
            if child.type == "identifier" and alias_name is None:
                alias_name = node_text(child, source)
            elif child.type == "selected_component":
                full_path = node_text(child, source)

        if alias_name and full_path:
            renames[alias_name] = full_path

    return renames


def _get_call_target_name(node: "tree_sitter.Node", source: bytes) -> tuple[Optional[str], Optional[str]]:
    """Extract the target name from a procedure_call_statement or function_call.

    Returns (target_name, receiver) where:
    - target_name is the simple name (last identifier) for resolution
    - receiver is the first part of qualified calls (e.g., "TIO" from "TIO.Put_Line")
    """
    for child in node.children:
        if child.type == "identifier":
            return (node_text(child, source), None)
        elif child.type == "selected_component":
            # Get all identifiers for qualified calls
            identifiers: list[str] = []
            for sub in child.children:
                if sub.type == "identifier":
                    identifiers.append(node_text(sub, source))
            if identifiers:
                # last is target, first is receiver
                target_name = identifiers[-1]
                receiver = identifiers[0] if len(identifiers) > 1 else None
                return (target_name, receiver)
    return (None, None)  # pragma: no cover - defensive


#: The declarations an Ada call is anchored on.
_ADA_SUBPROGRAM_BODIES = frozenset({"subprogram_body"})


def _find_enclosing_subprogram(
    node: "tree_sitter.Node",
    subprograms_at: SymbolsAt,
) -> Optional[Symbol]:
    """The function / procedure whose body holds ``node``, by POSITION.

    Looked up by the body's start (:func:`symbols_at`), not its name: two
    overloads, on one line or two, are two symbols and each anchors its own
    calls.
    """
    return enclosing_declared_symbol(node, subprograms_at, _ADA_SUBPROGRAM_BODIES)


class AdaAnalyzer(TreeSitterAnalyzer):
    """Ada language analyzer using tree-sitter-language-pack."""

    lang = "ada"
    file_patterns: ClassVar[list[str]] = ["*.ads", "*.adb", "*.ada"]

    #: ``package`` symbol ids by lowercased name, for what a ``with`` clause
    #: names. Built on first use in Pass 2 and live only inside ``analyze()``.
    _package_index: Optional[dict[str, str]] = None
    language_pack_name = "ada"
    #: Pass 1 keeps nothing between files; Pass 2 keeps only the package
    #: index, built from the run's registry, which each worker builds again
    #: with the same answer.
    keeps_no_pass_state: ClassVar[bool] = True

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract package, function, procedure, type, and constant symbols."""
        analysis = FileAnalysis()

        for node in iter_tree(tree.root_node):
            sym: Optional[Symbol] = None
            if node.type == "package_declaration":
                sym = _process_package_declaration(self, source, rel_path, run.execution_id, node)
            elif node.type == "package_body":
                sym = _process_package_body(self, source, rel_path, run.execution_id, node)
            elif node.type == "subprogram_declaration":
                sym = _process_subprogram_declaration(self, source, rel_path, run.execution_id, node)
            elif node.type == "subprogram_body":
                sym = _process_subprogram_body(self, source, rel_path, run.execution_id, node)
            elif node.type == "full_type_declaration":
                sym = _process_type_declaration(self, source, rel_path, run.execution_id, node)
            elif node.type == "object_declaration":
                sym = _process_object_declaration(self, source, rel_path, run.execution_id, node)

            if sym:
                analysis.add_symbol(sym, node)
                if sym.kind in ("function", "procedure"):
                    analysis.symbol_by_name[sym.name] = sym

        return analysis

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract Ada package renaming declarations for disambiguation."""
        return _extract_package_renames(tree, source)

    def analyze(
        self, repo_root: Path, max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run the base two-pass analysis with a fresh package index."""
        self._package_index = None
        try:
            return super().analyze(repo_root, max_files)
        finally:
            self._package_index = None

    def _package_ids(self, global_symbols: dict[str, Symbol]) -> dict[str, str]:
        """The run's ``package`` symbol ids by lowercased name, built once."""
        if self._package_index is None:
            self._package_index = {
                sym.name.lower(): sym.id
                for sym in global_symbols.values() if sym.kind == "package"
            }
        return self._package_index

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract import and call edges from an Ada file."""
        edges: list[Edge] = []
        subprograms_at = symbols_at(self.file_symbols(local_symbols))

        for node in iter_tree(tree.root_node):
            # Process imports (with_clause)
            if node.type == "with_clause":
                for child in node.children:
                    # The ``with`` keyword and the separators are their own
                    # node types; only a unit name is one of these two.
                    if child.type not in ("selected_component", "identifier"):
                        continue
                    import_name = node_text(child, source)
                    package_id = self._package_ids(global_symbols).get(
                        import_name.lower(),
                    )
                    edges.append(
                        Edge.create(
                            src=make_file_id("ada", rel_path),
                            dst=package_id
                            or make_module_import_dst("ada", import_name),
                            edge_type="imports",
                            evidence_type="import_declaration",
                            line=node.start_point[0] + 1,
                            confidence=0.9,
                            is_resolved=package_id is not None,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                        )
                    )

            # Process procedure calls
            elif node.type == "procedure_call_statement":
                target_name, receiver = _get_call_target_name(node, source)
                if target_name:
                    caller = _find_enclosing_subprogram(node, subprograms_at)
                    if caller:
                        # Get path hint from package renames
                        path_hint = import_aliases.get(receiver) if receiver else None
                        # Use resolver for callee resolution
                        lookup_result = resolver.lookup(target_name, path_hint=path_hint)
                        if lookup_result.found and lookup_result.symbol:
                            edges.append(Edge.create(
                                src=caller.id,
                                dst=lookup_result.symbol.id,
                                edge_type="calls",
                                evidence_type="ast_call",
                                line=node.start_point[0] + 1,
                                resolution_score=lookup_result.confidence,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                resolved_by=lookup_result.resolved_by,
                            ))
                        else:
                            # External procedure (e.g., Ada.Text_IO.Put_Line)
                            edges.append(make_unresolved_edge(
                                "ada", caller.id, target_name,
                                node.start_point[0] + 1,
                                PASS_ID, run.execution_id,
                            ))

            # Process function calls
            elif node.type == "function_call":
                target_name, receiver = _get_call_target_name(node, source)
                if target_name:
                    caller = _find_enclosing_subprogram(node, subprograms_at)
                    if caller:
                        # Get path hint from package renames
                        path_hint = import_aliases.get(receiver) if receiver else None
                        # Use resolver for callee resolution
                        lookup_result = resolver.lookup(target_name, path_hint=path_hint)
                        if lookup_result.found and lookup_result.symbol:
                            edges.append(Edge.create(
                                src=caller.id,
                                dst=lookup_result.symbol.id,
                                edge_type="calls",
                                evidence_type="ast_call",
                                line=node.start_point[0] + 1,
                                resolution_score=lookup_result.confidence,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                resolved_by=lookup_result.resolved_by,
                            ))
                        else:
                            # External function
                            edges.append(make_unresolved_edge(
                                "ada", caller.id, target_name,
                                node.start_point[0] + 1,
                                PASS_ID, run.execution_id,
                            ))

        return edges


_analyzer = AdaAnalyzer()


def is_ada_tree_sitter_available() -> bool:
    """Check if tree-sitter-ada is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("ada")
def analyze_ada(repo_root: Path) -> AnalysisResult:
    """Analyze Ada files in a repository."""
    return _analyzer.analyze(repo_root)
