# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared pass judges a Swift call's labels, and a tie is unresolved (WI-hinos).

Before, the pass chose among a Swift type's same-named members by argument
COUNT, preferring the one taking it with the least help, and then kept the
one its index listed last: ``bootstrap.bind(host: h, port: p) { .. }`` (three
arguments) ran ``bind(to:serverBackPressureStrategy:childChannelInitializer:)``,
whose three parameters take three arguments exactly, though its label is
``to``. Swift stubs now state their arguments (``meta["arguments"]``: label and
closure shape), and Swift has a table (``argument_fit.TABLES``) that says:

* arguments bind by the declaration's EXTERNAL labels, in order, a trailing
  closure binding forward to a parameter that can take a closure
  (``argument_fit.bindings``); a candidate no binding takes is dropped BEFORE
  the count chooses (``inherited_calls._Narrowing.screen``), then a closure
  against a parameter it cannot be passed as is a mismatch (``fits``);
* a member's modifiers say which calls reach it (``overload_arity.reaches``):
  ``T.m()`` a type member, ``x.m()`` an instance member, a ``private`` /
  ``fileprivate`` one only its own file;
* what is left several is a tie: unresolved, candidates kept (ruling 4).

* a ``@_disfavoredOverload`` candidate (``meta["decorators"]``) loses to
  another the facts show takes the call (every argument ``EXACT`` or
  ``FITS``), before the count's preference
  (``overload_arity.without_disfavoured``); else it stays among the others.

Each test has a control: the same call the facts decide, or the rule not
applying.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.argument_fit import (
    EXACT, FITS, MISMATCH, UNKNOWN, Binding, NOT_DECLARED, TypeWorld, bindings, binds,
    bound_types, cannot_bind, takes_closure, verdicts,
)
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.overload_arity import (
    best_by_arity, best_by_arity_shown, disfavoured, parameter_entry, reaches,
    without_disfavoured,
)

LAMBDA: dict[str, Any] = {"shape": "lambda"}


def _p(name: str, type_: str | None, default: bool = False, variadic: bool = False) -> dict[str, Any]:
    return parameter_entry(name, type_, default=default, variadic=variadic)


