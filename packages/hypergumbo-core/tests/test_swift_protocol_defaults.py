# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/protocol_defaults.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A Swift protocol requirement and its default implementation (WI-volul).

``protocol P { func f() }`` and ``extension P { func f() { .. } }`` are two
declarations of one name and one signature. A call on a value of protocol
type binds the REQUIREMENT, the declaration on the receiver's static type, as
an interface call does in Java and Kotlin (owner, 2026-12-06); before, the two
tied and the call stayed unresolved. A call on a value of a CONCRETE type that
declares no ``f`` runs the default in Swift, not the requirement: it keeps the
tie it had.

The pass tests run the Swift analyzer, the containment and inheritance
linkers and the inherited-calls pass across files. Each test asserts the shape reaches the
rule (the stub states what the walk starts from), and has a control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from hypergumbo_core.construction import ConstructionWorld
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.overload_arity import PARAMETERS_KEY, parameter_entry
from hypergumbo_core.protocol_defaults import (
    default_implementations, is_protocol, is_requirement, requirement_standing_for,
    supplies_defaults_in_extensions,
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
