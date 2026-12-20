# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fish shell analysis pass using tree-sitter.

Detects:
- Function definitions (the signature lists the names after a literal
  ``--argument`` flag; the ``--argument-names`` and ``-a`` spellings are not read)
- Alias declarations
- Global variable assignments (set -g, set -gx, set -U, set -Ux, set -x)
- Source statements, as ``sources`` edges from the file's node
  (``make_file_id``). ``source`` reads its path against the shell's working
  directory, which the script does not say, so the path is looked up next to
  the sourcing file and then at the repository root
  (``edge_target.in_tree_file_id``): a hit is that file's node, and anything
  else (an absolute path, a ``$var`` path, a file that is not here) is the
  ``make_module_import_dst`` stand-in for the path as written
- Command calls

Fish is a modern, user-friendly shell with clean syntax.
The tree-sitter-fish parser handles .fish configuration and script files.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract function definitions, aliases, and global variables
2. Pass 2: Extract source (import) edges and function call edges

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Fish-specific extraction
logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates ~150 lines of boilerplate
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for Fish grammar
- Identity (ADR-0035 §1, scheme v9; INV-punig): a function, alias or global
  variable defined inside a function hashes the chain of functions around it
  (``overload_arity.nested_qualified_name``), as Bash's nested functions do, so
  ``function inner`` in ``outer_a`` and in ``outer_b`` are two identities and
  deleting ``outer_a`` moves nothing. Fish makes such a definition global when
  its outer function runs; the chain says where it is written. A top-level
  symbol hashes no chain and keeps its value.
- Fish is a popular shell alternative with many users
- Enables analysis of Fish configurations for DevOps/automation
"""
from __future__ import annotations

import posixpath
from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    ancestor_labels,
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
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import nested_qualified_name

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("fish")


def find_fish_files(repo_root: Path) -> Iterator[Path]:
    """Find all Fish shell files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def is_fish_tree_sitter_available() -> bool:
    """Check if tree-sitter-fish is available."""
    return _analyzer._check_grammar_available()


def _find_children_by_type(
    node: "tree_sitter.Node", child_type: str
) -> list["tree_sitter.Node"]:
    """Find all children of given type."""
    return [child for child in node.children if child.type == child_type]


