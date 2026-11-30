# SPDX-License-Identifier: AGPL-3.0-or-later
"""CMake analysis pass using tree-sitter-cmake.

This analyzer uses tree-sitter to parse CMakeLists.txt and ``*.cmake`` files
and extract:
- Project definitions
- Library targets (add_library)
- Executable targets (add_executable)
- Function definitions
- Macro definitions
- Target link dependencies
- Subdirectory includes
- External package dependencies (find_package)

If tree-sitter-cmake is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter-cmake is available
2. If not available, return skipped result (not an error)
3. Single-pass, file-by-file analysis: for each file, a single tree traversal
   extracts target/function/macro definitions into a shared target registry
   and resolves target_link_libraries into edges in the same pass
4. Create links edges for library dependencies

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-cmake package for grammar
- Shared target registry across files allows resolution of targets defined
  earlier in iteration order; unresolved names are treated as external library
  references. Such a ``links`` edge ends at a stand-in in the id grammar
  (``edge_target.external_target``): ``cmake:external:0-0:<name>:unresolved``
  for a bare name, a ``${VAR}`` or a flag, and
  ``cmake:<Pkg>:0-0:<Lib>:unresolved`` for an imported target ``Pkg::Lib``.
  It was the four-slot string ``cmake:external:<name>:library``, which is no
  id, so finalize gave it the path slot ``<unknown>``
- Build-system-specific: targets, functions, macros are first-class

Function and macro identity (WI-tusad)
--------------------------------------
``function(name A B)`` / ``macro(name A B)`` record their named arguments in
``meta["parameters"]`` and mint the ADR-0035 producer stable_id through
``overload_arity.scoped_stable_id`` over the file, the name as written, that
argument count and the blocks enclosing the definition (:func:`_block_label`,
as for targets below). CMake commands are global, but a project defines one
conditionally (``if(WIN32) function(helper) ... else() function(helper)``),
and the two definitions are two identities (INV-punig, scheme v9); a
top-level definition hashes no chain. The count matters because two
definitions of one name in a file would otherwise share the backstop floor
key and both be left null; with it, ``function(run x)`` and a later
``function(run x y)`` hold ids that do not depend on each other. Every
CMake function also accepts extra arguments through ``ARGN``; that is true of
all of them, so it is not recorded as a variadic entry and does not enter the
hash.

Target identity (WI-tusad)
--------------------------
``add_library`` / ``add_executable`` / ``add_subdirectory`` / ``find_package``
symbols mint ``overload_arity.scoped_stable_id`` with the blocks enclosing the
command as the scope chain: each ``body`` is labelled by the command that
opens it (``if(WIN32)``, ``function(setup)``, ``foreach(...)``; an
``elseif(APPLE)`` / ``else()`` branch under its ``if``: ``if(WIN32)`` /
``else()``; :func:`_block_label`). ``add_library(foo ...)`` in two
branches of an ``if`` is two symbols, which the floor key ``(kind, path,
name)`` alone would tie and null. Two ``find_package(X)`` in one block remain a same-scope tie.
``project`` keeps the backstop's table formula.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, Span, StableId,
    Symbol, make_pass_id,
)
from hypergumbo_core.analyze.base import (
    AnalysisResult, TreeSitterAnalyzer, ancestor_labels, iter_tree, make_symbol_id, node_text,
    FileAnalysis,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, parameter_entry,
    scoped_stable_id,
)
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("cmake")


def find_cmake_files(repo_root: Path) -> Iterator[Path]:
    """Yield all CMake files in the repository."""
    yield from find_files(repo_root, ["CMakeLists.txt", "*.cmake"])



def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _get_command_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract the command name from a normal_command node."""
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source).lower()
    return None  # pragma: no cover


