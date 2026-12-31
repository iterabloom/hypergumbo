# SPDX-License-Identifier: AGPL-3.0-or-later
"""CMake analysis pass using tree-sitter.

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

If tree-sitter-language-pack is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter-language-pack is available
2. If not available, return skipped result (not an error)
3. Pass 1, file by file: a single tree traversal extracts target/function/
   macro definitions and the file's target steps (each target defined, each
   target_link_libraries read); the steps are replayed against a shared
   target registry in file order, which resolves the links into edges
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
transitively (cmake-commands(7) ``include``: a file, or a module name,
``<name>.cmake`` in a directory of CMAKE_MODULE_PATH as ``set()`` /
``list(APPEND|PREPEND)`` write it); and everything the files that include
it, or ``add_subdirectory()`` its directory, see (cmake-commands(7)
``add_subdirectory``: the child's CMakeLists.txt "will be processed
immediately ... before processing in the current input file continues").

Where a written path leads. The ``include`` page gives NO rule for a
relative file path; the narrowest reading is taken: the current source
directory, the directory of the CMakeLists.txt being processed, which for an
included ``.cmake`` file is that of each CMakeLists.txt that includes it
(through includes). No directory above is tried. A file read under two such
directories whose paths differ, or under none (included by no
CMakeLists.txt), gives no target. ``add_subdirectory``'s relative
``source_dir`` "will be evaluated with respect to the current directory",
read the same way. ``${CMAKE_CURRENT_LIST_DIR}`` is the file's own
directory, ``${CMAKE_CURRENT_SOURCE_DIR}`` the current source directory,
``${CMAKE_SOURCE_DIR}`` / ``${PROJECT_SOURCE_DIR}`` the tree's top (these
variables' own pages are not among the sources this was checked against);
any other variable leaves the path unread. The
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
- Uses tree-sitter-language-pack's grammar: tree-sitter-cmake has a wheel for Windows
  alone, so installing it elsewhere took a C compiler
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

Shapes (WI-gifak decision D6)
-----------------------------
A function or a macro hands its whole ``function_def`` / ``macro_def`` node
(the defining command with its arguments, the body, the end command) to the
shared shape step (``stamp_shape_ids``, which this analyzer's own loop runs
per file): the body parses with real structure (``if_condition``,
``foreach_loop``, ``while_loop``), so two definitions of one skeleton share
a shape and a different body does not. Targets, projects and packages carry
none; ``repeat-finder`` does not compare them. The node goes in as the
symbol's declaration (``add_symbol(sym, node)``); this loop extracts no
docstrings, so it moves nothing else.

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
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, NamedTuple, Optional, Union

from hypergumbo_core import resolved_by
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, Span, StableId,
    Symbol, make_pass_id,
)
from hypergumbo_core.analyze.base import (
    AnalysisResult, TreeSitterAnalyzer, ancestor_labels, iter_tree, make_file_id,
    make_module_import_dst, make_symbol_id, make_unresolved_edge, node_text,
    FileAnalysis, file_outcome, files_in_workers, stamp_shape_ids,
)
from hypergumbo_core.analyze.edge_target import external_target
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


class _TargetDefined(NamedTuple):
    """A target defined: registered under its lower-cased ``name``."""

    name: str
    symbol_id: NodeId


class _TargetLinked(NamedTuple):
    """A ``target_link_libraries``, read against the registry as it stands
    at this step (``_cmake_link_edges``)."""

    target: str
    dependencies: list[str]
    line: int


#: One step of a file's ``target_registry`` work, in file order
#: (``_process_cmake_tree``). Two record types, built by keyword, rather than
#: tagged tuples: the id-construction check follows ``step.symbol_id`` to the
#: ``sym.id`` passed for it, where a tuple's third item is the id of a
#: definition and the dependency list of a link alike.
_CMakeTargetStep = Union[_TargetDefined, _TargetLinked]


def _process_cmake_tree(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    declared: FileAnalysis,
    target_steps: list[_CMakeTargetStep],
) -> None:
    """Process CMake AST tree to extract symbols and target steps.

    Args:
        root_node: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        declared: The file's symbols; each goes through ``add_symbol`` (two
            same-name declarations on one line get two ids, ADR-0036 Ruling 1),
            so a ``define`` step records the id each symbol holds after it.
        target_steps: The file's target steps, in file order: each target
            defined and each ``target_link_libraries`` read. The run replays
            them against its registry (``_cmake_link_edges``), so a link
            sees the targets of the files read before it and of its own
            file above it, wherever the file was read.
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
                target_steps.append(_TargetDefined(name=project_name.lower(), symbol_id=sym.id))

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
                target_steps.append(_TargetDefined(name=lib_name.lower(), symbol_id=sym.id))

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
                target_steps.append(_TargetDefined(name=exe_name.lower(), symbol_id=sym.id))

            elif cmd_name == "target_link_libraries" and len(args) >= 2:
                # Link dependency edges (``_cmake_link_edges``)
                target_name = args[0]
                start_line = node.start_point[0] + 1

                target_steps.append(_TargetLinked(
                    target=target_name, dependencies=args[1:], line=start_line,
                ))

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
                        # The whole ``function_def`` (command, body, end
                        # command) is its shape (WI-gifak decision D6).
                        declared.add_symbol(sym, node)
                        target_steps.append(_TargetDefined(name=func_name.lower(), symbol_id=sym.id))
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
                        # The whole ``macro_def`` (command, body, end
                        # command) is its shape (WI-gifak decision D6).
                        declared.add_symbol(sym, node)
                        target_steps.append(_TargetDefined(name=macro_name.lower(), symbol_id=sym.id))
                    break


