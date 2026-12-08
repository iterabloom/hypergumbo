# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/construction.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A Swift initializer delegation to an initializer of another file (WI-bajik).

``self.init(..)`` in an initializer and ``super.init(..)`` run an initializer
without constructing: a ``calls`` edge to the one initializer of the
delegated-to type that takes the call. The Swift analyzer binds one whose type
is declared in the call's own file; a type declared in another file reached
the pass as an unresolved ``calls -> init`` stub, which nothing answered. The
pass now answers it (``delegation_edges``): the enclosing type for
``self.init``, the superclass named first in the class's clause for
``super.init``, chosen by ``construction.initializers_taking`` (labels, count,
stated types; ``@_disfavoredOverload`` decides nothing), unresolved with its
candidates when several take it. As Swift's own rules say: a ``self.init``
is unresolved where the type's row of undeclared competitors (a struct's
memberwise init, a class's inherited inits) says another may take it, as for
a construction; a ``super.init`` runs only a DESIGNATED init of the
superclass (its body's non-``convenience`` ones, else the next class's up),
and is unresolved at a class the run does not declare.

Each test asserts the stub reaches the pass as a delegation, and has a control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.construction import initializers_taking
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_lang_mainstream.swift import analyze_swift


def _linked(
    tmp_path: Path, files: dict[str, str],
) -> tuple[dict[str, Symbol], list[Edge], list[Edge], LinkerResult]:
    """The Swift analyzer, the containment and inheritance linkers, the
    inherited-calls pass: symbols, the analyzer's stubs, every edge, the
    pass's result."""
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


def _runs(symbols: dict[str, Symbol], edges: list[Edge], path: str, line: int) -> list[str]:
    """``name@path:line`` of each resolved ``calls`` edge to an initializer
    drawn at ``path``:``line``."""
    return sorted(
        f"{symbols[e.dst].name}@{symbols[e.dst].path}:{symbols[e.dst].span.start_line}"
        for e in edges
        if e.is_resolved and e.edge_type == "calls" and e.dst in symbols
        and symbols[e.dst].kind == "constructor" and e.line == line
        and symbols[e.src].path == path
    )


def _delegation(symbols: dict[str, Symbol], stubs: list[Edge], path: str, line: int) -> dict[str, Any]:
    """The meta of the one ``init`` stub at ``path``:``line``: reach, the
    stub is what the analyzer writes for a delegation."""
    found = [
        e for e in stubs
        if symbols.get(e.src) is not None and symbols[e.src].path == path and e.line == line
        and (e.meta or {}).get("callee_name") == "init"
    ]
    assert len(found) == 1, (path, line)
    meta = found[0].meta or {}
    assert symbols[found[0].src].kind == "constructor"
    assert meta.get("enclosing_class") and not meta.get("qualifier")
    return meta


def _refused(passed: LinkerResult, stubs: list[Edge], symbols: dict[str, Symbol],
             path: str, line: int) -> list[str]:
    ids = {e.id for e in stubs if symbols.get(e.src) is not None
           and symbols[e.src].path == path and e.line == line}
    return sorted(
        f"{symbols[c].name}@{symbols[c].span.start_line}"
        for stub_id, tied in passed.refused if stub_id in ids for c in tied
    )


_BASE = """\
class Base {
    init(x: Int) {}
    init(y: Int) {}
}
class Root {
    init(r: Int) {}
}
class Mid: Root {
    init(m: Int) { super.init(r: m) }
}
struct Grown {
    init(g: Int) {}
}
struct Memberwise { let a: Int }
"""

_SUB = """\
class Sub: Base {
    init() { super.init(x: 1) }
}
class Leaf: Mid {
    init() { super.init(m: 1) }
}
extension Grown {
    init(h: String) { self.init(g: 0) }
    init(i: Int) { self.init(i: i) }
}
extension Memberwise {
    init(b: Int) { self.init(a: b) }
}
"""


