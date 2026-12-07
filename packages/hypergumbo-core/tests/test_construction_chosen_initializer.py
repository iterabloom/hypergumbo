# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/construction.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""One chooser of a construction's initializer (``construction.chosen_initializer``).

A construction reaches the ONE declared initializer it selects, or none:

1. none when an initializer the source does not declare could take the call
   (``undeclared_initializer_competes``; C++'s implicit copy and move
   constructors take one argument, and a count the call does not state may
   be one);
2. the call's screen, in a language whose table reads labels and modifiers
   (``overload_arity.screened``: the labels bind, the call reaches the
   member, no definite mismatch), BEFORE the count, so a lone initializer
   that takes the count with the wrong labels is not chosen;
3. the count, with a preference only where the facts show it
   (``overload_arity.best_by_arity_shown``), else every one that takes it;
4. the stated types over the ones still several.

The pass finds the candidates by the method index and the qualified names,
never by the containment linker's ``contains`` edges, which root a member
defined in another file at the first namesake of its owner.

The chooser's own tests use Swift-shaped symbols (the fixture language of
the overload tests, a language with labels) and give the chooser the screen
and preference the inherited-calls pass gives it. Swift is not a language
that draws the second edge (``chooses_initializer``); C++ and Kotlin are,
and the pass tests here are C++ (Kotlin's: ``test_kotlin_constructions``). Each test has a control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.argument_fit import NOT_DECLARED, TypeWorld, bound_types, verdicts
from hypergumbo_core.construction import (
    _CHOSEN_INITIALIZER_LANGUAGES,
    _UNDECLARED_INITIALIZER_ROWS,
    chosen_initializer,
    undeclared_initializer_competes,
)
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, best_by_arity_shown, parameter_entry, screened,
)

SWIFT_FILE = "Sources/Store.swift"
CALLER_FILE = "Sources/App.swift"

_WORLD = TypeWorld(
    argument_type=lambda written: NOT_DECLARED,
    parameter_type=lambda written, callee: NOT_DECLARED,
    ancestors=lambda ids: frozenset(),
    is_class=lambda ids: False,
)


