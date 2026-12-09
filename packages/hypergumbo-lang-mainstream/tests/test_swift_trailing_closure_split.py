# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A call written with a trailing closure is ONE call wherever the grammar splits it.

tree-sitter-swift gives ``T(a: 1) { ... }`` as one ``call_expression`` (callee,
then a ``call_suffix`` holding the arguments AND the closure) in a statement, a
``return`` or an argument, but as TWO nested ``call_expression`` nodes when it
initialises a ``let`` / ``var`` inside a body (a local or a member): the inner
``T(a: 1)``, then an outer call whose suffix holds only the closures. A ``try``
or an ``await`` in front lands INSIDE the outer node. Before, every reader of a
call read the outer node as a call with no callee and the inner one as a call
without its closure, so (TCA: ``let store = TestStore(initialState: ..) {
Feature() }`` then ``store.send(..)``):

* the local, and a member through Pass 1's field registry, was untyped;
* the construction ran the init its labels chose WITHOUT the closure;
* the stub of a method call so written counted one argument too few;
* the property's ``constructed_from`` was not recorded;
* a chain on the whole call (``T(a) { }.m()``) had an untyped receiver.

Each test pairs the split shape with a control: the same construction with the
closure passed in parentheses (one call already), or a callee the run does not
type, which must stay untyped.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.swift import analyze_swift

STORE = (
    "struct Feature { }\n"                                                   # 1
    "final class TestStore {\n"                                              # 2
    "    init(initialState: Int, reducer: () -> Feature) { }\n"              # 3
    "    init(initialState: Int) { }\n"                                      # 4
    "    init(initialState: Int, reducer: () -> Feature, withDependencies: () -> Void) { }\n"  # 5
    "    func send(_ x: Int) { }\n"                                          # 6
    "    func make(a: Int, b: () -> Int) -> TestStore { return self }\n"     # 7
    "}\n"                                                                    # 8
)
INIT_CLOSURE = "swift:a.swift:3-3:TestStore.init:constructor"
INIT_PLAIN = "swift:a.swift:4-4:TestStore.init:constructor"
INIT_TWO_CLOSURES = "swift:a.swift:5-5:TestStore.init:constructor"