class TestADelegationAcrossFilesBinds:
    def test_super_init_to_a_superclass_in_another_file(self, tmp_path: Path) -> None:
        """Alamofire's shape (``DataRequest: Request``, Source/Core)."""
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": _BASE, "Sub.swift": _SUB})
        assert _delegation(symbols, stubs, "Sub.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Sub.swift", 2) == ["Base.init@Base.swift:2"]
        drawn = next(e for e in edges if e.is_resolved and e.line == 2
                     and symbols[e.src].path == "Sub.swift" and e.edge_type == "calls")
        assert drawn.resolved_by == "own_type" and drawn.confidence == 0.90
        assert drawn.derived_from is not None and symbols[drawn.derived_from[1]].name == "Base"
        # Up a chain of repository classes.
        assert _runs(symbols, edges, "Sub.swift", 5) == ["Mid.init@Base.swift:9"]

    def test_control_in_one_file_the_analyzer_draws_the_same(self, tmp_path: Path) -> None:
        """The analyzer binds the delegation in the superclass's own file
        (``Mid``'s ``super.init(r:)``): the pass leaves that file's calls to
        it, and both land on one initializer."""
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": _BASE, "Sub.swift": _SUB})
        assert not [e for e in stubs if symbols[e.src].path == "Base.swift" and e.line == 9
                    and (e.meta or {}).get("callee_name") == "init"]
        assert _runs(symbols, edges, "Base.swift", 9) == ["Root.init@Base.swift:6"]

    def test_self_init_in_an_extension_in_another_file(self, tmp_path: Path) -> None:
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": _BASE, "Sub.swift": _SUB})
        assert not _delegation(symbols, stubs, "Sub.swift", 8).get("super_receiver")
        assert _runs(symbols, edges, "Sub.swift", 8) == ["Grown.init@Base.swift:12"]

    def test_control_self_init_never_runs_itself(self, tmp_path: Path) -> None:
        symbols, stubs, edges, passed = _linked(tmp_path, {"Base.swift": _BASE, "Sub.swift": _SUB})
        _delegation(symbols, stubs, "Sub.swift", 9)
        assert _runs(symbols, edges, "Sub.swift", 9) == []
        assert _refused(passed, stubs, symbols, "Sub.swift", 9) == []

    def test_control_a_memberwise_initializer_has_no_symbol(self, tmp_path: Path) -> None:
        """``self.init(a:)`` runs the memberwise initializer, which the run
        does not declare: no declared one takes the labels, nothing is drawn."""
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": _BASE, "Sub.swift": _SUB})
        _delegation(symbols, stubs, "Sub.swift", 12)
        assert _runs(symbols, edges, "Sub.swift", 12) == []


_CONVENIENCE = """\
class Base {
    init(x: Int) { }
}
class MidConv: Base {
    convenience init(x: String) { self.init(x: Int(x)!) }
}
class SubC: Base {
    convenience init(x: String) { self.init(x: Int(x)!) }
}
"""

_CONVENIENCE_USE = """\
class LeafConv: MidConv {
    init(v: Int) { super.init(x: v) }
}
extension SubC {
    convenience init(z: Int) { self.init(x: z) }
}
"""