def _get_arguments(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract arguments from argument_list in a command."""
    args = []
    for child in node.children:
        if child.type == "argument_list":
            for arg in child.children:
                if arg.type == "argument":
                    args.append(node_text(arg, source))
    return args


def _get_function_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function/macro name from function_command or macro_command."""
    for child in node.children:
        if child.type == "argument_list":
            for arg in child.children:
                if arg.type == "argument":
                    return node_text(arg, source)
    return None  # pragma: no cover


def _get_parameter_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The named arguments of ``function(name A B)`` / ``macro(name A B)``: ``[A, B]``."""
    return _get_arguments(node, source)[1:]


def _extract_cmake_signature(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function/macro signature from function_command or macro_command.

    CMake functions are defined as: function(name ARG1 ARG2 ...)
    Returns signature in format: (ARG1, ARG2, ...)
    """
    return f"({', '.join(_get_parameter_names(node, source))})"


def _command_definition_identity(
    node: "tree_sitter.Node", source: bytes, rel_path: str, kind: str, name: str,
) -> tuple[Optional[StableId], dict[str, object]]:
    """``(stable_id, meta)`` of a ``function()`` / ``macro()`` definition.

    See the module docstring: the named arguments become ``meta["parameters"]``
    and the ADR-0035 producer formula hashes their count.
    """
    meta: dict[str, object] = {
        PARAMETERS_KEY: [
            parameter_entry(arg) for arg in _get_parameter_names(node, source)
        ],
    }
    # The definition node (``function_def`` / ``macro_def``) sits in the
    # blocks that enclose it; a top-level definition has no chain, so its
    # qualified name is just ``name`` (INV-punig).
    definition = node.parent if node.parent is not None else node
    stable_id = scoped_stable_id(
        kind=kind, lang="cmake", path=rel_path, name=name,
        scope=ancestor_labels(definition, lambda n: _block_label(n, source)),
        arity=declared_arity(meta),
    )
    return stable_id, meta


def _block_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The scope a block opens, its opening command whitespace collapsed.

    A ``body`` is labelled by the command before it (``function(setup)``,
    ``foreach(...)``, ``elseif(APPLE)``, ``else()``), so each function or loop
    body and each branch is its own scope in a target's stable_id chain. A
    whole conditional (``if_condition``) is labelled by its ``if(...)``, and its
    first branch adds nothing more, so an ``elseif`` / ``else`` branch is
    ``if(WIN32)`` / ``else()`` (the Makefile chain's shape). Labelling a
    branch by its own command alone would give the ``else()`` of two
    different conditionals one label, and two definitions in them would tie
    (INV-punig). The ``if`` branch's chain is the conditional's ``if(...)``
    label alone.
    """
    if node.type == "if_condition":
        return " ".join(node_text(node.children[0], source).split())
    if node.type != "body" or node.prev_sibling is None or node.prev_sibling.type == "if_command":
        return None
    return " ".join(node_text(node.prev_sibling, source).split())


def _target_stable_id(
    node: "tree_sitter.Node", source: bytes, rel_path: str, kind: str, name: str,
) -> StableId:
    """The ADR-0035 stable_id of a target-like command (see the docstring)."""
    return scoped_stable_id(
        kind=kind, lang="cmake", path=rel_path, name=name,
        scope=ancestor_labels(node, lambda n: _block_label(n, source)),
    )


def _process_cmake_tree(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    declared: FileAnalysis,
    edges: list[Edge],
    target_registry: dict[str, NodeId],
    *,
    run_id: str,
) -> None:
    """Process CMake AST tree to extract symbols and edges.

    Args:
        root_node: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        declared: The file's symbols; each goes through ``add_symbol`` (two
            same-name declarations on one line get two ids, ADR-0036 Ruling 1),
            so ``target_registry`` records the id each symbol holds after it.
        edges: List to append edges to
        target_registry: Registry mapping target names to symbol IDs
    """
    for node in iter_tree(root_node):
        if node.type == "normal_command":
            cmd_name = _get_command_name(node, source)
            args = _get_arguments(node, source)

            if cmd_name == "project" and args:
                # Project definition
                project_name = args[0]
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, project_name, "project")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=None,
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="project",
                    name=project_name,
                    path=rel_path,
                    language="cmake",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                declared.add_symbol(sym)
                target_registry[project_name.lower()] = sym.id

            elif cmd_name == "add_library" and args:
                # Library target
                lib_name = args[0]
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, lib_name, "library")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=_target_stable_id(node, source, rel_path, "library", lib_name),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="library",
                    name=lib_name,
                    path=rel_path,
                    language="cmake",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                declared.add_symbol(sym)
                target_registry[lib_name.lower()] = sym.id

            elif cmd_name == "add_executable" and args:
                # Executable target
                exe_name = args[0]
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, exe_name, "executable")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=_target_stable_id(node, source, rel_path, "executable", exe_name),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="executable",
                    name=exe_name,
                    path=rel_path,
                    language="cmake",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                declared.add_symbol(sym)
                target_registry[exe_name.lower()] = sym.id

            elif cmd_name == "target_link_libraries" and len(args) >= 2:
                # Link dependency edges
                target_name = args[0]
                start_line = node.start_point[0] + 1

                # Get source target ID
                src_id = target_registry.get(target_name.lower())
                if src_id:
                    # Skip visibility keywords
                    visibility_keywords = {"public", "private", "interface"}
                    for dep in args[1:]:
                        if dep.lower() in visibility_keywords:
                            continue
                        # Look up dependency
                        dst_ref: Optional[ExternalRef] = None
                        resolved = dep.lower() in target_registry
                        if resolved:
                            dst_id: str = target_registry[dep.lower()]
                            confidence = 0.90
                        else:
                            # A library no file read so far defines: a
                            # stand-in in the id grammar. An imported target
                            # ``Pkg::Lib`` names its package, which goes in
                            # the path slot (a colon in the name slot is no
                            # id); a bare name, a ``${VAR}`` or a flag has no
                            # known package.
                            package, scoped, library = dep.rpartition("::")
                            if scoped and package and library:
                                dst_id, dst_ref = external_target("cmake", library, package)
                            else:
                                dst_id, dst_ref = external_target("cmake", dep)
                            confidence = 0.70

                        edge = Edge.create(
                            src=src_id,
                            dst=dst_id,
                            edge_type="links",
                            line=start_line,
                            confidence=confidence,
                            origin=PASS_ID,
                            evidence_type="cmake_target_link",
                            origin_run_id=run_id,
                            is_resolved=resolved,
                            dst_ref=dst_ref,
                        )
                        edges.append(edge)

            elif cmd_name == "add_subdirectory" and args:
                # Subdirectory include
                subdir = args[0]
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, subdir, "subdirectory")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=_target_stable_id(node, source, rel_path, "subdirectory", subdir),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="subdirectory",
                    name=subdir,
                    path=rel_path,
                    language="cmake",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                declared.add_symbol(sym)

            elif cmd_name == "find_package" and args:
                # External package dependency
                pkg_name = args[0]
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, pkg_name, "package")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=_target_stable_id(node, source, rel_path, "package", pkg_name),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="package",
                    name=pkg_name,
                    path=rel_path,
                    language="cmake",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                declared.add_symbol(sym)

        elif node.type == "function_def":
            # Function definition
            for child in node.children:
                if child.type == "function_command":
                    func_name = _get_function_name(child, source)
                    if func_name:
                        start_line = node.start_point[0] + 1
                        end_line = node.end_point[0] + 1
                        symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, func_name, "function")
                        stable_id, meta = _command_definition_identity(
                            child, source, rel_path, "function", func_name,
                        )

                        sym = Symbol(
                            id=symbol_id,
                            stable_id=stable_id,
                            shape_id=None,
                            # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                            kind="function",
                            name=func_name,
                            path=rel_path,
                            language="cmake",
                            span=Span(
                                start_line=start_line,
                                end_line=end_line,
                                start_col=node.start_point[1],
                                end_col=node.end_point[1],
                            ),
                            origin=PASS_ID,
                            signature=_extract_cmake_signature(child, source),
                            meta=meta,
                            # INV-loguk: function() bodies carry control flow
                            # (if/elseif/foreach/while); walk the full
                            # function_def subtree (node). LOC from span.
                            cyclomatic_complexity=compute_cyclomatic_complexity(
                                node, "cmake",
                            ),
                            line_span=end_line - start_line + 1,
                        )
                        declared.add_symbol(sym)
                        target_registry[func_name.lower()] = sym.id
                    break

        elif node.type == "macro_def":
            # Macro definition
            for child in node.children:
                if child.type == "macro_command":
                    macro_name = _get_function_name(child, source)
                    if macro_name:
                        start_line = node.start_point[0] + 1
                        end_line = node.end_point[0] + 1
                        symbol_id = make_symbol_id("cmake", rel_path, start_line, end_line, macro_name, "macro")
                        stable_id, meta = _command_definition_identity(
                            child, source, rel_path, "macro", macro_name,
                        )

                        sym = Symbol(
                            id=symbol_id,
                            stable_id=stable_id,
                            shape_id=None,
                            # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                            kind="macro",
                            name=macro_name,
                            path=rel_path,
                            language="cmake",
                            span=Span(
                                start_line=start_line,
                                end_line=end_line,
                                start_col=node.start_point[1],
                                end_col=node.end_point[1],
                            ),
                            origin=PASS_ID,
                            signature=_extract_cmake_signature(child, source),
                            meta=meta,
                            # INV-loguk: macro() bodies carry control flow too;
                            # walk the full macro_def subtree (node). LOC from span.
                            cyclomatic_complexity=compute_cyclomatic_complexity(
                                node, "cmake",
                            ),
                            line_span=end_line - start_line + 1,
                        )
                        declared.add_symbol(sym)
                        target_registry[macro_name.lower()] = sym.id
                    break


class CMakeAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based CMake analyzer.

    Uses tree-sitter-cmake to parse CMakeLists.txt and *.cmake files.
    Extracts projects, library/executable targets, functions, macros,
    packages, subdirectories, and ``links`` edges from target_link_libraries.

    Overrides ``analyze`` because CMake uses a single-pass approach: both
    symbols and ``links`` edges (target_link_libraries) are extracted together since
    target link references need the target registry built during the same pass.
    """

    lang = "cmake"
    file_patterns: ClassVar[list[str]] = ["CMakeLists.txt", "*.cmake"]
    grammar_module = "tree_sitter_cmake"

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run CMake analysis with single-pass symbol+edge extraction.

        CMake target_link_libraries references need the target registry
        built during symbol extraction, so both symbols and edges are
        extracted in a single pass through ``_process_cmake_tree``.
        """
        import time as _time
        import warnings as _warnings

        start_time = _time.time()
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        if not self._check_grammar_available():
            _warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            run.duration_ms = int((_time.time() - start_time) * 1000)
            return AnalysisResult(
                run=run,
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        parser = self._create_parser()

        files_analyzed = 0
        files_skipped = 0
        warnings_list: list[str] = []

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        target_registry: dict[str, NodeId] = {}

        cmake_files = list(find_cmake_files(repo_root))

        for cmake_path in cmake_files:
            if max_files is not None and files_analyzed >= max_files:
                break  # pragma: no cover

            try:
                rel_path = str(cmake_path.relative_to(repo_root))
                source = cmake_path.read_bytes()
                tree = parser.parse(source)
                files_analyzed += 1

                declared = FileAnalysis()
                _process_cmake_tree(
                    tree.root_node,
                    source,
                    rel_path,
                    declared,
                    edges,
                    target_registry,

                    run_id=run.execution_id,
                )
                symbols.extend(declared.symbols)

            except Exception as e:  # pragma: no cover
                files_skipped += 1  # pragma: no cover
                warnings_list.append(f"Failed to parse {cmake_path}: {e}")  # pragma: no cover
                run.record_failed_file(str(cmake_path.relative_to(repo_root)), f"{type(e).__name__}: {e}")  # pragma: no cover

        run.files_analyzed = files_analyzed
        run.files_skipped = files_skipped
        run.duration_ms = int((_time.time() - start_time) * 1000)
        run.warnings = warnings_list

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = CMakeAnalyzer()


def is_cmake_tree_sitter_available() -> bool:
    """Check if tree-sitter with CMake grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("cmake")
def analyze_cmake_files(repo_root: Path) -> AnalysisResult:
    """Analyze CMake files in the repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult with symbols and edges
    """
    return _analyzer.analyze(repo_root)
