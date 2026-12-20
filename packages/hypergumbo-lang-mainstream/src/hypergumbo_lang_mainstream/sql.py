# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQL schema analysis pass using tree-sitter-sql.

This analyzer uses tree-sitter to parse SQL files and extract:
- Table definitions (CREATE TABLE)
- View definitions (CREATE VIEW)
- Function definitions (CREATE FUNCTION)
- Procedure definitions (CREATE PROCEDURE): not extracted, because the
  pinned tree-sitter-sql 0.3.x has no ``create_procedure`` node (the
  statement parses as ERROR), so that branch never fires
- Trigger definitions (CREATE TRIGGER)
- Index definitions (CREATE INDEX)
- Foreign key reference relationships
- Calls to the repository's own functions (``calls``): a trigger's
  ``EXECUTE FUNCTION|PROCEDURE``, and a function used in a view, an index
  expression, a column default or check, another function's body, or a
  statement at file level

If tree-sitter with SQL support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract tables, views, functions, triggers, indexes (fingerprints stamped later by the central post-pass, not here)
2. Pass 2: Extract foreign key reference edges using NameResolver, and the
   call edges (below)

Calls (ADR-0064)
----------------
Every ``.sql`` file of a repository is applied to one database, whose
schemas hold the functions; an unqualified name is looked up through the
search path and a qualified ``app.f`` in schema ``app``, with no import
(PostgreSQL manual, chapter "Data Definition", section "Schemas" and its
subsection "The Schema Search Path"; cited by title, as the section numbers
differ between releases). Unquoted names fold to lower case and a quoted
name keeps its case ("Identifiers and Key Words": ``FOO``, ``foo`` and ``"foo"`` are one
name, ``"Foo"`` and ``"FOO"`` two others), so every declaration, call and
foreign key is keyed by ``_sql_key``. So the database is ONE
namespace for a name: the name (``app.f`` or ``f``) is looked up
among the repository's functions (``admit``: functions only, not a table of
the name, and only those whose parameters take the number of arguments the
call writes: "Function Type Resolution" step 1 considers "the functions with
the matching name and argument count" (``_sql_call_bounds``: an OUT
parameter is not counted, one with a DEFAULT may be omitted, a VARIADIC one
takes any number; a trigger passes none), through the base class's
``NameResolver``. One declaration is bound (``same_module``; ``qualified``
for a schema-qualified call). Several are a tie: overloads of one argument
count, which the argument types tell apart (later steps of that procedure,
not read here), or one function redefined across migrations
(``CREATE OR REPLACE``), which the order of application settles; the one in
the caller's own file is bound (``same_file``), else the call is unresolved
(``make_unresolved_edge``, the schema as ``qualifier``). A name declared
only under another schema (``f()`` against ``app.f``; ``app.g()`` against
``g``), or only with other argument counts, is unresolved. A name no file
declares is a builtin (``count``, ``lower``) or an extension's, and makes
no edge; a repository function named like a builtin is bound like any other.
``pg_catalog``, which holds the built-in functions, "is implicitly searched
before searching the path's schemas" unless the path names it ("Schemas",
subsection "The System Catalog Schema"): this is NOT modelled, so a call a
built-in of the same name and argument count would take can be bound to the
repository's function.

A call is an ``invocation`` node the grammar builds; the caller is the
``CREATE`` statement holding it (function, view, index, table, trigger),
else the file's node. A dollar-quoted body is parsed as SQL: a
``LANGUAGE sql`` body is read whole, a plpgsql body where its statements are
SQL (``SELECT .. INTO``, ``INSERT``, ``RETURN f()``); plpgsql's own
statements (``v := f()``, ``IF f() THEN``, ``PERFORM f()``) are ERROR nodes
and their calls are not read, nor is a body in single quotes. Known limits:
``CREATE PROCEDURE`` / ``CALL`` do not parse (WI-furid), and a file the
grammar reads as one ERROR node yields no calls.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the SQL-specific extraction
logic.