def _cmake_link_edges(
    target_steps: list[_CMakeTargetStep],
    target_registry: dict[str, NodeId],
    run_id: str,
) -> list[Edge]:
    """Replay one file's target steps (``_process_cmake_tree``) against the
    run's registry: a ``define`` registers its target, a ``link`` makes one
    ``links`` edge per dependency, read against the registry as it stands
    at that step (the targets of the files read before and of this file
    above it)."""
    edges: list[Edge] = []
    for step in target_steps:
        if isinstance(step, _TargetDefined):
            target_registry[step.name] = step.symbol_id
            continue
        target_name, dependencies, start_line = step.target, step.dependencies, step.line
        # Get source target ID
        src_id = target_registry.get(target_name.lower())
        if src_id:
            # Skip visibility keywords
            visibility_keywords = {"public", "private", "interface"}
            for dep in dependencies:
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
    return edges


#: The variable naming the directory of the file being read itself.
_LIST_DIR_VARIABLE = "${CMAKE_CURRENT_LIST_DIR}"
#: The variable naming the current source directory: that of the
#: CMakeLists.txt being processed (an included module's includer's).
_SOURCE_DIR_VARIABLE = "${CMAKE_CURRENT_SOURCE_DIR}"
#: Variables that name the top of the source tree.
_ROOT_VARIABLES = ("${CMAKE_SOURCE_DIR}", "${PROJECT_SOURCE_DIR}")
#: ``list()`` operations that add directories to a list variable.
_LIST_ADDS = frozenset({"append", "prepend"})
#: What a written path is read from (``_written_path``).
_ROOT, _LIST_DIR, _SOURCE_DIR = "root", "list_dir", "source_dir"


@dataclass
class _CMakeFile:
    """One file's facts for the scope and call pass (pass 2).

    Its tree goes only as far as the process that parsed it: a forked worker
    sends the rest back (``root`` is then ``None``), and pass 2 parses the
    file again where it needs the tree (``_cmake_root``)."""

    rel_path: str
    source: bytes
    root: "Optional[tree_sitter.Node]"
    symbols: list[Symbol]
    #: ``include()`` arguments as written (quotes off), with their lines.
    includes: list[tuple[str, int]] = field(default_factory=list)
    #: ``add_subdirectory()`` source-directory arguments, with their lines.
    subdirs: list[tuple[str, int]] = field(default_factory=list)
    #: The directories this file adds to CMAKE_MODULE_PATH, as written.
    module_paths: list[str] = field(default_factory=list)

    def __getstate__(self) -> dict[str, Any]:
        return {**self.__dict__, "root": None}


