# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A C++ call the argument count leaves among overloads binds none of them.

``Util::Convert(x)``, where ``Util`` declares ``Convert(const Wide&)`` and
``Convert(const Narrow&)``, takes one argument either way. The linker does
not judge C++ argument types, and it kept the overload its index listed
last, so every such call went to one overload whatever ``x`` was. Now
overloads the count leaves several of are a tie in C++, as they are in the
languages whose argument types it judges: the call stays unresolved and the
overloads are its candidates. A count that leaves one binds it, and two
symbols with one parameter list (a declaration and its definition, or one
per ``#if`` branch) are one callable, not a tie.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import _a_tie, link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext


def _param(type_: str, declarator: str = "") -> dict[str, object]:
    out: dict[str, object] = {"name": "a", "type": type_, "default": False}
    if declarator:
        out["declarator"] = declarator
    return out


def _sym(
    path: str, line: int, name: str, kind: str, params: list[dict[str, object]] | None = None,
    language: str = "cpp", end: int | None = None,
) -> Symbol:
    short = name.replace("::", "..")
    return Symbol(
        id=f"{language}:/r/{path}:{line}-{end or line + 1}:{short}:{kind}", name=name,
        qualified_name=name, kind=kind, language=language, path=f"/r/{path}",
        span=Span(start_line=line, end_line=end or line + 1, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
        meta={"parameters": params} if params is not None else None,
    )


_UTIL = _sym("u.h", 3, "Util", "class", end=12)
_WIDE = _sym("u.h", 5, "Util::Convert", "method", [_param("const Wide", "&")])
_NARROW = _sym("u.h", 6, "Util::Convert", "method", [_param("const Narrow", "&")])
_PAIR = _sym("u.h", 7, "Util::Convert", "method", [_param("int"), _param("int")])
_CALLER_CLASS = _sym("a.cpp", 3, "Caller", "class", end=6)
_RUN = _sym("a.cpp", 7, "Caller::Run", "method", [])
_OTHER = _sym("u.cpp", 20, "Util::Other", "method", [])


def _call(caller: Symbol, count: int, *, qualifier: str | None = "Util",
          enclosing: str | None = None, language: str = "cpp") -> Edge:
    return make_unresolved_edge(
        lang=language, src_id=caller.id, callee_name="Convert", line=caller.span.start_line + 1,
        pass_id="test-pass", run_id="test-run", module_hint="u.h",
        qualifier=qualifier, enclosing_class=enclosing, argument_count=count,
    )


def _bound(symbols: list[Symbol], stub: Edge) -> list[str]:
    scopes = {s.path: ImportScope(module_kind="namespace") for s in symbols}
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub], import_scopes=scopes)
    return [e.dst for e in link_inherited_calls(ctx).edges if e.edge_type == "calls"]


def test_a_qualified_call_among_overloads_binds_none() -> None:
    symbols = [_UTIL, _WIDE, _NARROW, _CALLER_CLASS, _RUN]
    assert _bound(symbols, _call(_RUN, 1)) == []


def test_a_bare_call_in_the_class_among_overloads_binds_none() -> None:
    symbols = [_UTIL, _WIDE, _NARROW, _OTHER]
    assert _bound(symbols, _call(_OTHER, 1, qualifier=None, enclosing="Util")) == []


def test_the_count_that_leaves_one_binds_it() -> None:
    """Control: arity settles ``Convert(1, 2)`` on the two-parameter one."""
    symbols = [_UTIL, _WIDE, _NARROW, _PAIR, _CALLER_CLASS, _RUN]
    assert _bound(symbols, _call(_RUN, 2)) == [_PAIR.id]


def test_one_parameter_list_twice_is_one_callable() -> None:
    """Control: an inline declaration and an out-of-line definition, or one
    per ``#if`` branch, have the same parameters and are no tie."""
    twin = _sym("u.cpp", 30, "Util::Convert", "method", [_param("const  Wide", "&")])
    symbols = [_UTIL, _WIDE, twin, _CALLER_CLASS, _RUN]
    assert _bound(symbols, _call(_RUN, 1)) in ([_WIDE.id], [twin.id])


def test_a_single_method_binds() -> None:
    """Control: no overload, the call binds as before."""
    symbols = [_UTIL, _WIDE, _CALLER_CLASS, _RUN]
    assert _bound(symbols, _call(_RUN, 1)) == [_WIDE.id]


def test_a_pointer_and_a_reference_are_two_overloads() -> None:
    by_pointer = _sym("u.h", 8, "Util::Convert", "method", [_param("const Wide", "*")])
    symbols = [_UTIL, _WIDE, by_pointer, _CALLER_CLASS, _RUN]
    assert _bound(symbols, _call(_RUN, 1)) == []


def test_a_bare_call_among_free_overloads_binds_none() -> None:
    wide = _sym("f.h", 2, "Format", "function", [_param("const Wide", "&")])
    narrow = _sym("f.h", 3, "Format", "function", [_param("const Narrow", "&")])
    main = _sym("f.cpp", 5, "Main", "function", [])
    stub = make_unresolved_edge(
        lang="cpp", src_id=main.id, callee_name="Format", line=6, pass_id="test-pass",
        run_id="test-run", module_hint="f.h", argument_count=1,
    )
    assert _bound([wide, narrow, main], stub) == []
    assert _bound([wide, main], stub) == [wide.id]  # control: one binds


def test_which_languages_tie() -> None:
    """Languages whose argument types the linker judges tie on any two
    overloads (unchanged); C++ on two parameter lists; a language without
    overloading keeps its pick. A symbol that records no parameters counts as
    a parameter list of its own."""
    assert _a_tie("java", [_WIDE, _WIDE]) is True
    assert _a_tie("cpp", [_WIDE, _NARROW]) is True
    assert _a_tie("cpp", [_WIDE, _WIDE]) is False
    assert _a_tie("cpp", [_WIDE]) is False
    assert _a_tie("python", [_WIDE, _NARROW]) is False
    assert _a_tie("cpp", [_WIDE, _sym("u.h", 9, "Util::Convert", "method")]) is True
