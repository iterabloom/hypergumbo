# SPDX-License-Identifier: AGPL-3.0-or-later
"""R language analysis pass using tree-sitter.

This analyzer parses R source files and extracts:
- Function definitions (function <- function(...) { })
- Library/require imports as companion ``imports`` Edges (ADR-0027
  Cluster E sub-case (b) / audit-findings 0010 / WI-kunag — no per-import
  Symbol; src is the file id, dst is a 5-part dangling package id)
- Function calls
- Source file references
- A ``call`` UsageContext per called name per holder (see "Usage
  contexts" below), which the ``usage:`` rows of plumber.yaml and
  shiny.yaml read

If tree-sitter-r is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter with R grammar is available
2. If not available, return skipped result (not an error)
3. Parse all .R and .r files
4. Pass 1: extract functions (with their docstrings), each file's
   top-level functions by name, and emit library/require ``imports`` edges
   and ``source`` symbols
5. Pass 2: create call edges on R's own scoping rules, and hand over one
   import table per file (``AnalysisResult.import_scopes``); see "Calls"
   below

Calls (ADR-0064)
----------------
The analyzer binds a call only where R's rule places the callee in what it
has in hand (``_extract_r_edges``): a function defined in an enclosing
function (``lexical_scope``), at the top of the caller's own file
(``same_file``), or in the one other file of the caller's package ``R/``
directory that defines it (``same_module``: the files of ``R/`` are one
namespace). Packages, tests and scripts are told apart by the tree's
DESCRIPTION files (``_RTree``). Every other call is an unresolved stub made
by ``make_unresolved_edge``, with the facts it has: ``qualifier`` for
``pkg::f`` / ``pkg:::f`` (the package stays the stand-in's module, so the
dst is the one it was), ``call_construct="method"`` for ``obj$m()`` /
``obj@m()``. The table is one of FILES (``MODULES_ARE_FILES``; a module is a
file, or a package's ``R/`` written with a trailing slash): what the file
``source``s, the NAMESPACE exports of the tree's packages it attaches with
``library`` / ``require``, its own package as a namespace binding (so
``pkg::f`` binds only for the caller's own package; ``dplyr::filter`` binds
nothing), and for a testthat file its directory's helpers and its package's
namespace. The inherited-calls linker binds through it (``import``).

What this replaced: one run-wide name -> symbol registry, the last
definition registered winning, read through ``NameResolver`` (an exact key
before the package hint, then a suffix match that split R's dotted names at
``.``: a bare ``lapply()`` reached ``spark.lapply``). A call outside every
named function made nothing; it now has the file for its caller. The name
step of the shared pass is off for R (``library_names_screened`` is left
``False``): the analyzer has no screen of base R's names.

Why This Design
---------------
- Optional dependency keeps base install lightweight
- R is widely used in data science and statistics
- Function definitions use assignment operators (<-, =, <<-)
- library() and require() for package imports
- Useful for scientific computing and data analysis codebases

Function identity (WI-tusad)
----------------------------
Each ``name <- function(...)`` records its parameters in ``meta["parameters"]``
(``y = 2`` is a default, ``...`` a variadic) and mints the ADR-0035 producer
stable_id through ``overload_arity.declared_arity_stable_id``. The scope chain
is the names of the named functions the assignment sits in, outermost first,
joined by ``/`` (a character no plain R name contains, where ``.`` is common:
``print.default``), so ``inner`` inside ``outer_a`` and inside ``outer_b``
hash apart; a top-level function's chain is its name and its scope is the
file. A reassignment of one name in one file (``run <- function(x)`` then
``run <- function(x, y)``) is two definitions told apart by their parameters;
before this both shared the backstop floor key and were left null. Two
definitions alike in scope, name and parameters are a same-scope tie the
per-file occurrence pass orders. A ``source("x.R")`` symbol takes the same
chain over the sourced path (``outer/x.R``), with no parameters.

Function shape (WI-gifak)
-------------------------
A function's ``shape_id`` (spec §6, for ``repeat-finder``) is the skeleton of
its ``function_definition``, the right side of the binding: its parameters and
its body. The binding (``name <-``) is left out, so ``f <- function`` and
``f = function`` share a shape. Each file's symbols join a ``FileAnalysis``
through ``add_symbol`` (a second same-name declaration on one line gets its
``@<column>``, ADR-0036 Ruling 1), and the shared shape step
(``stamp_shape_ids``) runs once per file, since this ``analyze()`` replaces
the base loop.

Usage contexts
--------------
R's framework rows are ``usage:`` rows keyed on a call's name (``shinyApp``,
``plumb``, ``Plumber$new``, ``pr_get``, ``renderPlot``, ...), and a row stamps
its concept on the symbol the context's ``symbol_ref`` names. Until this
analyzer emitted contexts, none of those rows could fire, so a Shiny or
Plumber service had no ``application`` concept and no ``hosted_application``
entry. Every call whose callee has a name gets one ``call`` context,
``position`` ``caller``:

- ``context_name``: ``f`` for ``f()``; ``f`` for ``pkg::f()`` / ``pkg:::f()``
  (``metadata["package"]`` keeps ``pkg``); ``obj$m`` / ``obj@m`` for a
  method call, any ``pkg::`` before ``obj`` dropped (``plumber::Plumber$new``
  is ``Plumber$new``). A callee that is a call (``f()()``, ``get_app()$run``),
  a subset (``x[["f"]]``) or a string names nothing and gets no context.
- ``symbol_ref``: the CALLER, i.e. the innermost named function
  (``f <- function``) whose body holds the call, else the file. In R the
  application is a value (``app <- shinyApp(ui, server)``) or no binding at
  all (a bare ``shinyApp(ui, server)``, the last expression of ``app.R``),
  and this analyzer makes no variable symbols, so the caller is the one
  symbol that holds it; ``metadata["assigned_to"]`` records the bound name
  when there is one. The JS/TS analyzer names the module the same way for a
  module-level bootstrap call. A call inside an anonymous function
  (``server = function(input, output) ...`` passed inline) belongs to the
  named function or file around it. A pipe (``plumb(f) |> pr_run()``,
  ``%>%``) is two calls with one holder.
- One context per (holder, name): the first call of that name in the holder.
  A row stamps a concept once per symbol; the repeats would add records and
  nothing else.

The file a context names gets its node from the orchestrator when the file
holds a symbol or an ``imports`` edge leaves it; for a file with neither
(``shiny::shinyApp(...)`` alone) this analyzer emits the file symbol itself.
"""
from __future__ import annotations

