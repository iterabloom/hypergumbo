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
- Calls to the repository's own functions and macros (``calls``), and
  ``include()`` / ``add_subdirectory()`` as ``includes`` edges

If tree-sitter-cmake is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter-cmake is available
2. If not available, return skipped result (not an error)
3. Pass 1, file by file: a single tree traversal extracts target/function/
   macro definitions into a shared target registry and resolves
   target_link_libraries into edges in the same pass
4. Create links edges for library dependencies
5. Pass 2, once every file is read: the include scopes, then the calls
   (below)

Calls and include scope (ADR-0064)
----------------------------------
CMake keeps one table of commands, filled as files are processed: a
definition is visible to a call processed after it. Command names are
case-insensitive (cmake-commands(7), ``function`` and ``macro``, section
"Invocation"), so they are looked up lower-cased and the symbol keeps the
name as written. What a file sees, read from the forms the
language writes: its own definitions; those of each file it ``include()``s,
transitively (cmake-commands(7) ``include``: a path, read here from the
file's directory and each one above it, or a module name, ``<name>.cmake`` in
a directory of CMAKE_MODULE_PATH as ``set()`` / ``list(APPEND|PREPEND)``
write it); and everything the files that include it, or
``add_subdirectory()`` its directory, see (cmake-commands(7)
``add_subdirectory``: the parent is processed up to that command first). The
order of commands within those files is not read: a call before the include
that makes its target visible still binds.

A call is looked up among the definitions its file sees, through a
``NameResolver`` over a ``HolderRegistry``: one is bound (``same_file`` for
the caller's file's own, ``import`` for one an include or a parent makes
visible); several are a tie, which the one in the caller's own file settles
and nothing else does. A refused tie, or a name some file defines that the
caller's file cannot see (a function of a sibling directory, a definition
order would decide), is an unresolved edge
(``cmake:external:0-0:<name>:unresolved``). CMake is NOT treated as one
namespace for the name: the definition a call reaches depends on processing
order, which is not modelled, and no manual section states the table global
in words this pass could cite, so a single holder elsewhere in the
repository is not bound. A name no file of the repository defines is CMake's own
command (``message``, ``add_library``) or one a module outside the tree
defines, and makes no edge; a repository definition of such a name is bound
like any other. ``cmake_language(CALL name)`` is not read.

The caller is the enclosing ``function()`` / ``macro()``, else the file's
node. ``include()`` and ``add_subdirectory()`` are ``includes`` edges from
the file's node (evidence ``include`` / ``subdir_include``, as the Makefile
and Meson analyzers write them) to the node of the file read when the run
holds it, else to the ``make_module_import_dst`` stand-in for the argument as
written (a CMake-shipped module such as ``GNUInstallDirs``).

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
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, Span, StableId,
    Symbol, make_pass_id,
)
from hypergumbo_core.analyze.base import (
    AnalysisResult, TreeSitterAnalyzer, ancestor_labels, iter_tree, make_file_id,
    make_module_import_dst, make_symbol_id, make_unresolved_edge, node_text,
    FileAnalysis,
)
from hypergumbo_core.analyze.edge_target import external_target, search_path_candidates
from hypergumbo_core.symbol_resolution import MATCH_EXACT, HolderRegistry, NameResolver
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


#: Variables that name the directory of the file being read (the file's own
#: directory is used for both; in an included module CMAKE_CURRENT_SOURCE_DIR
#: is really the includer's directory, which a path joined onto the module's
#: own directory and the ones above it still finds).
_DIR_VARIABLES = ("${CMAKE_CURRENT_SOURCE_DIR}", "${CMAKE_CURRENT_LIST_DIR}")
#: Variables that name the top of the source tree.
_ROOT_VARIABLES = ("${CMAKE_SOURCE_DIR}", "${PROJECT_SOURCE_DIR}")
#: ``list()`` operations that add directories to a list variable.
_LIST_ADDS = frozenset({"append", "prepend"})


