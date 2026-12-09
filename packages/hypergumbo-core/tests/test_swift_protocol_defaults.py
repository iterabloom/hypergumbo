# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/protocol_defaults.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/type_hierarchy.py
"""A Swift protocol requirement and its default implementation (WI-volul).

``protocol P { func f() }`` and ``extension P { func f() { .. } }`` are two
declarations of one name and one signature. A call on a value of protocol
type binds the REQUIREMENT, the declaration on the receiver's static type, as
an interface call does in Java and Kotlin (owner, 2026-12-06); before, the two
tied and the call stayed unresolved. A call on a value of a CONCRETE type that
declares no ``f`` runs the default in Swift, not the requirement: it keeps the
tie it had. The requirement has a ``dispatches_to`` edge to each of its
default implementations (the type-hierarchy linker), so a default reached only
through its requirement is not dead code.

The pass tests run the Swift analyzer, the containment and inheritance
linkers and the inherited-calls pass across files. Each test asserts the shape reaches the
rule (the stub states what the walk starts from), and has a control.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Optional

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, run_behavior_map
from hypergumbo_core.construction import ConstructionWorld
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.linkers.type_hierarchy import link_type_hierarchy
from hypergumbo_core.overload_arity import PARAMETERS_KEY, parameter_entry
from hypergumbo_core.protocol_defaults import (
    default_implementations, is_protocol, is_requirement, requirement_standing_for,
    return_type_written, supplies_defaults_in_extensions,
)
from hypergumbo_lang_mainstream.swift import analyze_swift


def _linked(
    tmp_path: Path, files: dict[str, str],
) -> tuple[dict[str, Symbol], list[Edge], list[Edge], LinkerResult]:
    """The Swift analyzer, then the containment and inheritance linkers and
    the inherited-calls pass: the symbols, the analyzer's stubs, every edge,
    and the pass's result."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    result = analyze_swift(tmp_path)
    edges = list(result.edges)
    stubs = [e for e in edges if not e.is_resolved]
    passed: LinkerResult | None = None
    for link in (link_containment, link_inheritance, link_inherited_calls):
        passed = link(LinkerContext(
            repo_root=tmp_path, symbols=result.symbols, edges=edges,
            import_scopes=result.import_scopes,
        ))
        edges += passed.edges
    assert passed is not None
    return {s.id: s for s in result.symbols}, stubs, edges, passed


def _at(symbols: dict[str, Symbol], edges: list[Edge], caller: str) -> list[str]:
    """``name@line`` of every resolved ``calls`` target of ``caller``."""
    return sorted(
        f"{symbols[e.dst].name}@{symbols[e.dst].span.start_line}"
        for e in edges
        if e.is_resolved and e.edge_type == "calls" and e.dst in symbols
        and symbols[e.src].name == caller
    )


def _refused(
    symbols: dict[str, Symbol], stubs: list[Edge], passed: LinkerResult, caller: str,
) -> list[str]:
    """``name@line`` of the candidates the pass states on ``caller``'s stub."""
    ids = {e.id for e in stubs if symbols.get(e.src) is not None and symbols[e.src].name == caller}
    return sorted(
        f"{symbols[c].name}@{symbols[c].span.start_line}"
        for stub_id, tied in passed.refused if stub_id in ids for c in tied
    )


def _stub(symbols: dict[str, Symbol], stubs: list[Edge], caller: str) -> dict[str, Any]:
    """The meta of ``caller``'s one call stub."""
    found = [e for e in stubs if symbols.get(e.src) is not None and symbols[e.src].name == caller]
    assert len(found) == 1, caller
    return found[0].meta or {}


_P = """\
protocol P {
    func f()
    func g(x: Int)
}
extension P {
    func f() { }
    func helper() { }
    func viaP() { f() }
}
"""

_S = """\
struct S: P {
    func g(x: Int) {}
}
protocol Q: P {}
extension Q {
    func viaQ() { f() }
}
func useP(p: P) { p.f() }
func useS(s: S) { s.f() }
func useQ(q: Q) { q.f() }
func useH(p: P) { p.helper() }
"""