def _analyze(root: Path, src: str, extra: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.swift").write_text(src)
    for name, text in (extra or {}).items():
        (root / name).write_text(text)
    return analyze_swift(root)


def _edges(root: Path, src: str, extra: dict[str, str] | None = None) -> list[Edge]:
    return _analyze(root, src, extra).edges


def _calls(edges: list[Edge], method: str) -> list[Edge]:
    return [
        e for e in edges
        if e.edge_type == "calls" and e.dst.endswith(f":{method}:unresolved")
    ]


def _hints(edges: list[Edge], method: str) -> dict[int | None, object]:
    return {e.line: (e.meta or {}).get("receiver_type_hint") for e in _calls(edges, method)}


def _constructions(edges: list[Edge]) -> dict[int | None, list[str]]:
    """The init each construction of ``TestStore`` reaches, by line: its
    ``calls`` edge marked ``call_construct="constructor"`` beside the
    ``instantiates`` edge to the type (every site). No ``instantiates`` edge
    lands on an init."""
    out: dict[int | None, list[str]] = {}
    types = {
        e.line for e in edges
        if e.edge_type == "instantiates" and e.dst.endswith(":TestStore:class")
    }
    for e in edges:
        assert not (e.edge_type == "instantiates" and ":TestStore.init:" in e.dst), e.line
        if e.edge_type == "calls" and ":TestStore.init:" in e.dst and (
            (e.meta or {}).get("call_construct") == "constructor"
        ):
            assert e.line in types, e.line
            out.setdefault(e.line, []).append(e.dst)
    return out


class TestTheLocalIsTyped:
    @pytest.mark.parametrize("init", [
        "let s = TestStore(initialState: 1) { Feature() }",
        "var s = TestStore(initialState: 1) { Feature() }",
        "let s = try TestStore(initialState: 1) { Feature() }",
        "let s = await TestStore(initialState: 1) { Feature() }",
        "let s = try await TestStore(initialState: 1) { Feature() }",
        "let s = TestStore(initialState: 1) { Feature() } withDependencies: { }",
    ])
    def test_split_initialiser_types_the_local(self, tmp_path: Path, init: str) -> None:
        edges = _edges(tmp_path / "t", STORE + (
            "func go() async throws {\n"                                  # 9
            f"    {init}\n"                                               # 10
            "    s.send(1)\n"                                             # 11
            "}\n"
        ))
        assert _hints(edges, "send") == {11: "TestStore"}

    def test_controls(self, tmp_path: Path) -> None:
        """The closure in parentheses is one call already (typed before and
        after); a callee the run does not type leaves the local untyped."""
        edges = _edges(tmp_path / "c", STORE + (
            "func go() {\n"                                                        # 9
            "    let p = TestStore(initialState: 1, reducer: { Feature() })\n"     # 10
            "    p.send(1)\n"                                                      # 11
            "    let u = unknownFactory(initialState: 1) { Feature() }\n"          # 12
            "    u.send(2)\n"                                                      # 13
            "}\n"
        ))
        assert _hints(edges, "send") == {11: "TestStore", 13: None}


class TestTheConstructionIsOneCall:
    def test_the_init_is_chosen_with_the_closures(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "i", STORE + (
            "func go() {\n"                                                        # 9
            "    let a = TestStore(initialState: 1) { Feature() }\n"               # 10
            "    let b = TestStore(initialState: 1)\n"                             # 11
            "    let c = TestStore(initialState: 1) { Feature() } withDependencies: { }\n"  # 12
            "    let d = TestStore(initialState: 1, reducer: { Feature() })\n"     # 13
            "    TestStore(initialState: 1) { Feature() }\n"                       # 14
            "}\n"
        ))
        # One init edge per site, each on the init the WHOLE call binds.
        assert _constructions(edges) == {
            10: [INIT_CLOSURE],
            11: [INIT_PLAIN],
            12: [INIT_TWO_CLOSURES],
            13: [INIT_CLOSURE],
            14: [INIT_CLOSURE],
        }

    def test_a_member_initialiser_constructs_and_records_its_callee(
        self, tmp_path: Path,
    ) -> None:
        result = _analyze(tmp_path / "m", STORE + (
            "final class Holder {\n"                                               # 9
            "    let store = TestStore(initialState: 1) { Feature() }\n"           # 10
            "    let plain = TestStore(initialState: 1)\n"                         # 11
            "    func go() { store.send(1) }\n"                                    # 12
            "}\n"
        ))
        assert _constructions(result.edges) == {10: [INIT_CLOSURE], 11: [INIT_PLAIN]}
        assert _hints(result.edges, "send") == {12: "TestStore"}
        cf = {s.name: (s.meta or {}).get("constructed_from") for s in result.symbols
              if s.name in ("Holder.store", "Holder.plain")}
        assert cf == {"Holder.store": "TestStore", "Holder.plain": "TestStore"}

    def test_a_member_is_typed_in_another_file(self, tmp_path: Path) -> None:
        """Pass 1's field registry reads the same initialiser: an extension in
        another file sees ``store`` typed."""
        edges = _edges(tmp_path / "x", STORE + (
            "final class Holder {\n"
            "    let store = TestStore(initialState: 1) { Feature() }\n"
            "    let other = unknownFactory(initialState: 1) { Feature() }\n"
            "}\n"
        ), extra={"b.swift": (
            "extension Holder {\n"
            "    func go() {\n"
            "        store.send(1)\n"                                              # 3
            "        other.send(2)\n"                                              # 4
            "    }\n"
            "}\n"
        )})
        assert _hints(edges, "send") == {3: "TestStore", 4: None}


class TestAMethodCallSoWrittenIsOneCall:
    def test_argument_count_and_receiver(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "a", STORE + (
            "func go(t: TestStore) {\n"                                            # 9
            "    let s = t.make(a: 1) { 2 }\n"                                     # 10
            "    s.send(1)\n"                                                      # 11
            "    t.make(a: 1) { 2 }\n"                                             # 12
            "}\n"
        ))
        made = _calls(edges, "make")
        assert sorted(((e.line, (e.meta or {}).get("argument_count"),
                        (e.meta or {}).get("receiver_type_hint")) for e in made),
                      key=lambda r: r[0] or 0) == [
            (10, 2, "TestStore"), (12, 2, "TestStore"),
        ]
        # ``make`` returns ``TestStore`` (the registry): the local is typed.
        assert _hints(edges, "send") == {11: "TestStore"}

    def test_a_chain_on_the_whole_call(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "c", STORE + (
            "func go() {\n"                                                        # 9
            "    let v = TestStore(initialState: 1) { Feature() }.make(a: 1) { 3 }\n"  # 10
            "    v.send(1)\n"                                                      # 11
            "}\n"
        ))
        assert [(e.line, (e.meta or {}).get("receiver_type_hint"),
                 (e.meta or {}).get("argument_count"))
                for e in _calls(edges, "make")] == [(10, "TestStore", 2)]
        assert _hints(edges, "send") == {11: "TestStore"}
        assert _constructions(edges)[10] == [INIT_CLOSURE]

    def test_an_implicit_member_initialiser(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "im", STORE + (
            "func go() {\n"                                                        # 9
            "    let s: TestStore = .make(a: 1) { 2 }\n"                           # 10
            "    s.send(1)\n"                                                      # 11
            "}\n"
        ))
        assert [(e.line, (e.meta or {}).get("argument_count"))
                for e in _calls(edges, "make")] == [(10, 2)]


class TestACallOfNoNamedCallee:
    """A call of a closure literal or of a call's result names no callee: it is
    reported by no edge and types nothing (the lines were marked unreachable)."""

    def test_immediately_invoked_closure_and_call_of_a_call(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "n", STORE + (
            "func mk() -> () -> TestStore { return { TestStore(initialState: 1) } }\n"  # 9
            "func go() {\n"                                                        # 10
            "    let x = { TestStore(initialState: 1) }()\n"                       # 11
            "    x.send(1)\n"                                                      # 12
            "    let y = mk()()\n"                                                 # 13
            "    y.send(2)\n"                                                      # 14
            "    _ = { print(1) }()\n"                                             # 15
            "}\n"
        ))
        assert _hints(edges, "send") == {12: None, 14: None}
        assert not [e for e in edges if e.edge_type == "calls" and e.dst.endswith("::unresolved")]

    def test_what_is_not_a_split_call(self, tmp_path: Path) -> None:
        """A closure after a SUBSCRIPT (``handlers[0] { }``) or after a
        parenthesised expression (``(T(a: 1)) { }``, which calls the value) is
        not the trailing closure of a call: no construction, no callee. A
        closure after a call of a call's result belongs to that outer call,
        which names no callee; the inner ``mk()`` is still read, once."""
        edges = _edges(tmp_path / "ns", STORE + (
            "func mk() -> () -> () -> Int { return { { 1 } } }\n"                 # 9
            "func go(handlers: [Int]) {\n"                                         # 10
            "    let h = handlers[0] { 1 }\n"                                      # 11
            "    let p = (TestStore(initialState: 1)) { 1 }\n"                     # 12
            "    let q = mk()() { 1 }\n"                                           # 13
            "}\n"
        ))
        assert _constructions(edges) == {12: [INIT_PLAIN]}
        assert not [e for e in edges if e.edge_type == "calls" and "handlers" in e.dst]
        assert [e.line for e in edges if e.edge_type == "calls" and ":mk:" in e.dst] == [13]

    def test_the_line_is_the_callees(self, tmp_path: Path) -> None:
        """An ``await`` on the line before lands inside the outer node; the call
        is on the callee's line, as in the one-node shape."""
        edges = _edges(tmp_path / "ln", STORE + (
            "func go() async {\n"                                                  # 9
            "    let s = await\n"                                                  # 10
            "        TestStore(initialState: 1) { Feature() }\n"                   # 11
            "    s.send(1)\n"                                                      # 12
            "}\n"
        ))
        assert _constructions(edges) == {11: [INIT_CLOSURE]}
        assert _hints(edges, "send") == {12: "TestStore"}