def _init(line: int, labels: list[str | None], types: list[str], *, path: str = SWIFT_FILE,
          modifiers: list[str] | None = None) -> Symbol:
    params = [parameter_entry(f"p{i}", t) for i, t in enumerate(types)]
    return Symbol(
        id=f"swift:{path}:{line}-{line + 2}:Store.init:constructor", name="Store.init",
        kind="constructor", language="swift", path=path, qualified_name="App.Store.init",
        span=Span(start_line=line, end_line=line + 2, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", modifiers=modifiers or [],
        meta={"arg_labels": labels, PARAMETERS_KEY: params},
    )


def _judge(arguments: Any, candidate: Symbol) -> list[str]:
    meta = candidate.meta or {}
    return verdicts(arguments, meta[PARAMETERS_KEY], language="swift", world=_WORLD,
                    labels=meta["arg_labels"])


def _choose(initializers: list[Symbol], arguments: list[dict[str, Any]]) -> Symbol | None:
    """``Store(<arguments>)`` written in ``CALLER_FILE``, with the screen and
    the count's preference the inherited-calls pass gives a Swift call."""

    def screen(candidates: list[Symbol]) -> list[Symbol]:
        return screened(candidates, arguments, _judge, language="swift", on_type=None,
                        caller_path=CALLER_FILE)

    def prefer(candidates: list[Symbol], count: int | None) -> list[Symbol]:
        return best_by_arity_shown(
            candidates, count, arguments, _judge,
            lambda c: bound_types(arguments, (c.meta or {}).get("arg_labels"),
                                  (c.meta or {}).get(PARAMETERS_KEY)),
        )

    return chosen_initializer(STORE, initializers,
                              {"argument_count": len(arguments), "arguments": arguments},
                              screen=screen, prefer=prefer)


def _type(language: str, path: str = SWIFT_FILE) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:1-40:Store:class", name="Store", kind="class",
        language=language, path=path, qualified_name="App.Store",
        span=Span(start_line=1, end_line=40, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


STORE = _type("swift")
INITIAL_STATE = _init(10, ["initialState"], ["State"])
REDUCER = _init(20, ["reducer"], ["Reducer"])


class TestTheScreenComesFirst:
    def test_a_lone_initializer_with_the_wrong_labels_is_refused(self) -> None:
        """``Store(reducer: r)`` beside ``init(initialState:)`` alone: it takes
        one argument, as the call passes, but not by that label."""
        assert _choose([INITIAL_STATE], [{"label": "reducer"}]) is None

    def test_control_the_right_labels_choose_it(self) -> None:
        assert _choose([INITIAL_STATE], [{"label": "initialState"}]) == INITIAL_STATE

    def test_the_labels_pick_one_of_two_of_the_same_count(self) -> None:
        assert _choose([INITIAL_STATE, REDUCER], [{"label": "reducer"}]) == REDUCER

    def test_an_initializer_private_to_another_file_is_refused(self) -> None:
        hidden = _init(10, ["initialState"], ["State"], path="Sources/Other.swift",
                       modifiers=["private"])
        assert _choose([hidden], [{"label": "initialState"}]) is None
        # Control: the same initializer, not private.
        visible = _init(10, ["initialState"], ["State"], path="Sources/Other.swift")
        assert _choose([visible], [{"label": "initialState"}]) == visible


def test_two_that_fit_are_none() -> None:
    """``init(_ a: A)`` and ``init(_ b: B)`` both bind ``Store(x)``: the
    types are not stated, so the call ties and nothing is chosen."""
    one = _init(10, [None], ["A"])
    other = _init(20, [None], ["B"])
    assert _choose([one, other], [{}]) is None
    # Control: one of them alone is chosen.
    assert _choose([one], [{}]) == one


def test_with_no_screen_the_count_chooses_with_no_preference() -> None:
    """A language whose table reads no labels: every initializer that can
    take the count stays (a defaulted one too), and one is a choice."""
    exact = _init(10, ["a", "b"], ["Int", "Int"])
    defaulted = _init(20, ["a", "b", "c"], ["Int", "Int", "Int"])
    defaulted.meta = {**(defaulted.meta or {}), PARAMETERS_KEY: [
        parameter_entry("a", "Int"), parameter_entry("b", "Int"),
        parameter_entry("c", "Int", default=True),
    ]}
    kotlin = _type("kotlin")
    assert chosen_initializer(kotlin, [exact, defaulted], {"argument_count": 2}) is None
    assert chosen_initializer(kotlin, [exact, defaulted], {"argument_count": 3}) == defaulted


class TestTheCompetitorPredicate:
    def test_cpp_one_argument_or_an_unknown_count_competes(self) -> None:
        cpp = _type("cpp", "src/a.hpp")
        assert undeclared_initializer_competes(cpp, [], {"argument_count": 1})
        assert undeclared_initializer_competes(cpp, [], {})
        assert undeclared_initializer_competes(cpp, [], None)
        assert not undeclared_initializer_competes(cpp, [], {"argument_count": 0})
        assert not undeclared_initializer_competes(cpp, [], {"argument_count": 2})
        # A language with no row knows of no undeclared initializer.
        assert not undeclared_initializer_competes(_type("java"), [], {"argument_count": 1})

    def test_a_competitor_refuses_the_one_declared_initializer_that_takes_the_count(
        self,
    ) -> None:
        one = _init(10, [None], ["Int"])
        assert chosen_initializer(_type("cpp"), [one], {"argument_count": 1}) is None
        # Control: the same initializer and count where nothing competes.
        assert chosen_initializer(_type("java"), [one], {"argument_count": 1}) == one

    def test_every_language_that_draws_the_edge_has_its_row(self) -> None:
        """A language joins the chooser's languages with its competitors
        stated: a missing row would read as "none competes"."""
        assert _CHOSEN_INITIALIZER_LANGUAGES <= set(_UNDECLARED_INITIALIZER_ROWS)


# --- namesakes in other namespaces, through the pass (C++) -------------------


def _cpp(path: str, kind: str, name: str, lines: tuple[int, int], qualified: str,
         params: int | None = None) -> Symbol:
    meta = None if params is None else {
        PARAMETERS_KEY: [parameter_entry(n, "int") for n in "xy"[:params]],
    }
    return Symbol(
        id=f"cpp:{path}:{lines[0]}-{lines[1]}:{name.replace('::', '..')}:{kind}", name=name,
        kind=kind, language="cpp", path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta,
    )


def _contains(owner: Symbol, *members: Symbol) -> list[Edge]:
    """The ``contains`` edges the containment linker draws: a member defined
    out of line in another file is rooted at the FIRST same-language type of
    its owner's short name (``containment._find_parent``)."""
    return [
        Edge.create(src=owner.id, dst=m.id, edge_type="contains", line=m.span.start_line,
                    origin="test", origin_run_id="test-run")
        for m in members
    ]


class TestANamesakesConstructorIsNoCandidate:
    """``namespace a { struct C }`` and ``namespace b { struct C }``, each
    defining its members out of line in its own ``c.cpp``. The containment
    linker roots both namespaces' ``C::C`` and ``C::run`` at ``a::C``, the
    first namesake. The method index and the qualified names put each
    constructor under its own type."""

    A_C = _cpp("a/c.hpp", "struct", "C", (3, 7), "a::C")
    B_C = _cpp("b/c.hpp", "struct", "C", (3, 6), "b::C")
    B_CTOR = _cpp("b/c.cpp", "method", "C::C", (3, 3), "b::C::C", params=2)
    USE_A = _cpp("a/use.cpp", "function", "use_a", (3, 6), "a::use_a", params=0)
    USE_B = _cpp("b/use.cpp", "function", "use_b", (3, 6), "b::use_b", params=0)

    def _link(self, symbols: list[Symbol], edges: list[Edge], caller: Symbol) -> list[str]:
        stub = make_unresolved_edge("cpp", caller.id, "C", caller.span.start_line + 1,
                                    "test-pass", "test-run", instantiates=True,
                                    argument_count=2)
        context = LinkerContext(
            repo_root=Path("/"), symbols=symbols, edges=[*edges, stub],
            import_scopes={s.path: ImportScope() for s in symbols},
        )
        return [edge.dst for edge in link_inherited_calls(context).edges]

    def test_an_aggregate_gets_no_initializer_edge_from_its_namesake(self) -> None:
        """``a::C`` declares no constructor (``C c{1, 2}``, ``C c(1, 2)``
        initialize an aggregate); ``b::C(int, int)`` is contained by
        ``a::C``. No initializer of ``a::C`` is chosen."""
        symbols = [self.A_C, self.B_C, self.B_CTOR, self.USE_A, self.USE_B]
        edges = _contains(self.A_C, self.B_CTOR)
        assert self._link(symbols, edges, self.USE_A) == [self.A_C.id]
        # Control: ``b::C``'s own construction chooses its constructor.
        assert self._link(symbols, edges, self.USE_B) == [self.B_C.id, self.B_CTOR.id]

    def test_two_namesakes_that_take_the_count_choose_the_callers_own(self) -> None:
        """Both ``a::C`` and ``b::C`` declare ``C(int, int)``; containment
        roots both at ``a::C``. ``a::C``'s construction chooses ``a::C::C``."""
        a_ctor = _cpp("a/c.cpp", "method", "C::C", (3, 3), "a::C::C", params=2)
        symbols = [self.A_C, self.B_C, a_ctor, self.B_CTOR, self.USE_A, self.USE_B]
        edges = _contains(self.A_C, a_ctor, self.B_CTOR)
        assert self._link(symbols, edges, self.USE_A) == [self.A_C.id, a_ctor.id]
        assert self._link(symbols, edges, self.USE_B) == [self.B_C.id, self.B_CTOR.id]


class TestThePassHandsTheRowTheConstruction:
    """The pass asks the constructed type's row with the type, the
    initializers it found and the stub's own ``meta`` (the count and the
    stated arguments), the facts a row of a later language reads."""

    B_C = TestANamesakesConstructorIsNoCandidate.B_C
    B_CTOR = TestANamesakesConstructorIsNoCandidate.B_CTOR
    USE_B = TestANamesakesConstructorIsNoCandidate.USE_B

    def _link(self, monkeypatch: Any, competes: bool) -> tuple[list[str], list[Any], Edge]:
        from hypergumbo_core import construction

        asked: list[Any] = []

        def row(constructed: Symbol, initializers: Any, stated: Any) -> bool:
            asked.append((constructed, list(initializers), stated))
            return competes

        monkeypatch.setattr(construction, "_UNDECLARED_INITIALIZER_ROWS", {"cpp": row})
        stub = make_unresolved_edge(
            "cpp", self.USE_B.id, "C", 4, "test-pass", "test-run", instantiates=True,
            argument_count=2, arguments=[{"type": "int"}, {"type": "int"}],
        )
        symbols = [self.B_C, self.B_CTOR, self.USE_B]
        edges = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=symbols, edges=[stub],
            import_scopes={s.path: ImportScope() for s in symbols},
        )).edges
        return [edge.dst for edge in edges], asked, stub

    def test_a_row_that_competes_refuses_the_choice(self, monkeypatch: Any) -> None:
        drawn, asked, stub = self._link(monkeypatch, competes=True)
        assert drawn == [self.B_C.id]
        assert asked == [(self.B_C, [self.B_CTOR], stub.meta)]
        assert asked[0][2]["arguments"] == [{"type": "int"}, {"type": "int"}]

    def test_control_a_row_that_does_not_compete(self, monkeypatch: Any) -> None:
        drawn, asked, _ = self._link(monkeypatch, competes=False)
        assert drawn == [self.B_C.id, self.B_CTOR.id]
        assert len(asked) == 1