@dataclass
class _CMakeRead:
    """What pass 1 of one file gives the run, in the order the run adds it:
    whether the file was parsed (``counted``, which counts it as analysed),
    its target steps (replayed though a later step raised, as the run's
    registry and edge list kept what came before the raise), and its facts,
    or the exception's type and message when a step raised."""

    counted: bool = False
    target_steps: list[_CMakeTargetStep] = field(default_factory=list)
    info: Optional[_CMakeFile] = None
    error: Optional[tuple[str, str]] = None


def _cmake_root(info: _CMakeFile, parser: "tree_sitter.Parser") -> "tree_sitter.Node":
    """``info``'s tree, parsed again from its bytes when it came from a
    forked worker without it: the same bytes, the same tree."""
    if info.root is None:
        info.root = parser.parse(info.source).root_node
    return info.root


def _written_path(arg: str) -> Optional[tuple[str, str]]:
    """``(path, base)`` an include / subdirectory / module-path argument names.

    ``base`` says what the path is read from: the source tree's top
    (``${CMAKE_SOURCE_DIR}/x``), the file's own directory
    (``${CMAKE_CURRENT_LIST_DIR}/x``), or the current source directory
    (``${CMAKE_CURRENT_SOURCE_DIR}/x`` and a relative path). ``None`` when a
    variable or generator expression this pass does not evaluate is left in
    it.
    """
    text = arg.strip('"')
    for prefix, base in (*((v, _ROOT) for v in _ROOT_VARIABLES),
                         (_LIST_DIR_VARIABLE, _LIST_DIR), (_SOURCE_DIR_VARIABLE, _SOURCE_DIR)):
        if text.startswith(prefix):
            return text[len(prefix):].lstrip("/") or ".", base
    if "${" in text or "$<" in text or "$ENV{" in text:
        return None
    return text, _SOURCE_DIR


def _resolved_paths(written: str, rel_path: str, source_dirs: set[str]) -> set[str]:
    """Every repository-relative path ``written`` names in the file at
    ``rel_path``: one per current source directory the file is read under
    (``_source_dirs``), one for a rooted or own-directory path, none for a
    path with a variable left in it."""
    parsed = _written_path(written)
    if parsed is None:
        return set()
    path, base = parsed
    if base == _ROOT:
        bases = {""}
    elif base == _LIST_DIR:
        bases = {posixpath.dirname(rel_path)}
    else:
        bases = source_dirs
    return {posixpath.normpath(posixpath.join(b, path)) for b in bases}


def _scan_cmake_scope(info: _CMakeFile) -> None:
    """Fill ``info``'s include / add_subdirectory / module-path facts."""
    assert info.root is not None, "read while the file's tree is held"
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
                info.module_paths.extend(args[1:])
            elif cmd == "list" and args[0].lower() in _LIST_ADDS and args[1:2] == ["CMAKE_MODULE_PATH"]:
                info.module_paths.extend(args[2:])


def _unique_in(paths: set[str], files: set[str]) -> Optional[str]:
    """The one path, when ``paths`` is one path and the run holds it."""
    return next(iter(paths)) if len(paths) == 1 and paths <= files else None


def _include_target(
    written: str, rel_path: str, files: set[str], module_dirs: set[str],
    source_dirs: set[str],
) -> Optional[str]:
    """The file of the run an ``include(<file|module>)`` reads, else None.

    A module name (no ``/``, no ``.cmake``) is ``<name>.cmake`` in a directory
    of CMAKE_MODULE_PATH (cmake-commands(7), ``include``); the order of that
    list is not kept here, so a module two of its directories hold is None.
    The ``include`` page gives no rule for a relative FILE path: it is read
    from the current source directory (the narrowest reading; no directory
    above it is tried), and a module read under two directories that give
    two different paths is None.
    """
    parsed = _written_path(written)
    if parsed is None:
        return None
    path, base = parsed
    if base == _SOURCE_DIR and "/" not in path and not path.endswith(".cmake"):
        found = {
            posixpath.normpath(posixpath.join(d, f"{path}.cmake")) for d in module_dirs
        } & files
        return found.pop() if len(found) == 1 else None
    return _unique_in(_resolved_paths(written, rel_path, source_dirs), files)