@dataclass
class _CMakeFile:
    """One file's facts for the scope and call pass (pass 2)."""

    rel_path: str
    source: bytes
    root: "tree_sitter.Node"
    symbols: list[Symbol]
    #: ``include()`` arguments as written (quotes off), with their lines.
    includes: list[tuple[str, int]] = field(default_factory=list)
    #: ``add_subdirectory()`` source-directory arguments, with their lines.
    subdirs: list[tuple[str, int]] = field(default_factory=list)
    #: Repository-relative directories this file adds to CMAKE_MODULE_PATH.
    module_dirs: list[str] = field(default_factory=list)


def _written_path(arg: str) -> Optional[tuple[str, bool]]:
    """``(path, rooted)`` an include / subdirectory / module-path argument names.

    ``rooted`` is True when the path starts at the source tree's top
    (``${CMAKE_SOURCE_DIR}/x``). ``None`` when a variable or generator
    expression this pass does not evaluate is left in it.
    """
    text = arg.strip('"')
    for prefix in _ROOT_VARIABLES:
        if text.startswith(prefix):
            return text[len(prefix):].lstrip("/") or ".", True
    for prefix in _DIR_VARIABLES:
        if text.startswith(prefix):
            text = text[len(prefix):].lstrip("/") or "."
            break
    if "${" in text or "$<" in text or "$ENV{" in text:
        return None
    return text, False


def _scan_cmake_scope(info: _CMakeFile) -> None:
    """Fill ``info``'s include / add_subdirectory / module-path facts."""
    here = posixpath.dirname(info.rel_path)
    for node in iter_tree(info.root):
        if node.type != "normal_command":
            continue
        cmd = _get_command_name(node, info.source)
        args = [a.strip('"') for a in _get_arguments(node, info.source)]
        line = node.start_point[0] + 1
        if cmd == "include" and args:
            info.includes.append((args[0], line))
        elif cmd == "add_subdirectory" and args:
            info.subdirs.append((args[0], line))
        elif cmd in ("set", "list") and args:
            if cmd == "set" and args[0] == "CMAKE_MODULE_PATH":
                dirs = args[1:]
            elif cmd == "list" and args[0].lower() in _LIST_ADDS and args[1:2] == ["CMAKE_MODULE_PATH"]:
                dirs = args[2:]
            else:
                continue
            for written in dirs:
                parsed = _written_path(written)
                if parsed is not None:
                    path, rooted = parsed
                    info.module_dirs.append(
                        posixpath.normpath(path if rooted else posixpath.join(here, path))
                    )


def _include_target(
    written: str, rel_path: str, files: set[str], module_dirs: set[str],
) -> Optional[str]:
    """The file of the run an ``include(<file|module>)`` reads, else None.

    A module name (no ``/``, no ``.cmake``) is ``<name>.cmake`` in a directory
    of CMAKE_MODULE_PATH (cmake-commands(7), ``include``); the order of that
    list is not kept here, so a module two of its directories hold is None.
    A file name is read relative to the file's directory, then the ones
    above it, nearest first.
    """
    parsed = _written_path(written)
    if parsed is None:
        return None
    path, rooted = parsed
    if not rooted and "/" not in path and not path.endswith(".cmake"):
        found = {
            posixpath.normpath(posixpath.join(d, f"{path}.cmake")) for d in module_dirs
        } & files
        return found.pop() if len(found) == 1 else None
    candidates = [path] if rooted else search_path_candidates(rel_path, path)
    return next(
        (posixpath.normpath(c) for c in candidates if posixpath.normpath(c) in files), None,
    )


def _subdirectory_target(written: str, rel_path: str, files: set[str]) -> Optional[str]:
    """The ``CMakeLists.txt`` of the run an ``add_subdirectory(<dir>)`` enters, else None."""
    parsed = _written_path(written)
    if parsed is None:
        return None
    path, rooted = parsed
    base = path if rooted else posixpath.join(posixpath.dirname(rel_path), path)
    target = posixpath.normpath(posixpath.join(base, "CMakeLists.txt"))
    return target if target in files else None


