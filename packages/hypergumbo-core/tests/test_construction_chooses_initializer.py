# SPDX-License-Identifier: AGPL-3.0-or-later
"""A construction is drawn to the one constructor its argument count admits.

Where the inherited-calls linker binds a construction to its type, a language
of ``construction.chooses_initializer`` (C++) gets a ``calls`` edge marked
``call_construct="constructor"``, at the same caller and line, straight to the
constructor that can take the written number of arguments, when exactly one can
(``construction.chosen_initializer``, whose own tests are
``test_construction_chosen_initializer.py``). A walk then reaches
that constructor and not every one of the class
(``test_construction_reaches_cpp_constructor.py`` pins the reading side).
None or several admitting the count draws no second edge, and no
``instantiates`` edge ever lands on a constructor. Every site of one
(caller, type) pair is drawn its own edge to the type, so the folded edge
lists each site's line and each site's choice is read on its own.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.construction import (
    chooses_initializer,
    initializer_hops,
    undeclared_initializer_competes,
)
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol, deduplicate_edges
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.overload_arity import PARAMETERS_KEY, parameter_entry

PATH = "src/a.cpp"


def _symbol(kind: str, name: str, lines: tuple[int, int], language: str = "cpp",
            meta: dict[str, Any] | None = None) -> Symbol:
    return Symbol(
        id=f"{language}:{PATH}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=PATH, qualified_name=name,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta,
    )


def _constructor(line: int, *parameters: dict[str, Any], known: bool = True,
                 language: str = "cpp", name: str = "A::A") -> Symbol:
    meta = {PARAMETERS_KEY: list(parameters)} if known else None
    return _symbol("method", name, (line, line), language=language, meta=meta)


def _construction(caller: Symbol, line: int, argument_count: int | None,
                  language: str = "cpp") -> Edge:
    return make_unresolved_edge(
        language, caller.id, "A", line, "test-pass", "test-run",
        instantiates=True, argument_count=argument_count,
    )


def _link(symbols: list[Symbol], stubs: list[Edge]) -> list[Edge]:
    context = LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=list(stubs),
        import_scopes={PATH: ImportScope()},
    )
    return link_inherited_calls(context).edges


A = _symbol("struct", "A", (1, 9))
NO_ARGUMENTS = _constructor(2)
TWO = _constructor(3, parameter_entry("a", "int"), parameter_entry("b", "int"))
NAMED = _constructor(
    4, parameter_entry("name", "const char"), parameter_entry("a", "int", default=True),
)
CALLER = _symbol("function", "run", (20, 40))


def _targets(edges: list[Edge]) -> list[tuple[str, int | None]]:
    return [(edge.dst, edge.line) for edge in edges]


def test_cpp_and_kotlin_choose() -> None:
    assert chooses_initializer("cpp")
    assert chooses_initializer("kotlin")
    assert not chooses_initializer("java")
    assert not chooses_initializer("")


def test_the_one_constructor_that_takes_the_count_gets_the_second_edge() -> None:
    stub = _construction(CALLER, 21, 0)
    to_type, to_constructor = _link([A, NO_ARGUMENTS, TWO, CALLER], [stub])
    assert _targets([to_type, to_constructor]) == [(A.id, 21), (NO_ARGUMENTS.id, 21)]
    assert to_type.edge_type == "instantiates"
    assert to_constructor.edge_type == "calls" and to_constructor.is_resolved
    assert to_constructor.meta == {"call_construct": "constructor"}
    assert to_constructor.src == CALLER.id
    assert to_constructor.resolved_by == to_type.resolved_by == "same_module"
    assert to_constructor.derived_from == [stub.id, A.id]


def test_a_default_argument_is_counted() -> None:
    """``A(int, int, int = 0)`` takes two arguments or three."""
    defaulted = _constructor(
        5, parameter_entry("a", "int"), parameter_entry("b", "int"),
        parameter_entry("c", "int", default=True),
    )
    edges = _link([A, NO_ARGUMENTS, defaulted, CALLER], [_construction(CALLER, 21, 2)])
    assert _targets(edges) == [(A.id, 21), (defaulted.id, 21)]


def test_one_argument_never_chooses_in_cpp() -> None:
    """``features(features)`` copies: the implicit copy constructor takes one
    argument and has no declaration, so the one declared constructor of one
    parameter is not known to be what runs."""
    assert not undeclared_initializer_competes(A, [], {"argument_count": 0})
    assert not undeclared_initializer_competes(A, [], {"argument_count": 2})
    assert undeclared_initializer_competes(A, [], {"argument_count": 1})
    assert undeclared_initializer_competes(A, [], {})
    edges = _link([A, NO_ARGUMENTS, NAMED, CALLER], [_construction(CALLER, 21, 1)])
    assert _targets(edges) == [(A.id, 21)]


def test_several_or_none_taking_the_count_draw_no_second_edge() -> None:
    symbols = [A, NO_ARGUMENTS, TWO, NAMED, CALLER]
    # Two arguments: A(int, int) and A(const char*, int = 0) both take them.
    assert _targets(_link(symbols, [_construction(CALLER, 21, 2)])) == [(A.id, 21)]
    # Five arguments: none does.
    assert _targets(_link(symbols, [_construction(CALLER, 21, 5)])) == [(A.id, 21)]


def test_a_constructor_of_unknown_arity_can_take_any_count() -> None:
    unknown = _constructor(5, known=False)
    edges = _link([A, NO_ARGUMENTS, unknown, CALLER], [_construction(CALLER, 21, 0)])
    assert _targets(edges) == [(A.id, 21)]
    edges = _link([A, TWO, unknown, CALLER], [_construction(CALLER, 21, 3)])
    assert _targets(edges) == [(A.id, 21), (unknown.id, 21)]


def test_a_stub_with_no_count_draws_no_second_edge() -> None:
    edges = _link([A, NO_ARGUMENTS, CALLER], [_construction(CALLER, 21, None)])
    assert _targets(edges) == [(A.id, 21)]


def test_a_member_that_is_no_constructor_is_never_chosen() -> None:
    destructor = _constructor(6, name="A::~A")
    method = _constructor(7, name="A::run")
    edges = _link([A, destructor, method, CALLER], [_construction(CALLER, 21, 0)])
    assert _targets(edges) == [(A.id, 21)]


def test_a_constructor_credited_to_a_namesake_still_counts() -> None:
    """Two types named ``Impl`` in one file: the method index credits an
    out-of-class constructor to the first namesake. The second type's
    constructors are also read by its qualified name, so a constructor the
    index gave away still makes two that take the count, and none is chosen."""
    first = Symbol(
        id="cpp:src/a.cpp:1-3:Impl:struct", name="Impl", kind="struct", language="cpp",
        path=PATH, qualified_name="One::Impl",
        span=Span(start_line=1, end_line=3, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    second = Symbol(
        id="cpp:src/a.cpp:5-7:Impl:struct", name="Impl", kind="struct", language="cpp",
        path=PATH, qualified_name="Two::Impl",
        span=Span(start_line=5, end_line=7, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )

    def constructor(line: int, owner: str, *parameters: dict[str, Any]) -> Symbol:
        return Symbol(
            id=f"cpp:src/a.cpp:{line}-{line}:{owner}::Impl:method", name=f"{owner}::Impl",
            kind="method", language="cpp", path=PATH, qualified_name=f"{owner}::Impl",
            span=Span(start_line=line, end_line=line, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", meta={PARAMETERS_KEY: list(parameters)},
        )

    inside = constructor(6, "Two::Impl", parameter_entry("a", "int"), parameter_entry("b", "int"))
    outside = constructor(
        30, "Two::Impl", parameter_entry("n", "const char"), parameter_entry("b", "int"),
    )
    caller = Symbol(
        id="cpp:src/a.cpp:40-50:Two::run:method", name="Two::run", kind="method",
        language="cpp", path=PATH, qualified_name="Two::run",
        span=Span(start_line=40, end_line=50, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    stub = make_unresolved_edge(
        "cpp", caller.id, "Impl", 41, "test-pass", "test-run",
        instantiates=True, argument_count=2,
    )
    edges = _link([first, second, inside, outside, caller], [stub])
    assert [edge.dst for edge in edges] == [second.id]
    # With the out-of-class one absent, the count chooses the one that is left.
    edges = _link([first, second, inside, caller], [stub])
    assert [edge.dst for edge in edges] == [second.id, inside.id]


def test_a_contained_member_with_no_node_is_no_initializer() -> None:
    """A ``contains`` edge whose member the node list does not hold (a tier
    filter removed it) names no initializer to hop to."""
    dangling = Edge.create(
        src=A.id, dst="cpp:src/a.cpp:99-99:A::A:method", edge_type="contains", line=99,
        origin="test", origin_run_id="test-run",
    )
    to_type = Edge.create(
        src=CALLER.id, dst=A.id, edge_type="instantiates", line=21,
        origin="test", origin_run_id="test-run", is_resolved=True,
    )
    assert initializer_hops([A, CALLER], [to_type, dangling]) == []


def test_another_language_keeps_one_edge_per_pair() -> None:
    """Java lands a construction on the class and draws nothing else; a second
    site of the pair is answered by the first, as before."""
    cls = _symbol("class", "A", (1, 9), language="java")
    ctor = _symbol("constructor", "A.A", (2, 2), language="java",
                   meta={PARAMETERS_KEY: []})
    caller = _symbol("method", "Main.run", (20, 40), language="java")
    stubs = [_construction(caller, 21, 0, "java"), _construction(caller, 25, 0, "java")]
    assert _targets(_link([cls, ctor, caller], stubs)) == [(cls.id, 21)]


def test_every_site_of_a_pair_is_drawn_so_each_choice_is_read_at_its_line() -> None:
    """``A x(1, 2);`` then ``A y;`` in one function: two sites of (run, A).
    The fold leaves both lines on the one edge to the type, and each line's
    own second edge says which constructor that site reaches."""
    symbols = [A, NO_ARGUMENTS, TWO, CALLER]
    stubs = [_construction(CALLER, 21, 2), _construction(CALLER, 25, 0)]
    edges = _link(symbols, stubs)
    assert _targets(edges) == [
        (A.id, 21), (TWO.id, 21), (A.id, 25), (NO_ARGUMENTS.id, 25),
    ]
    folded = deduplicate_edges(edges)
    (to_type,) = [edge for edge in folded if edge.dst == A.id]
    assert to_type.meta is not None and to_type.meta["call_lines"] == [21, 25]
    contains = [
        Edge.create(src=A.id, dst=member.id, edge_type="contains", line=member.span.start_line,
                    origin="test", origin_run_id="test-run")
        for member in (NO_ARGUMENTS, TWO)
    ]
    assert initializer_hops(symbols, folded + contains) == [
        (A.id, NO_ARGUMENTS.id), (A.id, TWO.id),
    ]


def test_a_site_the_count_does_not_choose_still_reaches_every_constructor() -> None:
    """The first site chooses ``A()``; the second passes two arguments that
    two constructors take. Its line is on the edge to the type with no second
    edge of its own, so it reaches all three."""
    symbols = [A, NO_ARGUMENTS, TWO, NAMED, CALLER]
    edges = _link(symbols, [_construction(CALLER, 21, 0), _construction(CALLER, 25, 2)])
    assert _targets(edges) == [(A.id, 21), (NO_ARGUMENTS.id, 21), (A.id, 25)]
    contains = [
        Edge.create(src=A.id, dst=member.id, edge_type="contains", line=member.span.start_line,
                    origin="test", origin_run_id="test-run")
        for member in (NO_ARGUMENTS, TWO, NAMED)
    ]
    hops = initializer_hops(symbols, deduplicate_edges(edges) + contains)
    assert hops == [(A.id, NO_ARGUMENTS.id), (A.id, TWO.id), (A.id, NAMED.id)]


def test_a_pair_another_producer_holds_is_answered_and_stated() -> None:
    """The edge to the type is someone else's: no duplicate of it is drawn (the
    fold would mix two producers' facts on one edge), the stub is stated as
    consumed, and the constructor is still chosen."""
    held = Edge.create(
        src=CALLER.id, dst=A.id, edge_type="instantiates", line=21,
        origin="second-backend", origin_run_id="other-run", is_resolved=True,
    )
    stub = _construction(CALLER, 21, 0)
    context = LinkerContext(
        repo_root=Path("/"), symbols=[A, NO_ARGUMENTS, TWO, CALLER], edges=[held, stub],
        import_scopes={PATH: ImportScope()},
    )
    result = link_inherited_calls(context)
    assert _targets(result.edges) == [(NO_ARGUMENTS.id, 21)]
    assert result.consumed == [(stub.id, A.id)]


_CPP5 = {
    "w.hpp": (
        "#pragma once\nstruct W {\n    W();\n    W(int a, int b);\n    W(int a, int b, int c);\n"
        "    int get() const;\n};\n"
    ),
    "w.cpp": (
        '#include "w.hpp"\nW::W() {}\nW::W(int a, int b) {}\nW::W(int a, int b, int c) {}\n'
        "int W::get() const { return 0; }\n"
    ),
    "use.cpp": (
        '#include "w.hpp"\nint use1() {\n    W a(1, 2);\n    W b(1, 2, 3);\n    W c(3, 4);\n'
        "    W* d = new W(5, 6);\n    W e;\n    W f = W(7, 8);\n    return a.get();\n}\n"
    ),
}


def test_every_later_site_of_a_bound_pair_is_stated_consumed(tmp_path: Path) -> None:
    """Through the C++ analyzer and the pass: each site after the first of a
    (caller, type) pair the pass binds is drawn its own edge AND its stub is
    stated as consumed against the type, so a stub record that no drawn edge
    names (the analyzer emits two for one pair here) is still demoted by
    finalize. The first site's stub is named by its edge's ``derived_from``."""
    from hypergumbo_lang_mainstream.cpp import analyze_cpp

    for name, text in _CPP5.items():
        (tmp_path / name).write_text(text)
    result = analyze_cpp(tmp_path)
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=list(result.edges),
        import_scopes=result.import_scopes,
    ))
    (w_type,) = [s for s in result.symbols if s.name == "W" and s.kind in ("struct", "class")]
    stubs = {e.id: e.line for e in result.edges if e.edge_type == "instantiates"}
    to_type = sorted(e.line for e in linked.edges if e.dst == w_type.id)
    assert to_type == [3, 4, 5, 6, 7, 8]
    stated = sorted(stubs[stub] for stub, target in linked.consumed if target == w_type.id)
    assert stated == [4, 5, 6, 7, 8]


_CPP_CHOICE_AND_TIE = (
    "class C {\npublic:\n    C(int a, int b) { }\n    C() { }\n};\n"
    "class T {\npublic:\n    T(const char* n, int a = 0) { }\n    T(int a, int b) { }\n};\n"
    "int main() { C x(1, 2); T y(1, 2); return 0; }\n"
)


def test_a_chosen_constructor_is_a_marked_call_beside_the_type_edge(tmp_path: Path) -> None:
    """Through the C++ analyzer and the pass: ``C x(1, 2)`` with ``C(int, int)``
    and ``C()`` gives ``instantiates -> C`` and ``calls -> C::C(int, int)``
    marked ``call_construct="constructor"``, at the same caller and line;
    ``T y(1, 2)``, which two constructors take, gives the type edge alone. No
    ``instantiates`` edge lands on a constructor."""
    from hypergumbo_lang_mainstream.cpp import analyze_cpp

    (tmp_path / "app.cpp").write_text(_CPP_CHOICE_AND_TIE)
    result = analyze_cpp(tmp_path)
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=list(result.edges),
        import_scopes=result.import_scopes,
    ))
    by_id = {s.id: s for s in result.symbols}
    (main,) = [s for s in result.symbols if s.name == "main"]
    drawn = sorted(
        (e.edge_type, by_id[e.dst].name, by_id[e.dst].span.start_line, e.line,
         (e.meta or {}).get("call_construct"))
        for e in linked.edges if e.src == main.id
    )
    assert drawn == [
        ("calls", "C::C", 3, 11, "constructor"),
        ("instantiates", "C", 1, 11, None),
        ("instantiates", "T", 6, 11, None),
    ]