class TestACallOnAProtocolValueBindsTheRequirement:
    def test_a_receiver_typed_as_the_protocol(self, tmp_path: Path) -> None:
        symbols, stubs, edges, passed = _linked(tmp_path, {"P.swift": _P, "S.swift": _S})
        # Reach: the call states the protocol as its receiver's type.
        assert _stub(symbols, stubs, "useP").get("receiver_type_hint") == "P"
        assert _at(symbols, edges, "useP") == ["P.f@2"]
        assert _refused(symbols, stubs, passed, "useP") == []
        drawn = next(e for e in edges if e.is_resolved and e.edge_type == "calls"
                     and symbols[e.src].name == "useP")
        assert drawn.resolved_by == "receiver_type" and drawn.confidence == 0.85
        # Control: an extension member that is no default binds directly.
        assert _at(symbols, edges, "useH") == ["P.helper@7"]

    def test_a_bare_call_in_the_protocols_extension(self, tmp_path: Path) -> None:
        symbols, stubs, edges, _ = _linked(tmp_path, {"P.swift": _P, "S.swift": _S})
        assert _stub(symbols, stubs, "P.viaP").get("enclosing_class") == "P"
        assert _at(symbols, edges, "P.viaP") == ["P.f@2"]

    def test_a_refining_protocol_dispatches_through_the_requirement(self, tmp_path: Path) -> None:
        symbols, stubs, edges, _ = _linked(tmp_path, {"P.swift": _P, "S.swift": _S})
        assert _stub(symbols, stubs, "useQ").get("receiver_type_hint") == "Q"
        assert _at(symbols, edges, "useQ") == ["P.f@2"]
        assert _at(symbols, edges, "Q.viaQ") == ["P.f@2"]

    def test_control_a_concrete_receiver_keeps_the_tie(self, tmp_path: Path) -> None:
        """``s.f()`` with ``S`` declaring no ``f`` runs the default in Swift:
        it must not move to the requirement; it stays as it was, a tie."""
        symbols, stubs, edges, passed = _linked(tmp_path, {"P.swift": _P, "S.swift": _S})
        assert _stub(symbols, stubs, "useS").get("receiver_type_hint") == "S"
        assert _at(symbols, edges, "useS") == []
        assert _refused(symbols, stubs, passed, "useS") == ["P.f@2", "P.f@6"]

    def test_control_a_member_that_is_no_default_keeps_the_tie(self, tmp_path: Path) -> None:
        """An extension overload of the requirement's labels for another
        type is another function: the call stays among the three."""
        protocol = (
            "protocol P {\n    func put(_ v: Int)\n}\n"
            "extension P {\n    func put(_ v: Int) {}\n    func put(_ v: String) {}\n}\n"
        )
        use = "func use(p: P, v: Int) { p.put(v) }\n"
        symbols, stubs, edges, passed = _linked(tmp_path, {"P.swift": protocol, "U.swift": use})
        assert _stub(symbols, stubs, "use").get("receiver_type_hint") == "P"
        assert _at(symbols, edges, "use") == []
        assert _refused(symbols, stubs, passed, "use") == ["P.put@2", "P.put@5", "P.put@6"]

    def test_control_two_requirements_keep_the_tie(self, tmp_path: Path) -> None:
        protocol = (
            "protocol P {\n    func put(_ v: Int)\n    func put(_ v: String)\n}\n"
            "extension P {\n    func put(_ v: Int) {}\n}\n"
        )
        use = "func use(p: P, v: Int) { p.put(v) }\n"
        symbols, stubs, edges, passed = _linked(tmp_path, {"P.swift": protocol, "U.swift": use})
        assert _at(symbols, edges, "use") == []
        assert _refused(symbols, stubs, passed, "use") == ["P.put@2", "P.put@3", "P.put@6"]

    def test_a_pair_already_held_is_not_drawn_again(self, tmp_path: Path) -> None:
        """Two sites of one (caller, requirement) pair: the first is drawn,
        the second is stated consumed against it, as any Site's second site
        of a pair is."""
        use = "func use(p: P) {\n    p.f()\n    p.f()\n}\n"
        symbols, stubs, edges, passed = _linked(tmp_path, {"P.swift": _P, "U.swift": use})
        sites = [e for e in stubs if symbols[e.src].name == "use"]
        assert sorted(e.line for e in sites) == [2, 3]
        assert _at(symbols, edges, "use") == ["P.f@2"]
        requirement = next(s for s in symbols.values() if s.name == "P.f" and s.span.start_line == 2)
        assert [c for c in passed.consumed if c[1] == requirement.id] == [
            (max(sites, key=lambda e: e.line).id, requirement.id),
        ]