def _closure(start: str, links: dict[str, set[str]]) -> set[str]:
    """``start`` and every file reachable from it through ``links``."""
    seen = {start}
    todo = [start]
    while todo:
        for nxt in links.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _cmake_scopes(files: dict[str, _CMakeFile]) -> tuple[
    dict[str, set[str]], dict[str, list[tuple[str, int, Optional[str], str]]],
]:
    """Which files' commands each file sees, and where its include forms go.

    A file sees (cmake-language(7), cmake-commands(7) ``include``,
    ``add_subdirectory``): its own definitions; those of every file it
    includes, transitively; and everything the files that include it or
    ``add_subdirectory()`` it see. Module includes read CMAKE_MODULE_PATH,
    which a file inherits the same way, so the resolution runs to a fixed
    point. Returns ``(visible, forms)``; ``forms[file]`` lists
    ``(written, line, target file or None, evidence_type)``.
    """
    names = set(files)
    resolved: dict[tuple[str, int], Optional[str]] = {}
    upper: dict[str, set[str]] = {}
    downs: dict[str, set[str]] = {}
    # Each round can only add what a newly read module include brings; the
    # bound stops a cycle of module includes that keeps changing its mind.
    for _round in range(len(files) + 1):
        downs = {}
        ups: dict[str, set[str]] = {}
        for rel, info in files.items():
            for i in range(len(info.includes)):
                target = resolved.get((rel, i))
                if target is not None:
                    downs.setdefault(rel, set()).add(target)
                    ups.setdefault(target, set()).add(rel)
            for written, _line in info.subdirs:
                target = _subdirectory_target(written, rel, names)
                if target is not None:
                    ups.setdefault(target, set()).add(rel)
        upper = {rel: _closure(rel, ups) for rel in files}
        changed = False
        for rel, info in files.items():
            module_dirs = {d for u in upper[rel] for d in files[u].module_dirs}
            for i, (written, _line) in enumerate(info.includes):
                target = _include_target(written, rel, names, module_dirs)
                if resolved.get((rel, i)) != target:
                    resolved[(rel, i)] = target
                    changed = True
        if not changed:
            break
    visible = {
        rel: {seen for u in upper[rel] for seen in _closure(u, downs)} for rel in files
    }
    forms: dict[str, list[tuple[str, int, Optional[str], str]]] = {}
    for rel, info in files.items():
        out = forms.setdefault(rel, [])
        out.extend(
            (written, line, resolved.get((rel, i)), "include")
            for i, (written, line) in enumerate(info.includes)
        )
        out.extend(
            (written, line, _subdirectory_target(written, rel, names), "subdir_include")
            for written, line in info.subdirs
        )
    return visible, forms


def _cmake_include_edges(
    rel_path: str, forms: list[tuple[str, int, Optional[str], str]], run_id: str,
) -> list[Edge]:
    """One ``includes`` edge per ``include()`` / ``add_subdirectory()``.

    It ends on the file node of the file read when the run holds it, else on
    the ``make_module_import_dst`` stand-in for the argument as written (a
    CMake-shipped module such as ``GNUInstallDirs``, a generated file). An
    argument with a ``:`` (a generator expression) names no id and makes no
    edge.
    """
    edges: list[Edge] = []
    for written, line, target, evidence in forms:
        if ":" in written:
            continue
        edges.append(Edge.create(
            src=make_file_id("cmake", rel_path),
            dst=(make_file_id("cmake", target) if target is not None
                 else make_module_import_dst("cmake", written)),
            edge_type="includes",
            line=line,
            is_resolved=target is not None,
            origin=PASS_ID,
            evidence_type=evidence,
            meta={"include_file": written},
            origin_run_id=run_id,
        ))
    return edges


def _enclosing_definition(
    node: "tree_sitter.Node", definitions: dict[tuple[int, int], Symbol],
) -> Optional[Symbol]:
    """The function / macro symbol whose body holds ``node``, else None."""
    current = node.parent
    while current is not None:
        if current.type in ("function_def", "macro_def"):
            return definitions.get(current.start_point)
        current = current.parent
    return None


