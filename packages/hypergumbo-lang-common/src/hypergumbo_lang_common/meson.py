# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meson build system analyzer using tree-sitter.

This module provides static analysis for Meson build files, extracting symbols
(projects, executables, libraries) and edges (dependencies, subdirs). Variable
assignments are tracked internally (target registry) to resolve dependencies but
are not emitted as symbols.

Meson is a modern build system designed to be fast and user-friendly. It uses
a simple declarative language in meson.build files that define build targets
and their dependencies.

Uses TreeSitterAnalyzer base class for grammar checking and parser creation.
The analyze() method is fully overridden because Meson requires:
- Non-standard file patterns (meson.build, meson_options.txt, meson.options)
- Stateful target registry for cross-file dependency resolution
- Empty result (no run) when no Meson files found

Key constructs extracted:
- project('name', ...) - project definition
- executable('name', ...) - executable target
- library/shared_library/static_library/both_libraries('name', ...) - library targets
- custom_target/run_target('name', ...) - other build targets (emitted as kind 'target')
- var = command(...) - variable assignments are tracked (not emitted as symbols) to resolve cross-target dependencies
- subdir('path') - subdirectory includes
- dependencies: [...] - target dependencies (depends_on edges are emitted only for
  targets assigned to a variable, ``x = executable(..., dependencies: [...])``)

Identity (ADR-0035 §1, scheme v9; INV-punig): a target defined inside an
``if`` / ``elif`` / ``else`` branch or a ``foreach`` loop hashes the headers of
the blocks around it, so ``executable('tool', ...)`` in two branches (a common
per-platform pattern) is two identities and deleting the first branch moves
nothing; a top-level target hashes no chain and keeps its value.
"""

import posixpath
import time
import warnings
from pathlib import Path
from typing import ClassVar, Iterator, Optional, TYPE_CHECKING

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import new_execution_id
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, _get_python_toolchain, make_pass_id
from hypergumbo_core.analyze.base import (
    file_outcome, files_in_workers,
    skipping_failed_file,
    AnalysisResult, TreeSitterAnalyzer, ancestor_labels, make_module_import_dst,
    make_symbol_id,
    populate_docstrings_from_tree,
)
from hypergumbo_core.analyze.edge_target import in_tree_file_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE
from hypergumbo_core.overload_arity import nested_qualified_name

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("meson")


def find_meson_files(root: Path) -> Iterator[Path]:
    """Find all Meson build files in the given directory."""
    # Standard meson.build files
    for path in find_files(root, ["meson.build"]):
        if path.is_file():
            yield path
    # meson_options.txt files
    for path in find_files(root, ["meson_options.txt"]):
        if path.is_file():
            yield path
    # meson.options files (newer format)
    for path in find_files(root, ["meson.options"]):
        if path.is_file():
            yield path



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier child of a node."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_string_value(node: "tree_sitter.Node") -> Optional[str]:
    """Get the string value from a variableunit node."""
    for child in node.children:
        if child.type == "string":
            text = _get_node_text(child)
            # Remove quotes
            if text.startswith("'") and text.endswith("'"):
                return text[1:-1]
            elif text.startswith('"') and text.endswith('"'):  # pragma: no cover
                return text[1:-1]
    return None  # pragma: no cover


def _get_command_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a normal_command node."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_first_argument(node: "tree_sitter.Node") -> Optional[str]:
    """Get the first string argument from a command."""
    for child in node.children:
        if child.type == "variableunit":
            value = _get_string_value(child)
            if value is not None:
                return value
    return None  # pragma: no cover


def _is_target_command(name: str) -> bool:
    """Check if a command creates a build target."""
    return name in {
        "executable",
        "library",
        "shared_library",
        "static_library",
        "both_libraries",
        "custom_target",
        "run_target",
    }


def _get_dependencies_from_command(node: "tree_sitter.Node") -> list[str]:
    """Extract dependency names from a command's 'dependencies' argument."""
    deps = []
    for child in node.children:
        if child.type == "pair":
            # Check if this is a 'dependencies' pair
            key_id = _get_identifier(child)
            if key_id == "dependencies":
                # Find the list or single dependency
                for pair_child in child.children:
                    # Handle list: [dep1, dep2]
                    if pair_child.type == "list":
                        for list_child in pair_child.children:
                            if list_child.type == "identifier":
                                deps.append(_get_node_text(list_child))
                            elif list_child.type == "variableunit":  # pragma: no cover
                                for vc in list_child.children:
                                    if vc.type == "identifier":
                                        deps.append(_get_node_text(vc))
                    # Handle array: [dep1, dep2] (alternate grammar)
                    elif pair_child.type == "array":  # pragma: no cover
                        for array_child in pair_child.children:
                            if array_child.type == "identifier":
                                deps.append(_get_node_text(array_child))
                            elif array_child.type == "variableunit":
                                for vc in array_child.children:
                                    if vc.type == "identifier":
                                        deps.append(_get_node_text(vc))
                    # Handle single dependency reference
                    elif pair_child.type == "identifier":
                        deps.append(_get_node_text(pair_child))
                    elif pair_child.type == "variableunit":  # pragma: no cover
                        for vc in pair_child.children:
                            if vc.type == "identifier":
                                deps.append(_get_node_text(vc))
    return deps


