# SPDX-License-Identifier: AGPL-3.0-or-later
"""Erlang analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse Erlang files and extract:
- Module definitions (-module)
- Function definitions (fun_decl)
- Record definitions (-record)
- Macro definitions (-define)
- Behaviours as a TYPE relationship, the same shape the Elixir analyzer
  emits (history: WI-hidit, WI-vitas). ``-callback area() -> integer().`` is a symbol named ``area/0``
  (kind ``function``, ``modifiers=["abstract"]``, ``meta["optional"]`` when
  ``-optional_callbacks`` lists it), kept out of call resolution because it
  has no body. ``-behaviour(X)`` (or ``-behavior``) emits ``implements`` from
  the module to every in-repo module named X, else to
  ``erlang:external:0-0:X:unresolved``, and each of X's callbacks
  ``dispatches_to`` this module's function of the same ``name/arity``. The
  five OTP behaviours additionally root their callbacks from
  ``OTP_BEHAVIOUR_CALLBACKS`` (module -> callback ``dispatches_to``), since
  OTP's own ``-callback`` declarations are not in the tree. The directive
  also keeps its ``imports`` edge (evidence ``behaviour``)
- Type declarations (-type). ``-spec`` is NOT extracted — no dispatch
  branch matches a spec node.
- Function call relationships (ADR-0064): the analyzer binds a call to the
  caller's own module's function of that name AND arity, and a remote
  ``m:f(..)`` to ``m``'s ``f/N`` when ``m``'s file declares ``-callback f/N``
  beside it (``qualified``; the shared lookup would take the body-less
  callback for a second candidate and leave the call open); every other
  call is reported with its facts and the file's table of FILES
  (``_import_scope``: ``-import``, included headers, the modules remote calls
  name), for the shared linkers; a remote call to a module the tree does not
  declare keeps its synthetic external edge so it reaches I/O-boundary
  matching (``_ErlangCalls``)
- Logger macro calls: in a file that includes a ``logger.hrl`` header, each
  of the eight OTP ``?LOG_<LEVEL>(...)`` macros becomes a ``calls`` edge from
  the enclosing function to ``erlang:logger:0-0:<level>:function`` (evidence
  ``macro_expansion``, an inference, since tree-sitter expands no macros), so
  logging call sites can match catalogue rows
- Import statements (-import)

Erlang's multi-clause functions are coalesced: consecutive ``fun_decl``
clauses for the same name/arity become ONE symbol, with cyclomatic
complexity of one base path plus every clause's decision points and the
line span covering all of them. Emitting a symbol per clause would triple-count a idiomatic
pattern-matched function. Its ``shape_id`` is hashed from the run of those
clauses' ``fun_decl`` nodes (head and body each), in order (spec §6
``shape_id``); a ``-callback`` has no body and gets none.

Function and macro identity. A function's stable_id is the
ADR-0035 producer formula, minted at construction through
``overload_arity.declared_arity_stable_id`` from ``name/arity`` and the
``meta["arity"]`` count, the same inputs ``callback_stable_id`` hashes for a
``-callback`` (which adds the ``abstract`` decorator, so a callback and a
same-named function in one module stay apart). The scope chain is the file:
the compiler binds one module to one file. A ``-define(NAME(A, B), ...)``
macro records ``A, B`` in ``meta["parameters"]``, so ``?MAX`` and
``?MAX(X)`` (Erlang allows both) hash apart; a macro without an argument
list takes the zero-parameter formula. Minting here matters: left to the
backstop floor, a same-named pair in one file (``-ifdef``/``-else``
alternatives) would collide and both get a null stable_id; minted, such a
pair is a same-scope tie that the per-file occurrence pass orders. A
``-record(name, ...)`` mints the same formula over its name with no arity
(record names are unique per module). (history: WI-tusad)

If tree-sitter with Erlang support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract modules, functions, records, macros, types with signatures;
   register which file declares each module
2. Pass 2: Extract call edges and import edges, and each file's import table
   (``AnalysisResult.import_scopes``); no name is looked up among the run's
   declarations (the run-wide registry and its ``NameResolver`` lookups are
   gone: they bound a BIF such as ``length(X)`` to any tree function of that
   base name, and ``m:f(X)`` to whichever arity of ``m:f`` registered last)

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Erlang-specific extraction
logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for grammar (language_pack_name)
- Two-pass gives Pass 2 the run's modules and their files
- Same pattern as other tree-sitter analyzers for consistency

Erlang-Specific Considerations
------------------------------
- Erlang runs on the BEAM VM (same as Elixir)
- Functions are identified by name/arity (e.g., hello/1)
- Modules use -module(name) attribute
- Exports declared with -export([func/arity, ...])
- Behaviours define OTP patterns (gen_server, supervisor, etc.)
- Records are like structs with named fields
- Pattern matching is pervasive
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final, Iterator, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    ShapeSource,
)
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol, make_pass_id
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import (
    ARITY_KEY, PARAMETERS_KEY, declared_arity, declared_arity_stable_id,
    parameter_entry,
)
from hypergumbo_core.behaviours import (
    CALLBACK_MODIFIER,
    behaviour_implements_edge,
    callback_dispatch_edge,
    callback_stable_id,
)

if TYPE_CHECKING:
    import tree_sitter

    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("erlang")

# OTP behaviour callback mappings.
# When a module declares -behaviour(gen_server), these callbacks may be
# implemented. The OTP framework invokes them at runtime; without edges
# they appear as disconnected orphans in the call graph.
# Keys are behaviour names (atoms), values are lists of callback function names.
OTP_BEHAVIOUR_CALLBACKS: dict[str, list[str]] = {
    "gen_server": [
        "init", "handle_call", "handle_cast", "handle_info",
        "terminate", "code_change", "handle_continue",
    ],
    "supervisor": ["init"],
    "gen_statem": [
        "init", "callback_mode", "handle_event",
        "terminate", "code_change",
    ],
    "gen_event": [
        "init", "handle_event", "handle_call", "handle_info",
        "terminate", "code_change",
    ],
    "application": ["start", "stop"],
}


def _is_callback(symbol: Symbol) -> bool:
    """Is ``symbol`` a ``-callback`` declaration rather than a function?"""
    return CALLBACK_MODIFIER in symbol.modifiers


def find_erlang_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Erlang files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)




def _file_of_module(module: str, module_files: dict[str, list[str]]) -> Optional[str]:
    """The one file of the tree whose ``-module`` is ``module``, or None.

    An Erlang module is one file, and its name is global within a release,
    so a module two files declare (a test double, a per-platform copy) is
    a tie the build settles and the analyzer cannot: None, as for a module
    the tree does not declare.
    """
    files = module_files.get(module, [])
    return files[0] if len(files) == 1 else None


def _included_header(
    node: "tree_sitter.Node", source: bytes, file_path: str, paths: set[str],
) -> Optional[str]:
    """The tree file an ``-include("x.hrl")`` / ``-include_lib("x.hrl")`` names, or None.

    ``-include`` is textual inclusion: the header's functions become the
    including module's. The preprocessor (the reference manual's section
    "Preprocessor", ``epp``) looks for the file in the compiler's working
    directory, the directory of the module being compiled, and the include
    path the build passes (``{i, Dir}``); ``-include_lib`` first does the same
    and then takes the first path component as an application name. Of these
    the analyzer knows one: the directory of the including file (written from
    memory of the manual, not checked against it here). A path with a ``$VAR``
    is not expanded. A header found nowhere else in the tree is a library's
    or the build's (``kernel/include/file.hrl``): None.
    """
    written = find_child_by_type(node, "string")
    if written is None:  # pragma: no cover - grammar always gives the string
        return None
    name = node_text(written, source).strip('"')
    if "$" in name:
        return None
    candidate = posixpath.normpath(posixpath.join(posixpath.dirname(file_path), name))
    return candidate if candidate in paths else None


def _import_scope(
    root: "tree_sitter.Node",
    source: bytes,
    file_path: str,
    module_files: dict[str, list[str]],
    paths: set[str],
) -> ImportScope:
    """The file's table for the shared call resolution (ADR-0064): FILES.

    A module is its file, and a function's identity is its name AND arity:
    every entry names a function as the symbols do, ``f/N``, so the exact
    key decides between ``f/1`` and ``f/2``.

    * ``-import(m, [f/2])``: ``f/2`` named in ``m``'s file. A module the tree
      does not declare, or declares twice, is recorded under its atom, which
      names no file: the call is then the library's (or a tie), never a
      namesake's.
    * ``-include("x.hrl")`` of a tree file: a wildcard on that file (its
      functions are the module's; ``_included_header``).
    * The modules a remote call ``m:f(..)`` names are added by the call loop
      (``add_namespace``), where the call is read.

    ``library_names_screened`` stays False: no screen of the auto-imported
    BIFs is built, and the name step stays off (design E3).
    """
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    for node in root.children:
        if node.type == "import_attribute":
            atoms = [c for c in node.children if c.type == "atom"]
            if not atoms:  # pragma: no cover - grammar always gives the module
                continue
            module = node_text(atoms[0], source)
            where = _file_of_module(module, module_files) or module
            for fa in node.children:
                name = _fa_name(fa, source) if fa.type == "fa" else None
                if name is not None:
                    scope.add_named(where, name)
        elif node.type in ("pp_include", "pp_include_lib"):
            header = _included_header(node, source, file_path, paths)
            if header is not None:
                scope.add_open_wildcard(header)
    return scope


def _fa_name(fa: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """``f/N`` of an ``fa`` node (``f/2`` in an ``-import`` list), or None."""
    atom = find_child_by_type(fa, "atom")
    arity = find_child_by_type(fa, "arity") if atom is not None else None
    count = find_child_by_type(arity, "integer") if arity is not None else None
    if atom is None or count is None:
        return None
    return f"{node_text(atom, source)}/{node_text(count, source)}"


def _extract_erlang_signature(
    clause: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a function_clause node.

    Returns signature in format: (Param1, Param2, {tuple, param})
    Erlang uses pattern matching, so params can be complex patterns.
    """
    args = find_child_by_type(clause, "expr_args")
    if args is None:  # pragma: no cover - defensive for malformed AST
        return "()"

    params: list[str] = []
    for child in _argument_nodes(args):
        # Extract the parameter text directly
        param_text = node_text(child, source).strip()
        if param_text:
            params.append(param_text)

    return f"({', '.join(params)})"


def _optional_callbacks(root: "tree_sitter.Node", source: bytes) -> set[str]:
    """``name/arity`` of every callback ``-optional_callbacks([...])`` lists.

    The attribute names callbacks declared elsewhere in the module; it
    declares none itself, so it marks symbols rather than minting them.
    """
    names: set[str] = set()
    for node in root.children:
        if node.type != "optional_callbacks_attribute":
            continue
        for fa in node.children:
            name = _fa_name(fa, source) if fa.type == "fa" else None
            if name is not None:
                names.add(name)
    return names


def _callback_symbol(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: str,
    run_id: str,
    optional_callbacks: set[str],
) -> Optional[Symbol]:
    """The symbol a ``-callback name(Args) -> T.`` declares, or None.

    Named ``name/arity`` like every Erlang function, which is what lets a
    callback be matched to its implementation exactly. Both spellings parse
    to the same node -- ``-callback f() -> t().`` and ``-callback(f() -> t()).``
    -- and a multi-clause spec (``(a()) -> x; (b()) -> y``) is one callback:
    every clause has the same arity. The signature is the declaration
    surface after the name, verbatim (ADR-0058).

    The stable_id is minted here (``callback_stable_id``), not left to the
    backstop floor, where it would collide with a same-named ``area/0``
    defined in the behaviour module itself and null both.
    """
    atom = find_child_by_type(node, "atom")
    sigs = [c for c in node.children if c.type == "type_sig"]
    if atom is None or not sigs:  # pragma: no cover - grammar always gives both
        return None
    name = node_text(atom, source)
    arity = _arity_of(sigs[0])
    full_name = f"{name}/{arity}"
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    meta: dict[str, object] = {"arity": arity, "base_name": name}
    if full_name in optional_callbacks:
        meta["optional"] = True
    return Symbol(
        id=make_symbol_id(
            "erlang", file_path, start_line, end_line, full_name, "function",
        ),
        stable_id=callback_stable_id("erlang", file_path, full_name, arity),
        name=full_name,
        kind="function",
        language="erlang",
        path=file_path,
        span=Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run_id,
        meta=meta,
        signature=source[sigs[0].start_byte:sigs[-1].end_byte].decode(
            "utf-8", errors="replace",
        ),
        modifiers=[CALLBACK_MODIFIER],
    )


def _macro_meta(
    macro_lhs: "tree_sitter.Node", source: bytes,
) -> Optional[dict[str, object]]:
    """``meta["parameters"]`` of ``-define(NAME(A, B), ...)``; None for ``-define(NAME, ...)``.

    ``NAME()`` gives the empty list. A macro without an argument list has no
    parameters to record, so it gets no meta (see the module docstring).
    """
    var_args = find_child_by_type(macro_lhs, "var_args")
    if var_args is None:
        return None
    return {
        PARAMETERS_KEY: [
            parameter_entry(node_text(arg, source))
            for arg in var_args.children if arg.type == "var"
        ],
    }


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    shapes: dict[str, ShapeSource],
) -> tuple[list[Symbol], str]:
    """Extract all symbols from a parsed Erlang file.

    Returns (symbols, module_name).

    ``shapes`` (``FileAnalysis.shape_from_for_symbol``) is filled: it maps each
    function symbol to the run of its clauses' ``fun_decl`` nodes, in source
    order, for the shared shape step (spec §6 ``shape_id``): the grammar gives
    each clause its own ``fun_decl``, head and body. A ``-callback`` has no
    body and gets none.

    Detects:
    - module_attribute (module name)
    - fun_decl (functions)
    - record_decl (records)
    - pp_define (macros)
    - callback (behaviour callbacks, ``name/arity`` with ``abstract``)
    - type_alias (types)
    """
    symbols: list[Symbol] = []
    module_name = ""
    optional_callbacks = _optional_callbacks(tree.root_node, source)

    # Track pending function for clause coalescing.  Tree-sitter Erlang
    # emits a separate fun_decl per clause (e.g. fib(0)->0; fib(1)->1;
    # fib(N)->… produces 3 fun_decl nodes).  We coalesce consecutive
    # fun_decl nodes with the same name/arity into a single symbol whose
    # span covers all clauses.
    pending_func: dict | None = None  # {name, arity, start_line, end_line, ...}

    def _flush_pending_func() -> None:
        """Emit the coalesced function symbol from pending_func."""
        nonlocal pending_func
        if pending_func is None:
            return
        pf = pending_func
        pending_func = None
        span = Span(
            start_line=pf["start_line"],
            end_line=pf["end_line"],
            start_col=pf["start_col"],
            end_col=pf["end_col"],
        )
        full_name = f"{pf['func_name']}/{pf['arity']}"
        sym_id = make_symbol_id(
            "erlang", file_path, pf["start_line"], pf["end_line"],
            full_name, "function",
        )
        # INV-loguk: aggregate CC across all coalesced clauses. The first
        # clause is the implicit entry path (base 1); each clause contributes
        # its own decision points (its per-clause CC minus its own base 1).
        cc = 1
        for clause_node in pf["clause_nodes"]:
            cc += compute_cyclomatic_complexity(clause_node, "erlang") - 1
        meta: dict[str, object] = {
            ARITY_KEY: pf["arity"], "base_name": pf["func_name"],
        }
        shapes[sym_id] = pf["clause_nodes"]
        symbols.append(Symbol(
            id=sym_id,
            stable_id=declared_arity_stable_id(
                kind="function", lang="erlang", path=file_path,
                name=full_name, qualified_name=full_name,
                arity=declared_arity(meta),
            ),
            name=full_name,
            kind="function",
            language="erlang",
            path=file_path,
            span=span,
            origin=PASS_ID,
            origin_run_id=run_id,
            meta=meta,
            signature=pf["signature"],
            cyclomatic_complexity=cc,
            line_span=pf["end_line"] - pf["start_line"] + 1,
        ))

    for node in tree.root_node.children:
        # Module definition
        if node.type == "module_attribute":
            _flush_pending_func()
            atom = find_child_by_type(node, "atom")
            if atom:
                module_name = node_text(atom, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                sym_id = make_symbol_id("erlang", file_path, start_line, end_line, module_name, "module")
                symbols.append(Symbol(
                    id=sym_id,
                    name=module_name,
                    kind="module",
                    language="erlang",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Function definition — coalesce consecutive clauses
        elif node.type == "fun_decl":
            clause = find_child_by_type(node, "function_clause")
            if clause:
                atom = find_child_by_type(clause, "atom")
                if atom:
                    func_name = node_text(atom, source)
                    arity = _arity_of(clause)

                    clause_start = node.start_point[0] + 1
                    clause_end = node.end_point[0] + 1

                    # Same function as pending? Extend span.
                    if (
                        pending_func is not None
                        and pending_func["func_name"] == func_name
                        and pending_func["arity"] == arity
                    ):
                        pending_func["end_line"] = clause_end
                        pending_func["end_col"] = node.end_point[1]
                        # INV-loguk: collect each clause's fun_decl node so the
                        # coalesced symbol's CC aggregates every clause's branches.
                        pending_func["clause_nodes"].append(node)
                    else:
                        # Different function — flush previous, start new
                        _flush_pending_func()
                        pending_func = {
                            "func_name": func_name,
                            "arity": arity,
                            "start_line": clause_start,
                            "end_line": clause_end,
                            "start_col": node.start_point[1],
                            "end_col": node.end_point[1],
                            "signature": _extract_erlang_signature(
                                clause, source,
                            ),
                            "clause_nodes": [node],
                        }
            continue

        # Record definition
        elif node.type == "record_decl":
            _flush_pending_func()
            # Record name is an atom after 'record'
            atom = find_child_by_type(node, "atom")
            if atom:
                record_name = node_text(atom, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                sym_id = make_symbol_id("erlang", file_path, start_line, end_line, record_name, "record")
                symbols.append(Symbol(
                    id=sym_id,
                    stable_id=declared_arity_stable_id(
                        kind="record", lang="erlang", path=file_path,
                        name=record_name, qualified_name=record_name, arity=None,
                    ),
                    name=record_name,
                    kind="record",
                    language="erlang",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Macro definition
        elif node.type == "pp_define":
            _flush_pending_func()
            # Macro name from macro_lhs
            macro_lhs = find_child_by_type(node, "macro_lhs")
            if macro_lhs:
                var = find_child_by_type(macro_lhs, "var")
                if var:
                    macro_name = node_text(var, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    span = Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    )
                    sym_id = make_symbol_id("erlang", file_path, start_line, end_line, macro_name, "macro")
                    macro_meta = _macro_meta(macro_lhs, source)
                    symbols.append(Symbol(
                        id=sym_id,
                        stable_id=declared_arity_stable_id(
                            kind="macro", lang="erlang", path=file_path,
                            name=macro_name, qualified_name=macro_name,
                            arity=declared_arity(macro_meta),
                        ),
                        name=macro_name,
                        kind="macro",
                        language="erlang",
                        path=file_path,
                        span=span,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        meta=macro_meta,
                    ))

        # Behaviour callback declaration (WI-hidit)
        elif node.type == "callback":
            _flush_pending_func()
            callback = _callback_symbol(
                node, source, file_path, run_id, optional_callbacks,
            )
            if callback is not None:
                symbols.append(callback)

        # Type alias
        elif node.type == "type_alias":
            _flush_pending_func()
            # Type name is inside type_name node: type_name -> atom
            type_name_node = find_child_by_type(node, "type_name")
            atom = None
            if type_name_node:
                atom = find_child_by_type(type_name_node, "atom")
            if atom:
                type_name = node_text(atom, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                span = Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                sym_id = make_symbol_id("erlang", file_path, start_line, end_line, type_name, "type")
                symbols.append(Symbol(
                    id=sym_id,
                    name=type_name,
                    kind="type",
                    language="erlang",
                    path=file_path,
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

    # Flush any remaining pending function at end of file
    _flush_pending_func()

    return symbols, module_name


#: OTP's eight logger levels, as declared in ``kernel/include/logger.hrl``,
#: mapped to the ``logger:`` function each expands to (history: INV-zihor).
#:
#: EIGHT NAMES, NOT A ``?LOG_`` PREFIX. Projects define their own ``?LOG_*``
#: macros that are not logging calls -- rabbitmq has ``?LOG_DIR`` (a directory
#: string), ``?LOG_PREFIX`` and ``?LOG_EXCH_NAME`` -- so a prefix match would
#: mint logging sinks out of string literals.
#:
#: Widening this set is the unsafe direction. These eight are safe to match by
#: name because real projects do not redefine them, whereas user-defined
#: function-like macro names are redefined across files often enough that
#: matching them by name alone would be wrong. So a ninth entry needs evidence
#: that its name is likewise never redefined; anything broader means a real
#: preprocessor, not a name table.
OTP_LOGGER_LEVEL_MACROS: Final[dict[str, str]] = {
    "LOG_EMERGENCY": "emergency",
    "LOG_ALERT": "alert",
    "LOG_CRITICAL": "critical",
    "LOG_ERROR": "error",
    "LOG_WARNING": "warning",
    "LOG_NOTICE": "notice",
    "LOG_INFO": "info",
    "LOG_DEBUG": "debug",
}

#: A file only receives OTP's macros by including a header named
#: ``logger.hrl``. Gating on the INCLUDE rather than on the name is what makes
#: this sound instead of merely probable. The pattern accepts any ``-include``
#: or ``-include_lib`` path ending in ``logger.hrl``, not only the literal
#: ``include_lib("kernel/include/logger.hrl")``: a project can reach kernel's
#: header through its OWN same-named header (ejabberd does), one level of
#: indirection that a literal match misses.
_LOGGER_HRL_INCLUDE = re.compile(
    r'-include(?:_lib)?\(\s*"[^"]*logger\.hrl"\s*\)'
)


#: Children of an ``expr_args`` that are not arguments: its punctuation and a
#: comment written between two arguments (the grammar puts it there).
_NOT_ARGUMENTS = frozenset({"(", ")", ",", "comment"})


def _argument_nodes(args: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The arguments (or parameters) of an ``expr_args``, comments left out."""
    return [c for c in args.children if c.type not in _NOT_ARGUMENTS]


def _arity_of(node: "tree_sitter.Node") -> int:
    """Count the arguments of a function clause, a callback or a call.

    A ``function_clause``, a ``-callback``'s ``type_sig`` and a local
    ``call`` carry their arguments in an ``expr_args`` child, so one counter
    serves the declaration and the call site -- which is what lets a call be
    matched to a declaration by name AND arity, the way Erlang itself does.

    A comment between two arguments is a child of ``expr_args`` and is no
    argument. Counting it (it was, on the declaration side, before stable-id
    scheme v21) named ``f(A, % why\n B)`` ``f/3`` -- a name, so a stable-id
    input -- and coalesced it with a real ``f/3`` written after it.
    (history: WI-dirus part 7)
    """
    args = find_child_by_type(node, "expr_args")
    if args is None:  # pragma: no cover - defensive for malformed AST
        # The grammar gives every function_clause and local call an
        # expr_args, even ``f()``, so only a malformed tree reaches this.
        # Same guard as _extract_erlang_signature.
        return 0
    return len(_argument_nodes(args))


def _get_enclosing_function_erlang(
    node: "tree_sitter.Node",
    source: bytes,
    functions: dict[str, list[Symbol]],
) -> Symbol | None:
    """Find the function whose declaration encloses ``node``.

    The lookup key is ``name/arity``, the symbol's own name, read off the
    enclosing ``fun_decl``. Not the bare atom: every arity registers under
    that (``base_name``), so a call inside ``get_timeout/0`` would be anchored
    to whichever arity registered last -- a source attributed to a function
    that does not contain it (history: INV-mozas). Erlang
    rejects two same-name/arity functions in one module, and consecutive
    clauses coalesce into one symbol under that name, so a call in any clause
    finds the coalesced function. The key is NOT unique per file, though:
    ``-ifdef``/``-else`` defines the same name/arity once per branch, and
    tree-sitter parses unpreprocessed source, so both are symbols. Of the
    candidates, the one whose span contains the declaration is the answer;
    taking any other anchors one branch's calls to the other branch's
    definition, such as an ``-else`` stub.
    """
    current = node.parent
    while current is not None:
        if current.type == "fun_decl":
            clause = find_child_by_type(current, "function_clause")
            if clause:
                atom = find_child_by_type(clause, "atom")
                if atom:
                    full_name = f"{node_text(atom, source)}/{_arity_of(clause)}"
                    line = current.start_point[0] + 1
                    return next(
                        (s for s in functions.get(full_name, ())
                         if s.span is not None
                         and s.span.start_line <= line <= s.span.end_line),
                        None,
                    )
        current = current.parent
    return None


@dataclass
class _ErlangCalls:
    """One file's call sites: what the analyzer binds, what it reports (ADR-0064).

    Erlang names a function by name AND arity, and a local call ``f(A, B)``
    with two arguments is exactly ``f/2`` of: the module itself, an
    ``-import`` that lists ``f/2``, or an auto-imported BIF of ``erlang``
    (the reference manual's "Function Calls"). A remote call ``m:f(A)`` is
    exactly ``m:f/1``. So:

    * a local call the module defines (one ``f/N`` in the file): bound here,
      ``same_module``. ``?MODULE:f(..)`` and ``m:f(..)`` naming the file's own
      module: bound here, ``qualified``;
    * any other local call: a stub with the callee spelled ``f/N`` and no
      fact; the shared linker binds it through the file's table (an
      ``-import``, an included header) or leaves it open (a BIF, an undefined
      function). Two ``f/N`` in the file (``-ifdef`` / ``-else``
      alternatives, which tree-sitter parses unpreprocessed) are a tie the
      analyzer does not break: a stub;
    * a remote call to a module the tree declares: a stub with
      ``qualifier=m`` and the callee spelled ``f/N``, the module's file added
      to the table as a namespace when one file declares it, so that the
      linker's exact key ``(file, f/N)`` decides;
    * a remote call to a module the tree does not declare (``lists:map``):
      the synthetic external node ``erlang:<m>:0-0:<f>:function`` it always
      had, unchanged (the I/O catalogue matches on it);
    * ``M:f(..)`` / ``?SERVER:f(..)``, a module that is a value or another
      macro: a stub on a receiver (``call_construct="method"``), which no
      import or name binds.

    Not bound: the name of a function looked up among the whole tree
    (deleted, with the run-wide registry it read).
    """

    source: bytes
    run_id: str
    functions: dict[str, list[Symbol]]
    scope: ImportScope
    module_files: dict[str, list[str]]
    own_module: str
    #: Every module's ``-callback`` declarations, and every file's functions
    #: (callbacks left out) by ``(path, f/N)``: read only for the one shape
    #: the shared lookup cannot take (a module declaring a callback beside
    #: the function, ``edge``).
    callbacks: dict[str, list[Symbol]]
    functions_of: dict[tuple[str, str], list[Symbol]]

    def edge(self, node: "tree_sitter.Node", caller: Symbol) -> Optional[Edge]:
        """The edge (resolved, stub, or synthetic external) of the call ``node``."""
        line = node.start_point[0] + 1
        count = _arity_of(node)
        remote = find_child_by_type(node, "remote")
        if remote is None:
            atom = find_child_by_type(node, "atom")
            if atom is None:
                return None  # ``F(..)``, ``(fun g/1)(..)``: no name written
            name = f"{node_text(atom, self.source)}/{count}"
            return self._own(
                caller, name, line, call_construct="local", by=resolved_by.SAME_MODULE,
            ) or (
                self._stub(caller, name, line, count, call_construct="local")
            )
        func_atom = next((c for c in remote.children if c.type == "atom"), None)
        remote_module = find_child_by_type(remote, "remote_module")
        if func_atom is None or remote_module is None:
            return None  # ``m:F(..)``: the function is a value
        name = f"{node_text(func_atom, self.source)}/{count}"
        written = remote_module.children[0] if remote_module.children else None
        module = (
            node_text(written, self.source) if written is not None and written.type == "atom"
            else self.own_module if written is not None and written.type == "macro_call_expr"
            and node_text(written, self.source) == "?MODULE"
            else None
        )
        if module is None:
            return self._stub(caller, name, line, count, call_construct="method")
        if module == self.own_module:
            return self._own(
                caller, name, line, call_construct="remote", by=resolved_by.QUALIFIED,
            ) or (
                self._stub(caller, name, line, count, call_construct="remote", module=module)
            )
        if module in self.module_files:
            where = _file_of_module(module, self.module_files)
            if where is not None and any(
                c.name == name and c.path == where for c in self.callbacks.get(module, ())
            ):
                # The module's file declares ``-callback f/N`` beside the
                # function ``f/N``. The shared lookup of a function in a file
                # takes the body-less callback for a second candidate and
                # leaves the call open (reported); this route is left as the
                # analyzer had it, on the exact key.
                found = self.functions_of.get((where, name), [])
                if len(found) == 1:
                    return self._bind(
                        caller, found[0], line,
                        call_construct="remote", by=resolved_by.QUALIFIED,
                    )
            if where is not None:
                self.scope.add_namespace(where, module)
            return self._stub(caller, name, line, count, call_construct="remote", module=module)
        base_name = name.rpartition("/")[0]
        return Edge.create(
            src=caller.id,
            dst=f"erlang:{module}:0-0:{base_name}:function",
            edge_type="calls",
            line=line,
            origin=PASS_ID,
            origin_run_id=self.run_id,
            evidence_type="ast_call",
            # NOT "remote_external": whether the callee is in the tree is
            # already recoverable from ``dst`` (a synthetic external node id
            # vs an in-repo symbol id), and the construct is the same either
            # way: ``mod:func(args)``. (history: INV-tadup)
            meta={"call_construct": "remote"},
            # A synthetic external node, kept for I/O boundary matching
            # (``file:read_file``, ``gen_tcp:send``): no in-repository
            # target was chosen.
            resolved_by=None,
        )

    def _own(
        self, caller: Symbol, name: str, line: int, *, call_construct: str, by: str,
    ) -> Optional[Edge]:
        """The call bound to the caller's file's one function ``name`` (``f/N``),
        or None (none, or ``-ifdef`` alternatives: a tie)."""
        found = self.functions.get(name, [])
        return (
            self._bind(caller, found[0], line, call_construct=call_construct, by=by)
            if len(found) == 1 else None
        )

    def _bind(
        self, caller: Symbol, callee: Symbol, line: int, *, call_construct: str, by: str,
    ) -> Edge:
        """The call bound to ``callee``, marked ``by``."""
        return Edge.create(
            src=caller.id,
            dst=callee.id,
            edge_type="calls",
            line=line,
            origin=PASS_ID,
            origin_run_id=self.run_id,
            evidence_type="ast_call",
            resolution_score=1.0,
            meta={"call_construct": call_construct},
            resolved_by=by,
        )

    def _stub(
        self, caller: Symbol, name: str, line: int, count: int, call_construct: str,
        module: Optional[str] = None,
    ) -> Edge:
        """The call reported with what its site writes: ``f/N``, the module."""
        return make_unresolved_edge(
            "erlang", caller.id, name, line, PASS_ID, self.run_id,
            module_hint=module or "external", qualifier=module,
            call_construct=call_construct, argument_count=count,
        )


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    run_id: str,
    module_files: dict[str, list[str]],
    paths: set[str],
    module_symbols: dict[str, list[Symbol]],
    callbacks_by_module: dict[str, list[Symbol]],
    functions_of: dict[tuple[str, str], list[Symbol]],
) -> tuple[list[Edge], ImportScope]:
    """Extract call and import edges from a parsed Erlang file, and its table.

    Detects:
    - Function calls (call nodes with remote or local), see ``_ErlangCalls``
    - Behaviour implementation (-behaviour), see
      ``_extract_behaviour_callback_edges``
    - Import statements (-import)

    A ``-callback`` symbol is left out of every lookup here: it has no body,
    so it neither encloses a call nor answers one (WI-hidit).
    """
    edges: list[Edge] = []
    callables = [s for s in file_symbols if not _is_callback(s)]
    file_id = make_file_id("erlang", file_path)
    scope = _import_scope(tree.root_node, source, file_path, module_files, paths)

    # INV-zihor: whether THIS file can see OTP's ?LOG_* macros. Computed once
    # per file rather than per node -- the answer cannot vary within a file.
    logger_macros_visible = bool(_LOGGER_HRL_INCLUDE.search(source.decode(
        "utf-8", errors="replace")))

    # Every function of this file under its name/arity. A list, because
    # -ifdef/-else can define one name/arity twice (see the enclosing lookup).
    functions: dict[str, list[Symbol]] = {}
    for s in callables:
        if s.kind == "function":
            functions.setdefault(s.name, []).append(s)
    calls = _ErlangCalls(
        source=source, run_id=run_id, functions=functions, scope=scope,
        module_files=module_files,
        own_module=next((s.name for s in callables if s.kind == "module"), ""),
        callbacks=callbacks_by_module, functions_of=functions_of,
    )

    for node in iter_tree(tree.root_node):
        if node.type == "behaviour_attribute":
            # -behaviour(gen_server)
            atom = find_child_by_type(node, "atom")
            if atom:
                behaviour_name = node_text(atom, source)
                # Create import edge to behaviour module
                module_id = f"erlang:{behaviour_name}:0-0:module:module"
                edge = Edge.create(
                    src=file_id,
                    dst=module_id,
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="behaviour",
                )
                edges.append(edge)

        elif node.type == "import_attribute":
            # -import(module, [func/arity, ...])
            # First atom is module name
            atoms = [c for c in node.children if c.type == "atom"]
            if atoms:
                module_name = node_text(atoms[0], source)
                module_id = f"erlang:{module_name}:0-0:module:module"
                edge = Edge.create(
                    src=file_id,
                    dst=module_id,
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="import",
                )
                edges.append(edge)

        elif node.type == "macro_call_expr" and logger_macros_visible:
            # ?LOG_DEBUG("...", [Secret]) IS a logging call, but tree-sitter
            # parses source rather than preprocessed source, so without this
            # branch the site yields no edge and no catalogue row can match it.
            #
            # EXPANDED HERE, NOT IN THE CATALOGUE, because the catalogue can
            # only match a call the analyzer emitted; no row can stand in for
            # a missing edge. (history: INV-zihor)
            macro_var = find_child_by_type(node, "var")
            level = OTP_LOGGER_LEVEL_MACROS.get(
                node_text(macro_var, source) if macro_var else "",
            )
            caller = _get_enclosing_function_erlang(
                node, source, functions,
            )
            if level and caller:
                edges.append(Edge.create(
                    src=caller.id,
                    dst=f"erlang:logger:0-0:{level}:function",
                    edge_type="calls",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    # NOT ``ast_call``. tree-sitter expanded nothing; this edge
                    # is an inference from a macro name plus an include, and a
                    # consumer telling a seen call from an inferred one reads
                    # exactly this field.
                    #
                    # NO ``call_construct``. No call construct was parsed at the
                    # site, and "it came from a macro" is already stated by
                    # ``evidence_type`` above; a ``macro`` construct would
                    # restate the pathway on a second axis (history: WI-dapap).
                    evidence_type="macro_expansion",
                    # OTP's logger, never a declaration of the tree: no
                    # in-repository target was chosen.
                    resolved_by=None,
                ))

        elif node.type == "call":
            caller = _get_enclosing_function_erlang(node, source, functions)
            edge = calls.edge(node, caller) if caller is not None else None
            if edge is not None:
                edges.append(edge)

    # Behaviour edges: OTP callback rooting (-behaviour(gen_server) →
    # dispatches_to → init/1) and the type relationship (WI-hidit).
    callback_edges = _extract_behaviour_callback_edges(
        tree, source, callables, run_id, module_symbols, callbacks_by_module,
    )
    edges.extend(callback_edges)

    return edges, scope


def _extract_behaviour_callback_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_symbols: list[Symbol],
    run_id: str,
    module_symbols: dict[str, list[Symbol]],
    callbacks_by_module: dict[str, list[Symbol]],
) -> list[Edge]:
    """Extract the edges each ``-behaviour(X)`` implies, once per X.

    1. OTP CALLBACK ROOTING. For X in ``OTP_BEHAVIOUR_CALLBACKS``
       (gen_server, supervisor, ...), the OTP framework invokes specific
       callback functions (init, handle_call, ...), so the module
       ``dispatches_to`` each one it defines. Without these edges the
       callbacks are disconnected orphans in the graph.
    2. THE TYPE RELATIONSHIP (WI-hidit, the Erlang half of WI-vitas):
       ``implements`` from the module to X -- every in-repo module named X,
       else ``erlang:external:0-0:X:unresolved`` -- and ``dispatches_to``
       from each of X's ``-callback`` symbols to this module's function of
       the SAME ``name/arity``. Erlang names a function by name and arity,
       so the match is exact: ``area/1`` does not implement ``area/0``.

       OTP behaviours get the ``implements`` edge too, to their external
       target. ``-behaviour(gen_server)`` IS a type relationship to a library
       module, and stating it is what lets ``owner_ancestry`` read
       ``gen_server`` as the module's library ancestor -- the same edge
       Elixir emits for ``use GenServer``. The OTP table roots the callbacks
       because OTP's ``-callback`` declarations are not in the tree.

       Every in-repo module of that name, not one: Erlang module names are
       global, so a repository that defines X twice (a test double, a
       per-platform copy) has two candidate behaviours and the build picks
       one. A module naming itself is skipped, as in Elixir.

    A file with no ``-module`` (a ``.hrl``) has no module to attribute the
    directive to and emits nothing.
    """
    edges: list[Edge] = []

    # Find module symbol (source of callback edges)
    module_sym = None
    for s in file_symbols:
        if s.kind == "module":
            module_sym = s
            break

    if module_sym is None:
        return edges

    # Build lookups: base_name -> functions (the OTP table names callbacks
    # without arity) and name/arity -> functions (a -callback's own name).
    # A list each, because -ifdef/-else can define one name/arity twice.
    func_by_base_name: dict[str, list[Symbol]] = {}
    func_by_name: dict[str, list[Symbol]] = {}
    for s in file_symbols:
        if s.kind == "function" and s.meta:
            func_by_name.setdefault(s.name, []).append(s)
            base = s.meta.get("base_name")
            if base:
                func_by_base_name.setdefault(base, []).append(s)

    seen: set[str] = set()
    for node in iter_tree(tree.root_node):
        if node.type != "behaviour_attribute":
            continue

        atom = find_child_by_type(node, "atom")
        if not atom:  # pragma: no cover - behaviour_attribute always has atom
            continue

        behaviour_name = node_text(atom, source)
        if behaviour_name in seen:
            continue
        seen.add(behaviour_name)

        for callback_name in OTP_BEHAVIOUR_CALLBACKS.get(behaviour_name, []):
            for func_sym in func_by_base_name.get(callback_name, []):
                edges.append(Edge.create(
                    src=module_sym.id,
                    dst=func_sym.id,
                    edge_type="dispatches_to",
                    line=func_sym.span.start_line if func_sym.span else 0,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="behaviour_callback",
                    meta={"mechanism": "callback"},
                ))

        if behaviour_name == module_sym.name:
            continue
        line = node.start_point[0] + 1
        targets = module_symbols.get(behaviour_name, [])
        target_ids: list[Optional[str]] = [t.id for t in targets] or [None]
        for target_id in target_ids:
            edges.append(behaviour_implements_edge(
                src=module_sym.id, lang="erlang", behaviour=behaviour_name,
                target_id=target_id, line=line, origin=PASS_ID, run_id=run_id,
            ))
        for callback in callbacks_by_module.get(behaviour_name, []):
            for impl in func_by_name.get(callback.name, []):
                edges.append(callback_dispatch_edge(
                    callback_id=callback.id, impl_id=impl.id, line=line,
                    origin=PASS_ID, run_id=run_id,
                ))

    return edges


class ErlangAnalyzer(TreeSitterAnalyzer):
    """Erlang language analyzer using tree-sitter-language-pack.

    Pass 1 registers, per run, which files declare each module (an Erlang
    module is its file) and the paths analysed; Pass 2 binds each call the
    file decides itself and reports the rest with the file's table
    (``_ErlangCalls``, ``_import_scope``), handed over in
    ``AnalysisResult.import_scopes``.
    """

    lang = "erlang"
    file_patterns: ClassVar[list[str]] = ["*.erl", "*.hrl"]
    language_pack_name = "erlang"
    create_file_symbols = True
    #: Pass 1 only adds each file's module name, and Pass 2 of a file only
    #: adds its import table: both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    pass2_file_tables: ClassVar[tuple[str, ...]] = ("_import_scopes",)

    _file_module_names: dict[str, str]  # rel_path -> module_name
    # WI-hidit: behaviour resolution. Filled by ``register_symbol`` (run over
    # every file before Pass 2), read by Pass 2's behaviour edges.
    _module_symbols: dict[str, list[Symbol]]  # module_name -> module symbols
    _callbacks_by_module: dict[str, list[Symbol]]  # module_name -> callbacks
    _module_files: dict[str, list[str]]  # module_name -> files declaring it
    _paths: set[str]  # every file analysed, as ``Symbol.path``
    _functions_of: dict[tuple[str, str], list[Symbol]]  # (path, f/N) -> functions
    _import_scopes: dict[str, ImportScope]  # rel_path -> the file's table

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._file_module_names = {}
        self._module_symbols = {}
        self._callbacks_by_module = {}
        self._module_files = {}
        self._paths = set()
        self._functions_of = {}
        self._import_scopes = {}

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract modules, functions, records, macros, types from an Erlang file."""
        analysis = FileAnalysis()

        file_symbols, module_name = _extract_symbols_from_file(
            tree, source, rel_path, run.execution_id,
            shapes=analysis.shape_from_for_symbol,
        )
        analysis.symbols.extend(file_symbols)

        # Store module name for this file (used in register_symbol)
        if module_name:
            self._file_module_names[rel_path] = module_name

        # A -callback is not callable, so it is not a name a call resolves to.
        for sym in file_symbols:
            if not _is_callback(sym):
                analysis.symbol_by_name[sym.name] = sym

        return analysis

    def fresh_pass1_state(self) -> dict[str, str]:
        """An empty module-name table, put on ``self`` for a forked worker."""
        self._file_module_names = {}
        return self._file_module_names

    def merge_pass1_state(self, state: dict[str, str]) -> None:
        """Add a worker's module names to the run's, in file order."""
        self._file_module_names.update(state)

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict[str, Symbol],
    ) -> None:
        """Index what Pass 2 asks of the run: modules, their files, callbacks.

        No name table: a call is bound on the file's own functions or through
        its table, never by a name looked up among the run's declarations.

        A ``-callback`` (WI-hidit) is filed under its module in
        ``_callbacks_by_module``. Modules are indexed by name for
        ``-behaviour`` resolution and, by file, for the module a remote call
        or an ``-import`` names.
        """
        self._paths.add(symbol.path)
        module_name = self._file_module_names.get(symbol.path, "")
        if _is_callback(symbol):
            if module_name:
                self._callbacks_by_module.setdefault(module_name, []).append(symbol)
            return
        if symbol.kind == "module":
            self._module_symbols.setdefault(symbol.name, []).append(symbol)
            files = self._module_files.setdefault(symbol.name, [])
            if symbol.path not in files:
                files.append(symbol.path)
        elif symbol.kind == "function":
            self._functions_of.setdefault((symbol.path, symbol.name), []).append(symbol)

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from an Erlang file; keep its table."""
        # The full list, not the name-keyed dict: -ifdef/-else defines one
        # name/arity twice and the dict keeps only the last (INV-mozas).
        file_symbols = self.file_symbols(local_symbols)
        edges, scope = _extract_edges_from_file(
            tree, source, rel_path, file_symbols, run.execution_id,
            self._module_files, self._paths, self._module_symbols,
            self._callbacks_by_module, self._functions_of,
        )
        self._import_scopes[rel_path] = scope
        return edges

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Reset per-run state, delegate to base class, hand over the tables."""
        self._reset()
        result = super().analyze(repo_root, max_files)
        result.import_scopes = self._import_scopes
        self._import_scopes = {}
        return result


_analyzer = ErlangAnalyzer()


def is_erlang_tree_sitter_available() -> bool:
    """Check if tree-sitter with Erlang grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("erlang")
def analyze_erlang(repo_root: Path) -> AnalysisResult:
    """Analyze Erlang files in a repository."""
    return _analyzer.analyze(repo_root)