def test_the_stated_types_are_asked_only_of_several() -> None:
    """``after`` (the stated types) narrows what the count leaves several,
    and is not asked of one."""
    one = _init(10, [None], ["A"])
    other = _init(20, [None], ["B"])
    asked: list[int] = []

    def after(candidates: list[Symbol]) -> list[Symbol]:
        asked.append(len(candidates))
        return [c for c in candidates if c is other]

    java = _type("java")
    assert chosen_initializer(java, [one, other], {"argument_count": 1}, after=after) == other
    assert chosen_initializer(java, [one], {"argument_count": 1}, after=after) == one
    assert asked == [2]


def test_the_stated_types_narrow_what_the_preference_leaves() -> None:
    """``prefer`` (the count's preference) runs first; ``after`` (the stated
    types) is asked of exactly the ones it leaves, when several."""
    one = _init(10, [None], ["A"])
    two = _init(20, [None], ["B"])
    three = _init(30, [None], ["C"])
    asked: list[list[Symbol]] = []

    def prefer(candidates: list[Symbol], count: int | None) -> list[Symbol]:
        return [c for c in candidates if c is not three]

    def after(candidates: list[Symbol]) -> list[Symbol]:
        asked.append(list(candidates))
        return [c for c in candidates if c is not one]

    java = _type("java")
    stated = {"argument_count": 1}
    assert chosen_initializer(java, [one, two, three], stated, prefer=prefer,
                              after=after) == two
    assert asked == [[one, two]]
    # Control: a preference that leaves one is not asked about again.
    assert chosen_initializer(java, [one, three], stated, prefer=prefer, after=after) == one
    assert asked == [[one, two]]