#: The nodes that scope a target, labelled by their header line. A whole
#: ``if`` (``if_condition``) is labelled by its ``if`` header and holds its
#: ``elif`` / ``else`` branches, so an ``else`` is ``if x`` / ``else`` and the
#: ``else`` of two different conditionals are two scopes.
_BLOCK_NODES = frozenset({"if_condition", "elseif_command", "else_command", "foreach_command"})


def _block_label(node: "tree_sitter.Node") -> Optional[str]:
    """The scope a branch or loop opens: its header line (``if get_option('a')``,
    ``elif x``, ``else``, ``foreach f : fs``), whitespace collapsed."""
    if node.type not in _BLOCK_NODES:
        return None
    return " ".join(_get_node_text(node).split("\n", 1)[0].split())


def _qualified_name(node: "tree_sitter.Node", name: str) -> str:
    """The qualified-name slot of a meson symbol: the branches and loops
    enclosing it, ``""`` at top level (INV-punig, scheme v9)."""
    return nested_qualified_name(ancestor_labels(node, _block_label), name)


def _extract_symbols_recursive(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    symbols: list[Symbol],
    target_registry: dict[str, str],
    run_id: str,
    analyzer: "MesonAnalyzer",
) -> None:
    """Extract symbols from a syntax tree node recursively."""
    if node.type == "normal_command":
        cmd_name = _get_command_name(node)
        if cmd_name:
            if cmd_name == "project":
                # Project definition
                proj_name = _get_first_argument(node)
                if proj_name:
                    rel_path = str(path.relative_to(repo_root))
                    sym = Symbol(
                        id=make_symbol_id(
                            "meson", rel_path,
                            node.start_point[0] + 1, node.end_point[0] + 1,
                            proj_name, "project",
                        ),
                        stable_id=analyzer.compute_stable_id(
                            node, kind="project", name=proj_name,
                            qualified_name=_qualified_name(node, proj_name),
                            file_stable_id=analyzer._file_anchor(rel_path),
                        ),
                        name=proj_name,
                        kind="project",
                        language="meson",
                        path=rel_path,
                        span=Span(
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    symbols.append(sym)

            elif _is_target_command(cmd_name):
                # Build target
                target_name = _get_first_argument(node)
                if target_name:
                    rel_path = str(path.relative_to(repo_root))

                    # Determine kind based on command
                    if cmd_name == "executable":
                        kind = "executable"
                    elif cmd_name in ("library", "shared_library", "static_library", "both_libraries"):
                        kind = "library"
                    else:
                        kind = "target"

                    sym = Symbol(
                        id=make_symbol_id(
                            "meson", rel_path,
                            node.start_point[0] + 1, node.end_point[0] + 1,
                            target_name, kind,
                        ),
                        stable_id=analyzer.compute_stable_id(
                            node, kind=kind, name=target_name,
                            qualified_name=_qualified_name(node, target_name),
                            file_stable_id=analyzer._file_anchor(rel_path),
                        ),
                        name=target_name,
                        kind=kind,
                        language="meson",
                        path=rel_path,
                        span=Span(
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        meta={"command": cmd_name},
                    )
                    symbols.append(sym)

    elif node.type == "operatorunit":
        # Variable assignment: var = command(...)
        var_name = _get_identifier(node)
        if var_name:
            # Find the command being assigned
            for child in node.children:
                if child.type == "normal_command":
                    cmd_name = _get_command_name(child)
                    if cmd_name and _is_target_command(cmd_name):
                        target_name = _get_first_argument(child)
                        if target_name:
                            # Register this variable as pointing to a target
                            target_kind = "library" if "library" in cmd_name else "executable"
                            rel_path = str(path.relative_to(repo_root))
                            target_id = make_symbol_id(
                                "meson", rel_path,
                                child.start_point[0] + 1, child.end_point[0] + 1,
                                target_name, target_kind,
                            )
                            target_registry[var_name] = target_id

    # Recursively process children
    for child in node.children:
        _extract_symbols_recursive(child, path, repo_root, symbols, target_registry, run_id, analyzer)


def _subdir_dst(path: Path, repo_root: Path, subdir: str) -> tuple[str, bool]:
    """The dst of ``subdir('<subdir>')`` and whether it is a file of the tree.

    Meson reads ``<subdir>/meson.build`` relative to the calling build file.
    That file, when the tree holds it, ends the edge on its node (in the
    ``meson`` language: the taxonomy names none for ``meson.build``); else
    the stand-in ``make_module_import_dst("meson", <dir>)``. It was
    ``meson:subdir:<dir>``, no id (WI-tatop).
    """
    rel = path.relative_to(repo_root).as_posix()
    target = posixpath.normpath(posixpath.join(posixpath.dirname(rel), subdir))
    found = in_tree_file_id(
        path, rel, [posixpath.join(target, "meson.build")],
        own_lang="meson", own_suffixes=("meson.build",),
    )
    if found is not None:
        return found, True
    return make_module_import_dst("meson", target), False


def _extract_edges_recursive(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    edges: list[Edge],
    symbols: list[Symbol],
    target_registry: dict[str, str],
    run_id: str,
) -> None:
    """Extract edges from a syntax tree node recursively."""
    if node.type == "operatorunit":
        # Check for target with dependencies
        var_name = _get_identifier(node)
        if var_name:
            for child in node.children:
                if child.type == "normal_command":
                    cmd_name = _get_command_name(child)
                    if cmd_name and _is_target_command(cmd_name):
                        target_name = _get_first_argument(child)
                        if target_name:
                            # Get dependencies
                            deps = _get_dependencies_from_command(child)
                            for dep_var in deps:
                                dep_id = target_registry.get(dep_var)
                                if dep_id:
                                    # Create dependency edge
                                    src_kind = "library" if "library" in cmd_name else "executable"
                                    src_id = make_symbol_id(
                                        "meson", str(path.relative_to(repo_root)),
                                        child.start_point[0] + 1, child.end_point[0] + 1,
                                        target_name, src_kind,
                                    )
                                    edge = Edge.create(
                                        src=src_id,
                                        dst=dep_id,
                                        edge_type="depends_on",
                                        line=node.start_point[0] + 1,
                                        origin=PASS_ID,
                                        origin_run_id=run_id,
                                        evidence_type="build_dependency",
                                        # WI-radim: no confidence= — Edge.create
                                        # derives the in-band 0.95 seed
                                        # (confidence_source=evidence_derived),
                                        # not the reserved-1.0 ceiling breach.
                                        evidence_lang="meson",
                                    )
                                    edges.append(edge)

    elif node.type == "normal_command":
        cmd_name = _get_command_name(node)
        if cmd_name == "subdir":
            # subdir() includes another meson.build
            subdir_name = _get_first_argument(node)
            if subdir_name:
                # Create include edge (but only if we have a project symbol)
                if symbols:
                    project_sym = next(
                        (s for s in symbols if s.kind == "project"),
                        None
                    )
                    if project_sym:
                        dst, in_tree = _subdir_dst(path, repo_root, subdir_name)
                        edge = Edge.create(
                            src=project_sym.id,
                            dst=dst,
                            is_resolved=in_tree,
                            edge_type="includes",
                            line=node.start_point[0] + 1,
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            evidence_type="subdir_include",
                            # WI-radim: evidence-derived in-band confidence.
                            evidence_lang="meson",
                        )
                        edges.append(edge)

    # Recursively process children
    for child in node.children:
        _extract_edges_recursive(child, path, repo_root, edges, symbols, target_registry, run_id)


class MesonAnalyzer(TreeSitterAnalyzer):
    """Meson build system analyzer using tree-sitter-language-pack.

    Overrides analyze() entirely because Meson requires:
    - Non-standard file patterns (meson.build, meson_options.txt, meson.options)
    - Stateful target registry for cross-file dependency resolution
    - Empty result (no run) when no Meson files found
    """

    lang = "meson"
    file_patterns: ClassVar[list[str]] = ["meson.build", "meson_options.txt", "meson.options"]
    language_pack_name = "meson"
    #: ``analyze`` shares both passes' files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files=None) -> AnalysisResult:
        """Analyze all Meson files in the repository."""
        if not self._check_grammar_available():
            warnings.warn(
                "Meson analysis skipped: tree-sitter-language-pack not available",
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
        meson_files = list(find_meson_files(repo_root))

        if not meson_files:
            return AnalysisResult()

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        target_registry: dict[str, str] = {}  # var_name -> symbol_id

        # The run exists before the files are read, so a file whose reading
        # raises is recorded on it (``skipping_failed_file``).
        run = AnalysisRun(
            execution_id=run_id,
            run_signature="",
            pass_id=PASS_ID,
            version=PASS_VERSION,
            toolchain=_get_python_toolchain(),
        )
        # Pass 1: Collect all symbols
        def symbols_of(path: Path) -> tuple[list[Symbol], dict[str, str]]:
            """The file's symbols and the target variables it assigns, as far
            as its reading got (a file that raises keeps what it had read)."""
            file_symbols: list[Symbol] = []
            file_targets: dict[str, str] = {}
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols"):
                content = path.read_bytes()
                tree = parser.parse(content)
                _extract_symbols_recursive(
                    tree.root_node, path, repo_root, file_symbols, file_targets, run_id, self
                )
                populate_docstrings_from_tree(tree.root_node, content, file_symbols)
            return file_symbols, file_targets

        # Each pass of a file reads only the file and what the passes before
        # it built: forked workers may share the files out
        # (``files_in_workers``), and the results are added here in file
        # order, as a serial loop adds them (a later file's assignment of a
        # target variable replaces an earlier one's).
        outcomes = files_in_workers(meson_files, symbols_of, run)
        for index, path in enumerate(meson_files):
            file_symbols, file_targets = file_outcome(outcomes, index, path, symbols_of, run)
            symbols.extend(file_symbols)
            target_registry.update(file_targets)

        # Pass 2: Extract edges (dependencies between targets)
        def edges_of(path: Path) -> list[Edge]:
            """The file's edges, as far as its reading got."""
            file_edges: list[Edge] = []
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "edges"):
                content = path.read_bytes()
                tree = parser.parse(content)
                _extract_edges_recursive(
                    tree.root_node, path, repo_root, file_edges, symbols, target_registry, run_id
                )
            return file_edges

        outcomes = files_in_workers(meson_files, edges_of, run)
        for index, path in enumerate(meson_files):
            edges.extend(file_outcome(outcomes, index, path, edges_of, run))

        elapsed = time.time() - start_time

        run.duration_ms = int(elapsed * 1000)

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = MesonAnalyzer()


def is_meson_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Meson support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("meson", language_state="no_taxonomy_spec")  # WI-futin
def analyze_meson(repo_root: Path) -> AnalysisResult:
    """Analyze Meson build files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
