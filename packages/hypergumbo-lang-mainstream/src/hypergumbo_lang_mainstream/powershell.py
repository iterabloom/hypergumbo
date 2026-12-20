# SPDX-License-Identifier: AGPL-3.0-or-later
"""PowerShell analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse PowerShell files and extract:
- Function definitions
- Filter definitions
- Workflow definitions (PowerShell 5.1)
- Parameter declarations with types
- Command/function calls. A module-qualified cmdlet that does not resolve
  in-repo still emits an unresolved edge carrying a structured
  ``ExternalRef`` and ``module_hint`` (WI-nigah Tier 2), so the callee is
  named rather than dropped
- Module imports (Import-Module, using module)
- One ``file`` symbol per script, which is the enclosing scope Pass 2
  attributes top-level calls to
- Per-symbol identity (``stable_id``, anchored on the file's own stable id;
  a function nested in another hashes the enclosing functions, INV-fabih)
  and metrics (cyclomatic complexity, line span)

If tree-sitter with PowerShell support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter with PowerShell grammar is available
2. If not available, return skipped result (not an error)
3. Parse all PowerShell files and extract symbols
4. Detect Import-Module and using statements for import edges (file node ->
   ``make_module_import_dst("powershell", <module>)``; it was
   ``powershell:?:?:<module>:module``, ``?`` in the span slot, WI-tatop)
5. Detect command invocations for call edges

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for PowerShell grammar
- PowerShell is essential for Windows/Azure automation
- Enables analysis of DevOps and infrastructure scripts

PowerShell-Specific Considerations
----------------------------------
- Functions use verb-noun naming (Get-User, Set-Config)
- Parameters can have types, defaults, and attributes
- Filters are special functions for pipeline processing
- Workflows (deprecated) may appear in legacy code
- Import-Module and using module for dependencies
"""
from __future__ import annotations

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
from hypergumbo_core.ir import AnalysisRun, Edge, ExternalRef, Span, Symbol, make_pass_id
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import nested_qualified_name
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("powershell")


def find_powershell_files(repo_root: Path) -> Iterator[Path]:
    """Yield all PowerShell files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _extract_function_signature(func_node: "tree_sitter.Node", source: bytes) -> str:
    """Extract function signature showing parameters and types.

    PowerShell function syntax:
        function Verb-Noun {
            param(
                [Type]$ParamName,
                [Type]$ParamName = Default
            )
        }

    Returns signature like "([string]$UserId, [int]$Age)".
    """
    # Find the script_block inside the function
    script_block = find_child_by_type(func_node, "script_block")
    if not script_block:
        return "()"

    # Find param_block inside script_block
    param_block = find_child_by_type(script_block, "param_block")
    if not param_block:
        return "()"

    # Find parameter_list inside param_block
    param_list = find_child_by_type(param_block, "parameter_list")
    if not param_list:
        return "()"  # pragma: no cover - defensive

    # Extract parameters
    params: list[str] = []
    for child in param_list.children:
        if child.type == "script_parameter":
            param_str = _extract_parameter(child, source)
            if param_str:
                params.append(param_str)

    return f"({', '.join(params)})"


def _extract_parameter(param_node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract a single parameter with its type annotation."""
    type_str: Optional[str] = None
    var_name: Optional[str] = None

    for child in param_node.children:
        if child.type == "attribute_list":
            # Look for type_literal in attribute
            for attr in child.children:
                if attr.type == "attribute":
                    type_lit = find_child_by_type(attr, "type_literal")
                    if type_lit:
                        type_str = node_text(type_lit, source).strip()
        elif child.type == "variable":
            var_name = node_text(child, source).strip()

    if var_name:
        if type_str:
            return f"{type_str}{var_name}"
        return var_name
    return None  # pragma: no cover - defensive


def _make_powershell_symbol(
    file_path: str,
    run_id: str,
    node: "tree_sitter.Node",
    name: str,
    kind: str,
    signature: Optional[str] = None,
) -> Symbol:
    """Create a Symbol from a tree-sitter node."""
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
    sym_id = make_symbol_id("powershell", file_path, start_line, end_line, name, kind)
    return Symbol(
        id=sym_id,
        name=name,
        # ADR-0032: canonical_name dropped (was redundant with name=).
        kind=kind,
        language="powershell",
        path=file_path,
        span=span,
        origin=PASS_ID,
        origin_run_id=run_id,
        signature=signature,
        cyclomatic_complexity=compute_cyclomatic_complexity(node, "powershell"),
        line_span=end_line - start_line + 1,
    )