A CREATE FUNCTION records its arguments in ``meta["parameters"]``
(``_sql_parameters``) and its stable_id hashes them
(``overload_arity.node_declared_arity_stable_id``, WI-tusad), so the
overloads ``run(integer)`` / ``run(integer, integer)`` do not tie.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- tree-sitter-sql is a required dependency of hypergumbo-lang-mainstream;
  the empty-result path above is the base class's defensive fallback
- Uses tree-sitter-sql package for grammar
- Two-pass allows cross-file reference resolution
- SQL-specific: tables, views, functions, triggers are first-class symbols
"""
from __future__ import annotations

import functools
import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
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
    refused_tie,
    tie_candidates,
)
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.symbol_resolution import MATCH_EXACT
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, ArityBounds, node_declared_arity_stable_id, parameter_entry,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("sql")


def find_sql_files(repo_root: Path) -> Iterator[Path]:
    """Yield all SQL files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _find_children_by_type(node: "tree_sitter.Node", type_name: str) -> list["tree_sitter.Node"]:  # pragma: no cover
    """Find all children of given type."""
    return [child for child in node.children if child.type == type_name]  # pragma: no cover


def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


#: One part of a dotted name: a quoted identifier (``""`` is a quote inside
#: it), or an unquoted run.
_NAME_PART = re.compile(r'"((?:[^"]|"")*)"|([^".]+)')


def _sql_key(written: str) -> str:
    """A name as PostgreSQL compares it: each dotted part folded to lower case
    unless it is quoted, a quoted part kept exactly, its quotes off
    (PostgreSQL manual, "Identifiers and Key Words": ``FOO``, ``foo`` and
    ``"foo"`` are one name, ``"Foo"`` and ``"FOO"`` two others). Every
    declaration is registered, and every call and foreign key looked up,
    under this key. A dot inside a quoted part is not told from a schema
    separator.
    """
    return ".".join(
        m.group(2).strip().lower() if m.group(1) is None else m.group(1).replace('""', '"')
        for m in _NAME_PART.finditer(written.strip())
        if m.group(1) is not None or m.group(2).strip()
    )


def _extract_table_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract table name from a CREATE TABLE node."""
    obj_ref = find_child_by_type(node, "object_reference")
    if obj_ref:
        return node_text(obj_ref, source)
    ident = find_child_by_type(node, "identifier")  # pragma: no cover
    if ident:  # pragma: no cover
        return node_text(ident, source)  # pragma: no cover
    return None  # pragma: no cover


def _extract_view_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract view name from a CREATE VIEW node."""
    obj_ref = find_child_by_type(node, "object_reference")
    if obj_ref:
        return node_text(obj_ref, source)
    return None  # pragma: no cover