def _subdirectory_target(
    written: str, rel_path: str, files: set[str], source_dirs: set[str],
) -> Optional[str]:
    """The ``CMakeLists.txt`` of the run an ``add_subdirectory(<dir>)`` enters,
    else None. A relative ``source_dir`` "will be evaluated with respect to
    the current directory" (cmake-commands(7), ``add_subdirectory``)."""
    dirs = _resolved_paths(written, rel_path, source_dirs)
    return _unique_in(
        {posixpath.normpath(posixpath.join(d, "CMakeLists.txt")) for d in dirs}, files,
    )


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


def _source_dirs(files: dict[str, _CMakeFile], downs: dict[str, set[str]]) -> dict[str, set[str]]:
    """The current source directories each file is read under.

    A ``CMakeLists.txt`` is read in its own directory. Any other file is read
    in the directory of each ``CMakeLists.txt`` that includes it, through
    includes; a file no ``CMakeLists.txt`` includes has none.
    """
    out: dict[str, set[str]] = {rel: set() for rel in files}
    for rel in files:
        if posixpath.basename(rel) == "CMakeLists.txt":
            here = posixpath.dirname(rel)
            for reached in _closure(rel, downs):
                if reached == rel or posixpath.basename(reached) != "CMakeLists.txt":
                    out[reached].add(here)
    return out