# ---------------------------------------------------------------------------
# The pairing rule, on symbols.
# ---------------------------------------------------------------------------


def _symbol(name: str, kind: str, lines: tuple[int, int], *, path: str = "P.swift",
            qualified: Optional[str] = None, labels: Optional[list[Optional[str]]] = None,
            types: Optional[list[str]] = None, static: bool = False,
            language: str = "swift") -> Symbol:
    meta: dict[str, Any] = {}
    if labels is not None:
        meta["arg_labels"] = labels
        meta[PARAMETERS_KEY] = [
            parameter_entry(label or f"p{i}", (types or [])[i] if types else "Int")
            for i, label in enumerate(labels)
        ]
    if static:
        meta["static"] = True
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=qualified or name,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=80),
        origin="test", origin_run_id="test-run", meta=meta,
    )


def _world(*types: Symbol, modules: Optional[dict[str, str]] = None) -> ConstructionWorld:
    """A world over ``types``; ``modules``: path -> module, every file seeing
    only its own module."""
    by_name: dict[str, list[Symbol]] = {}
    for t in types:
        by_name.setdefault(t.name.rsplit(".", 1)[-1], []).append(t)
    module_of = (modules or {}).get

    def chain(symbol: Symbol) -> str:
        module = module_of(symbol.path)
        qualified = symbol.qualified_name or symbol.name
        return qualified[len(module) + 1:] if module and qualified.startswith(f"{module}.") else qualified

    return ConstructionWorld(
        types_named=lambda name: by_name.get(name, []),
        initializers_named=lambda name: [],
        chain=chain,
        sees=lambda a, b: module_of(a) == module_of(b),
        same_module=lambda a, b: module_of(a) == module_of(b),
    )