class TestThePassBindsTheCallerIntoTheScreenAndThePreference:
    """``Store(y)`` written inside ``init(_ x: Int)`` of ``Store`` itself,
    beside ``init(_ s: String)``; the argument's type is not stated. The
    pass hands the screen and the preference the caller's id
    (``_Narrowing``): among initializers that take the call equally well,
    the one the call is written in is set aside while another remains. The
    test registers Swift for its own run; the Swift analyzer emits no
    ``instantiates`` stub today."""

    CALLER = _init(5, [None], ["Int"])

    def _chosen(self, monkeypatch: Any, other: Symbol) -> list[str]:
        from hypergumbo_core import construction

        monkeypatch.setattr(construction, "_CHOSEN_INITIALIZER_LANGUAGES",
                            frozenset({"cpp", "swift"}))
        stub = make_unresolved_edge(
            "swift", self.CALLER.id, "Store", 6, "test-pass", "test-run",
            instantiates=True, argument_count=1, arguments=[{}],
        )
        return [edge.dst for edge in link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[STORE, self.CALLER, other],
            edges=[stub], import_scopes={SWIFT_FILE: ImportScope()},
        )).edges]

    def test_the_preference_sets_the_caller_aside(self, monkeypatch: Any) -> None:
        other = _init(20, [None], ["String"])
        assert self._chosen(monkeypatch, other) == [STORE.id, other.id]

    def test_the_screen_does_not_let_the_caller_set_a_disfavoured_one_aside(
        self, monkeypatch: Any,
    ) -> None:
        """``@_disfavoredOverload init(_ s: String)``: the caller is the only
        one not disfavoured, and the screen does not count it
        (``overload_arity.without_disfavoured``), so the disfavoured one stays
        and the preference then sets the caller aside."""
        other = _init(20, [None], ["String"])
        other.meta = {**(other.meta or {}), "decorators": [{"name": "_disfavoredOverload"}]}
        assert self._chosen(monkeypatch, other) == [STORE.id, other.id]