def _find_enclosing_function_powershell(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function whose ``function`` statement contains ``node``.

    Keyed by the statement's POSITION, not its name (INV-midag, WI-mapor).
    PowerShell lets a script define a function twice (the later definition
    wins at run time), and the name lookup credited both bodies' calls to
    the last one.
    """
    current = node.parent
    while current is not None:
        if current.type == "function_statement":
            sym = symbol_declared_by(current, decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None  # pragma: no cover - defensive


def _process_import_module(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: str,
    edges: list[Edge],
    *,
    run_id: str,
) -> None:
    """Process Import-Module command to extract module name."""
    elements_node = find_child_by_type(node, "command_elements")
    if elements_node:
        for child in elements_node.children:
            if child.type == "generic_token":
                module_text = node_text(child, source).strip()
                if module_text and not module_text.startswith("-"):
                    edges.append(Edge.create(
                        src=make_file_id("powershell", file_path),
                        dst=make_module_import_dst("powershell", module_text),
                        edge_type="imports",
                        evidence_type="import",
                        line=node.start_point[0] + 1,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))
                    return


def _process_using_command(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: str,
    edges: list[Edge],
    *,
    run_id: str,
) -> None:
    """Process 'using' command to extract module imports."""
    elements_node = find_child_by_type(node, "command_elements")
    if elements_node:
        tokens = [
            node_text(child, source).strip()
            for child in elements_node.children
            if child.type == "generic_token"
        ]
        if len(tokens) >= 2 and tokens[0].lower() == "module":
            module_name = tokens[1]
            edges.append(Edge.create(
                src=make_file_id("powershell", file_path),
                dst=make_module_import_dst("powershell", module_name),
                edge_type="imports",
                evidence_type="import",
                line=node.start_point[0] + 1,
                origin=PASS_ID,
                origin_run_id=run_id,
            ))


def _extract_powershell_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    analysis: FileAnalysis,
    symbol_registry: dict[str, Symbol],
) -> None:
    """Extract symbols from a parsed PowerShell file (pass 1).

    Each symbol goes through ``analysis.add_symbol`` with its node (base-class
    shape_id auto-wiring, spec §6 shape_id): two same-name functions on one
    line get two ids, the later with its ``@<column>`` (ADR-0036 Ruling 1).
    """
    # WI-bokab (v7): file-identity anchor for this file's symbols. ``file_path``
    # is the repo-relative path here — the ``extract_symbols_from_file`` override
    # passes ``rel_path`` into this argument. Folded into compute_stable_id's
    # containing slot (via the base ``_file_anchor`` helper) so same-name
    # functions/filters/workflows in different files hash distinctly.
    file_stable_id = _analyzer._file_anchor(file_path)
    for node in iter_tree(tree.root_node):
        if node.type == "function_statement":
            # Process a function, filter, or workflow definition
            kind = "function"
            for child in node.children:
                if child.type == "filter":
                    kind = "filter"
                    break
                elif child.type == "workflow":
                    kind = "workflow"
                    break
                elif child.type == "function":
                    kind = "function"
                    break

            name_node = find_child_by_type(node, "function_name")
            if name_node:
                func_name = node_text(name_node, source).strip()
                sig = _extract_function_signature(node, source)
                sym = _make_powershell_symbol(
                    file_path, run_id, node, func_name, kind, signature=sig
                )
                # INV-fabih: a function nested in another hashes the
                # enclosing functions ("" at top level, which keeps its value).
                enclosing = ancestor_labels(node, lambda n: (
                    node_text(nm, source).strip()
                    if n.type == "function_statement"
                    and (nm := find_child_by_type(n, "function_name")) is not None
                    else None
                ))
                sym.stable_id = _analyzer.compute_stable_id(
                    node, kind=kind, name=func_name,
                    qualified_name=nested_qualified_name(enclosing, func_name),
                    file_stable_id=file_stable_id,
                )
                analysis.add_symbol(sym, node)
                # Register functions for call resolution
                if kind in ("function", "filter", "workflow"):
                    symbol_registry[func_name] = sym


def _extract_powershell_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    edges: list[Edge],
    decl_index: SymbolsAt,
    resolver: NameResolver,
    module_symbol: Optional[Symbol] = None,
    run_id: str = "",
) -> None:
    """Extract edges from a parsed PowerShell file (pass 2)."""
    _caller_path = str(file_path)
    for node in iter_tree(tree.root_node):
        if node.type == "command":
            command_name_node = find_child_by_type(node, "command_name")
            if command_name_node:
                command_name = node_text(command_name_node, source).strip()

                if command_name.lower() == "import-module":
                    _process_import_module(node, source, file_path, edges, run_id=run_id)
                elif command_name.lower() == "using":
                    _process_using_command(node, source, file_path, edges, run_id=run_id)
                else:
                    # Check if inside a function, fall back to module symbol
                    caller = _find_enclosing_function_powershell(node, decl_index) or module_symbol
                    if caller:
                        # Use resolver for callee resolution
                        lookup_result = resolver.lookup(command_name, caller_path=_caller_path)
                        if lookup_result.found and lookup_result.symbol:
                            edges.append(Edge.create(
                                src=caller.id,
                                dst=lookup_result.symbol.id,
                                edge_type="calls",
                                evidence_type="ast_call",
                                line=node.start_point[0] + 1,
                                resolution_score=lookup_result.confidence,
                                origin=PASS_ID,
                                origin_run_id=run_id,
                                resolved_by=lookup_result.resolved_by,
                            ))
                        else:
                            # External cmdlet or function. WI-nigah Tier 2:
                            # PowerShell module-qualified calls use ``\``
                            # (e.g., ``Microsoft.PowerShell.Management\Get-Process``).
                            # Split at the rightmost ``\`` so the unresolved
                            # edge carries a structured ``dst_ref`` keyed by
                            # module. Bare cmdlets / functions have no
                            # module signal at the call site — ``dst_ref``
                            # stays None.
                            if "\\" in command_name:
                                mod, _, bare = command_name.rpartition("\\")
                                edges.append(make_unresolved_edge(
                                    "powershell", caller.id, bare,
                                    node.start_point[0] + 1, PASS_ID, run_id,
                                    module_hint=mod,
                                    dst_ref=ExternalRef(
                                        lang="powershell",
                                        module_path=mod,
                                        name=bare,
                                    ),
                                ))
                            else:
                                edges.append(make_unresolved_edge(
                                    "powershell", caller.id, command_name,
                                    node.start_point[0] + 1, PASS_ID, run_id,
                                ))


class PowerShellAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based PowerShell analyzer.

    Uses tree-sitter-language-pack for the PowerShell grammar.
    Two-pass analysis: Pass 1 extracts function/filter/workflow symbols,
    Pass 2 resolves command calls and module imports into edges.
    """

    lang = "powershell"
    file_patterns: ClassVar[list[str]] = ["*.ps1", "*.psm1", "*.psd1"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "powershell"

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract function, filter, and workflow symbols from a PowerShell file."""
        analysis = FileAnalysis()
        symbol_registry: dict[str, Symbol] = {}

        # INV-kokaj: emit the file pseudo-node as kind="file" with the
        # canonical file-id shape so the orchestrator file-symbol synthesizer
        # dedups against it (existing_ids check). Edges in this analyzer
        # already source from make_file_id("powershell", file_path) (see
        # the dot-source and module-import edge emitters above), so before
        # this fix the analyzer-emitted kind="module" Symbol was orphaned
        # — edges targeted a different id that the synthesizer then
        # created. This Symbol provides an enclosing scope for top-level
        # call attribution in Pass 2.
        end_line = tree.root_node.end_point[0] + 1
        module_sym = Symbol(
            id=make_file_id("powershell", rel_path),
            name=rel_path,
            kind="file",
            language="powershell",
            path=rel_path,
            span=Span(start_line=1, end_line=end_line, start_col=0, end_col=0),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
        )
        analysis.symbols.append(module_sym)

        _extract_powershell_symbols(
            tree, source, rel_path, run.execution_id,
            analysis, symbol_registry,
        )

        # Populate symbol_by_name for edge resolution (functions/filters/workflows)
        analysis.symbol_by_name = {
            s.name: s for s in analysis.symbols
            if s.kind in ("function", "filter", "workflow")
        }

        return analysis

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict,
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> list[Edge]:
        """Extract import and call edges from a PowerShell file."""
        edges: list[Edge] = []
        # INV-kokaj: file pseudo-node is now keyed by rel_path in the
        # global registry (kind="file", name=rel_path).
        module_symbol = global_symbols.get(rel_path)
        _extract_powershell_edges(
            tree, source, rel_path, edges,
            symbols_at(self.file_symbols(local_symbols)), resolver,
            module_symbol=module_symbol,
            run_id=run.execution_id,
        )
        return edges


_analyzer = PowerShellAnalyzer()


def is_powershell_tree_sitter_available() -> bool:
    """Check if tree-sitter with PowerShell grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("powershell")
def analyze_powershell(repo_root: Path) -> AnalysisResult:
    """Analyze all PowerShell files in the repository.

    Uses two-pass analysis:
    - Pass 1: Extract all symbols from all files
    - Pass 2: Extract edges (imports + calls) using NameResolver

    Args:
        repo_root: Path to the repository root.

    Returns:
        AnalysisResult with symbols and edges found.
    """
    return _analyzer.analyze(repo_root)