class TestWhichPairs:
    def test_swift_alone_supplies_defaults_in_extensions(self) -> None:
        assert supplies_defaults_in_extensions("swift")
        assert not supplies_defaults_in_extensions("kotlin")
        assert not is_protocol(_symbol("P", "protocol", (1, 3), language="kotlin"))
        assert not is_protocol(None)

    def test_a_requirement_is_written_in_the_protocols_body(self) -> None:
        protocol = _symbol("P", "protocol", (1, 3))
        requirement = _symbol("P.f", "method", (2, 2), labels=[])
        default = _symbol("P.f", "method", (5, 5), labels=[])
        assert is_requirement(requirement, protocol)
        assert not is_requirement(default, protocol)
        world = _world(protocol)
        assert default_implementations(requirement, protocol, [requirement, default], world) == [default]
        # Control: a member is no requirement of a struct.
        holder = _symbol("P", "struct", (1, 3))
        assert not is_requirement(requirement, holder)
        assert default_implementations(requirement, holder, [default], world) == []

    def test_the_signature_must_be_the_requirements(self) -> None:
        protocol = _symbol("P", "protocol", (1, 3))
        requirement = _symbol("P.f", "method", (2, 2), labels=["x"], types=["Int"])
        world = _world(protocol)
        same = _symbol("P.f", "method", (5, 5), labels=["x"], types=[" Int "])
        other_label = _symbol("P.f", "method", (6, 6), labels=["y"], types=["Int"])
        other_type = _symbol("P.f", "method", (7, 7), labels=["x"], types=["String"])
        static = _symbol("P.f", "method", (8, 8), labels=["x"], types=["Int"], static=True)
        other_name = _symbol("P.g", "method", (9, 9), labels=["x"], types=["Int"])
        found = default_implementations(
            requirement, protocol, [same, other_label, other_type, static, other_name], world,
        )
        assert found == [same]

    def test_an_extension_of_another_chain_is_no_default(self) -> None:
        protocol = _symbol("P", "protocol", (1, 3))
        requirement = _symbol("P.f", "method", (2, 2), labels=[])
        refining = _symbol("Q.f", "method", (5, 5), qualified="Q.f", labels=[])
        assert default_implementations(requirement, protocol, [refining], _world(protocol)) == []

    def test_two_protocols_of_one_chain_the_extensions_file_names_one(self) -> None:
        """One protocol declared in modules ``A`` and ``B``: a member in
        ``B``'s twin's body is ``B``'s requirement, and an extension in a file
        of ``A`` extends ``A``'s."""
        mod = {"A/P.swift": "A", "B/P.swift": "B", "A/E.swift": "A", "B/E.swift": "B"}
        pa = _symbol("P", "protocol", (1, 3), path="A/P.swift", qualified="A.P")
        pb = _symbol("P", "protocol", (1, 3), path="B/P.swift", qualified="B.P")
        ra = _symbol("P.f", "method", (2, 2), path="A/P.swift", qualified="A.P.f", labels=[])
        rb = _symbol("P.f", "method", (2, 2), path="B/P.swift", qualified="B.P.f", labels=[])
        da = _symbol("P.f", "method", (2, 2), path="A/E.swift", qualified="A.P.f", labels=[])
        db = _symbol("P.f", "method", (2, 2), path="B/E.swift", qualified="B.P.f", labels=[])
        world = _world(pa, pb, modules=mod)
        assert default_implementations(ra, pa, [rb, da, db], world) == [da]
        assert default_implementations(rb, pb, [ra, da, db], world) == [db]

    def test_which_of_a_tie_stands(self) -> None:
        protocol = _symbol("P", "protocol", (1, 3))
        requirement = _symbol("P.f", "method", (2, 2), labels=[])
        first = _symbol("P.f", "method", (5, 5), labels=[])
        second = _symbol("P.f", "method", (9, 9), labels=[])
        world = _world(protocol)
        assert requirement_standing_for([requirement, first, second], protocol, world) is requirement
        # Controls: no default beside it, no requirement, a member no default.
        assert requirement_standing_for([requirement], protocol, world) is None
        assert requirement_standing_for([first, second], protocol, world) is None
        stranger = _symbol("P.f", "method", (7, 7), labels=["x"])
        assert requirement_standing_for([requirement, first, stranger], protocol, world) is None


# ---------------------------------------------------------------------------
# The dispatch edge from a requirement to its defaults.
# ---------------------------------------------------------------------------


def _dispatched(tmp_path: Path, files: dict[str, str]) -> tuple[dict[str, Symbol], list[Edge]]:
    """The run of :func:`_linked`, then the type-hierarchy linker: the symbols
    and its ``dispatches_to`` edges."""
    symbols, _, edges, _ = _linked(tmp_path, files)
    result = analyze_swift(tmp_path)
    drawn = link_type_hierarchy(LinkerContext(
        repo_root=tmp_path, symbols=list(symbols.values()), edges=edges,
        import_scopes=result.import_scopes,
    )).edges
    return symbols, [e for e in drawn if e.edge_type == "dispatches_to"]


def _pairs(symbols: dict[str, Symbol], edges: list[Edge]) -> list[tuple[str, str]]:
    def at(symbol_id: str) -> str:
        symbol = symbols[symbol_id]
        return f"{symbol.name}@{symbol.path}:{symbol.span.start_line}"
    return sorted((at(e.src), at(e.dst)) for e in edges)