def _method(
    name: str, path: str, line: int, labels: list[str | None], params: list[dict[str, Any]],
    *, modifiers: list[str] | None = None, kind: str = "method", static: bool = False,
    attributes: list[str] | None = None,
) -> Symbol:
    owner, short = name.split(".")
    meta: dict[str, Any] = {"arg_labels": labels, "parameters": params}
    if static:
        meta["static"] = True
    if attributes:
        meta["decorators"] = [{"name": a} for a in attributes]
    return Symbol(
        id=f"swift:{path}:{line}-{line + 2}:{name}:{kind}", name=name, kind=kind,
        language="swift", path=path, qualified_name=f"Lib.{owner}.{short}",
        span=Span(start_line=line, end_line=line + 2, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", modifiers=modifiers or [],
        meta=meta,
    )


def _type(name: str, path: str) -> Symbol:
    return Symbol(
        id=f"swift:{path}:1-200:{name}:class", name=name, kind="class", language="swift",
        path=path, qualified_name=f"Lib.{name}",
        span=Span(start_line=1, end_line=200, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


CALLER = Symbol(
    id="swift:app/App.swift:2-20:App.run:method", name="App.run", kind="method",
    language="swift", path="app/App.swift", qualified_name="Lib.App.run",
    span=Span(start_line=2, end_line=20, start_col=0, end_col=0),
    origin="test", origin_run_id="test-run", meta={"arg_labels": [], "parameters": []},
)
HANDLER = "@escaping @Sendable (Channel) -> EventLoopFuture<Output>"
BOOT = "lib/Bootstrap.swift"
WORLD = {
    "boot": _type("ServerBootstrap", BOOT),
    "host": _method("ServerBootstrap.bind", BOOT, 10, ["host", "port", "strategy", "childChannelInitializer"],
                    [_p("host", "String"), _p("port", "Int"), _p("strategy", "S?", default=True),
                     _p("initializer", HANDLER)]),
    "vsock": _method("ServerBootstrap.bind", BOOT, 20, ["to", "strategy", "childChannelInitializer"],
                     [_p("address", "VsockAddress"), _p("strategy", "S?", default=True),
                      _p("initializer", HANDLER)]),
    "unix": _method("ServerBootstrap.bind", BOOT, 30, ["unixDomainSocketPath", "cleanup"],
                    [_p("path", "String"), _p("cleanup", "Bool")]),
    "send": _method("ServerBootstrap.send", BOOT, 40, [None, "assert"],
                    [_p("action", "Action"), _p("assert", "((State) -> Void)?", default=True)]),
    "send_int": _method("ServerBootstrap.send", BOOT, 50, [None, None],
                        [_p("action", "Action"), _p("value", "Int")]),
    "make_static": _method("ServerBootstrap.make", BOOT, 60, [None], [_p("x", "Int")],
                           modifiers=["static"], static=True),
    "make_class": _method("ServerBootstrap.make", BOOT, 70, [None], [_p("x", "Int")],
                          modifiers=["final", "class"], static=True),
    "make_instance": _method("ServerBootstrap.make", BOOT, 80, [None], [_p("x", "Int")]),
    "go": _method("ServerBootstrap.go", BOOT, 90, [None], [_p("x", "Int")]),
    "go_private": _method("ServerBootstrap.go", "lib/Bootstrap+Ext.swift", 5, [None],
                          [_p("x", "Int")], modifiers=["fileprivate"]),
    "tie_a": _method("ServerBootstrap.pick", BOOT, 100, [None], [_p("x", "Action")]),
    "tie_b": _method("ServerBootstrap.pick", BOOT, 110, [None], [_p("x", "CaseKeyPath<Action, Void>")]),
    "app": _type("App", "app/App.swift"),
    "run": CALLER,
}


def _stub(callee: str, arguments: list[dict[str, Any]], *, hint: str | None = "ServerBootstrap",
          qualifier: str | None = None, caller: Symbol = CALLER) -> Edge:
    return make_unresolved_edge(
        "swift", caller.id, callee, 5, "test-pass", "test-run",
        call_construct="method", receiver_type_hint=hint, qualifier=qualifier,
        argument_count=len(arguments), arguments=arguments,
    )


def _link(stubs: list[Edge], world: dict[str, Symbol] = WORLD) -> LinkerResult:
    """One module, ``Lib``: every file's table says so."""
    scopes = {s.path: ImportScope(own_namespace="Lib") for s in world.values()}
    return link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=list(world.values()), edges=stubs, import_scopes=scopes,
    ))


def _calls(result: LinkerResult) -> list[str]:
    return [e.dst for e in result.edges if e.edge_type == "calls"]


class TestThePassReadsLabels:
    def test_the_labels_name_the_overload_before_the_count(self) -> None:
        """``bind(host:port:) { }``: the vsock overload takes three arguments
        exactly, the host overload only with a default; the labels say host."""
        result = _link([_stub("bootstrap.bind", [{"label": "host"}, {"label": "port"}, LAMBDA])])
        assert _calls(result) == [WORLD["host"].id]
        assert result.refused == []

    def test_control_the_vsock_call(self) -> None:
        result = _link([_stub("bootstrap.bind", [{"label": "to"}, LAMBDA])])
        assert _calls(result) == [WORLD["vsock"].id]

    def test_a_trailing_closure_binds_a_function_typed_parameter(self) -> None:
        """``send(x) { }``: the closure cannot be the ``Int``; it binds
        ``assert:``, though that one is labelled and has a default."""
        result = _link([_stub("store.send", [{}, LAMBDA])])
        assert _calls(result) == [WORLD["send"].id]

    def test_a_tie_is_unresolved_with_its_candidates(self) -> None:
        stub = _stub("store.pick", [{}])
        result = _link([stub])
        assert _calls(result) == []
        assert result.refused == [(stub.id, [WORLD["tie_a"].id, WORLD["tie_b"].id])]

    def test_labels_no_overload_takes_leave_the_call_open(self) -> None:
        result = _link([_stub("bootstrap.bind", [{"label": "nowhere"}])])
        assert _calls(result) == [] and result.refused == []


class TestAMismatchBeforeTheCount:
    """A candidate an argument definitely cannot be passed to is dropped
    BEFORE the count prefers the one needing the least help: else the count
    keeps it alone and the judge after the count is never asked."""

    SVC = "lib/Svc.swift"
    ONE: ClassVar[Symbol] = _method("Svc.run", SVC, 2, [None], [_p("f", "(Int, Int) -> Void")])
    TWO: ClassVar[Symbol] = _method(
        "Svc.run", SVC, 4, [None, "tag"],
        [_p("f", "(Int, Int, Int) -> Void"), _p("tag", "Int", default=True)],
    )

    def _world(self, *members: Symbol) -> dict[str, Symbol]:
        return {"svc": _type("Svc", self.SVC), "run": CALLER,
                **{str(m.span.start_line): m for m in members}}

    def test_a_closure_of_another_parameter_count(self) -> None:
        """``s.run { a, b, c in }``: ``run(_: (Int, Int) -> Void)`` takes the
        count exactly, but not a three-parameter closure."""
        stub = _stub("s.run", [{"shape": "lambda", "arity": 3}], hint="Svc")
        assert _calls(_link([stub], self._world(self.ONE, self.TWO))) == [self.TWO.id]

    def test_control_a_closure_that_fits_both_takes_the_one_needing_no_default(self) -> None:
        stub = _stub("s.run", [{"shape": "lambda", "arity": 2}], hint="Svc")
        two = _method("Svc.run", self.SVC, 4, [None, "tag"],
                      [_p("f", "(Int, Int) -> Void"), _p("tag", "Int", default=True)])
        assert _calls(_link([stub], self._world(self.ONE, two))) == [self.ONE.id]


class TestAStatedTrailingClosure:
    SVC = "lib/Svc.swift"
    DONE: ClassVar[Symbol] = _method(
        "Svc.k", SVC, 2, [None, "done"], [_p("x", "Int"), _p("done", "() -> Void")],
    )
    BARE: ClassVar[Symbol] = _method(
        "Svc.k", SVC, 4, [None, None], [_p("x", "Int"), _p("f", "() -> Void")],
    )

    def _link(self, closure: dict[str, Any]) -> LinkerResult:
        world = {"svc": _type("Svc", self.SVC), "run": CALLER, "d": self.DONE, "b": self.BARE}
        return _link([_stub("s.k", [{}, closure], hint="Svc")], world)

    def test_in_parentheses_it_binds_the_unlabelled_parameter(self) -> None:
        assert _calls(self._link({"shape": "lambda", "trailing": False})) == [self.BARE.id]

    def test_trailing_it_binds_either(self) -> None:
        result = self._link({"shape": "lambda", "trailing": True})
        assert _calls(result) == [] and len(result.refused) == 1


class TestTheCountPrefersOnlyWhatIsShown:
    """The count prefers the overload needing the least help (no default, no
    variadic) only where that is Swift's rank between overloads the call can
    both take: the preferred one is shown to take it (every argument
    ``EXACT`` or ``FITS``), or both take the arguments at the same written
    types. Otherwise the preference is a guess: a tie (ADR-0064 rulings 3,
    4). The blind read's TCA concatenate and receive sites."""

    EFF = "lib/Effect.swift"
    VARIADIC: ClassVar[Symbol] = _method(
        "Effect.concatenate", EFF, 313, [None], [_p("effects", "Self", variadic=True)],
        static=True,
    )
    COLLECTION: ClassVar[Symbol] = _method(
        "Effect.concatenate", EFF, 347, [None], [_p("effects", "some Collection<Self>")],
        static=True,
    )
    STORE = "lib/TestStore.swift"
    BY_VALUE: ClassVar[Symbol] = _method(
        "TestStore.receive", STORE, 1295, [None, "timeout"],
        [_p("expectedAction", "Action"), _p("duration", "Duration?", default=True)],
    )
    BY_CASE: ClassVar[Symbol] = _method(
        "TestStore.receive", STORE, 1588, [None, "timeout"],
        [_p("actionCase", "CaseKeyPath<Action, Value>"), _p("duration", "Duration?", default=True)],
        attributes=["_disfavoredOverload"],
    )

    def _world(self, path: str, owner: str, *members: Symbol) -> dict[str, Symbol]:
        return {"t": _type(owner, path), "run": CALLER,
                **{str(m.span.start_line): m for m in members}}

    def test_a_variadic_beside_a_collection(self) -> None:
        """``Effect.concatenate(.publisher { })``: one argument the call
        types nowhere. The count preferred ``concatenate(_: some
        Collection<Self>)`` over the variadic ``concatenate(_: Self...)``,
        though nothing shows the collection overload can take it (it
        cannot: the variadic one runs)."""
        stub = _stub("Effect.concatenate", [{}], hint=None, qualifier="Effect")
        result = _link([stub], self._world(self.EFF, "Effect", self.VARIADIC, self.COLLECTION))
        assert _calls(result) == []
        assert [(i, sorted(c)) for i, c in result.refused] == [
            (stub.id, sorted([self.COLLECTION.id, self.VARIADIC.id])),
        ]

    def test_a_key_path_keeps_the_key_path_overload_in(self) -> None:
        """``store.receive(\\.factResponse)`` beside ``receive(_: Action)``
        and a disfavoured ``receive(_: CaseKeyPath<Action, Value>)``: the
        key-path literal is a known fit for the second (its type's name ends
        in ``KeyPath``), unknown for the first, so the attribute does not set
        the second aside, and the two are a tie (Swift runs the second)."""
        stub = _stub("store.receive", [{"shape": "key_path"}], hint="TestStore")
        result = _link([stub], self._world(self.STORE, "TestStore", self.BY_VALUE, self.BY_CASE))
        assert _calls(result) == []
        assert [(i, sorted(c)) for i, c in result.refused] == [
            (stub.id, sorted([self.BY_VALUE.id, self.BY_CASE.id])),
        ]

    def test_control_an_argument_stating_nothing_binds_the_value_overload(self) -> None:
        """The disfavoured-overload rule's stated limit: an argument the call
        states nothing about (``.factResponse``, a member of ``Action``)
        binds ``receive(_: Action)``; the attribute decides."""
        stub = _stub("store.receive", [{}], hint="TestStore")
        result = _link([stub], self._world(self.STORE, "TestStore", self.BY_VALUE, self.BY_CASE))
        assert _calls(result) == [self.BY_VALUE.id]

    def test_a_key_path_fit_is_no_ground_for_the_counts_preference(self) -> None:
        """``k.get(\\.a)`` beside ``get(_: KeyPath<R, Int>)`` (no default) and
        ``get(_: Value, x: Int = 0)``: the literal's fit is read from a
        name, so it does not show that the preferred one takes the call, and
        the other is not set aside: a tie, as with nothing stated."""
        by_path = _method("K.get", BOOT, 2, [None], [_p("path", "KeyPath<R, Int>")])
        by_value = _method("K.get", BOOT, 4, [None, "x"],
                           [_p("v", "Value"), _p("x", "Int", default=True)])
        world = self._world(BOOT, "K", by_path, by_value)
        for argument in ({"shape": "key_path"}, {}):
            stub = _stub("k.get", [argument], hint="K")
            result = _link([stub], world)
            assert _calls(result) == [], argument
            assert [sorted(c) for _, c in result.refused] == [
                sorted([by_path.id, by_value.id]),
            ], argument

    def test_control_the_same_types_take_the_one_needing_no_default(self) -> None:
        """``on("a") { }`` beside ``on(_:handler:)`` and
        ``on(_:other:handler:)``: the arguments meet the same written types
        in both, so Swift's rank decides: the one needing no default."""
        plain = _method("Svc.on", BOOT, 2, [None, "handler"],
                        [_p("name", "String"), _p("handler", "() -> Void")])
        more = _method("Svc.on", BOOT, 4, [None, "other", "handler"],
                       [_p("name", "String"), _p("other", "Int", default=True),
                        _p("handler", "() -> Void")])
        stub = _stub("s.on", [{}, {"shape": "lambda", "trailing": True}], hint="Svc")
        assert _calls(_link([stub], self._world(BOOT, "Svc", plain, more))) == [plain.id]

    def test_control_shown_to_take_it(self) -> None:
        """A closure against a function type is EXACT: the preferred one is
        shown, and the count decides."""
        one = _method("Svc.go", BOOT, 2, [None], [_p("f", "() -> Void")])
        two = _method("Svc.go", BOOT, 4, [None, "x"],
                      [_p("f", "(() -> Void)?"), _p("x", "Int", default=True)])
        stub = _stub("s.go", [{"shape": "lambda", "trailing": False}], hint="Svc")
        assert _calls(_link([stub], self._world(BOOT, "Svc", one, two))) == [one.id]


class TestTheMemberRules:
    def test_a_call_on_the_type_reaches_type_members(self) -> None:
        stub = _stub("ServerBootstrap.make", [{}], hint=None, qualifier="ServerBootstrap")
        result = _link([stub])
        # ``static`` and ``class`` are both type members: still a tie.
        assert _calls(result) == []
        assert result.refused == [(stub.id, [WORLD["make_static"].id, WORLD["make_class"].id])]

    def test_a_call_on_a_value_reaches_instance_members(self) -> None:
        result = _link([_stub("b.make", [{}])])
        assert _calls(result) == [WORLD["make_instance"].id]

    def test_a_fileprivate_member_of_another_file_is_not_reached(self) -> None:
        result = _link([_stub("b.go", [{}])])
        assert _calls(result) == [WORLD["go"].id]

    def test_control_in_its_own_file_it_is(self) -> None:
        caller = Symbol(
            id="swift:lib/Bootstrap+Ext.swift:20-30:helper:function", name="helper",
            kind="function", language="swift", path="lib/Bootstrap+Ext.swift",
            qualified_name="Lib.helper",
            span=Span(start_line=20, end_line=30, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run",
        )
        stub = _stub("b.go", [{}], caller=caller)
        result = _link([stub], {**WORLD, "helper": caller})
        assert _calls(result) == []
        assert result.refused == [(stub.id, [WORLD["go"].id, WORLD["go_private"].id])]


class TestReaches:
    @pytest.mark.parametrize(("key", "on_type", "expected"), [
        ("make_static", True, True), ("make_static", False, False),
        ("make_class", True, True), ("make_class", False, False),
        ("make_instance", True, False), ("make_instance", False, True),
        ("make_static", None, True), ("make_instance", None, True),
    ])
    def test_static_and_instance(self, key: str, on_type: bool | None, expected: bool) -> None:
        assert reaches(WORLD[key], language="swift", on_type=on_type,
                       caller_path="app/App.swift") is expected

    def test_the_fact_read_is_meta_static(self) -> None:
        # The registered ``meta["static"]`` (no implicit self receiver) says
        # a member is a type member; the modifier words alone say nothing.
        fact = _method("ServerBootstrap.f", BOOT, 1, [], [], static=True)
        words = _method("ServerBootstrap.w", BOOT, 1, [], [], modifiers=["static"])
        assert reaches(fact, language="swift", on_type=False, caller_path=BOOT) is False
        assert reaches(words, language="swift", on_type=True, caller_path=BOOT) is False

    def test_access_and_other_kinds(self) -> None:
        private = _method("ServerBootstrap.p", BOOT, 1, [], [])
        private.visibility = "private"
        assert reaches(private, language="swift", on_type=None, caller_path="x.swift") is False
        assert reaches(private, language="swift", on_type=None, caller_path=BOOT) is True
        init = _method("ServerBootstrap.init", BOOT, 1, [], [], kind="constructor")
        assert reaches(init, language="swift", on_type=False, caller_path="x.swift") is True
        # Control: a language whose table screens nothing.
        assert reaches(WORLD["make_static"], language="java", on_type=False,
                       caller_path="x.java") is True
        assert reaches(WORLD["make_static"], language="go", on_type=False,
                       caller_path="x.go") is True


class TestAnyTakesEveryValue:
    """Swift's ``Any`` (``Any?``, ``Swift.Any``) takes every value, a closure
    included: ``FITS`` for an argument the call types nowhere. A composition
    (``Any & Sendable``) is not ``Any``; other languages keep their own
    reading (a Java ``Object`` is judged by the stated type alone)."""

    @pytest.mark.parametrize("written", ["Any", "Any?", "Swift.Any", " Any! "])
    def test_any(self, written: str) -> None:
        for argument, label in (({}, None), ({"label": "x"}, "x"), ({"shape": "lambda"}, None)):
            assert verdicts([argument], [_p("x", written)], language="swift", world=_WORLD,
                            labels=[label]) == [FITS]

    @pytest.mark.parametrize(("written", "language"), [
        ("Any & Sendable", "swift"), ("any P", "swift"), ("Object", "java"), ("Any", "kotlin"),
    ])
    def test_not_any(self, written: str, language: str) -> None:
        assert verdicts([{}], [_p("x", written)], language=language, world=_WORLD,
                        labels=[None]) == [UNKNOWN]


class TestTheBinding:
    @pytest.mark.parametrize(("written", "expected"), [
        ("@escaping () -> Void", True), ("((A) -> B)?", True), ("(Int) throws -> Void", True),
        ("Int", False), ("Swift.String", False), ("[Int]", False), ("[K: V]", False),
        ("(Int, Int)", False), ("some Reducer", False), ("any P", False), ("P & Q", False),
        ("any Sendable", None), ("some Any", None), ("Value", None), ("Handler", None),
        (None, None), ("@escaping", None),
        # An ``@autoclosure`` parameter takes an EXPRESSION of its result
        # type (the compiler wraps it): a closure literal fits only where
        # that result could be a function.
        ("@autoclosure () -> String", False), ("@autoclosure () -> S", None),
        ("@autoclosure () -> () -> Void", True), ("@autoclosure", None),
    ])
    def test_takes_closure(self, written: str | None, expected: bool | None) -> None:
        assert takes_closure(written) is expected

    def test_takes_closure_needs_a_table(self) -> None:
        assert takes_closure("Int", "go") is None

    def test_labels_defaults_and_variadics(self) -> None:
        labels = [None, "b", "c"]
        params = [_p("a", "Int"), _p("b", "Int", default=True), _p("c", "Int", variadic=True)]
        assert bindings([{}, {"label": "c"}, {}, {}], labels, params, trailing=None) == [
            Binding((0, 2, 2, 2), False),
        ]
        assert bindings([{}], labels, params, trailing=None) == [Binding((0,), False)]
        assert bindings([{}, {"label": "b"}], labels, params, trailing=None) == [
            Binding((0, 1), False),
        ]
        assert bindings([{"label": "b"}], labels, params, trailing=None) == []
        assert bindings([{}, {}], labels, params, trailing=None) == []

    def test_a_variadic_then_a_trailing_closure(self) -> None:
        labels: list[str | None] = [None, "f"]
        params = [_p("xs", "Int", variadic=True), _p("f", "() -> Void")]
        assert bindings([{}, {}, LAMBDA], labels, params, trailing=2) == [
            Binding((0, 0, 1), True),
        ]

    def test_a_closure_whose_parameter_type_does_not_say_binds_both_ways(self) -> None:
        labels = [None, "g"]
        params = [_p("h", "Handler", default=True), _p("g", "() -> Void", default=True)]
        assert bindings([LAMBDA], labels, params, trailing=0) == [
            Binding((0,), False), Binding((1,), False),
        ]

    def test_a_closure_cannot_bind_a_required_value(self) -> None:
        assert bindings([LAMBDA], [None], [_p("x", "Int")], trailing=0) == []

    def test_nor_in_parentheses(self) -> None:
        """``f({ })`` binds by position, and a closure is still no ``Int``."""
        assert bindings([LAMBDA], [None], [_p("x", "Int")], trailing=None) == []
        # Control: a name the spelling does not settle may take it.
        assert bindings([LAMBDA], [None], [_p("x", "Value")], trailing=None) == [
            Binding((0,), True),
        ]

    def test_what_a_name_means_is_asked_of_the_caller(self) -> None:
        """``named`` answers for a name the spelling does not settle (the
        analyzer knows ``Value`` is a struct of the run): its answer stands,
        trailing or in parentheses; a spelling that settles is not asked."""
        asked: list[str] = []

        def named(name: str) -> bool | None:
            asked.append(name)
            return False if name == "Value" else None

        assert takes_closure("Value?", named=named) is False
        assert takes_closure("Mod.Value<Int>", named=named) is False
        assert takes_closure("Other", named=named) is None
        assert takes_closure("() -> Value", named=named) is True
        assert takes_closure("Int", named=named) is False
        assert asked == ["Value", "Value", "Other"]
        params = [_p("v", "Value")]
        assert bindings([LAMBDA], [None], params, trailing=0, named=named) == []
        assert bindings([LAMBDA], [None], params, trailing=None, named=named) == []
        assert binds([LAMBDA], [None], params, named=named) is None
        assert binds([LAMBDA], [None], params) is True

    def test_unstated_trailing_is_read_both_ways(self) -> None:
        """``f(x, { })`` and ``f(x) { }`` are the same list: the closure may
        bind ``assert:`` (trailing) or a ``_`` parameter (in parentheses)."""
        labels = [None, "assert"]
        params = [_p("a", "Action"), _p("b", "(() -> Void)?", default=True)]
        assert bindings([{}, LAMBDA], labels, params) == [Binding((0, 1), True)]
        assert bindings([{}, LAMBDA], labels, params, trailing=None) == []
        assert bindings([LAMBDA, {}], labels, params) == []

    def test_a_defaulted_closure_parameter_before_a_required_one_is_skipped(self) -> None:
        """SE-0286's backward-compatible forward scan: the unlabelled trailing
        closure skips a parameter that requires no argument (a default, a
        variadic) when a later one does, up to the parameter the next trailing
        closure's label names. ``sheet(isPresented:onDismiss:content:)``
        called ``sheet(isPresented: x) { }`` binds ``content``."""
        trail = {"shape": "lambda", "trailing": True}
        labels = ["isPresented", "onDismiss", "content"]
        params = [_p("isPresented", "Bool"), _p("onDismiss", "(() -> Void)?", default=True),
                  _p("content", "() -> V")]
        assert bindings([{"label": "isPresented"}, trail], labels, params) == [
            Binding((0, 2), False),
        ]
        # The next trailing closure names ``content``: nothing required before
        # it, so the first closure is ``onDismiss``'s.
        assert bindings(
            [{"label": "isPresented"}, trail, {"label": "content", "shape": "lambda",
                                               "trailing": False}],
            labels, params,
        ) == [Binding((0, 1, 2), True)]
        # Control: nothing required after it, the closure takes it.
        assert bindings([trail], [None], [_p("f", "(() -> Void)?", default=True)]) == [
            Binding((0,), True),
        ]
        # Control: a closure in the parentheses is matched by label, not scanned.
        assert bindings(
            [{"label": "isPresented"}, {"shape": "lambda", "trailing": False}], labels, params,
        ) == []

    def test_a_stated_trailing_closure_is_one_reading(self) -> None:
        """``k(1, { })`` and ``k(1) { }`` differ, and a stub that says which
        it wrote (``trailing`` on each closure entry) is read that way only:
        a closure in parentheses binds no labelled ``done:``, the trailing
        one binds it forward."""
        labels = [None, "done"]
        params = [_p("x", "Int"), _p("done", "() -> Void")]
        written_in = [{}, {"shape": "lambda", "trailing": False}]
        written_after = [{}, {"shape": "lambda", "trailing": True}]
        assert bindings(written_in, labels, params) == []
        assert bindings(written_after, labels, params) == [Binding((0, 1), True)]
        # Control: the list stating neither is read both ways.
        assert bindings([{}, LAMBDA], labels, params) == [Binding((0, 1), True)]
        assert cannot_bind(written_in, labels, params) is True

    def test_binds_and_cannot_bind(self) -> None:
        params = [_p("a", "Int"), _p("b", "Int", default=True)]
        assert binds([{}], [None, "b"], params, trailing=None) is False
        assert binds([{}, {"label": "b"}], [None, "b"], params, trailing=None) is True
        assert binds([{"label": "z"}], [None, "b"], params, trailing=None) is None
        # Not recorded one to one: read as declaring no parameter.
        assert binds([], None, None) is True
        assert binds([{}], ["a"], [], trailing=None) is None
        assert cannot_bind([{"label": "z"}], [None, "b"], params) is True
        assert cannot_bind([{}], [None, "b"], params) is False
        assert cannot_bind([{}], None, None) is False
        assert bindings([{}], [1], [_p("a", "Int")]) is None
        assert bindings([{}], [None], ["a"]) is None


_WORLD = TypeWorld(
    argument_type=lambda written: NOT_DECLARED,
    parameter_type=lambda written, callee: NOT_DECLARED,
    ancestors=lambda ids: frozenset(),
    is_class=lambda ids: False,
)


class TestVerdicts:
    def _v(self, arguments: list[dict[str, Any]], labels: Any, params: Any) -> list[str]:
        return verdicts(arguments, params, language="swift", world=_WORLD, labels=labels)

    def test_by_label(self) -> None:
        params = [_p("a", "Int"), _p("f", "(() -> Void)?", default=True)]
        assert self._v([{}, LAMBDA], [None, "f"], params) == [UNKNOWN, EXACT]
        # A closure binds no ``Int``, trailing or in parentheses: no binding.
        assert self._v([{}, LAMBDA], [None, None], [_p("a", "Int"), _p("b", "Int")]) == [
            MISMATCH, MISMATCH,
        ]
        # A name the spelling does not settle: the closure binds, not known.
        assert self._v([{}, LAMBDA], [None, None], [_p("a", "Int"), _p("b", "V")]) == [
            UNKNOWN, UNKNOWN,
        ]

    def test_no_binding_is_a_mismatch_even_with_no_argument(self) -> None:
        assert self._v([], [None], [_p("a", "Int")]) == [MISMATCH]
        assert self._v([{"label": "z"}, {}], [None], [_p("a", "Int")]) == [MISMATCH, MISMATCH]

    def test_an_autoclosure_is_judged_by_its_result(self) -> None:
        # ``validate(contentType: @autoclosure () -> S)`` against
        # ``validate { _, r, _ in ... }``: the trailing closure is no ``S``
        # the spelling can show, so the verdict is unknown, never exact.
        assert self._v([LAMBDA], ["contentType"], [_p("t", "@autoclosure () -> S")]) == [UNKNOWN]
        assert self._v([LAMBDA], ["contentType"], [_p("t", "@autoclosure () -> [String]")]) == [
            MISMATCH,
        ]
        # Control: the same spelling without the attribute is a function type.
        assert self._v([LAMBDA], ["contentType"], [_p("t", "() -> S")]) == [EXACT]

    @pytest.mark.parametrize(("arity", "written", "expected"), [
        # A closure that writes its parameters fits a function type of that
        # many and no other (``validate { _, r, _ in }`` against
        # ``validate(performing: @escaping () -> Void)``).
        (3, "() -> Void", MISMATCH), (0, "() -> Void", EXACT),
        (3, "(A, B, C) -> R", EXACT), (1, "(A, B) throws -> R", MISMATCH),
        (2, "((A, B) -> R)?", EXACT), (1, "@escaping (inout V) throws -> U", EXACT),
        # One parameter may be a tuple a closure destructures: not known.
        (2, "((A, B)) -> R", UNKNOWN), (2, "(Pair) -> R", UNKNOWN),
        # Control: a closure that writes no parameter list says nothing, and
        # neither does a function type whose spelling shows none.
        (None, "() -> Void", EXACT), (2, "Input -> R", EXACT),
    ])
    def test_a_closure_s_parameter_count(self, arity: int | None, written: str,
                                         expected: str) -> None:
        closure = {"shape": "lambda"} if arity is None else {"shape": "lambda", "arity": arity}
        assert self._v([closure], [None], [_p("f", written)]) == [expected]

    def test_control_kotlin_lambda_arity_is_not_read_by_this_rule(self) -> None:
        assert verdicts([{"shape": "lambda", "arity": 3}], [_p("f", "() -> Unit")],
                        language="kotlin", world=_WORLD) == [EXACT]

    def test_labels_not_recorded_say_nothing(self) -> None:
        assert self._v([{}, {}], None, [_p("a", "Int")]) == [UNKNOWN, UNKNOWN]

    def test_control_another_language_pairs_by_position(self) -> None:
        assert verdicts([{"label": "a"}], [_p("a", "Int")], language="kotlin", world=_WORLD,
                        labels=["nope"]) == [UNKNOWN]


def _function(path: str, line: int, label: str) -> Symbol:
    return Symbol(
        id=f"swift:{path}:{line}-{line + 2}:helper:function", name="helper", kind="function",
        language="swift", path=path, qualified_name="Lib.helper",
        span=Span(start_line=line, end_line=line + 2, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
        meta={"arg_labels": [label], "parameters": [_p("v", "Int")]},
    )


class TestABareCallOfADeclaredName:
    """A bare call the file's table answers (``_declaration_named``): its
    overloads are screened by labels before the count, as a method's are."""

    WORLD: ClassVar[dict[str, Symbol]] = {
        "x": _function("lib/Helpers.swift", 1, "x"),
        "y": _function("lib/Helpers.swift", 5, "y"),
        "run": CALLER,
    }

    def _bare(self, label: str) -> Edge:
        return make_unresolved_edge(
            "swift", CALLER.id, "helper", 5, "test-pass", "test-run",
            argument_count=1, arguments=[{"label": label}],
        )

    def test_the_label_names_the_function(self) -> None:
        result = _link([self._bare("y")], self.WORLD)
        assert _calls(result) == [self.WORLD["y"].id]

    def test_control_no_function_takes_the_label(self) -> None:
        result = _link([self._bare("z")], self.WORLD)
        assert _calls(result) == [] and result.refused == []


class TestADisfavouredOverload:
    """NIO's ``executeThenClose``: ``(isolation: = #isolation, _ body:)`` and
    a ``@_disfavoredOverload`` ``(_ body:)``. The count prefers the one that
    needs no default; the attribute says the other wins."""

    PLAIN: ClassVar[Symbol] = _method(
        "AsyncChannel.executeThenClose", BOOT, 300, ["isolation", None],
        [_p("actor", "isolated (any Actor)?", default=True), _p("body", "(Inbound) async throws -> R")],
    )
    MARKED: ClassVar[Symbol] = _method(
        "AsyncChannel.executeThenClose", BOOT, 320, [None],
        [_p("body", "(Inbound) async throws -> R")], attributes=["_disfavoredOverload", "inlinable"],
    )
    OTHER: ClassVar[Symbol] = _method(
        "AsyncChannel.executeThenClose", BOOT, 340, ["timeout", None],
        [_p("timeout", "Duration"), _p("body", "(Inbound) async throws -> R")],
    )

    def _world(self, *members: Symbol) -> dict[str, Symbol]:
        return {"boot": _type("AsyncChannel", BOOT), "run": CALLER,
                **{str(m.span.start_line): m for m in members}}

    def test_it_loses_to_another_that_takes_the_call(self) -> None:
        stub = _stub("ch.executeThenClose", [LAMBDA], hint="AsyncChannel")
        result = _link([stub], self._world(self.PLAIN, self.MARKED))
        assert _calls(result) == [self.PLAIN.id]

    def test_control_without_the_attribute_the_count_prefers_it(self) -> None:
        bare = _method(
            "AsyncChannel.executeThenClose", BOOT, 320, [None], [_p("body", "(Inbound) async throws -> R")],
        )
        stub = _stub("ch.executeThenClose", [LAMBDA], hint="AsyncChannel")
        assert _calls(_link([stub], self._world(self.PLAIN, bare))) == [bare.id]

    def test_left_alone_it_is_chosen(self) -> None:
        """``executeThenClose(timeout:)`` needs a ``timeout`` label the call
        does not write: the disfavoured overload is the only one left."""
        stub = _stub("ch.executeThenClose", [LAMBDA], hint="AsyncChannel")
        assert _calls(_link([stub], self._world(self.OTHER, self.MARKED))) == [self.MARKED.id]

    def test_known_limit_put_of_a_string_literal_binds_the_int_overload(self) -> None:
        """The rule's stated limit (review fixture f7): ``f.put("hello")``
        beside ``put(_: Int)`` and a disfavoured ``put(_: String)`` binds
        ``put(_: Int)``, which Swift does not run. No stated fact shows
        ``put(Int)`` cannot take the literal (Swift states no literal's type),
        so the attribute decides, as the ranking the declaration states."""
        as_int = _method("Fmt.put", BOOT, 2, [None], [_p("x", "Int")])
        as_string = _method("Fmt.put", BOOT, 4, [None], [_p("x", "String")],
                            attributes=["_disfavoredOverload"])
        stub = _stub("f.put", [{}], hint="Fmt")
        result = _link([stub], {"fmt": _type("Fmt", BOOT), "run": CALLER,
                                "i": as_int, "s": as_string})
        assert _calls(result) == [as_int.id]

    def test_to_one_no_fact_refutes(self) -> None:
        """TCA's ``store.send(.buttonTapped)`` beside ``send(_: Action)`` and
        a disfavoured ``send(_: CaseKeyPath<Action, Void>)``: no stated fact
        shows ``send(Action)`` cannot take ``.buttonTapped``, so it is the
        one run."""
        plain = _method("Store.send", BOOT, 2, [None], [_p("action", "Action")])
        by_case = _method("Store.send", BOOT, 6, [None], [_p("action", "CaseKeyPath<Action, Void>")],
                          attributes=["_disfavoredOverload"])
        stub = _stub("store.send", [{}], hint="Store")
        world = {"store": _type("Store", BOOT), "run": CALLER, "p": plain, "k": by_case}
        assert _calls(_link([stub], world)) == [plain.id]

    def test_to_one_taking_any(self) -> None:
        """``f { }`` beside ``f(_: Any)`` and a disfavoured
        ``f(_: () -> Void)``: every Swift value converts to ``Any``, so the
        plain one FITS where the disfavoured one's fit is known, and it is
        the one run. Without that fact its fit would be ``UNKNOWN`` against
        a known verdict, and the attribute would decide nothing."""
        plain = _method("Ctx.fire", BOOT, 2, [None], [_p("event", "Any")])
        marked = _method("Ctx.fire", BOOT, 4, [None], [_p("body", "() -> Void")],
                         attributes=["_disfavoredOverload"])
        stub = _stub("context.fire", [{"shape": "lambda", "arity": 0}], hint="Ctx")
        world = {"ctx": _type("Ctx", BOOT), "run": CALLER, "p": plain, "m": marked}
        assert _calls(_link([stub], world)) == [plain.id]

    def test_not_to_one_a_closure_cannot_be_passed_to(self) -> None:
        """``f.put { }`` beside ``put(_: Int)`` and a disfavoured
        ``put(_: () -> Void)``: a closure is no ``Int``, a definite
        ``MISMATCH``, so the plain one sets nothing aside and the disfavoured
        one is chosen."""
        plain = _method("Fmt.put", BOOT, 2, [None], [_p("x", "Int")])
        marked = _method("Fmt.put", BOOT, 4, [None], [_p("body", "() -> Void")],
                         attributes=["_disfavoredOverload"])
        stub = _stub("f.put", [{"shape": "lambda", "arity": 0}], hint="Fmt")
        world = {"fmt": _type("Fmt", BOOT), "run": CALLER, "p": plain, "m": marked}
        assert _calls(_link([stub], world)) == [marked.id]

    def test_not_by_the_caller_itself(self) -> None:
        """TCA's ``presentation(store:state:action:body:)`` calls the
        disfavoured overload of its own name with the same types: the pass
        does not take the caller as its own callee, so the caller sets
        nothing aside either, and the disfavoured overload is the one left."""
        plain = _method("View.present", BOOT, 2, [None], [_p("x", "Int")])
        marked = _method("View.present", BOOT, 6, [None], [_p("x", "Int")],
                         attributes=["_disfavoredOverload"])
        stub = _stub("self.present", [{}], hint="View", caller=plain)
        world = {"view": _type("View", BOOT), "p": plain, "m": marked}
        assert _calls(_link([stub], world)) == [marked.id]

    def test_the_fact_read(self) -> None:
        assert disfavoured(self.MARKED) and not disfavoured(self.PLAIN)
        assert not disfavoured(_method("A.f", BOOT, 1, [], [], attributes=["discardableResult"]))

    def test_not_to_one_its_closure_cannot_be_passed_to(self) -> None:
        """A three-parameter closure: the plain overload's body takes two, a
        MISMATCH, so it is not viable and the disfavoured one is chosen."""
        three = _method(
            "AsyncChannel.executeThenClose", BOOT, 320, [None],
            [_p("body", "(A, B, C) async throws -> R")], attributes=["_disfavoredOverload"],
        )
        plain = _method(
            "AsyncChannel.executeThenClose", BOOT, 300, ["isolation", None],
            [_p("actor", "isolated (any Actor)?", default=True), _p("body", "(A, B) async throws -> R")],
        )
        stub = _stub("ch.executeThenClose", [{"shape": "lambda", "arity": 3}], hint="AsyncChannel")
        assert _calls(_link([stub], self._world(plain, three))) == [three.id]

    @pytest.mark.parametrize(("members", "verdicts", "count", "kept"), [
        # both fit: the attribute decides
        (["PLAIN", "MARKED"], {"PLAIN": EXACT, "MARKED": EXACT}, 1, ["PLAIN"]),
        # the plain one only fits: shown to take the call
        (["PLAIN", "MARKED"], {"PLAIN": FITS, "MARKED": UNKNOWN}, 1, ["PLAIN"]),
        # both unknown alike: no fact refutes the plain one, the attribute decides
        (["PLAIN", "MARKED"], {"PLAIN": UNKNOWN, "MARKED": UNKNOWN}, 1, ["PLAIN"]),
        # the plain one cannot take the argument: not viable
        (["PLAIN", "MARKED"], {"PLAIN": MISMATCH, "MARKED": EXACT}, 1, ["PLAIN", "MARKED"]),
        # its fit is unknown where the marked one's is known: not decided here
        (["PLAIN", "MARKED"], {"PLAIN": UNKNOWN, "MARKED": EXACT}, 1, ["PLAIN", "MARKED"]),
        # ``timeout:`` takes no fewer than two: none but the marked one is left
        (["OTHER", "MARKED"], {"OTHER": EXACT, "MARKED": EXACT}, 1, ["OTHER", "MARKED"]),
        (["OTHER", "MARKED"], {"OTHER": EXACT, "MARKED": EXACT}, 2, ["OTHER"]),
    ])
    def test_without_disfavoured(
        self, members: list[str], verdicts: dict[str, str], count: int, kept: list[str],
    ) -> None:
        names = {getattr(self, m).id: m for m in ("PLAIN", "MARKED", "OTHER")}

        def judge(arguments: Any, candidate: Symbol) -> list[str]:
            return [verdicts[names[candidate.id]]] * len(arguments)

        candidates = [getattr(self, m) for m in members]
        left = without_disfavoured(candidates, [LAMBDA] * count, judge)
        assert [names[c.id] for c in left] == kept


class TestWhatTheReadingsLeaveOpen:
    """What ``best_by_arity_shown`` does where the facts give it nothing to
    weigh. ``bound_types`` gives no reading (``None``) of a candidate whose
    labels and parameters are not listed one to one, and a candidate with no
    reading is never taken to meet the same types as a preferred one, so it
    is not set aside on that ground. A call that states no arguments
    (``arguments`` ``None``) leaves the count's preference as
    ``best_by_arity`` gives it: the candidate needing no default."""

    LIB = "lib/Svc.swift"
    PLAIN: ClassVar[Symbol] = _method("Svc.put", LIB, 2, [None], [_p("x", "Int")])

    @staticmethod
    def _unknown(arguments: Any, candidate: Symbol) -> list[str]:
        return [UNKNOWN] * len(arguments)

    def test_labels_and_parameters_not_one_to_one_give_no_types(self) -> None:
        assert bound_types([{}], [None, "x"], [_p("a", "Int")]) is None

    def test_nothing_stated_is_the_count_alone(self) -> None:
        defaulted = _method("Svc.put", self.LIB, 10, [None, "tag"],
                            [_p("x", "Int"), _p("tag", "Int", default=True)])
        candidates = [self.PLAIN, defaulted]
        assert best_by_arity_shown(
            candidates, 1, None, self._unknown, lambda c: None,
        ) == best_by_arity(candidates, 1) == [self.PLAIN]


class TestAClosureAgainstARepositoryName:
    """Review fixtures n1 / n7: a closure against a parameter written with
    the name of a repository struct is no definite ``MISMATCH`` from the
    callee's place, since a generic parameter of the callee or of its type,
    or a typealias the type declares, may share the name, and no fact on the
    symbol says which. The one answer is ``argument_fit.takes_closure``'s,
    with nothing known of the name."""

    LIB = "lib/Svc.swift"

    def _struct(self, name: str, line: int) -> Symbol:
        return Symbol(
            id=f"swift:{self.LIB}:{line}-{line}:{name}:struct", name=name, kind="struct",
            language="swift", path=self.LIB, qualified_name=f"Lib.{name}",
            span=Span(start_line=line, end_line=line, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run",
        )

    def test_it_is_not_screened_out(self) -> None:
        """``on<Value>(_ v: Value)`` with a ``struct Value`` in the
        repository, beside ``on(_ t: Thing, x: Int = 0)``: the pass keeps
        both (a tie), never the second alone."""
        generic = _method("Svc.on", self.LIB, 4, [None], [_p("v", "Value")])
        other = _method("Svc.on", self.LIB, 5, [None, "x"],
                        [_p("t", "Thing"), _p("x", "Int", default=True)])
        world = {"svc": _type("Svc", self.LIB), "value": self._struct("Value", 1),
                 "run": CALLER, "g": generic, "o": other}
        stub = _stub("s.on", [{"shape": "lambda", "arity": 0, "trailing": True}], hint="Svc")
        result = _link([stub], world)
        assert _calls(result) == []
        assert result.refused == [(stub.id, [generic.id, other.id])]

    def test_a_builtin_still_refuses_a_closure(self) -> None:
        """Control: ``on(_ n: Int)`` cannot take a closure, whatever is in
        scope, so the other overload is the one left."""
        builtin = _method("Svc.on", self.LIB, 4, [None], [_p("n", "Int")])
        other = _method("Svc.on", self.LIB, 5, [None, "x"],
                        [_p("t", "Thing"), _p("x", "Int", default=True)])
        world = {"svc": _type("Svc", self.LIB), "run": CALLER, "b": builtin, "o": other}
        stub = _stub("s.on", [{"shape": "lambda", "arity": 0, "trailing": True}], hint="Svc")
        assert _calls(_link([stub], world)) == [other.id]


class TestAKeyPathLiteralIsReadByName:
    """``argument_fit.names_a_key_path``: lexical, and only ever keeping a
    candidate in."""

    def test_names(self) -> None:
        from hypergumbo_core.argument_fit import names_a_key_path

        for written in ("KeyPath<R, V>", "WritableKeyPath<R, V>", "CaseKeyPath<Action, Void>",
                        "Swift.PartialKeyPath<R>?", "AnyKeyPath", "@escaping KeyPath<R, V>"):
            assert names_a_key_path(written), written
        for written in ("Action", "KeyPathish", "[KeyPath<R, V>]", "Path"):
            assert not names_a_key_path(written), written

    def test_verdicts(self) -> None:
        params = [_p("p", "CaseKeyPath<Action, Void>")]
        path = {"shape": "key_path"}
        assert verdicts([path], params, language="swift", world=_WORLD, labels=[None]) == [FITS]
        # Never a mismatch: not against a value type, not against a builtin.
        for written in ("Action", "Int"):
            assert verdicts([path], [_p("p", written)], language="swift", world=_WORLD,
                            labels=[None]) == [UNKNOWN], written

    def test_shown_reads_it_as_not_known(self) -> None:
        from hypergumbo_core.argument_fit import shown

        assert shown([{"shape": "key_path"}, LAMBDA], [FITS, EXACT]) == [UNKNOWN, EXACT]
        assert shown([{}], [FITS]) == [FITS]
        assert shown([], [MISMATCH]) == [MISMATCH]

    def test_a_favoured_key_path_overload_sets_no_disfavoured_one_aside(self) -> None:
        """``f.put(\\.a)`` beside ``put(_: KeyPath<R, Int>)`` and a disfavoured
        ``put(_: Any)``: the literal's fit for the first is lexical, so it
        does not beat the second (whose ``Any`` fit is known): a tie, as
        with nothing stated."""
        plain = _method("Fmt.put", BOOT, 2, [None], [_p("p", "KeyPath<R, Int>")])
        marked = _method("Fmt.put", BOOT, 4, [None], [_p("v", "Any")],
                         attributes=["_disfavoredOverload"])
        world = {"fmt": _type("Fmt", BOOT), "run": CALLER, "p": plain, "m": marked}
        for argument in ({"shape": "key_path"}, {}):
            stub = _stub("f.put", [argument], hint="Fmt")
            result = _link([stub], world)
            assert _calls(result) == [], argument
            assert [sorted(c) for _, c in result.refused] == [
                sorted([plain.id, marked.id]),
            ], argument