class TestThePassHandsTheScreenToTheChooser:
    """Through the inherited-calls pass, for a language with labels. Only
    C++ draws the second edge in the product; here the test registers Swift
    for its own run, to show the pass screens the call before the count. The
    Swift analyzer emits no ``instantiates`` stub today."""

    MAKER = Symbol(
        id=f"swift:{SWIFT_FILE}:50-60:make:function", name="make", kind="function",
        language="swift", path=SWIFT_FILE, qualified_name="App.make",
        span=Span(start_line=50, end_line=60, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )

    def _link(self, monkeypatch: Any, label: str) -> list[str]:
        from hypergumbo_core import construction

        monkeypatch.setattr(construction, "_CHOSEN_INITIALIZER_LANGUAGES",
                            frozenset({"cpp", "swift"}))
        stub = make_unresolved_edge(
            "swift", self.MAKER.id, "Store", 55, "test-pass", "test-run",
            instantiates=True, argument_count=1, arguments=[{"label": label}],
        )
        return [edge.dst for edge in link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[STORE, INITIAL_STATE, self.MAKER],
            edges=[stub], import_scopes={SWIFT_FILE: ImportScope()},
        )).edges]

    def test_the_wrong_label_chooses_nothing(self, monkeypatch: Any) -> None:
        assert self._link(monkeypatch, "reducer") == [STORE.id]

    def test_control_the_right_label_chooses_the_initializer(self, monkeypatch: Any) -> None:
        assert self._link(monkeypatch, "initialState") == [STORE.id, INITIAL_STATE.id]


def test_an_out_of_line_constructor_only_the_method_index_credits_is_a_candidate() -> None:
    """libzmq ``session_base.cpp``: ``new req_session_t (a, b, c, d, e)``.
    The class's qualified name is ``req_session_t``; its constructor is
    defined out of line as ``zmq::req_session_t::req_session_t`` in another
    file, where containment roots it at the FILE and no qualified name puts
    it under the class. The method index credits it by the type's name."""
    session = Symbol(
        id="cpp:src/req.hpp:62-86:req_session_t:class", name="req_session_t", kind="class",
        language="cpp", path="src/req.hpp", qualified_name="req_session_t",
        span=Span(start_line=62, end_line=86, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    defined = Symbol(
        id="cpp:src/req.cpp:232-240:zmq..req_session_t..req_session_t:method",
        name="zmq::req_session_t::req_session_t", kind="method", language="cpp",
        path="src/req.cpp", qualified_name="zmq::req_session_t::req_session_t",
        span=Span(start_line=232, end_line=240, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
        meta={PARAMETERS_KEY: [parameter_entry(n, "int") for n in "abcde"]},
    )
    caller = Symbol(
        id="cpp:src/req.hpp:90-99:create:function", name="create", kind="function",
        language="cpp", path="src/req.hpp", qualified_name="create",
        span=Span(start_line=90, end_line=99, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    stub = make_unresolved_edge("cpp", caller.id, "req_session_t", 91, "test-pass",
                                "test-run", instantiates=True, argument_count=5)
    edges = link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=[session, defined, caller], edges=[stub],
        import_scopes={"src/req.hpp": ImportScope(), "src/req.cpp": ImportScope()},
    )).edges
    assert [edge.dst for edge in edges] == [session.id, defined.id]