class TestTheRequirementDispatchesToItsDefaults:
    def test_with_no_conforming_type(self, tmp_path: Path) -> None:
        """Reach: no type conforms, so no inheritance edge exists; the edge is
        drawn all the same, with the conventions of a dispatch to a
        conforming type's implementation."""
        protocol = "protocol P {\n    func f()\n}\n"
        extension = "extension P {\n    func f() {}\n    func helper() {}\n}\n"
        symbols, edges = _dispatched(tmp_path, {"P.swift": protocol, "E.swift": extension})
        assert _pairs(symbols, edges) == [("P.f@P.swift:2", "P.f@E.swift:2")]
        edge = edges[0]
        assert edge.evidence_type == "type_hierarchy"
        assert edge.confidence == 0.85 and edge.rank_score == 0.85
        assert edge.derived_from is not None
        assert [symbols[i].name for i in edge.derived_from] == ["P.f", "P.f", "P"]
        assert edge.line == 2

    def test_beside_the_conforming_types_implementation(self, tmp_path: Path) -> None:
        symbols, edges = _dispatched(tmp_path, {
            "P.swift": "protocol P {\n    func f()\n}\nextension P {\n    func f() {}\n}\n",
            "S.swift": "struct S: P {\n    func f() {}\n}\n",
        })
        assert ("P.f@P.swift:2", "P.f@P.swift:5") in _pairs(symbols, edges)
        assert ("P.f@P.swift:2", "S.f@S.swift:2") in _pairs(symbols, edges)

    def test_two_conditional_extensions_each_get_one(self, tmp_path: Path) -> None:
        protocol = (
            "protocol P {\n    func f()\n}\n"
            "extension P where Self: Equatable {\n    func f() {}\n}\n"
            "extension P where Self: Hashable {\n    func f() {}\n}\n"
        )
        symbols, edges = _dispatched(tmp_path, {"P.swift": protocol})
        assert _pairs(symbols, edges) == [
            ("P.f@P.swift:2", "P.f@P.swift:5"), ("P.f@P.swift:2", "P.f@P.swift:8"),
        ]
        assert all(abs((e.rank_score or 0) - 0.85 / 2 ** 0.5) < 1e-9 for e in edges)

    def test_a_default_in_a_test_file_ranks_low(self, tmp_path: Path) -> None:
        symbols, edges = _dispatched(tmp_path, {
            "Sources/P.swift": "protocol P {\n    func f()\n}\n",
            "Tests/PTests.swift": "extension P {\n    func f() {}\n}\n",
        })
        assert len(edges) == 1 and edges[0].rank_score == 0.30

    def test_control_no_edge_to_what_is_no_default(self, tmp_path: Path) -> None:
        """An extension member of another signature is no default of
        ``P.f``. A refining protocol's extension member is not paired here
        either; the hierarchy walk already reaches it, as a child type's
        member of the name (``Q`` extends ``P``): those edges, older than
        this rule, name inheritance edges in ``derived_from``; no edge of
        this rule (which names the protocol, a symbol) is drawn."""
        protocol = (
            "protocol P {\n    func f(_ v: Int)\n}\n"
            "extension P {\n    func f(_ v: String) {}\n    func g() {}\n}\n"
            "protocol Q: P {}\n"
            "extension Q {\n    func f(_ v: Int) {}\n}\n"
        )
        symbols, edges = _dispatched(tmp_path, {"P.swift": protocol})
        assert ("P.f@P.swift:2", "Q.f@P.swift:10") in _pairs(symbols, edges)
        assert ("P.f@P.swift:2", "P.f@P.swift:5") not in _pairs(symbols, edges)
        assert [e for e in edges if any(i in symbols for i in (e.derived_from or [])[2:])] == []