import hashlib
import posixpath
import re
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    file_outcome,
    files_in_workers,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    populate_docstrings_from_tree,
    stamp_shape_ids,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.discovery import find_files
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import (
    AnalysisRun, Edge, PASS_VERSION, Span, Symbol, UsageContext, make_pass_id,
)
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, declared_arity_stable_id, parameter_entry,
)
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE, PASS_CRASHED

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("r")

# R file extensions
R_EXTENSIONS = ["*.R", "*.r"]


def find_r_files(repo_root: Path) -> Iterator[Path]:
    """Yield all R files in the repository."""
    yield from find_files(repo_root, R_EXTENSIONS)




def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _extract_r_signature(func_def: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function signature from an R function_definition node.

    Returns signature in format: (param1, param2, ...)
    R is dynamically typed so no type annotations.
    Handles default values (shown as = ...).
    """
    params_node = find_child_by_type(func_def, "parameters")
    if params_node is None:  # pragma: no cover - function() always has params node
        return "()"

    params: list[str] = []
    for child in params_node.children:
        if child.type == "parameter":
            # Parameter may have name and default value
            name_node = find_child_by_type(child, "identifier")
            if name_node:
                param_name = node_text(name_node, source)
                # Check for default value (has more than just identifier)
                has_default = len([c for c in child.children if c.type not in ("identifier", "=", ",")]) > 0
                if has_default:
                    params.append(f"{param_name} = ...")
                else:
                    params.append(param_name)
        elif child.type == "identifier":  # pragma: no cover - wrapped in parameter node
            # Simple parameter (no default)
            params.append(node_text(child, source))  # pragma: no cover
        elif child.type == "dots":  # pragma: no cover - R's ... varargs
            params.append("...")

    return f"({', '.join(params)})"


def _r_parameters(
    func_def: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """``meta["parameters"]`` of an R ``function_definition``.

    A ``parameter`` holding an ``identifier`` is a named parameter (with a
    default when it holds anything past the name and ``=``); one holding
    ``dots`` is ``...``, the variadic.
    """
    params_node = find_child_by_type(func_def, "parameters")
    entries: list[dict[str, object]] = []
    if params_node is None:  # pragma: no cover - function() always has params node
        return entries
    for child in params_node.children:
        if child.type != "parameter":
            continue
        name_node = find_child_by_type(child, "identifier")
        if name_node is not None:
            has_default = any(
                c.type not in ("identifier", "=", ",") for c in child.children
            )
            entries.append(
                parameter_entry(node_text(name_node, source), default=has_default),
            )
        elif find_child_by_type(child, "dots") is not None:
            entries.append(parameter_entry("...", variadic=True))
    return entries


def _assigned_function_name(
    node: "Optional[tree_sitter.Node]", source: bytes,
) -> Optional[str]:
    """The name ``node`` binds when it is ``name <- function(...)``, else None.

    ``node`` is the ``binary_operator``; ``<-``, ``=`` and ``<<-`` all count.
    """
    if node is None or node.type != "binary_operator":
        return None
    name: Optional[str] = None
    is_assignment = has_function = False
    for child in node.children:
        if child.type == "identifier":
            name = node_text(child, source)
        elif child.type in ("<-", "=", "<<-"):
            is_assignment = True
        elif child.type == "function_definition":
            has_function = True
    return name if is_assignment and has_function else None


def _r_scope_chain(
    node: "tree_sitter.Node", source: bytes, func_name: str,
) -> str:
    """``outer/inner`` for ``inner`` assigned inside ``outer``'s body.

    Walks up from the assignment, prepending every enclosing named function
    (an anonymous ``function(i)`` passed to ``lapply`` has no name and is
    passed over). See the module docstring for the separator.
    """
    chain = [func_name]
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            enclosing = _assigned_function_name(current.parent, source)
            if enclosing is not None:
                chain.append(enclosing)
        current = current.parent
    return "/".join(reversed(chain))


def _inside_a_function(node: "tree_sitter.Node") -> bool:
    """Is ``node`` in the body of a function, named or not? A definition
    there is local to that function's environment, not the file's (the scope
    chain of the stable id passes over anonymous functions; this does not)."""
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            return True
        current = current.parent
    return False


def _find_enclosing_function_r(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function whose assignment (``f <- function(...) ...``) contains ``node``.

    The symbol is declared by the ASSIGNMENT, the ``binary_operator`` whose
    right side is the ``function_definition``, and is found by that node's
    POSITION, not its name (INV-midag, WI-mapor). A local helper of one name
    in two functions (``inner <- function()`` in each) and a redefinition
    share a name, and the name lookup credited both bodies' calls to the last.
    """
    current = node.parent
    while current:
        if current.type == "function_definition":
            parent = current.parent
            if parent and parent.type == "binary_operator":
                sym = symbol_declared_by(parent, decl_index)
                if sym is not None:
                    return sym
        current = current.parent
    return None


def _r_callee_name(
    func_node: "tree_sitter.Node", source: bytes,
) -> tuple[Optional[str], Optional[str]]:
    """``(name, package)`` of a call's ``function`` node; ``(None, None)`` if unnamed.

    ``f`` -> ``f``; ``pkg::f`` / ``pkg:::f`` -> ``f`` with package ``pkg``
    (rows key on the bare name); ``obj$m`` / ``obj@m`` -> ``obj$m`` / ``obj@m``
    with any ``pkg::`` before ``obj`` dropped, so ``plumber::Plumber$new`` is
    ``Plumber$new``. A backquoted name loses its backquotes. A callee that is
    itself a call, a subset (``x[["f"]]``), a string or a function literal
    names nothing.
    """
    kind = func_node.type
    if kind == "identifier":
        return node_text(func_node, source).strip("`"), None
    rhs = func_node.child_by_field_name("rhs")
    if rhs is None or rhs.type != "identifier":
        return None, None
    rhs_name = node_text(rhs, source).strip("`")
    lhs = func_node.child_by_field_name("lhs")
    if kind == "namespace_operator":
        package = node_text(lhs, source) if lhs is not None else None
        return rhs_name, package
    if kind == "extract_operator" and lhs is not None:
        operator = func_node.child_by_field_name("operator")
        owner, package = _r_callee_name(lhs, source)
        if owner is not None and operator is not None:
            return f"{owner}{node_text(operator, source)}{rhs_name}", package
    return None, None


def _r_assigned_name(call: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name ``call``'s value is bound to: ``x <- call`` / ``x = call`` /
    ``x <<- call`` / ``call -> x`` / ``call ->> x``; None otherwise."""
    parent = call.parent
    if parent is None or parent.type != "binary_operator":
        return None
    operator = parent.child_by_field_name("operator")
    op = node_text(operator, source) if operator is not None else ""
    if op in ("<-", "=", "<<-"):
        target, value = parent.child_by_field_name("lhs"), parent.child_by_field_name("rhs")
    elif op in ("->", "->>"):
        target, value = parent.child_by_field_name("rhs"), parent.child_by_field_name("lhs")
    else:
        return None
    if value is None or value.id != call.id or target is None or target.type != "identifier":
        return None
    return node_text(target, source).strip("`")


def _extract_r_usage_contexts(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    decl_index: SymbolsAt,
) -> list[UsageContext]:
    """One ``call`` UsageContext per (holder, called name) in an R file.

    The holder, the context's ``symbol_ref``, is the innermost NAMED function
    whose body holds the call, else the file (``make_file_id``); ``position``
    is ``caller``. See the module docstring for why. ``metadata`` carries the
    ``package`` of a ``pkg::f`` call and the ``assigned_to`` name of a call
    whose value is bound (``app <- shinyApp(...)``), each only when present.
    Only the first call of a name per holder is kept: a row stamps a concept
    once per symbol, and every repeat would add a record and nothing else.
    """
    file_id = make_file_id("r", rel_path)
    contexts: list[UsageContext] = []
    seen: set[tuple[str, str]] = set()
    for node in iter_tree(root_node):
        if node.type != "call":
            continue
        func_node = node.child_by_field_name("function")
        if func_node is None:  # pragma: no cover - the grammar always fills it
            continue
        name, package = _r_callee_name(func_node, source)
        if not name:
            continue
        holder = _find_enclosing_function_r(node, decl_index)
        holder_id = holder.id if holder is not None else file_id
        if (holder_id, name) in seen:
            continue
        seen.add((holder_id, name))
        metadata: dict[str, object] = {}
        if package:
            metadata["package"] = package
        assigned = _r_assigned_name(node, source)
        if assigned:
            metadata["assigned_to"] = assigned
        contexts.append(UsageContext.create(
            kind="call",
            context_name=name,
            position="caller",
            path=rel_path,
            span=Span(
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
                start_col=node.start_point[1],
                end_col=node.end_point[1],
            ),
            symbol_ref=holder_id,
            metadata=metadata,
        ))
    return contexts


def _extract_r_symbols(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    analysis: FileAnalysis,
    edges: list[Edge],
    top_level: dict[str, list[tuple[int, Symbol]]],
    *,
    run_id: str,
) -> None:
    """Extract symbols and per-file edges from R AST tree (pass 1).

    Args:
        root_node: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        analysis: The file's analysis; each symbol joins it through
            ``add_symbol``, a function with its ``function_definition`` as
            the source of its shape
        edges: List to append edges to (companion ``imports`` edges per
            ADR-0027 Cluster E sub-case (b) for ``library()`` / ``require()``)
        top_level: This file's functions defined at its top (outside every
            function, named or anonymous), by name, with the byte offset of each definition: the
            file's own environment, which ``_extract_r_edges`` reads
    """
    for node in iter_tree(root_node):
        # Function definitions: binary_operator with <- and function_definition on right
        if node.type == "binary_operator":
            func_name = _assigned_function_name(node, source)
            right_node = find_child_by_type(node, "function_definition")
            if func_name is not None and right_node is not None:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("r", rel_path, start_line, end_line, func_name, "function")
                meta = {PARAMETERS_KEY: _r_parameters(right_node, source)}
                chain = _r_scope_chain(node, source, func_name)

                sym = Symbol(
                    id=symbol_id,
                    stable_id=declared_arity_stable_id(
                        kind="function", lang="r", path=rel_path, name=func_name,
                        qualified_name=chain,
                        arity=declared_arity(meta),
                    ),
                    shape_id=None,
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="function",
                    name=func_name,
                    path=rel_path,
                    language="r",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    signature=_extract_r_signature(right_node, source),
                    meta=meta,
                    cyclomatic_complexity=compute_cyclomatic_complexity(right_node, "r"),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(sym, shape_from=right_node)
                if not _inside_a_function(node):
                    top_level.setdefault(func_name, []).append((node.end_byte, sym))

        # Library/require imports (as ``imports`` edges) and source() calls
        # (as ``source`` symbols)
        elif node.type == "call":
            func_name_node = None
            for child in node.children:
                if child.type == "identifier":
                    func_name_node = child
                    break

            if func_name_node:
                func_name = node_text(func_name_node, source)
                start_line = node.start_point[0] + 1

                # Check for library/require imports
                if func_name in ("library", "require"):
                    # Extract package name from arguments
                    for child in node.children:
                        if child.type == "arguments":
                            for arg in child.children:
                                if arg.type == "argument":
                                    pkg_name = node_text(arg, source).strip("\"'")
                                    # Remove "package = " prefix if present
                                    if "=" in pkg_name:  # pragma: no cover - named arg syntax
                                        pkg_name = pkg_name.split("=")[-1].strip().strip("\"'")  # pragma: no cover
                                    if pkg_name and pkg_name not in ("(", ")"):
                                        # ADR-0027 Cluster E sub-case (b)
                                        # shape 3 (audit-findings 0010,
                                        # WI-kunag): drop the per-import Symbol
                                        # and emit a companion `imports` Edge
                                        # so the package-import relationship
                                        # keeps representation. ``src`` is the
                                        # R file id; ``dst`` is a 5-part
                                        # dangling id naming the package (R
                                        # packages live in CRAN/Bioconductor —
                                        # the local scan does not enumerate
                                        # them).
                                        # ``r:<pkg>:…`` shape: profile.py's
                                        # framework-refinement consumer splits
                                        # dst on ``:`` and reads parts[1] as
                                        # the imported module name, so the
                                        # package name must occupy parts[1].
                                        edges.append(Edge.create(
                                            src=make_file_id("r", rel_path),
                                            dst=f"r:{pkg_name}:0-0:{pkg_name}:package",
                                            edge_type="imports",
                                            line=start_line,
                                            origin=PASS_ID,
                                            evidence_type="import",
                                            meta={
                                                "package": pkg_name,
                                                "import_form": func_name,
                                            },
                                            origin_run_id=run_id,
                                        ))
                                    break  # Only first argument is package name
                elif func_name == "source":
                    # source() imports another R file
                    for child in node.children:
                        if child.type == "arguments":
                            for arg in child.children:
                                if arg.type == "argument":
                                    for sub in arg.children:
                                        if sub.type == "string":
                                            file_path = node_text(sub, source).strip("\"'")
                                            source_id = make_symbol_id("r", rel_path, start_line, start_line, file_path, "source")
                                            src_sym = Symbol(
                                                id=source_id,
                                                # WI-tusad: scoped by the enclosing
                                                # named functions (``outer/x.R``).
                                                stable_id=declared_arity_stable_id(
                                                    kind="source", lang="r", path=rel_path,
                                                    name=file_path,
                                                    qualified_name=_r_scope_chain(
                                                        node, source, file_path,
                                                    ),
                                                    arity=None,
                                                ),
                                                shape_id=None,
                                                fingerprint=None,  # the central stamp_symbol_fingerprints owns this (was dead bare-hex of the path)
                                                kind="source",
                                                name=file_path,
                                                path=rel_path,
                                                language="r",
                                                span=Span(
                                                    start_line=start_line,
                                                    end_line=start_line,
                                                    start_col=node.start_point[1],
                                                    end_col=node.end_point[1],
                                                ),
                                                origin=PASS_ID,
                                            )
                                            analysis.add_symbol(src_sym)
                                            break
                                    break


def _first_argument_name(call: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The first argument of ``call`` when it is a plain name or a string
    literal (``library(dplyr)``, ``library("dplyr")``, ``source("x.R")``)."""
    args = call.child_by_field_name("arguments")
    if args is None:  # pragma: no cover - the grammar always fills it
        return None
    for arg in args.children:
        if arg.type != "argument":
            continue
        value = arg.child_by_field_name("value")
        if value is None or arg.child_by_field_name("name") is not None:
            return None
        if value.type == "identifier":
            return node_text(value, source).strip("`")
        if value.type == "string":
            return node_text(value, source).strip("\"'")
        return None
    return None


def _called_name(call: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The plain name a ``call`` calls (``f`` of ``f(x)``), else None."""
    func = call.child_by_field_name("function")
    if func is not None and func.type == "identifier":
        return node_text(func, source)
    return None


def _extract_loaded_packages(
    root_node: "tree_sitter.Node",
    source: bytes,
) -> list[str]:
    """The packages ``library(pkg)`` / ``require(pkg)`` attach, in file order.

    Read for the file's table (``_RTree.import_scope``): an attached package's
    exports are on the search path, the package attached LAST searched first.
    """
    packages: list[str] = []
    for node in iter_tree(root_node):
        if node.type == "call" and _called_name(node, source) in ("library", "require"):
            name = _first_argument_name(node, source)
            if name:
                packages.append(name)
    return packages


def _sourced_paths(root_node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The literal paths ``source("x.R")`` evaluates at the top of a file
    (outside every function), in file order."""
    paths: list[str] = []
    for node in iter_tree(root_node):
        if node.type != "call" or _called_name(node, source) != "source":
            continue
        written = None if _inside_a_function(node) else _first_argument_name(node, source)
        if written and written.lower().endswith(".r"):
            paths.append(written)
    return paths


#: POSIX bracket classes an ``exportPattern`` regex may use, in the form
#: Python's ``re`` reads (R's regular expressions are POSIX ERE / PCRE).
_POSIX_CLASSES = {
    "[:alpha:]": "a-zA-Z", "[:alnum:]": "a-zA-Z0-9", "[:digit:]": "0-9",
    "[:upper:]": "A-Z", "[:lower:]": "a-z", "[:space:]": " \\t\\n\\r\\f\\v",
    "[:punct:]": "!-/:-@\\[-`{-~",
}


def _namespace_exports(
    parser: "tree_sitter.Parser", text: bytes,
) -> tuple[set[str], list["re.Pattern[str]"]]:
    """The names a package's NAMESPACE file exports (``export(f, "g")``) and
    its ``exportPattern("regex")`` patterns ("Writing R Extensions", section
    1.5.1). NAMESPACE is R syntax, so the R grammar reads it. A pattern that
    Python's ``re`` cannot compile exports nothing."""
    names: set[str] = set()
    patterns: list[re.Pattern[str]] = []
    root = parser.parse(text).root_node
    for node in root.children:
        directive = _called_name(node, text) if node.type == "call" else None
        if directive not in ("export", "exportPattern"):
            continue
        args = node.child_by_field_name("arguments")
        for arg in args.children if args is not None else ():
            value = arg.child_by_field_name("value") if arg.type == "argument" else None
            if value is None or value.type not in ("identifier", "string"):
                continue
            written = node_text(value, text).strip("`\"'")
            if directive == "export":
                names.add(written)
                continue
            regex = written.replace("\\\\", "\\")
            for posix, python in _POSIX_CLASSES.items():
                regex = regex.replace(posix, python)
            try:
                patterns.append(re.compile(regex))
            except re.error:
                continue
    return names, patterns


def _description_package(text: str) -> Optional[str]:
    """The ``Package:`` field of a DESCRIPTION file (Debian control format)."""
    for line in text.splitlines():
        if line.startswith("Package:"):
            return line[len("Package:"):].strip() or None
    return None


def _join(directory: str, name: str) -> str:
    """``directory/name`` with the tree's root written ``""``."""
    return f"{directory}/{name}" if directory else name


class _RTree:
    """What R's own scoping rules need to know about the analysed tree.

    PACKAGES. A directory holding a DESCRIPTION file with a ``Package:``
    field is a package ("Writing R Extensions", section 1.1). The functions
    defined at the top of its ``R/*.R`` files are ONE namespace (section 1.6:
    the files are sourced into the namespace environment), so a function of
    one of them is called by its bare name from any of them. Its NAMESPACE
    file says which of them ``library(pkg)`` attaches (``export``,
    ``exportPattern``). A file under the package's directory belongs to the
    package; ``pkg::f`` / ``pkg:::f`` written in it names this tree's code.

    TESTS. A file in a subdirectory of the package's ``tests/`` (or
    ``inst/tests/``) is a testthat test: testthat runs it in an environment
    whose parent is the package's namespace, after sourcing the directory's
    ``helper*.R`` files into that parent (testthat's documentation of
    ``test_check`` / ``test_dir``, from memory: not re-read here).

    SCRIPTS. Any other file is a script: it sees its own definitions, what it
    ``source``s, and the exports of the packages it attaches with
    ``library`` / ``require``.
    """

    def __init__(
        self,
        repo_root: Path,
        r_files: list[str],
        top_level: dict[str, dict[str, list[tuple[int, Symbol]]]],
        parser: "tree_sitter.Parser",
    ) -> None:
        self.files = set(r_files)
        self.top_level = top_level
        #: package directory -> package name; one entry per DESCRIPTION.
        self.packages: dict[str, str] = {}
        exports: dict[str, tuple[set[str], list[re.Pattern[str]]]] = {}
        for description in find_files(repo_root, ["DESCRIPTION"]):
            directory = description.parent.relative_to(repo_root).as_posix()
            directory = "" if directory == "." else directory
            name = _description_package(description.read_text(errors="replace"))
            if name is None:
                continue
            self.packages[directory] = name
            namespace = description.parent / "NAMESPACE"
            exports[directory] = (
                _namespace_exports(parser, namespace.read_bytes())
                if namespace.is_file() else (set(), [])
            )
        #: package name -> its directory, for a name exactly one package has.
        by_name: dict[str, list[str]] = {}
        for directory, name in self.packages.items():
            by_name.setdefault(name, []).append(directory)
        self.package_named = {n: ds[0] for n, ds in by_name.items() if len(ds) == 1}
        #: package directory -> the names ``library(pkg)`` attaches.
        self.exports: dict[str, list[str]] = {}
        for directory, (names, patterns) in exports.items():
            code = self.code_dir(directory)
            defined = {
                name for path, table in top_level.items()
                if path.rpartition("/")[0] == code for name in table
            }
            self.exports[directory] = sorted(
                (names & defined)
                | {n for n in defined if any(p.search(n) for p in patterns)}
            )

    @staticmethod
    def code_dir(package: str) -> str:
        """A package's ``R/`` directory, relative to the tree."""
        return _join(package, "R")

    def package_of(self, rel_path: str) -> Optional[str]:
        """The directory of the package ``rel_path`` belongs to: the nearest
        enclosing directory with a DESCRIPTION."""
        parts = rel_path.split("/")[:-1]
        for n in range(len(parts), -1, -1):
            directory = "/".join(parts[:n])
            if directory in self.packages:
                return directory
        return None

    def role(self, rel_path: str) -> tuple[Optional[str], str]:
        """``(package directory, role)``: role ``code`` (a file of the
        package's ``R/``), ``test`` (testthat) or ``script``."""
        package = self.package_of(rel_path)
        if package is None:
            return None, "script"
        directory = rel_path.rpartition("/")[0]
        if directory == self.code_dir(package):
            return package, "code"
        for tests in (_join(package, "tests"), _join(package, "inst/tests")):
            if directory.startswith(tests + "/"):
                return package, "test"
        return package, "script"

    def defined_in(self, rel_path: str, name: str) -> list[tuple[int, Symbol]]:
        """The top-level definitions of ``name`` in the file ``rel_path``."""
        return self.top_level.get(rel_path, {}).get(name, [])

    def sourced_file(self, importer: str, written: str) -> Optional[str]:
        """The tree file ``source(written)`` in ``importer`` evaluates: the
        path relative to the importer's directory, else to the tree's root
        (the working directory a script is run from is not known)."""
        here = importer.rpartition("/")[0]
        for candidate in (posixpath.normpath(_join(here, written)), posixpath.normpath(written)):
            if candidate in self.files:
                return candidate
        return None

    def import_scope(
        self, rel_path: str, attached: list[str], sourced: list[str],
    ) -> ImportScope:
        """The file's table (ADR-0064): what its bare and ``pkg::`` names
        mean beyond the file itself, which the analyzer binds.

        In R's order of search: what the file ``source``s (the global
        environment, a later ``source`` replacing an earlier binding), then
        the exports of the packages it attaches (the last attached first),
        each a named binding to the directory of the package's code; a test
        sees its directory's helper files, then the whole namespace of its
        package (a wildcard on the package's ``R/``). The file's own package
        is a namespace binding (``pkg::f``). A package of no tree directory is
        a library: it is not recorded."""
        package, role = self.role(rel_path)
        scope = ImportScope(
            module_kind=MODULES_ARE_FILES,
            own_namespace=self.code_dir(package) + "/" if role == "code" and package is not None else None,
        )
        if package is not None:
            scope.add_namespace(self.code_dir(package) + "/", self.packages[package])
        for written in sourced:
            found = self.sourced_file(rel_path, written)
            if found is not None:
                for name in self.top_level.get(found, {}):
                    scope.add_named(found, name)
        for attached_name in reversed(attached):
            directory = self.package_named.get(attached_name)
            if directory is None:
                continue
            for name in self.exports.get(directory, ()):
                if scope.named(name) is None:
                    scope.add_named(self.code_dir(directory) + "/", name)
        if role == "test" and package is not None:
            here = rel_path.rpartition("/")[0]
            for helper in sorted(self.files):
                if (
                    helper != rel_path and helper.rpartition("/")[0] == here
                    and helper.rpartition("/")[2].startswith("helper")
                ):
                    for name in self.top_level.get(helper, {}):
                        if scope.named(name) is None:
                            scope.add_named(helper, name)
            scope.add_open_wildcard(self.code_dir(package) + "/")
        return scope


#: What a bare name means inside the functions around a call: a function
#: defined in one of them (``"function"``), nothing (``"none"``), or
#: undecided (``"undecided"``): a value one of them binds (a parameter, a
#: ``for`` variable, an assignment of anything but a function literal), or
#: several definitions of the name where the call runs later than the
#: definer's body (which of them is bound then depends on when the inner
#: function is called). R skips a binding that does not
#: hold a function when it looks a name up in call position ("R Language
#: Definition", its section on scope, from memory: not re-read here), so a value of the name leaves two
#: candidates, itself if it holds a function and the function further out
#: (``writeType(con, t)`` under a logical parameter ``writeType`` calls the
#: package's ``writeType``; ``func(i, part)`` under a parameter ``func``
#: calls the argument): the call is reported, not bound.
_UNDECIDED, _NESTED, _NOTHING = "undecided", "function", "none"


def _function_scope(
    func_def: "tree_sitter.Node", source: bytes, decl_index: SymbolsAt,
) -> tuple[set[str], list[tuple[str, int]], dict[str, list[tuple[int, Symbol]]]]:
    """The names ``func_def`` binds in its own environment: parameters,
    values (assignments with ``<-`` / ``=`` / ``->`` of anything but a
    function, ``for`` variables) with the offset where each binding is made,
    and the functions defined in it with theirs. Nested function bodies are their own
    environments and are not entered. ``<<-`` assigns in an enclosing
    environment and binds nothing here."""
    params: set[str] = set()
    parameters = func_def.child_by_field_name("parameters")
    for param in parameters.children if parameters is not None else ():
        param_name = param.child_by_field_name("name") if param.type == "parameter" else None
        if param_name is not None and param_name.type == "identifier":
            params.add(node_text(param_name, source))
    values: list[tuple[str, int]] = []
    functions: dict[str, list[tuple[int, Symbol]]] = {}
    body = func_def.child_by_field_name("body")
    stack = [body] if body is not None else []
    while stack:
        node = stack.pop()
        if node.type == "binary_operator":
            operator = node.child_by_field_name("operator")
            op = node_text(operator, source) if operator is not None else ""
            target, value = (
                (node.child_by_field_name("lhs"), node.child_by_field_name("rhs")) if op in ("<-", "=")
                else (node.child_by_field_name("rhs"), node.child_by_field_name("lhs")) if op == "->"
                else (None, None)
            )
            if target is not None and target.type == "identifier" and value is not None:
                name = node_text(target, source)
                defined = symbol_declared_by(node, decl_index) if value.type == "function_definition" else None
                # The name is bound once the assignment is evaluated, after
                # its right side: ``x <- x(y)`` calls the outer ``x``.
                if defined is not None:
                    functions.setdefault(name, []).append((node.end_byte, defined))
                else:
                    values.append((name, node.end_byte))
        elif node.type == "for_statement":
            variable = node.child_by_field_name("variable")
            if variable is not None and variable.type == "identifier":
                values.append((node_text(variable, source), variable.end_byte))
        stack.extend(c for c in node.children if c.type != "function_definition")
    return params, values, functions


def _lexical_binding(
    call: "tree_sitter.Node",
    name: str,
    scope_of: "Callable[[tree_sitter.Node], tuple[set[str], list[tuple[str, int]], dict[str, list[tuple[int, Symbol]]]]]",
) -> tuple[str, Optional[Symbol], bool]:
    """What ``name`` means in the functions around ``call``, innermost first
    (R's lexical scoping, "R Language Definition", section 3.5): see
    ``_UNDECIDED`` / ``_NESTED`` / ``_NOTHING``. A binding is seen when it is
    made before the call (an assignment binds once its right side has been
    evaluated), or anywhere in an environment the call is nested below (the
    inner function runs after its definer's body has bound it); of several
    made before the call, the last. The third value: whether the call sits
    in a function at all (a call at the top of a file runs as the file is
    read)."""
    deferred = False
    node = call.parent
    while node is not None:
        if node.type == "function_definition":
            params, values, functions = scope_of(node)
            if name in params:
                return _UNDECIDED, None, True
            seen_function = [b for b in functions.get(name, ()) if deferred or b[0] <= call.start_byte]
            seen_value = [p for n, p in values if n == name and (deferred or p <= call.start_byte)]
            if seen_value or (deferred and len(seen_function) > 1):
                return _UNDECIDED, None, True
            if seen_function:
                return _NESTED, max(seen_function, key=lambda b: b[0])[1], True
            deferred = True
        node = node.parent
    return _NOTHING, None, deferred


def _extract_r_edges(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    edges: list[Edge],
    decl_index: SymbolsAt,
    tree: _RTree,
    *,
    run_id: str,
) -> None:
    """Extract call edges from R AST tree (pass 2), on R's own scoping rules.

    A bare ``f(x)`` is bound here when R's rule finds the function in what
    the analyzer has in hand, in R's order: a function defined in an
    enclosing function (``lexical_scope``); a function defined at the top of
    the caller's own file (``same_file``); for a file of a package's ``R/``,
    the one file of that directory that defines it (``same_module``: the
    package namespace). Where R's rule does not decide from the text
    (``_UNDECIDED``; a script's function calling a name its file defines
    twice at the top) the call is reported, not bound. Anything else is
    reported as a stub with no facts, for the linkers to read the file's
    table (sourced files, attached packages of the tree, a test's
    package). ``pkg::f`` / ``pkg:::f`` is
    reported with ``qualifier="pkg"``: the table binds only the caller's own
    package, so a library's ``dplyr::filter`` binds nothing. ``obj$m()`` /
    ``obj@m()`` is reported as a call on an untyped receiver. A call outside
    every named function has the file for its caller.
    """
    file_id = make_file_id("r", rel_path)
    package, role = tree.role(rel_path)
    package_files = sorted(
        f for f in tree.files
        if role == "code" and f != rel_path and f.rpartition("/")[0] == rel_path.rpartition("/")[0]
    )
    scopes: dict[int, tuple[set[str], list[tuple[str, int]], dict[str, list[tuple[int, Symbol]]]]] = {}

    def scope_of(func_def: "tree_sitter.Node") -> tuple[set[str], list[tuple[str, int]], dict[str, list[tuple[int, Symbol]]]]:
        if func_def.id not in scopes:
            scopes[func_def.id] = _function_scope(func_def, source, decl_index)
        return scopes[func_def.id]

    for node in iter_tree(root_node):
        if node.type != "call":
            continue
        func = node.child_by_field_name("function")
        if func is None:  # pragma: no cover - the grammar always fills it
            continue
        line = node.start_point[0] + 1
        caller = _find_enclosing_function_r(node, decl_index)
        src = caller.id if caller is not None else file_id
        if func.type == "extract_operator":
            rhs = func.child_by_field_name("rhs")
            if rhs is not None and _r_callee_name(func, source)[0] is not None:
                # ``obj$m()``, ``obj@m()``: a receiver nobody types.
                edges.append(make_unresolved_edge(
                    "r", src, node_text(rhs, source).strip("`"), line, PASS_ID, run_id,
                    call_construct="method",
                ))
            continue
        if func.type == "namespace_operator":
            lhs, rhs = func.child_by_field_name("lhs"), func.child_by_field_name("rhs")
            if lhs is None or rhs is None or rhs.type != "identifier":
                continue
            qualifier, name = node_text(lhs, source), node_text(rhs, source)
            if name in ("library", "require", "source"):
                continue
            edges.append(make_unresolved_edge(
                "r", src, name, line, PASS_ID, run_id,
                module_hint=qualifier, qualifier=qualifier,
            ))
            continue
        if func.type != "identifier":
            continue
        name = node_text(func, source)
        # library/require/source: the imports edges and ``source`` symbols
        # of pass 1, and the file's table.
        if name in ("library", "require", "source"):
            continue
        meaning, nested, in_function = _lexical_binding(node, name, scope_of)
        target, scoped_by = nested, resolved_by.LEXICAL_SCOPE
        if meaning == _NOTHING:
            own = [b for b in tree.defined_in(rel_path, name) if in_function or b[0] <= node.start_byte]
            if in_function and len(own) > 1 and role != "code":
                # A package's files are all sourced before any of its
                # functions runs, so its last definition is the one; a
                # script's function may run between two of them.
                meaning = _UNDECIDED
            elif own:
                target = max(own, key=lambda b: b[0])[1]
                scoped_by = resolved_by.SAME_FILE
        if target is None and package_files and meaning == _NOTHING:
            holders = [f for f in package_files if tree.defined_in(f, name)]
            if len(holders) == 1:
                target = max(tree.defined_in(holders[0], name), key=lambda b: b[0])[1]
                scoped_by = resolved_by.SAME_MODULE
        if target is None:
            edges.append(make_unresolved_edge("r", src, name, line, PASS_ID, run_id))
            continue
        edges.append(Edge.create(
            src=src,
            dst=target.id,
            edge_type="calls",
            line=line,
            is_resolved=True,
            origin=PASS_ID,
            evidence_type="ast_call_direct",
            origin_run_id=run_id,
            resolved_by=scoped_by,
        ))


@dataclass
class _RFile:
    """A file Pass 1 read: what Pass 2 reads of it (its source, the packages
    it attaches, the paths it sources). The tree is dropped when the file
    leaves a forked worker (a tree-sitter ``Tree`` cannot be pickled); Pass
    2 then parses the source again."""

    rel_path: str
    source: bytes
    attached: list[str]
    sourced: list[str]
    tree: Optional["tree_sitter.Tree"] = None

    def __getstate__(self) -> dict[str, Any]:
        return {**self.__dict__, "tree": None}


@dataclass
class _RRead:
    """What Pass 1 gives for one file: whether it was parsed, its symbols and
    pass-1 edges (those made before an error included), its table of
    top-level functions (``(rel_path, table)``, once its walk began), the
    file for Pass 2 (``None`` when it raised), and, when it raised, the
    warning and the failed-file record."""

    parsed: bool = False
    symbols: list[Symbol] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    top_level: Optional[tuple[str, dict[str, list[tuple[int, Symbol]]]]] = None
    file: Optional[_RFile] = None
    problem: Optional[tuple[str, dict[str, str]]] = None


class RAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based analyzer for R source files.

    Extracts function definitions, library/require imports, source() calls,
    function call edges on R's scoping (module docstring, "Calls"), and a
    ``call`` UsageContext per called name per holder (module docstring).
    Uses language_pack_name for the r grammar with fallback to standalone tree_sitter_r.
    """

    lang = "r"
    file_patterns: ClassVar[list[str]] = ["**/*.R", "**/*.r"]
    language_pack_name = "r"
    # Both passes of analyze() run per file in forked workers (files_in_workers).
    own_loop_in_workers: ClassVar[bool] = True

    def _create_parser(self) -> "tree_sitter.Parser":
        """Create R parser, trying language pack first then standalone package."""
        import tree_sitter

        try:
            from tree_sitter_language_pack import get_language

            r_lang = get_language("r")
            return tree_sitter.Parser(r_lang)
        except Exception:  # pragma: no cover - language pack available
            import tree_sitter_r  # pragma: no cover

            return tree_sitter.Parser(tree_sitter.Language(tree_sitter_r.language()))  # pragma: no cover

    def analyze(self, repo_root: Path, max_files: int | None = None) -> AnalysisResult:
        """Run R analysis: symbols of every file, then calls on R's scoping."""
        if not self._check_grammar_available():  # pragma: no cover
            return AnalysisResult(  # pragma: no cover
                skipped=True,  # pragma: no cover
                skip_reason="tree-sitter-r not installed (pip install tree-sitter-language-pack)", skip_reason_code=DEPENDENCY_UNAVAILABLE,  # pragma: no cover
            )  # pragma: no cover

        start_time = time.time()
        files_analyzed = 0
        files_skipped = 0
        warnings_list: list[str] = []
        failed_files_list: list[dict[str, str]] = []

        symbols: list[Symbol] = []
        edges: list[Edge] = []

        # Each file's top-level functions by name (``_RTree``).
        top_level: dict[str, dict[str, list[tuple[int, Symbol]]]] = {}

        try:
            parser = self._create_parser()
        except Exception as e:  # pragma: no cover
            warnings.warn(f"Failed to initialize R parser: {e}")
            return AnalysisResult(
                skipped=True,
                skip_reason=f"Failed to initialize parser: {e}",
                skip_reason_code=PASS_CRASHED,
            )

        # WI-higap: create run before edge construction so Edge.__post_init__
        # validates origin_run_id at producer time.
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        r_files = list(find_r_files(repo_root))

        # Pass 1: Extract symbols from all files. A file's symbols, its
        # pass-1 edges and its table of top-level functions read only the
        # file, so forked workers may share the files out
        # (``files_in_workers``); what each file gives is added here in file
        # order.
        def symbols_of(r_path: Path) -> _RRead:
            analysis = FileAnalysis()
            read = _RRead()
            try:
                rel_path = r_path.relative_to(repo_root).as_posix()
                source = r_path.read_bytes()
                tree = parser.parse(source)
                read.parsed = True

                # Extract symbols
                read.top_level = (rel_path, {})
                _extract_r_symbols(
                    tree.root_node,
                    source,
                    rel_path,
                    analysis,
                    read.edges,
                    read.top_level[1],

                    run_id=run.execution_id,
                )
                # This analyze() replaces the base loop: run its shape step here.
                stamp_shape_ids(analysis)
                populate_docstrings_from_tree(tree.root_node, source, analysis.symbols)

                # Store for pass 2
                read.file = _RFile(
                    rel_path, source,
                    _extract_loaded_packages(tree.root_node, source),
                    _sourced_paths(tree.root_node, source),
                    tree,
                )

            except MemoryError:
                raise  # the machine's, not the file's: the run stops (cli: exit 75)
            except Exception as e:
                read.problem = (
                    f"Failed to parse {r_path}: {e}",
                    {"path": str(r_path.relative_to(repo_root)), "reason": f"{type(e).__name__}: {e}"},
                )
            # Outside the ``try``: a file whose walk raised part-way keeps the
            # symbols made before the error (and the edges made before it),
            # and is counted as skipped.
            read.symbols = analysis.symbols
            return read

        parsed_files: list[_RFile] = []
        symbol_outcomes = files_in_workers(r_files, symbols_of, run)
        for index, r_path in enumerate(r_files):
            read = file_outcome(symbol_outcomes, index, r_path, symbols_of, run)
            files_analyzed += int(read.parsed)
            edges.extend(read.edges)
            if read.top_level is not None:
                top_level[read.top_level[0]] = read.top_level[1]
            if read.file is not None:
                parsed_files.append(read.file)
            if read.problem is not None:
                files_skipped += 1
                warnings_list.append(read.problem[0])
                failed_files_list.append(read.problem[1])
            symbols.extend(read.symbols)

        r_tree = _RTree(repo_root, [f.rel_path for f in parsed_files], top_level, parser)
        import_scopes: dict[str, ImportScope] = {}

        # The paths the orchestrator will give a file node of its own: one
        # holding a symbol, or one an ``imports`` edge leaves (WI-dagif /
        # WI-ramuv). Any other file a usage context names gets its file
        # symbol here, or the context would name nothing.
        anchored_paths = {s.path for s in symbols}
        anchored_ids = {e.src for e in edges}
        usage_contexts: list[UsageContext] = []
        # Each file's functions, in the order of ``symbols``: what the edge
        # pass indexes by declaration position, gathered in one sweep.
        functions_by_path: dict[str, list[Symbol]] = {}
        for sym in symbols:
            if sym.kind == "function":
                functions_by_path.setdefault(sym.path, []).append(sym)

        # Pass 2: Extract edges, and each file's table. A file's contexts,
        # file symbol, edges and table read the file and what Pass 1 built,
        # and change nothing else, so forked workers may share the files
        # out; they are added here in file order.
        def edges_of(r_file: _RFile) -> tuple[list[UsageContext], Optional[Symbol], list[Edge], ImportScope]:
            rel_path, source = r_file.rel_path, r_file.source
            # A file read in a forked worker comes without its tree.
            tree = r_file.tree or parser.parse(source)
            # This file's functions by declaration position (INV-midag): a
            # name-keyed map keeps one symbol per name.
            decl_index = symbols_at(functions_by_path.get(rel_path, []))

            file_contexts = _extract_r_usage_contexts(
                tree.root_node, source, rel_path, decl_index)
            file_id = make_file_id("r", rel_path)
            file_symbol: Optional[Symbol] = None
            if (
                rel_path not in anchored_paths and file_id not in anchored_ids
                and any(c.symbol_ref == file_id for c in file_contexts)
            ):
                file_symbol = Symbol(
                    id=file_id,
                    name=rel_path,
                    kind="file",
                    language="r",
                    path=rel_path,
                    span=Span(
                        start_line=1, start_col=0,
                        end_line=tree.root_node.end_point[0] + 1,
                        end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                )

            file_edges: list[Edge] = []
            _extract_r_edges(
                tree.root_node,
                source,
                rel_path,
                file_edges,
                decl_index,
                r_tree,

                run_id=run.execution_id,
            )
            return (
                file_contexts, file_symbol, file_edges,
                r_tree.import_scope(rel_path, r_file.attached, r_file.sourced),
            )

        edge_outcomes = files_in_workers(parsed_files, edges_of, run)
        for index, r_file in enumerate(parsed_files):
            file_contexts, file_symbol, file_edges, scope = file_outcome(
                edge_outcomes, index, r_file, edges_of, run)
            usage_contexts.extend(file_contexts)
            if file_symbol is not None:
                symbols.append(file_symbol)
            edges.extend(file_edges)
            import_scopes[r_file.rel_path] = scope

        duration_ms = int((time.time() - start_time) * 1000)

        run.files_analyzed = files_analyzed
        run.files_skipped = files_skipped
        run.duration_ms = duration_ms
        run.warnings = warnings_list
        run.failed_files = failed_files_list

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            usage_contexts=usage_contexts,
            run=run,
            import_scopes=import_scopes,
        )


_analyzer = RAnalyzer()


def is_r_tree_sitter_available() -> bool:
    """Check if tree-sitter with R grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("r")
def analyze_r_files(repo_root: Path) -> AnalysisResult:
    """Analyze R files in the repository.

    Uses two-pass analysis:
    - Pass 1: Extract all symbols from all files
    - Pass 2: Extract call edges on R's scoping, and each file's table

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult with symbols and edges
    """
    return _analyzer.analyze(repo_root)


# Convenience alias
analyze_r = analyze_r_files