def _cmake_call_edges(
    info: _CMakeFile, visible: set[str], resolver: NameResolver, run_id: str,
) -> list[Edge]:
    """A ``calls`` edge per command invocation naming a repository command.

    The caller is the enclosing ``function()`` / ``macro()``, else the file.
    The name is looked up lower-cased (command names are case-insensitive)
    among the definitions ``visible`` holds: one is bound (``same_file`` when
    it is the caller's file's, ``import`` when an include or a parent
    directory makes it visible); several are a tie the lookup refuses (the
    one in the caller's own file wins, when there is exactly one). A name
    some file defines but none visible does, or a refused tie, is an
    unresolved edge. A name no file defines is CMake's own command (or one a
    module outside the tree defines): no edge.
    """
    definitions = {
        (s.span.start_line - 1, s.span.start_col): s
        for s in info.symbols if s.kind in ("function", "macro") and s.span is not None
    }
    file_id = make_file_id("cmake", info.rel_path)
    edges: list[Edge] = []
    for node in iter_tree(info.root):
        if node.type != "normal_command":
            continue
        name = _get_command_name(node, info.source)
        if name is None or not resolver.holders(name):
            continue
        caller = _enclosing_definition(node, definitions)
        src = caller.id if caller is not None else file_id
        line = node.start_point[0] + 1
        found = resolver.lookup(
            name, allow_suffix=False, caller_path=info.rel_path,
            admit=lambda s: s.path in visible,
        )
        if found.symbol is not None:
            mark = found.resolved_by
            if found.match_type == MATCH_EXACT:
                mark = (resolved_by.SAME_FILE if found.symbol.path == info.rel_path
                        else resolved_by.IMPORT)
            edges.append(Edge.create(
                src=src,
                dst=found.symbol.id,
                edge_type="calls",
                evidence_type="ast_call",
                line=line,
                resolution_score=found.confidence,
                is_resolved=True,
                origin=PASS_ID,
                origin_run_id=run_id,
                resolved_by=mark,
            ))
        else:
            # A refused tie (``refused_tie``), or a definition no include
            # form makes visible: the call is in the repository, its target
            # undecided.
            written = node_text(node.children[0], info.source)
            edges.append(make_unresolved_edge(
                "cmake", src, written, line, PASS_ID, run_id,
            ))
    return edges


class CMakeAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based CMake analyzer.

    Uses tree-sitter-cmake to parse CMakeLists.txt and *.cmake files.
    Extracts projects, library/executable targets, functions, macros,
    packages, subdirectories, and ``links`` edges from target_link_libraries.

    Overrides ``analyze`` because CMake uses a single-pass approach: both
    symbols and ``links`` edges (target_link_libraries) are extracted together since
    target link references need the target registry built during the same pass.
    A second pass, after every file is read, builds the include scopes and the
    ``calls`` / ``includes`` edges (module docstring).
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
        # Every function / macro under its lower-cased name (command names
        # are case-insensitive), so a name two files define is a tie the
        # lookup sees (ADR-0064).
        commands: dict[str, Symbol] = HolderRegistry()
        parsed: dict[str, _CMakeFile] = {}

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
                for sym in declared.symbols:
                    if sym.kind in ("function", "macro"):
                        commands[sym.name.lower()] = sym
                parsed[rel_path] = _CMakeFile(rel_path, source, tree.root_node, declared.symbols)

            except Exception as e:  # pragma: no cover
                files_skipped += 1  # pragma: no cover
                warnings_list.append(f"Failed to parse {cmake_path}: {e}")  # pragma: no cover
                run.record_failed_file(str(cmake_path.relative_to(repo_root)), f"{type(e).__name__}: {e}")  # pragma: no cover

        # Pass 2: include scopes, then calls (every definition is known).
        for info in parsed.values():
            _scan_cmake_scope(info)
        visible, forms = _cmake_scopes(parsed)
        resolver = NameResolver(commands)
        for rel_path, info in parsed.items():
            edges.extend(_cmake_include_edges(rel_path, forms[rel_path], run.execution_id))
            edges.extend(_cmake_call_edges(info, visible[rel_path], resolver, run.execution_id))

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