class TestTheReturnTypeIsPartOfThePair:
    """A member of the requirement's labels and parameter types that returns
    another type cannot witness it (the review's ``fx/a7``)."""

    _OTHER_RETURN = (
        "protocol P {\n    func value() -> Int\n}\n"
        "extension P {\n    func value() -> String { \"\" }\n}\n"
    )

    def test_no_dispatch_edge_and_the_call_stays_open(self, tmp_path: Path) -> None:
        use = "func use(p: P) -> String { let s: String = p.value(); return s }\n"
        symbols, stubs, edges, passed = _linked(
            tmp_path / "linked", {"P.swift": self._OTHER_RETURN, "U.swift": use},
        )
        # Reach: the call states the protocol as its receiver's type, and the
        # two members are its candidates.
        assert _stub(symbols, stubs, "use").get("receiver_type_hint") == "P"
        assert _at(symbols, edges, "use") == []
        assert _refused(symbols, stubs, passed, "use") == ["P.value@2", "P.value@5"]
        symbols, drawn = _dispatched(tmp_path / "dispatched", {"P.swift": self._OTHER_RETURN})
        assert _pairs(symbols, drawn) == []

    def test_control_self_qualified_return_type_is_one_type(self, tmp_path: Path) -> None:
        """Alamofire's ``-> SerializedObject`` requirement and its default's
        ``-> Self.SerializedObject``: one return type, paired."""
        protocol = (
            "protocol P {\n    associatedtype Value\n    func value() -> Value\n}\n"
            "extension P {\n    func value() -> Self.Value { fatalError() }\n}\n"
        )
        symbols, drawn = _dispatched(tmp_path, {"P.swift": protocol})
        assert _pairs(symbols, drawn) == [("P.value@P.swift:3", "P.value@P.swift:6")]

    def test_the_written_return_type(self) -> None:
        def declaring(meta: Optional[dict[str, Any]]) -> Symbol:
            return Symbol(
                id="swift:T.swift:1-1:P.f:method", name="P.f", kind="method",
                language="swift", path="T.swift",
                span=Span(start_line=1, end_line=1, start_col=0, end_col=1),
                origin="test", origin_run_id="test-run", meta=meta,
            )

        assert return_type_written(declaring({"return_type": "[String: Int]"})) == "[String:Int]"
        assert return_type_written(declaring({"return_type": "Self.Value"})) == "Value"
        assert return_type_written(declaring({"return_type": "(Int) -> Int"})) == "(Int)->Int"
        assert return_type_written(declaring({})) == return_type_written(declaring(None)) == ""
        assert return_type_written(declaring({"return_type": "Void"})) == ""
        assert return_type_written(declaring({"return_type": "( )"})) == ""
        assert return_type_written(declaring({"return_type": "Swift.Void"})) == "Swift.Void"

    def test_void_and_no_arrow_are_one_return_type(self, tmp_path: Path) -> None:
        """The re-check's ``fx/p_rt`` ``v1`` / ``v2`` / ``v3``: a requirement
        and a default that return nothing, one by writing no arrow and the
        other ``-> Void`` or ``-> ()``, are paired."""
        protocol = (
            "protocol P {\n    func v1()\n    func v2() -> Void\n    func v3() -> ()\n}\n"
            "extension P {\n    func v1() -> Void { }\n    func v2() { }\n"
            "    func v3() -> Void { }\n}\n"
        )
        symbols, drawn = _dispatched(tmp_path, {"P.swift": protocol})
        assert _pairs(symbols, drawn) == [
            ("P.v1@P.swift:2", "P.v1@P.swift:7"),
            ("P.v2@P.swift:3", "P.v2@P.swift:8"),
            ("P.v3@P.swift:4", "P.v3@P.swift:9"),
        ]

    def test_control_other_spellings_of_one_type_stay_unpaired(self, tmp_path: Path) -> None:
        """``[Int]`` / ``Array<Int>`` and ``Int?`` / ``Optional<Int>`` are one
        type each, and are not paired (a limit: the call stays a tie)."""
        protocol = (
            "protocol P {\n    func arr() -> [Int]\n    func opt() -> Int?\n}\n"
            "extension P {\n    func arr() -> Array<Int> { [] }\n"
            "    func opt() -> Optional<Int> { nil }\n}\n"
        )
        symbols, drawn = _dispatched(tmp_path, {"P.swift": protocol})
        assert _pairs(symbols, drawn) == []


GREETER = """\
protocol Greeter {
    func greet()
}
extension Greeter {
    func greet() { helperOfDefault() }
    func helperOfDefault() {}
    func unusedHelper() {}
}
struct Plain: Greeter {}
"""


