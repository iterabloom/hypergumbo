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
candidates when several take it, unresolved when the superclass chain may
reach a library class.

Each test asserts the stub reaches the pass as a delegation, and has a control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.construction import (
    ConstructionWorld, initializers_taking, swift_superclass_chain_leaves_the_repository,
)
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


class TestADelegationStaysOpen:
    def test_a_superclass_chain_reaching_a_library_class(self, tmp_path: Path) -> None:
        base = "import Foundation\nclass Base: NSObject {\n    init(x: Int) { super.init() }\n}\n"
        sub = "class Sub: Base {\n    init() { super.init(x: 1) }\n}\n"
        symbols, stubs, edges, _ = _linked(tmp_path, {"Base.swift": base, "Sub.swift": sub})
        assert _delegation(symbols, stubs, "Sub.swift", 2).get("super_receiver") is True
        assert _runs(symbols, edges, "Sub.swift", 2) == []
        # Control: the same superclass with a repository root binds.
        base = "class Root {}\nclass Base: Root {\n    init(x: Int) {}\n}\n"
        symbols, _, edges, _ = _linked(tmp_path, {"Base.swift": base, "Sub.swift": sub})
        assert _runs(symbols, edges, "Sub.swift", 2) == ["Base.init@Base.swift:3"]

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

    def test_an_extension_that_may_extend_the_superclass_chooses_nothing(
        self, tmp_path: Path,
    ) -> None:
        """``D`` imports ``A`` alone, so ``Base`` is ``A``'s; another file of
        ``D`` imports ``A`` and ``B`` and extends ``Base``, which there names
        neither: its initializer may be the superclass's, so nothing is
        chosen (``initializers_by_name`` answers ``None``). Control: without
        that extension the call binds."""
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
        assert _runs(symbols, edges, "Sources/D/Sub.swift", 3) == []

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


def _class(name: str, bases: list[str], path: str = "T.swift") -> Symbol:
    return Symbol(
        id=f"swift:{path}:1-3:{name}:class", name=name, kind="class", language="swift",
        path=path, qualified_name=name, span=Span(start_line=1, end_line=3, start_col=0, end_col=1),
        origin="test", origin_run_id="test-run", meta={"base_classes": bases},
    )


def _world(*types: Symbol) -> ConstructionWorld:
    return ConstructionWorld(
        types_named=lambda name: [t for t in types if t.name == name],
        initializers_named=lambda name: [],
        chain=lambda symbol: symbol.qualified_name or symbol.name,
    )


class TestTheRules:
    def test_initializers_taking_has_no_competitor_row(self) -> None:
        """A struct with no init in its body has a memberwise one, which the
        construction row weighs; a delegation's choice does not."""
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

    def test_the_superclass_chain_leaves_the_repository(self) -> None:
        root = _class("Root", [])
        mid = _class("Mid", ["Root"])
        lib = _class("Lib", ["NSObject"])
        leaf = _class("Leaf", ["Lib", "Sendable"])
        world = _world(root, mid, lib, leaf)
        assert not swift_superclass_chain_leaves_the_repository(mid, world)
        assert swift_superclass_chain_leaves_the_repository(lib, world)
        assert swift_superclass_chain_leaves_the_repository(leaf, world)
        # A known protocol first is no superclass; no world sees no type.
        assert not swift_superclass_chain_leaves_the_repository(_class("P", ["Sendable"]), world)
        assert swift_superclass_chain_leaves_the_repository(mid, None)