class TestADelegationRunsWhatSwiftRuns:
    """The review's ``fx/b2``, ``fx/b3``, ``fx/b4``: an initializer the source
    does not declare may take a ``self.init``; ``super.init`` runs a
    designated one only."""

    def test_super_init_skips_the_superclass_convenience_init(self, tmp_path: Path) -> None:
        """``MidConv`` declares only a convenience ``init(x: String)``; it
        inherits ``Base.init(x: Int)``, the one ``super.init(x: v)`` runs."""
        symbols, stubs, edges, _ = _linked(
            tmp_path, {"A.swift": _CONVENIENCE, "B.swift": _CONVENIENCE_USE},
        )
        assert _delegation(symbols, stubs, "B.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "B.swift", 2) == ["Base.init@A.swift:2"]

    def test_self_init_with_an_inherited_designated_init_draws_nothing(
        self, tmp_path: Path,
    ) -> None:
        """``SubC``'s body declares only a convenience init, so it inherits
        ``Base.init(x: Int)``, which ``self.init(x: z)`` runs: the row says an
        undeclared initializer competes, and nothing is drawn (not
        ``SubC.init(x: String)``)."""
        symbols, stubs, edges, passed = _linked(
            tmp_path, {"A.swift": _CONVENIENCE, "B.swift": _CONVENIENCE_USE},
        )
        assert not _delegation(symbols, stubs, "B.swift", 5).get("super_receiver")
        assert _runs(symbols, edges, "B.swift", 5) == []
        assert _refused(passed, stubs, symbols, "B.swift", 5) == []

    def test_self_init_beside_the_memberwise_init_draws_nothing(self, tmp_path: Path) -> None:
        """``Point``'s body declares no init: it has the memberwise
        ``init(x: Double, y: Double)``, which inits written in an extension do
        not take away; each extension init's ``self.init(x:y:)`` runs it, not
        the other extension init (``fx/b3``)."""
        point = "struct Point { var x: Double; var y: Double }\n"
        ext = (
            "extension Point {\n"
            "    init(x: Int, y: Int) { self.init(x: Double(x), y: Double(y)) }\n"
            "    init(x: Float, y: Float) { self.init(x: Double(x), y: Double(y)) }\n"
            "}\n"
        )
        symbols, stubs, edges, passed = _linked(tmp_path, {"A.swift": point, "B.swift": ext})
        for line in (2, 3):
            _delegation(symbols, stubs, "B.swift", line)
            assert _runs(symbols, edges, "B.swift", line) == []
            assert _refused(passed, stubs, symbols, "B.swift", line) == []

    def test_control_a_struct_whose_body_declares_the_init(self, tmp_path: Path) -> None:
        """The same calls on a struct whose body declares ``init(x:y:)``:
        no memberwise init, and the body's is drawn."""
        point = (
            "struct Point {\n    var x: Double; var y: Double\n"
            "    init(x: Double, y: Double) { self.x = x; self.y = y }\n}\n"
        )
        ext = (
            "extension Point {\n"
            "    init(x: Int, y: Int) { self.init(x: Double(x), y: Double(y)) }\n"
            "}\n"
        )
        symbols, stubs, edges, _ = _linked(tmp_path, {"A.swift": point, "B.swift": ext})
        _delegation(symbols, stubs, "B.swift", 2)
        assert _runs(symbols, edges, "B.swift", 2) == ["Point.init@A.swift:3"]

    def test_a_designated_init_under_a_library_class_binds(self, tmp_path: Path) -> None:
        """``ObjBase: NSObject`` declares a designated ``init(x:)``, so it
        inherits none of ``NSObject``'s: ``super.init(x: 1)`` runs it (``fx/b4``)."""
        base = "import Foundation\nclass ObjBase: NSObject {\n    init(x: Int) { super.init() }\n}\n"
        sub = "class ObjSub: ObjBase {\n    init() { super.init(x: 1) }\n}\n"
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": base, "Sub.swift": sub})
        assert _delegation(symbols, stubs, "Sub.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Sub.swift", 2) == ["ObjBase.init@Base.swift:3"]

    def test_control_a_superclass_declaring_none_under_a_library_class(
        self, tmp_path: Path,
    ) -> None:
        """``Base: NSObject`` declares no designated init: it inherits
        ``NSObject``'s, which the run does not see, and nothing is drawn;
        its convenience init is no candidate."""
        base = (
            "import Foundation\nclass Base: NSObject {\n"
            "    convenience init(x: Int) { self.init() }\n}\n"
        )
        sub = "class Sub: Base {\n    init(y: Int) { super.init(x: y) }\n}\n"
        symbols, stubs, edges, passed = _linked(tmp_path, {"Base.swift": base, "Sub.swift": sub})
        assert _delegation(symbols, stubs, "Sub.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Sub.swift", 2) == []
        assert _refused(passed, stubs, symbols, "Sub.swift", 2) == []


class TestADelegationStaysOpen:

    def test_a_library_superclass(self, tmp_path: Path) -> None:
        sub = "import UIKit\nclass Sub: UIViewController {\n    init() { super.init(nibName: nil, bundle: nil) }\n}\n"
        symbols, stubs, edges, _ = _linked(tmp_path, {"Sub.swift": sub, "Other.swift": "class X {}\n"})
        assert _delegation(symbols, stubs, "Sub.swift", 3).get("super_receiver") is True
        assert _runs(symbols, edges, "Sub.swift", 3) == []

    def test_several_initializers_take_it(self, tmp_path: Path) -> None:
        """Two initializers the count and labels leave alike: unresolved,
        both stated as candidates; ``@_disfavoredOverload`` decides nothing."""
        base = (
            "class Base {\n    init(_ v: Int) {}\n"
            "    @_disfavoredOverload init(_ v: String) {}\n}\n"
        )
        sub = "class Sub: Base {\n    init() { super.init(1) }\n}\n"
        symbols, stubs, edges, passed = _linked(tmp_path, {"Base.swift": base, "Sub.swift": sub})
        _delegation(symbols, stubs, "Sub.swift", 2)
        assert _runs(symbols, edges, "Sub.swift", 2) == []
        assert _refused(passed, stubs, symbols, "Sub.swift", 2) == ["Base.init@2", "Base.init@3"]

    def test_a_superclass_two_imported_modules_declare(self, tmp_path: Path) -> None:
        """Modules ``A`` and ``B`` each declare ``Base``; a class in ``C``,
        importing both, names neither: unresolved. Control: in ``D``,
        importing only ``A``, it is ``A``'s."""
        base = "open class Base {\n    public init(x: Int) {}\n}\n"
        sub = "class Sub: Base {\n    init() { super.init(x: 1) }\n}\n"
        files = {
            "Package.swift": (
                "// swift-tools-version:5.9\nimport PackageDescription\n"
                "let package = Package(name: \"Q\", targets: [\n"
                "  .target(name: \"A\"), .target(name: \"B\"),\n"
                "  .target(name: \"C\", dependencies: [\"A\", \"B\"]),\n"
                "  .target(name: \"D\", dependencies: [\"A\"]),\n])\n"
            ),
            "Sources/A/Base.swift": base, "Sources/B/Base.swift": base,
            "Sources/C/Sub.swift": "import A\nimport B\n" + sub,
            "Sources/D/Sub.swift": "import A\n" + sub,
        }
        symbols, stubs, edges, _ = _linked(tmp_path, files)
        _delegation(symbols, stubs, "Sources/C/Sub.swift", 4)
        assert _runs(symbols, edges, "Sources/C/Sub.swift", 4) == []
        assert _runs(symbols, edges, "Sources/D/Sub.swift", 3) == ["Base.init@Sources/A/Base.swift:2"]

    def test_an_extension_of_the_superclass_adds_no_candidate(
        self, tmp_path: Path,
    ) -> None:
        """``D`` imports ``A`` alone, so ``Base`` is ``A``'s; another file of
        ``D`` imports ``A`` and ``B`` and extends ``Base``, which there names
        neither. An extension of a class adds convenience inits only, which a
        ``super.init`` never runs: the call binds with and without it."""
        base = "open class Base {\n    public init(x: Int) {}\n}\n"
        sub = "import A\nclass Sub: Base {\n    init() { super.init(x: 1) }\n}\n"
        ext = "import A\nimport B\nextension Base {\n    convenience init(x: Int, y: Int = 0) { self.init(x: x) }\n}\n"
        package = (
            "// swift-tools-version:5.9\nimport PackageDescription\n"
            "let package = Package(name: \"Q\", targets: [\n"
            "  .target(name: \"A\"), .target(name: \"B\"),\n"
            "  .target(name: \"D\", dependencies: [\"A\", \"B\"]),\n])\n"
        )
        files = {"Package.swift": package, "Sources/A/Base.swift": base,
                 "Sources/B/Base.swift": base, "Sources/D/Sub.swift": sub}
        symbols, stubs, edges, _ = _linked(tmp_path / "one", files)
        assert _runs(symbols, edges, "Sources/D/Sub.swift", 3) == ["Base.init@Sources/A/Base.swift:2"]
        symbols, stubs, edges, _ = _linked(tmp_path / "two", {**files, "Sources/D/Ext.swift": ext})
        _delegation(symbols, stubs, "Sources/D/Sub.swift", 3)
        assert _runs(symbols, edges, "Sources/D/Sub.swift", 3) == ["Base.init@Sources/A/Base.swift:2"]

    def test_an_extension_of_a_type_two_modules_declare(self, tmp_path: Path) -> None:
        """``self.init`` in an extension in module ``A`` of ``Grown``, which
        ``A`` and ``B`` both declare: ``A``'s own, whose init is drawn."""
        grown = "public struct Grown {\n    public init(g: Int) {}\n}\n"
        ext = "import B\nextension Grown {\n    init(h: String) { self.init(g: 0) }\n}\n"
        files = {
            "Package.swift": (
                "// swift-tools-version:5.9\nimport PackageDescription\n"
                "let package = Package(name: \"Q\", targets: [\n"
                "  .target(name: \"A\", dependencies: [\"B\"]), .target(name: \"B\"),\n])\n"
            ),
            "Sources/A/Grown.swift": grown, "Sources/B/Grown.swift": grown,
            "Sources/A/Ext.swift": ext,
        }
        symbols, stubs, edges, _ = _linked(tmp_path, files)
        _delegation(symbols, stubs, "Sources/A/Ext.swift", 3)
        assert _runs(symbols, edges, "Sources/A/Ext.swift", 3) == ["Grown.init@Sources/A/Grown.swift:2"]

    def test_a_second_site_of_one_pair_is_stated_consumed(self, tmp_path: Path) -> None:
        sub = (
            "class Sub: Base {\n    init(c: Bool) {\n"
            "        if c { super.init(x: 1) } else { super.init(x: 2) }\n    }\n}\n"
        )
        symbols, stubs, edges, passed = _linked(tmp_path, {"Base.swift": _BASE, "Sub.swift": sub})
        sites = [e for e in stubs if symbols[e.src].path == "Sub.swift"]
        assert len(sites) == 2 and all((e.meta or {}).get("super_receiver") for e in sites)
        assert _runs(symbols, edges, "Sub.swift", 3) == ["Base.init@Base.swift:2"]
        assert len([c for c in passed.consumed if c[0] in {e.id for e in sites}]) == 1

    def test_control_a_class_with_no_superclass(self, tmp_path: Path) -> None:
        """``super.init`` in a class whose clause names nothing names no type."""
        lone = "class Lone {\n    init() { super.init() }\n}\n"
        symbols, stubs, edges, _ = _linked(tmp_path, {"Lone.swift": lone, "Base.swift": _BASE})
        assert _delegation(symbols, stubs, "Lone.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Lone.swift", 2) == []

    def test_control_a_construction_is_no_delegation(self, tmp_path: Path) -> None:
        """``Self.init(..)`` constructs (its stub names the type as its
        qualifier), and ``self.init(..)`` in a static member constructs too:
        neither is answered as a delegation."""
        base = "struct Grown {\n    init(g: Int) {}\n}\n"
        ext = (
            "extension Grown {\n    init(h: Int) { self = Self.init(g: h) }\n"
            "    static func make() -> Grown { self.init(g: 1) }\n}\n"
        )
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": base, "Ext.swift": ext})
        # Reach: the two stubs the analyzer writes, one naming the type as its
        # qualifier, the other written in a static member.
        reported = {e.line: (symbols[e.src].kind, (e.meta or {}).get("qualifier"))
                    for e in stubs if symbols[e.src].path == "Ext.swift"}
        assert reported == {2: ("constructor", "Grown"), 3: ("method", None)}
        assert not [e for e in edges if e.is_resolved and e.edge_type == "calls"
                    and symbols.get(e.src) is not None and symbols[e.src].path == "Ext.swift"]


class TestTheRules:
    def test_initializers_taking_chooses_among_what_it_is_given(self) -> None:
        """``initializers_taking`` weighs no undeclared initializer: its caller
        does (a ``self.init``) or has none to weigh (a ``super.init``'s
        designated candidates)."""
        init = Symbol(
            id="swift:T.swift:5-5:S.init:constructor", name="S.init", kind="constructor",
            language="swift", path="T.swift", qualified_name="S.init",
            span=Span(start_line=5, end_line=5, start_col=0, end_col=1),
            origin="test", origin_run_id="test-run",
            meta={"arg_labels": ["a"], "parameters": [{"name": "a", "type": "Int", "default": False}]},
        )
        stated = {"argument_count": 1, "arguments": [{"label": "a"}]}
        assert initializers_taking([init], stated) == [init]
        assert initializers_taking([init], {"argument_count": 2}) == []


def _chosen(symbols: dict[str, Symbol], edges: list[Edge], path: str, line: int) -> list[str]:
    """``name@path:line`` of each initializer a construction at ``path``:``line``
    is drawn to (the chosen-initializer ``calls`` edge, marked
    ``call_construct="constructor"``)."""
    return sorted(
        f"{symbols[e.dst].name}@{symbols[e.dst].path}:{symbols[e.dst].span.start_line}"
        for e in edges
        if e.is_resolved and e.edge_type == "calls" and e.dst in symbols
        and (e.meta or {}).get("call_construct") == "constructor"
        and symbols[e.dst].kind == "constructor" and e.line == line
        and symbols[e.src].path == path
    )


class TestARequiredShapeIsADeclaredInitOfItsType:
    """The re-check's ``fx/n_d6c`` / ``n_d6d`` / ``n_d6b``: a declared init of
    a library-required shape's labels replaces the synthesized one only when
    its parameter is of the type the protocol demands; else the synthesized
    one competes, for a delegation as for a construction."""

    _USE_LEVEL = (
        "extension Level {\n    init?(code: Int) { self.init(rawValue: code) }\n}\n"
        "func useLevel(c: Int) -> Level? { Level(rawValue: c) }\n"
    )

    def _level(self, raw_type: str) -> str:
        return (
            "enum Level: Int {\n    case low = 0, high = 1\n"
            f"    init?(rawValue: {raw_type}) {{ return nil }}\n}}\n"
        )

    def test_a_raw_value_init_of_another_type(self, tmp_path: Path) -> None:
        symbols, stubs, edges, passed = _linked(
            tmp_path, {"A.swift": self._level("String"), "B.swift": self._USE_LEVEL},
        )
        _delegation(symbols, stubs, "B.swift", 2)
        assert _runs(symbols, edges, "B.swift", 2) == []
        assert _refused(passed, stubs, symbols, "B.swift", 2) == []
        assert _chosen(symbols, edges, "B.swift", 4) == []

    def test_control_the_raw_value_init_of_the_raw_type(self, tmp_path: Path) -> None:
        symbols, stubs, edges, _ = _linked(
            tmp_path, {"A.swift": self._level("Int"), "B.swift": self._USE_LEVEL},
        )
        _delegation(symbols, stubs, "B.swift", 2)
        assert _runs(symbols, edges, "B.swift", 2) == ["Level.init@A.swift:3"]
        assert _chosen(symbols, edges, "B.swift", 4) == ["Level.init@A.swift:3"]

    _USE_PAYLOAD = (
        "extension Payload {\n    init(decoder d: Decoder) throws { try self.init(from: d) }\n}\n"
        "func usePayload(d: Decoder) throws -> Payload { try Payload(from: d) }\n"
    )

    def _payload(self, parameter: str) -> str:
        return (
            "import Foundation\nstruct Payload: Decodable {\n    var a: Int\n"
            "    init(a: Int) { self.a = a }\n"
            f"    init(from {parameter}) throws {{ self.a = 0 }}\n}}\n"
        )

    def test_a_from_init_of_another_type(self, tmp_path: Path) -> None:
        symbols, stubs, edges, _ = _linked(
            tmp_path, {"A.swift": self._payload("data: Data"), "B.swift": self._USE_PAYLOAD},
        )
        _delegation(symbols, stubs, "B.swift", 2)
        assert _runs(symbols, edges, "B.swift", 2) == []
        assert _chosen(symbols, edges, "B.swift", 4) == []

    def test_control_the_from_init_of_a_decoder(self, tmp_path: Path) -> None:
        symbols, stubs, edges, _ = _linked(
            tmp_path, {"A.swift": self._payload("decoder: any Decoder"), "B.swift": self._USE_PAYLOAD},
        )
        _delegation(symbols, stubs, "B.swift", 2)
        assert _runs(symbols, edges, "B.swift", 2) == ["Payload.init@A.swift:5"]
        assert _chosen(symbols, edges, "B.swift", 4) == ["Payload.init@A.swift:5"]

    def test_inits_of_other_raw_types_do_not_answer_each_other(self, tmp_path: Path) -> None:
        """``fx/n_d6b``: two extension inits ``init?(rawValue: String)`` and
        ``init?(rawValue: Double)``, each calling ``self.init(rawValue:)``
        with an ``Int``: the synthesized ``init?(rawValue: Int)`` runs, and
        neither is drawn to the other."""
        ext_b = (
            "extension Color: Equatable {\n"
            "    init?(rawValue: String) { self.init(rawValue: Int(rawValue)!) }\n}\n"
        )
        ext_c = (
            "extension Color {\n"
            "    init?(rawValue: Double) { self.init(rawValue: Int(rawValue)) }\n}\n"
        )
        symbols, stubs, edges, passed = _linked(tmp_path, {
            "A.swift": "enum Color: Int { case red, green }\n", "B.swift": ext_b, "C.swift": ext_c,
        })
        for path in ("B.swift", "C.swift"):
            _delegation(symbols, stubs, path, 2)
            assert _runs(symbols, edges, path, 2) == []
            assert _refused(passed, stubs, symbols, path, 2) == []

    def test_control_an_enum_with_no_raw_type_conforming_itself(self, tmp_path: Path) -> None:
        """swift-nio's ``HTTPMethod``: an enum with no raw type that conforms
        to ``RawRepresentable`` in an extension declaring ``init(rawValue:
        String)``. That init IS the conformance's (``RawValue`` is the type it
        takes), and a construction in another file runs it."""
        method = (
            "enum Method: Equatable { case get; case raw(String) }\n"
            "extension Method: RawRepresentable {\n"
            "    init(rawValue: String) { self = .raw(rawValue) }\n"
            "    var rawValue: String { \"\" }\n}\n"
        )
        use = "func use() -> Method { Method(rawValue: \"GET\") }\n"
        symbols, _, edges, _ = _linked(tmp_path, {"A.swift": method, "B.swift": use})
        assert _chosen(symbols, edges, "B.swift", 1) == ["Method.init@A.swift:3"]


class TestTheSuperInitWalkStopsAtAMacro:
    """The re-check's ``fx/n_e10b``: a class an attribute may give
    initializers (``construction.attribute_may_add_initializers``, the
    competitor row's rule) ends the ``super.init`` walk with nothing drawn,
    the superclass itself or one above it."""

    _BASE = "class Base {\n    init() { }\n    init(x: Int) { }\n}\n"

    def test_the_superclass_carries_a_macro(self, tmp_path: Path) -> None:
        mid = "import MemberwiseInit\n@MemberwiseInit\nclass Mid: Base { let x: Int }\n"
        leaf = "class Leaf: Mid {\n    init() { super.init(x: 1) }\n}\n"
        symbols, stubs, edges, passed = _linked(
            tmp_path, {"A.swift": self._BASE, "M.swift": mid, "L.swift": leaf},
        )
        assert _delegation(symbols, stubs, "L.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "L.swift", 2) == []
        assert _refused(passed, stubs, symbols, "L.swift", 2) == []

    def test_a_class_above_the_superclass_carries_a_macro(self, tmp_path: Path) -> None:
        top = "import MemberwiseInit\n@MemberwiseInit\nclass Top: Base { let x: Int }\n"
        mid = "class Mid: Top { }\n"
        leaf = "class Leaf: Mid {\n    init() { super.init(x: 1) }\n}\n"
        symbols, stubs, edges, _ = _linked(
            tmp_path, {"A.swift": self._BASE, "T.swift": top, "M.swift": mid, "L.swift": leaf},
        )
        assert _delegation(symbols, stubs, "L.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "L.swift", 2) == []

    def test_control_a_language_attribute_does_not_stop_it(self, tmp_path: Path) -> None:
        mid = "import Foundation\n@objcMembers\nclass Mid: Base { }\n"
        leaf = "class Leaf: Mid {\n    init() { super.init(x: 1) }\n}\n"
        symbols, stubs, edges, _ = _linked(
            tmp_path, {"A.swift": self._BASE, "M.swift": mid, "L.swift": leaf},
        )
        assert _delegation(symbols, stubs, "L.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "L.swift", 2) == ["Base.init@A.swift:3"]


class TestTheDelegationShapesTheRecheckNamed:
    """Shapes the re-check found no test for: a superclass with a designated
    and a convenience init of the same labels, a superclass that declares no
    init under a repository class, and one known miss pinned."""

    def test_the_designated_one_of_two_inits_of_the_same_labels(self, tmp_path: Path) -> None:
        base = (
            "class Base {\n    init(_ a: Int) { }\n"
            "    convenience init(_ s: String) { self.init(0) }\n}\n"
        )
        sub = "class Sub: Base {\n    init() { super.init(1) }\n}\n"
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": base, "Sub.swift": sub})
        assert _delegation(symbols, stubs, "Sub.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Sub.swift", 2) == ["Base.init@Base.swift:2"]

    def test_a_superclass_declaring_no_init_under_a_repository_class(self, tmp_path: Path) -> None:
        """``fx/n_e3``: ``Mid: Top`` declares no init and inherits
        ``Top.init(y:)``, which ``super.init(y:)`` in ``Leaf: Mid`` runs."""
        top = "class Top {\n    init(y: Int) { }\n}\nclass Mid: Top { }\n"
        leaf = "class Leaf: Mid {\n    init() { super.init(y: 2) }\n}\n"
        symbols, stubs, edges, _ = _linked(tmp_path, {"Top.swift": top, "Leaf.swift": leaf})
        assert _delegation(symbols, stubs, "Leaf.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Leaf.swift", 2) == ["Top.init@Top.swift:2"]

    def test_known_miss_a_class_with_a_designated_init_under_a_library_class(
        self, tmp_path: Path,
    ) -> None:
        """KNOWN MISS, pinned (``fx/n_d9``): ``K: NSObject`` declares a
        designated ``init(x:)`` and does not override ``init()``, so it
        inherits nothing from ``NSObject`` and ``self.init(x: i)`` runs
        ``K.init(x:)``. The competitor row counts a library first base as a
        source of inherited inits whatever the class declares, so nothing is
        drawn. A change that draws the edge turns this test red on purpose:
        update it then."""
        k = "import Foundation\nclass K: NSObject {\n    init(x: Int) { super.init() }\n}\n"
        ext = "extension K {\n    convenience init(i: Int) { self.init(x: i) }\n}\n"
        symbols, stubs, edges, passed = _linked(tmp_path, {"K.swift": k, "E.swift": ext})
        _delegation(symbols, stubs, "E.swift", 2)
        assert _runs(symbols, edges, "E.swift", 2) == []
        assert _refused(passed, stubs, symbols, "E.swift", 2) == []


class TestARawValueInitTheRowMustNotLose:
    """The second re-check's ``fx/q_enum``: a declared ``init?(rawValue:)``
    the required-type rule must keep. ``RawValue`` / ``Self.RawValue`` is the
    raw type spelled by the requirement's own name (E11, E12); a clause whose
    first name is a known library protocol (E6b, CK4: ``CodingKey``) or a
    repository protocol names no raw type, so the declared init is the
    conformance's."""

    _TYPES = (
        "import Foundation\n"                                                         # 1
        "protocol RepoProto {}\n"                                                     # 2
        "enum E11: String { case a; init?(rawValue: RawValue) { self = .a } }\n"      # 3
        "enum E12: String { case a; init?(rawValue: Self.RawValue) { self = .a } }\n"  # 4
        "enum CK4: CodingKey { case a; init?(rawValue: String) { self = .a } }\n"     # 5
        "enum E6b: RawRepresentable, URLRequestConvertible { case a\n"               # 6
        "    init?(rawValue: String) { self = .a }; var rawValue: String { \"a\" } }\n"  # 7
        "enum E5: RepoProto, RawRepresentable { case a\n"                             # 8
        "    init?(rawValue: String) { self = .a }; var rawValue: String { \"a\" } }\n"  # 9
        "enum K: String, CodingKey { case a; init?(rawValue: String) { self = .a } }\n"  # 10
        "enum Level: Int { case a; init?(rawValue: String) { return nil } }\n"        # 11
        "enum E6: URLRequestConvertible, RawRepresentable { case a\n"                # 12
        "    init?(rawValue: String) { self = .a }; var rawValue: String { \"a\" } }\n"  # 13
    )
    _USE = (
        "func use(s: String, i: Int) {\n"            # 1
        "    _ = E11(rawValue: s)\n"                 # 2
        "    _ = E12(rawValue: s)\n"                 # 3
        "    _ = CK4(rawValue: s)\n"                 # 4
        "    _ = E6b(rawValue: s)\n"                 # 5
        "    _ = E5(rawValue: s)\n"                  # 6
        "    _ = K(rawValue: s)\n"                   # 7
        "    _ = Level(rawValue: i)\n"               # 8
        "    _ = E6(rawValue: s)\n"                  # 9
        "}\n"
    )

    def test_constructions(self, tmp_path: Path) -> None:
        symbols, _, edges, _ = _linked(tmp_path, {"A.swift": self._TYPES, "B.swift": self._USE})
        chosen = {line: _chosen(symbols, edges, "B.swift", line) for line in range(2, 10)}
        assert chosen == {
            2: ["E11.init@A.swift:3"],
            3: ["E12.init@A.swift:4"],
            4: ["CK4.init@A.swift:5"],
            5: ["E6b.init@A.swift:7"],
            6: ["E5.init@A.swift:9"],
            # Control: a String raw type and its declared String init.
            7: ["K.init@A.swift:10"],
            # Control: an Int raw type beside a String init: the synthesized
            # one competes and nothing is chosen.
            8: [],
            # Limit, pinned: a library protocol the table does not list,
            # written first, is read as the raw type, and the declared init
            # is lost (never a wrong edge).
            9: [],
        }