def _enclosing_functions(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The names of the functions whose bodies hold ``node``, outermost first."""
    def label_of(ancestor: "tree_sitter.Node") -> Optional[str]:
        if ancestor.type != "function_definition":
            return None
        words = _find_children_by_type(ancestor, "word")
        return node_text(words[0], source) if words else None
    return ancestor_labels(node, label_of)


def _make_symbol(
    analyzer: "FishAnalyzer", rel_path: str, run_id: str, node: "tree_sitter.Node",
    source: bytes, name: str, kind: str,
    signature: Optional[str] = None, meta: Optional[dict[str, Any]] = None,
) -> Symbol:
    """Create a Symbol with consistent formatting."""
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    sym_id = make_symbol_id("fish", rel_path, start_line, end_line, name, kind)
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
        language="fish",
        path=rel_path,
        span=span,
        origin=PASS_ID,
        origin_run_id=run_id,
        stable_id=analyzer.compute_stable_id(
            node, kind=kind, name=name,
            # INV-punig (scheme v9): the functions this one is defined in, as
            # Bash's nested functions hash them; empty at top level, where the
            # value is unchanged.
            qualified_name=nested_qualified_name(_enclosing_functions(node, source), name),
            # WI-bokab (v7): fold the declaring file's identity so two symbols
            # with the same (kind, name) in different files hash distinctly.
            # ``rel_path`` is the repo-relative path threaded down from
            # extract_symbols_from_file(self, ..., rel_path, run).
            file_stable_id=analyzer._file_anchor(rel_path),
        ),
        signature=signature,
        meta=meta,
    )


def _get_enclosing_function_fish(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function whose definition contains ``node``.

    Keyed by the definition's POSITION, not its name (INV-midag, WI-mapor).
    Fish lets a script define a function twice (the later definition wins
    when it runs), and the name lookup credited both bodies' calls to the
    last one.
    """
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            sym = symbol_declared_by(current, decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None  # pragma: no cover - no enclosing function found


# ---------------------------------------------------------------------------
# FishAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


class FishAnalyzer(TreeSitterAnalyzer):
    """Fish shell analyzer using tree-sitter-language-pack."""

    lang = "fish"
    file_patterns: ClassVar[list[str]] = ["*.fish"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "fish"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract function, alias, and variable symbols from a Fish file."""
        analysis = FileAnalysis()

        for node in iter_tree(tree.root_node):
            if node.type == "function_definition":
                self._process_function(node, source, rel_path, run.execution_id, analysis)
            elif node.type == "command":
                self._process_command_symbols(node, source, rel_path, run.execution_id, analysis)

        return analysis

    def _process_function(
        self, node: "tree_sitter.Node", source: bytes,
        rel_path: str, run_id: str, analysis: FileAnalysis,
    ) -> None:
        """Process a function definition for symbol extraction."""
        words = _find_children_by_type(node, "word")
        if not words:
            return  # pragma: no cover

        func_name = None
        arguments = []
        in_arguments = False

        for word in words:
            text = node_text(word, source)
            if func_name is None:
                func_name = text
            elif text == "--argument":
                in_arguments = True
            elif text.startswith("--"):
                in_arguments = False
            elif in_arguments:
                arguments.append(text)

        if func_name:
            signature = f"({', '.join(arguments)})" if arguments else "()"
            sym = _make_symbol(self, rel_path, run_id, node, source, func_name, "function", signature=signature)
            analysis.add_symbol(sym, node)
            analysis.symbol_by_name[func_name] = sym

    def _process_command_symbols(
        self, node: "tree_sitter.Node", source: bytes,
        rel_path: str, run_id: str, analysis: FileAnalysis,
    ) -> None:
        """Process a command for symbol extraction (alias, set -g)."""
        words = _find_children_by_type(node, "word")
        if not words:
            return  # pragma: no cover

        cmd_name = node_text(words[0], source)

        if cmd_name == "alias" and len(words) >= 2:
            alias_name = node_text(words[1], source)
            sym = _make_symbol(self, rel_path, run_id, node, source, alias_name, "alias")
            analysis.add_symbol(sym, node)

        elif cmd_name == "set" and len(words) >= 2:
            var_name = None
            is_global = False

            for word in words[1:]:
                text = node_text(word, source)
                if text in ["-g", "-gx", "-U", "-Ux", "-x"]:
                    is_global = True
                elif not text.startswith("-") and var_name is None:
                    var_name = text
                    break

            if var_name and is_global:
                sym = _make_symbol(self, rel_path, run_id, node, source, var_name, "variable")
                analysis.add_symbol(sym, node)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract source and call edges from Fish commands."""
        edges: list[Edge] = []
        # Every declaration of this file, by position (INV-midag).
        decl_index = symbols_at(self.file_symbols(local_symbols))

        for node in iter_tree(tree.root_node):
            if node.type == "command":
                self._process_command_edges(
                    node, source, file_path, rel_path, run.execution_id,
                    decl_index, resolver, edges,
                )

        return edges

    def _process_command_edges(
        self, node: "tree_sitter.Node", source: bytes,
        file_path: Path, rel_path: str, run_id: str,
        decl_index: SymbolsAt, resolver: "NameResolver",
        edges: list[Edge],
    ) -> None:
        """Process a command for edge extraction."""
        words = _find_children_by_type(node, "word")
        if not words:
            return  # pragma: no cover - defensive

        cmd_name = node_text(words[0], source)

        if cmd_name == "source":
            source_path = None
            found_source_cmd = False
            for child in node.children:
                if child.type == "word":
                    text = node_text(child, source)
                    if text == "source":
                        found_source_cmd = True
                    elif found_source_cmd:
                        source_path = text
                        break
                elif child.type == "concatenation" and found_source_cmd:
                    source_path = node_text(child, source)
                    break

            if source_path:
                # The sourced file's node when it is a file of this
                # repository, else the stand-in for the path as written.
                target = in_tree_file_id(file_path, rel_path, [
                    posixpath.join(posixpath.dirname(rel_path), source_path),
                    source_path,
                ])
                edges.append(
                    Edge.create(
                        src=make_file_id("fish", rel_path),
                        dst=target or make_module_import_dst("fish", source_path),
                        edge_type="sources",
                        evidence_type="source_statement",
                        line=node.start_point[0] + 1,
                        confidence=0.9,
                        is_resolved=target is not None,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    )
                )

        elif cmd_name not in ("alias", "set"):
            caller = _get_enclosing_function_fish(node, decl_index)
            if caller:
                result = resolver.lookup(cmd_name)
                if result.symbol is not None:
                    edges.append(
                        Edge.create(
                            src=caller.id,
                            dst=result.symbol.id,
                            edge_type="calls",
                            evidence_type="ast_call",
                            line=node.start_point[0] + 1,
                            resolution_score=result.confidence,
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            resolved_by=result.resolved_by,
                        )
                    )
                else:
                    edges.append(make_unresolved_edge(
                        "fish", caller.id, cmd_name,
                        node.start_point[0] + 1,
                        PASS_ID, run_id,
                    ))


_analyzer = FishAnalyzer()


@register_analyzer("fish")
def analyze_fish(repo_root: Path) -> AnalysisResult:
    """Analyze Fish shell files in a repository."""
    return _analyzer.analyze(repo_root)