def _extract_function_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function name from a CREATE FUNCTION node."""
    obj_ref = find_child_by_type(node, "object_reference")
    if obj_ref:
        return node_text(obj_ref, source)
    return None  # pragma: no cover


#: Argument-mode keywords: not part of the argument's type.
_SQL_ARG_MODES = frozenset({"keyword_in", "keyword_out", "keyword_inout", "keyword_variadic"})


def _sql_parameters(node: "tree_sitter.Node", source: bytes) -> list[dict[str, Any]]:
    """``meta["parameters"]`` of a CREATE FUNCTION / PROCEDURE (WI-tusad).

    Each ``function_argument`` is ``[mode] [name] type [DEFAULT expr | = expr]``.
    The type is the text between the name and the default (``integer``,
    ``int[]``); an argument with a single word and no other type node is an
    UNNAMED argument of that type (``run(mytype)``). ``VARIADIC`` is
    variadic; ``DEFAULT`` / ``=`` is defaulted. Overloads in PostgreSQL are
    told apart by these types, so they are the identity input.
    """
    entries: list[dict[str, Any]] = []
    args = find_child_by_type(node, "function_arguments")
    for arg in args.children if args is not None else ():
        if arg.type != "function_argument":
            continue
        variadic = any(c.type == "keyword_variadic" for c in arg.children)
        default = False
        parts: list["tree_sitter.Node"] = []
        for child in arg.children:
            if child.type in ("keyword_default", "="):
                default = True
                break
            if child.type not in _SQL_ARG_MODES:
                parts.append(child)
        name = ""
        if len(parts) > 1 and parts[0].type == "identifier":
            name = node_text(parts[0], source)
            parts = parts[1:]
        type_text = " ".join(
            " ".join(node_text(p, source).split()) for p in parts
        ).lower() or None
        entries.append(parameter_entry(name, type_text, default=default, variadic=variadic))
    return entries


def _extract_sql_signature(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function signature from a CREATE FUNCTION node.

    Returns signature in format: (param_name TYPE, ...) RETURNS return_type
    SQL functions have typed parameters.
    """
    params: list[str] = []
    return_type: Optional[str] = None

    func_args = find_child_by_type(node, "function_arguments")
    if func_args:
        for child in func_args.children:
            if child.type == "function_argument":
                param_text = node_text(child, source).strip()
                params.append(param_text)

    found_returns = False
    for child in node.children:
        if child.type == "keyword_returns":
            found_returns = True
        elif found_returns and child.type not in ("keyword_returns",):
            if child.type in ("decimal", "int", "varchar", "text", "boolean",
                              "float", "double", "bigint", "smallint", "real",
                              "numeric", "char", "timestamp", "date", "time",
                              "identifier", "type_identifier"):
                return_type = node_text(child, source)
                break
            if child.type not in ("function_body", "function_language"):
                return_type = node_text(child, source)
                break

    params_str = ", ".join(params) if params else ""
    signature = f"({params_str})"
    if return_type:
        signature += f" RETURNS {return_type}"

    return signature


def _extract_trigger_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract trigger name from a CREATE TRIGGER node."""
    for child in node.children:
        if child.type == "object_reference":
            return node_text(child, source)
    return None  # pragma: no cover


def _extract_index_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract index name from a CREATE INDEX node."""
    ident = find_child_by_type(node, "identifier")
    if ident:
        return node_text(ident, source)
    obj_ref = find_child_by_type(node, "object_reference")  # pragma: no cover
    if obj_ref:  # pragma: no cover
        return node_text(obj_ref, source)  # pragma: no cover
    return None  # pragma: no cover


def _extract_procedure_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract procedure name from a CREATE PROCEDURE node (dialect-specific)."""
    obj_ref = find_child_by_type(node, "object_reference")  # pragma: no cover
    if obj_ref:  # pragma: no cover
        return node_text(obj_ref, source)  # pragma: no cover
    ident = find_child_by_type(node, "identifier")  # pragma: no cover
    if ident:  # pragma: no cover
        return node_text(ident, source)  # pragma: no cover
    return None  # pragma: no cover


def _find_references_in_columns(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Find REFERENCES clauses in column definitions."""
    references: list[str] = []

    for n in iter_tree(node):
        if n.type == "column_definition":
            has_references = False
            for child in n.children:
                if child.type == "keyword_references":
                    has_references = True
                elif has_references and child.type == "object_reference":
                    ref_text = node_text(child, source)
                    if ref_text and ref_text not in references:
                        references.append(ref_text)
                    has_references = False

        if n.type == "object_reference" and n.parent:  # pragma: no cover
            parent_text = node_text(n.parent, source).upper()  # pragma: no cover
            if "REFERENCES" in parent_text:  # pragma: no cover
                ref_name = node_text(n, source)  # pragma: no cover
                if ref_name and ref_name not in references:  # pragma: no cover
                    references.append(ref_name)  # pragma: no cover

    return references