def test_a_default_reached_through_its_requirement_is_not_dead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """``g.greet()`` on a ``Greeter`` binds the requirement; the default and
    what it calls are reached through the dispatch edge. Control: an
    extension member nothing calls is listed."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "P.swift").write_text(GREETER)
    (repo / "main.swift").write_text("let g: Greeter = Plain()\ng.greet()\n")
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    graph = json.loads(out.read_text())
    # Reach: the call binds the requirement, and only the dispatch edge
    # leads on to the default.
    requirement, default = (f"swift:P.swift:{n}-{n}:Greeter.greet:method" for n in (2, 5))
    assert any(e["type"] == "calls" and e["dst"] == requirement for e in graph["edges"])
    assert [
        e["src"] for e in graph["edges"] if e["dst"] == default and e["type"] != "contains"
    ] == [requirement]
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(repo), input=str(out), format="json", seeds="entrypoints", min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    dead = sorted(c["name"] for c in json.loads(capsys.readouterr().out)["dead_candidates"])
    assert dead == ["Greeter.unusedHelper"]


def test_a_member_filed_under_no_tied_name_has_no_owner() -> None:
    """``_owner_of`` answers ``None``, not ``StopIteration``, for a member the
    index files under none of the names."""
    from hypergumbo_core.linkers.inherited_calls import _owner_of
    from hypergumbo_core.linkers.type_hierarchy import build_method_index

    assert _owner_of(build_method_index([], {}, {}), {"f"}, "swift:x:1-1:P.f:method") is None


class TestAnAsyncMemberWitnessesNoSynchronousRequirement:
    """An ``async`` member of the requirement's signature is no default of a
    synchronous requirement (the review's ``fx/a8``); a synchronous member
    may witness an ``async`` requirement (SE-0296)."""

    _ASYNC_DEFAULT = (
        "protocol Chan {\n    func write(_ v: Int) -> Int\n}\n"
        "extension Chan {\n    func write(_ v: Int) async -> Int { 0 }\n}\n"
    )

    def test_no_dispatch_edge_and_the_calls_stay_open(self, tmp_path: Path) -> None:
        use = (
            "func useAsync(c: Chan) async -> Int { await c.write(1) }\n"
            "func useSync(c: Chan) -> Int { c.write(1) }\n"
        )
        symbols, stubs, edges, passed = _linked(
            tmp_path / "linked", {"Chan.swift": self._ASYNC_DEFAULT, "U.swift": use},
        )
        for caller in ("useAsync", "useSync"):
            assert _stub(symbols, stubs, caller).get("receiver_type_hint") == "Chan"
            assert _at(symbols, edges, caller) == []
            assert _refused(symbols, stubs, passed, caller) == ["Chan.write@2", "Chan.write@5"]
        symbols, drawn = _dispatched(tmp_path / "dispatched", {"Chan.swift": self._ASYNC_DEFAULT})
        assert _pairs(symbols, drawn) == []

    def test_control_both_async_are_paired(self, tmp_path: Path) -> None:
        protocol = (
            "protocol Chan {\n    func write(_ v: Int) async -> Int\n}\n"
            "extension Chan {\n    func write(_ v: Int) async -> Int { 0 }\n}\n"
        )
        symbols, drawn = _dispatched(tmp_path, {"Chan.swift": protocol})
        assert _pairs(symbols, drawn) == [("Chan.write@Chan.swift:2", "Chan.write@Chan.swift:5")]

    def test_control_a_synchronous_default_of_an_async_requirement(self, tmp_path: Path) -> None:
        protocol = (
            "protocol Chan {\n    func write(_ v: Int) async -> Int\n}\n"
            "extension Chan {\n    func write(_ v: Int) -> Int { 0 }\n}\n"
        )
        symbols, drawn = _dispatched(tmp_path, {"Chan.swift": protocol})
        assert _pairs(symbols, drawn) == [("Chan.write@Chan.swift:2", "Chan.write@Chan.swift:5")]