def _cmake_scopes(files: dict[str, _CMakeFile]) -> tuple[
    dict[str, set[str]], dict[str, list[tuple[str, int, Optional[str], str]]],
]:
    """Which files' commands each file sees, and where its include forms go.

    A file sees (cmake-language(7), cmake-commands(7) ``include``,
    ``add_subdirectory``): its own definitions; those of every file it
    includes, transitively; and everything the files that include it or
    ``add_subdirectory()`` it see. Where an include or a subdirectory
    leads depends on the directory the file is read under (its includers')
    and on CMAKE_MODULE_PATH, which a file inherits the same way, so the
    resolution runs to a fixed point. Returns ``(visible, forms)``;
    ``forms[file]`` lists ``(written, line, target file or None,
    evidence_type)``.
    """
    names = set(files)
    included: dict[tuple[str, int], Optional[str]] = {}
    entered: dict[tuple[str, int], Optional[str]] = {}
    upper: dict[str, set[str]] = {}
    downs: dict[str, set[str]] = {}
    # Each round can only add what a newly read include brings; the bound
    # stops a cycle of includes that keeps changing its mind.
    for _round in range(len(files) + 1):
        downs = {}
        ups: dict[str, set[str]] = {}
        for (rel, _i), target in included.items():
            if target is not None:
                downs.setdefault(rel, set()).add(target)
                ups.setdefault(target, set()).add(rel)
        for (rel, _i), target in entered.items():
            if target is not None:
                ups.setdefault(target, set()).add(rel)
        upper = {rel: _closure(rel, ups) for rel in files}
        source_dirs = _source_dirs(files, downs)
        changed = False
        for rel, info in files.items():
            module_dirs = {
                d for u in upper[rel] for written in files[u].module_paths
                for d in _resolved_paths(written, u, source_dirs[u])
            }
            for i, (written, _line) in enumerate(info.includes):
                target = _include_target(written, rel, names, module_dirs, source_dirs[rel])
                if (rel, i) not in included or included[(rel, i)] != target:
                    included[(rel, i)] = target
                    changed = True
            for i, (written, _line) in enumerate(info.subdirs):
                target = _subdirectory_target(written, rel, names, source_dirs[rel])
                if (rel, i) not in entered or entered[(rel, i)] != target:
                    entered[(rel, i)] = target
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
            (written, line, included.get((rel, i)), "include")
            for i, (written, line) in enumerate(info.includes)
        )
        out.extend(
            (written, line, entered.get((rel, i)), "subdir_include")
            for i, (written, line) in enumerate(info.subdirs)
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
    assert info.root is not None, "edges_of parses it again first (_cmake_root)"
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

    Uses tree-sitter to parse CMakeLists.txt and *.cmake files.
    Extracts projects, library/executable targets, functions, macros,
    packages, subdirectories, and ``links`` edges from target_link_libraries.

    Overrides ``analyze`` because CMake uses a single-pass approach: both
    symbols and ``links`` edges (target_link_libraries) come from pass 1, since
    target link references need the target registry as the files before
    them left it (each file's target steps, replayed in file order).
    A second pass, after every file is read, builds the include scopes and the
    ``calls`` / ``includes`` edges (module docstring).
    """

    lang = "cmake"
    file_patterns: ClassVar[list[str]] = ["CMakeLists.txt", "*.cmake"]
    #: ``analyze`` shares both passes' files among forked workers.
    own_loop_in_workers = True
    language_pack_name = "cmake"

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run CMake analysis with single-pass symbol+edge extraction.

        CMake target_link_libraries references need the target registry
        built during symbol extraction: ``_process_cmake_tree`` records a
        file's target steps, and ``_cmake_link_edges`` replays them against
        the registry in file order, which makes the ``links`` edges.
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

        def read_of(cmake_path: Path) -> _CMakeRead:
            """Pass 1 of one file (``_CMakeRead``)."""
            read = _CMakeRead()
            try:
                rel_path = str(cmake_path.relative_to(repo_root))
                source = cmake_path.read_bytes()
                tree = parser.parse(source)
                read.counted = True

                declared = FileAnalysis()
                _process_cmake_tree(
                    tree.root_node,
                    source,
                    rel_path,
                    declared,
                    read.target_steps,
                )
                # This loop replaces the base class's, so it runs the shared
                # shape step itself (functions and macros hand their nodes).
                stamp_shape_ids(declared)
                read.info = _CMakeFile(rel_path, source, tree.root_node, declared.symbols)

            except MemoryError:
                raise  # the machine's, not the file's: the run stops (cli: exit 75)
            except Exception as e:  # pragma: no cover
                read.error = (type(e).__name__, str(e))  # pragma: no cover
                return read  # pragma: no cover
            # The file's include / add_subdirectory / module-path facts, for
            # pass 2's scopes; they read only the file.
            _scan_cmake_scope(read.info)
            return read

        # Pass 1 of a file reads only the file, so forked workers may share
        # the files out (``files_in_workers``). What a file does to the
        # target registry comes back as its steps, replayed here in file
        # order: a link sees the targets of the files before it, as when
        # each file read and wrote the registry in turn. With a file budget,
        # the files are read here, one by one, until it is spent.
        read_outcomes = files_in_workers(cmake_files, read_of, run) if max_files is None else None
        for index, cmake_path in enumerate(cmake_files):
            if max_files is not None and files_analyzed >= max_files:
                break  # pragma: no cover

            read = file_outcome(read_outcomes, index, cmake_path, read_of, run)
            if read.counted:
                files_analyzed += 1
            edges.extend(_cmake_link_edges(read.target_steps, target_registry, run.execution_id))
            if read.info is not None:
                symbols.extend(read.info.symbols)
                for sym in read.info.symbols:
                    if sym.kind in ("function", "macro"):
                        commands[sym.name.lower()] = sym
                parsed[read.info.rel_path] = read.info
            else:  # pragma: no cover
                kind, message = read.error or ("", "")  # pragma: no cover
                files_skipped += 1  # pragma: no cover
                warnings_list.append(f"Failed to parse {cmake_path}: {message}")  # pragma: no cover
                run.record_failed_file(str(cmake_path.relative_to(repo_root)), f"{kind}: {message}")  # pragma: no cover

        # Pass 2: include scopes, then calls (every definition is known).
        visible, forms = _cmake_scopes(parsed)
        resolver = NameResolver(commands)

        def edges_of(info: _CMakeFile) -> list[Edge]:
            """Pass 2 of one file: its includes and calls edges."""
            _cmake_root(info, parser)
            return [
                *_cmake_include_edges(info.rel_path, forms[info.rel_path], run.execution_id),
                *_cmake_call_edges(info, visible[info.rel_path], resolver, run.execution_id),
            ]

        # Pass 2 of a file reads the run's scopes and commands (made before
        # the workers fork) and returns its edges, so forked workers may
        # share the files out; the edges are added in file order.
        pass2_files = list(parsed.values())
        edge_outcomes = files_in_workers(pass2_files, edges_of, run) if max_files is None else None
        for index, info in enumerate(pass2_files):
            edges.extend(file_outcome(edge_outcomes, index, info, edges_of, run))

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