def _extract_sql_symbols(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    analysis: FileAnalysis,
    symbol_registry: dict[str, Symbol],
) -> None:
    """Extract symbols from SQL AST tree (pass 1).

    Each symbol goes through ``analysis.add_symbol`` with its node (base-class
    shape_id auto-wiring, spec §6 shape_id): two same-name tables on one line
    get two ids, the later with its ``@<column>`` (ADR-0036 Ruling 1).
    """
    # File-identity anchor for this file's symbols (WI-bokab). ``rel_path``
    # is the repo-relative path threaded down from ``extract_symbols_from_file``.
    # Folded into compute_stable_id's containing slot so same-(kind, name)
    # symbols in different files hash distinctly. Computed once and reused.
    file_stable_id = _analyzer._file_anchor(rel_path)
    for node in iter_tree(root_node):
        if node.type == "create_table":
            name = _extract_table_name(node, source)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("sql", rel_path, start_line, end_line, name, "table")
                sym = Symbol(
                    id=symbol_id,
                    stable_id=_analyzer.compute_stable_id(node, kind="table", name=name, file_stable_id=file_stable_id),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="table",
                    name=name,
                    path=rel_path,
                    language="sql",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                analysis.add_symbol(sym, node)
                symbol_registry[_sql_key(name)] = sym

        elif node.type == "create_view":
            name = _extract_view_name(node, source)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("sql", rel_path, start_line, end_line, name, "view")
                sym = Symbol(
                    id=symbol_id,
                    stable_id=_analyzer.compute_stable_id(node, kind="view", name=name, file_stable_id=file_stable_id),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="view",
                    name=name,
                    path=rel_path,
                    language="sql",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                analysis.add_symbol(sym, node)
                symbol_registry[_sql_key(name)] = sym

        elif node.type == "create_function":
            name = _extract_function_name(node, source)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("sql", rel_path, start_line, end_line, name, "function")
                fn_meta = {PARAMETERS_KEY: _sql_parameters(node, source)}
                sym = Symbol(
                    id=symbol_id,
                    # Arity (with types) from meta["parameters"], so the
                    # overloads run(int) / run(int, int) do not tie (WI-tusad).
                    stable_id=node_declared_arity_stable_id(
                        _analyzer, node, kind="function", name=name, meta=fn_meta,
                        file_stable_id=file_stable_id,
                    ),
                    meta=fn_meta,
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="function",
                    name=name,
                    path=rel_path,
                    language="sql",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    signature=_extract_sql_signature(node, source),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "sql"),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(sym, node)
                symbol_registry[_sql_key(name)] = sym

        elif node.type == "create_procedure":  # pragma: no cover
            name = _extract_procedure_name(node, source)  # pragma: no cover
            if name:  # pragma: no cover
                start_line = node.start_point[0] + 1  # pragma: no cover
                end_line = node.end_point[0] + 1  # pragma: no cover
                symbol_id = make_symbol_id("sql", rel_path, start_line, end_line, name, "procedure")  # pragma: no cover
                sym = Symbol(  # pragma: no cover
                    id=symbol_id,  # pragma: no cover
                    stable_id=_analyzer.compute_stable_id(node, kind="procedure", name=name, file_stable_id=file_stable_id),  # pragma: no cover
                    shape_id=None,  # pragma: no cover
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="procedure",  # pragma: no cover
                    name=name,  # pragma: no cover
                    path=rel_path,  # pragma: no cover
                    language="sql",  # pragma: no cover
                    span=Span(  # pragma: no cover
                        start_line=start_line,  # pragma: no cover
                        end_line=end_line,  # pragma: no cover
                        start_col=node.start_point[1],  # pragma: no cover
                        end_col=node.end_point[1],  # pragma: no cover
                    ),  # pragma: no cover
                    origin=PASS_ID,  # pragma: no cover
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "sql"),  # pragma: no cover
                    line_span=end_line - start_line + 1,  # pragma: no cover
                )  # pragma: no cover
                analysis.add_symbol(sym, node)  # pragma: no cover
                symbol_registry[_sql_key(name)] = sym  # pragma: no cover

        elif node.type == "create_trigger":
            name = _extract_trigger_name(node, source)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("sql", rel_path, start_line, end_line, name, "trigger")
                sym = Symbol(
                    id=symbol_id,
                    stable_id=_analyzer.compute_stable_id(node, kind="trigger", name=name, file_stable_id=file_stable_id),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="trigger",
                    name=name,
                    path=rel_path,
                    language="sql",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                analysis.add_symbol(sym, node)
                symbol_registry[_sql_key(name)] = sym

        elif node.type == "create_index":
            name = _extract_index_name(node, source)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("sql", rel_path, start_line, end_line, name, "index")
                sym = Symbol(
                    id=symbol_id,
                    stable_id=_analyzer.compute_stable_id(node, kind="index", name=name, file_stable_id=file_stable_id),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="index",
                    name=name,
                    path=rel_path,
                    language="sql",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                analysis.add_symbol(sym, node)
                symbol_registry[_sql_key(name)] = sym


def _extract_sql_edges(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    symbols: list[Symbol],
    edges: list[Edge],
    resolver: "NameResolver",
    *,
    run_id: str,
) -> None:
    """Extract edges from SQL AST tree (pass 2)."""
    _caller_path = rel_path
    for node in iter_tree(root_node):
        if node.type == "create_table":
            name = _extract_table_name(node, source)
            if name:
                table_sym = None
                for sym in symbols:
                    if sym.name == name and sym.kind == "table" and sym.path == rel_path:
                        table_sym = sym
                        break

                if table_sym:
                    start_line = node.start_point[0] + 1
                    col_defs = find_child_by_type(node, "column_definitions")
                    if col_defs:
                        refs = _find_references_in_columns(col_defs, source)
                        for ref_table in refs:
                            lookup_result = resolver.lookup(_sql_key(ref_table), caller_path=_caller_path)
                            if lookup_result.found and lookup_result.symbol:
                                dst_id = lookup_result.symbol.id
                                edge = Edge.create(
                                    src=table_sym.id,
                                    dst=dst_id,
                                    edge_type="references",
                                    line=start_line,
                                    resolution_score=lookup_result.confidence,
                                    origin=PASS_ID,
                                    evidence_type="sql_foreign_key",
                                    origin_run_id=run_id,
                                )
                                edges.append(edge)


#: Statements whose symbol is the caller of the calls inside them.
_CALLER_STATEMENTS: dict[str, str] = {
    "create_function": "function", "create_view": "view", "create_index": "index",
    "create_table": "table", "create_trigger": "trigger",
}


def _admits(
    symbol: Symbol, argc: int, call_bounds: dict[tuple[str, int, int], ArityBounds],
) -> bool:
    """Can a call passing ``argc`` arguments reach ``symbol``? True when its
    bounds are not known (no CREATE FUNCTION node was read for it)."""
    span = symbol.span
    bounds = None if span is None else call_bounds.get((symbol.path, span.start_line, span.start_col))
    return bounds is None or bounds.admits(argc)


def _callable_with(
    symbol: Symbol, *, argc: int, call_bounds: dict[tuple[str, int, int], ArityBounds],
) -> bool:
    """What a call passing ``argc`` arguments can reach: a function that takes them."""
    return _is_function(symbol) and _admits(symbol, argc, call_bounds)


def _is_function(symbol: Symbol) -> bool:
    """What a call can reach: a declared function, not a table or view of the name."""
    return symbol.kind == "function"


def _trigger_function(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The ``object_reference`` a trigger's ``EXECUTE FUNCTION|PROCEDURE name()`` names.

    A ``create_trigger`` without one does not parse (the statement is an
    ERROR node), so None is the grammar's to give, not a shape seen here.
    """
    children = node.children
    execute = next((i for i, c in enumerate(children) if c.type == "keyword_execute"), len(children))
    return next((c for c in children[execute:] if c.type == "object_reference"), None)


def _sql_call_bounds(node: "tree_sitter.Node") -> ArityBounds:
    """How many arguments a call of a CREATE FUNCTION passes.

    An OUT parameter is not part of the calling signature (PostgreSQL manual,
    "SQL Functions with Output Parameters"); a parameter with a DEFAULT (or
    ``=``) may be omitted ("Function Type Resolution", step 1's substep on
    defaults); a VARIADIC one takes any number from zero up (the manual's
    "one or more occurrences" unless it has a default: zero is admitted here,
    one wider than the language).
    """
    required = total = 0
    unbounded = False
    args = find_child_by_type(node, "function_arguments")
    for arg in args.children if args is not None else ():
        if arg.type != "function_argument":
            continue
        kinds = {c.type for c in arg.children}
        if "keyword_out" in kinds:
            continue
        if "keyword_variadic" in kinds:
            unbounded = True
            continue
        total += 1
        if not kinds & {"keyword_default", "="}:
            required += 1
    return ArityBounds(required=required, maximum=None if unbounded else total)


def _argument_count(invocation: "tree_sitter.Node") -> int:
    """How many arguments an ``invocation`` writes: its top-level commas plus
    one, or zero for ``f()``."""
    inner = [c for c in invocation.children if c.type not in ("object_reference", "(", ")")]
    return sum(1 for c in inner if c.type == ",") + 1 if inner else 0


def _call_sites(
    root: "tree_sitter.Node",
) -> Iterator[tuple["tree_sitter.Node", Optional["tree_sitter.Node"], int]]:
    """``(callee object_reference, caller statement or None, argument count)``.

    A call is an ``invocation`` node the grammar builds, wherever it sits (a
    view's query, an index expression, a column default or check, a
    function body), or the function a ``CREATE TRIGGER`` executes. The
    caller is the ``CREATE`` statement that holds it, else None (a statement
    at file level: ``SELECT f();``). A trigger's function passes no
    argument: it is "declared as taking no arguments", the ones written
    reaching it as TG_ARGV (manual, CREATE TRIGGER, ``function_name``).
    """
    stack: list[tuple["tree_sitter.Node", Optional["tree_sitter.Node"]]] = [(root, None)]
    while stack:
        node, owner = stack.pop()
        if node.type in _CALLER_STATEMENTS:
            owner = node
        if node.type == "invocation":
            callee = find_child_by_type(node, "object_reference")
            if callee is not None:
                yield callee, owner, _argument_count(node)
        elif node.type == "create_trigger":
            target = _trigger_function(node)
            if target is not None:
                yield target, owner, 0
        stack.extend((child, owner) for child in reversed(node.children))


def _extract_sql_calls(
    root: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    file_symbols: list[Symbol],
    resolver: "NameResolver",
    call_bounds: dict[tuple[str, int, int], ArityBounds],
    *,
    run_id: str,
) -> list[Edge]:
    """A ``calls`` edge per call of a function the repository declares (module docstring)."""
    declared = {
        (s.span.start_line - 1, s.span.start_col, s.kind): s
        for s in file_symbols if s.span is not None
    }
    file_id = make_file_id("sql", rel_path)
    edges: list[Edge] = []
    for callee, owner, argc in _call_sites(root):
        caller = None if owner is None else declared.get(
            (*owner.start_point, _CALLER_STATEMENTS[owner.type]),
        )
        src = caller.id if caller is not None else file_id
        key = _sql_key(node_text(callee, source))
        qualifier, _, short = key.rpartition(".")
        line = callee.start_point[0] + 1
        found = resolver.lookup(
            key, allow_suffix=False, caller_path=rel_path,
            admit=functools.partial(_callable_with, argc=argc, call_bounds=call_bounds),
        )
        if found.symbol is not None:
            mark = found.resolved_by
            if found.match_type == MATCH_EXACT:
                mark = resolved_by.QUALIFIED if qualifier else resolved_by.SAME_MODULE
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
            continue
        if not refused_tie(found):
            # No declaration of the name as written. Under another schema
            # (``app.f`` for ``f()``, ``g`` for ``app.g()``) it is a function
            # of the repository the search path may or may not reach: an
            # unresolved call. Nowhere: a builtin or an extension's.
            elsewhere = resolver.lookup(
                short, allow_suffix=True, caller_path=rel_path, admit=_is_function,
            )
            if elsewhere.symbol is None and not elsewhere.candidates:
                continue
        edges.append(make_unresolved_edge(
            "sql", src, short, line, PASS_ID, run_id,
            module_hint=qualifier or "external", qualifier=qualifier or None,
            candidates=tie_candidates(found),
        ))
    return edges


class SqlAnalyzer(TreeSitterAnalyzer):
    """SQL language analyzer using tree-sitter-sql."""

    lang = "sql"
    file_patterns: ClassVar[list[str]] = ["*.sql"]
    grammar_module = "tree_sitter_sql"

    def __init__(self) -> None:
        super().__init__()
        #: Each CREATE FUNCTION's call arity, by (path, start line, start
        #: column), filled in pass 1 for pass 2 (``_sql_call_bounds``).
        self._call_bounds: dict[tuple[str, int, int], ArityBounds] = {}

    #: Pass 1 only adds to the arity table, and Pass 2 reads it and keeps
    #: nothing: both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads the arity table from ``self`` and writes nothing. Pass 2
    #: may run in forked workers.
    declares_pass2_facts: ClassVar[bool] = True

    def fresh_pass1_state(self) -> "dict[tuple[str, int, int], ArityBounds]":
        """An empty arity table, put on ``self`` for a forked worker."""
        self._call_bounds = {}
        return self._call_bounds

    def merge_pass1_state(self, state: "dict[tuple[str, int, int], ArityBounds]") -> None:
        """Add a worker's arities to the run's table."""
        self._call_bounds.update(state)


    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base class's two passes, with this run's arity table."""
        self._call_bounds = {}
        return super().analyze(repo_root, max_files)

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract SQL symbols (tables, views, functions, triggers, indexes)."""
        analysis = FileAnalysis()
        symbol_registry: dict[str, Symbol] = {}
        _extract_sql_symbols(
            tree.root_node, source, rel_path,
            analysis, symbol_registry,
        )
        analysis.symbol_by_name.update(symbol_registry)
        for sym in analysis.symbols:
            if sym.kind == "function" and sym.span is not None:
                self._call_bounds[(rel_path, sym.span.start_line, sym.span.start_col)] = (
                    _sql_call_bounds(analysis.node_for_symbol[sym.id])
                )
        return analysis

    def register_symbol(
        self, symbol: Symbol, global_symbols: dict,
    ) -> None:
        """Register symbol under its name as PostgreSQL compares it (``_sql_key``)."""
        global_symbols[_sql_key(symbol.name)] = symbol

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract foreign key reference edges and call edges from SQL."""
        file_symbols = [s for s in local_symbols.values() if s.path == rel_path]
        edges: list[Edge] = []
        _extract_sql_edges(
            tree.root_node, source, rel_path,
            file_symbols, edges, resolver,

            run_id=run.execution_id,
        )
        edges.extend(_extract_sql_calls(
            tree.root_node, source, rel_path, self.file_symbols(local_symbols), resolver,
            self._call_bounds, run_id=run.execution_id,
        ))
        return edges


_analyzer = SqlAnalyzer()


def is_sql_tree_sitter_available() -> bool:
    """Check if tree-sitter with SQL grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("sql")
def analyze_sql_files(repo_root: Path) -> AnalysisResult:
    """Analyze SQL files in a repository."""
    return _analyzer.analyze(repo_root)
