# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""What the Swift analyzer binds itself, and what it hands the shared pass (ADR-0064, batch 5d).

A Swift module is the files of one build target, and it is written nowhere in
the source: ``_SwiftModules`` finds it (a SwiftPM manifest's targets, the
``Sources/<T>`` / ``Tests/<T>`` layout, an Xcode project's target folder, else
the tree's one unnamed module). Every symbol's ``qualified_name`` is its full
declared name with the module first, and no symbol id or stable id moves for
it. Each file hands over a table of namespaces whose own namespace is its
module; ``import Other`` is an open wildcard when ``Other`` is a module of the
tree.

The analyzer binds a call only on what Swift's scoping puts in its hand (a
construction of a type this file declares in view, and the init its labels
choose; ``self.init`` / ``super.init``). Every other call is emitted
unresolved with the facts the shared linkers read:

* ``receiver_type_hint``: a typed receiver's type as written;
* ``qualifier``: a receiver that names a type or a module (``Kid.make()``);
* ``qualifier``: the enclosing type's name for ``Self.m()``, a call on the
  type as ``T.m()`` is (WI-hinos);
* ``enclosing_class`` for ``self.m()`` and a bare ``m()``, with
  ``super_receiver`` for ``super.m()``; none for a call of a local value;
* ``stdlib_member_name`` on an untyped receiver's call whose name the
  standard library defines on its types;
* ``argument_count`` on every stub, and ``meta["parameters"]`` on every
  function and method.

The first half pins what the analyzer emits, route by route. The second half
runs the whole pipeline for the cases the shared pass exists for, each with a
namesake in another module that a bind by name would reach or tie with.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream import swift as m
from hypergumbo_lang_mainstream.swift import _SWIFT_LIBRARY_MEMBER_NAMES, analyze_swift


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _analyze(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    return analyze_swift(_write(tmp_path, files))


def _calls(result: AnalysisResult, caller: str) -> list[Edge]:
    """The ``calls`` edges the analyzer emits from the symbol named ``caller``."""
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src]


def _built(result: AnalysisResult, caller: str) -> list[Edge]:
    """The construction edges from the symbol named ``caller``: each
    ``instantiates`` edge (to a type) and each ``calls`` edge marked
    ``call_construct="constructor"`` (to the init a construction chose). The
    shape is asserted on the way: no ``instantiates`` edge lands on an init."""
    src = next(s.id for s in result.symbols if s.name == caller)
    by_id = {s.id: s for s in result.symbols}
    built = [
        e for e in result.edges if e.src == src and (
            e.edge_type == "instantiates"
            or (e.edge_type == "calls" and (e.meta or {}).get("call_construct") == "constructor")
        )
    ]
    for e in built:
        if e.dst in by_id:
            assert (by_id[e.dst].kind == "constructor") == (e.edge_type == "calls"), e
    return built


def _one(edges: list[Edge], callee: str) -> Edge:
    found = [e for e in edges if (e.meta or {}).get("callee_name") == callee]
    assert len(found) == 1, (callee, [(e.dst, e.meta) for e in edges])
    return found[0]


_FACTS = ("receiver_type_hint", "qualifier", "enclosing_class", "super_receiver",
          "call_construct", "stdlib_member_name", "argument_count")


def _facts(edge: Edge) -> dict[str, Any]:
    assert not edge.is_resolved, edge.dst
    meta = edge.meta or {}
    return {k: meta[k] for k in _FACTS if k in meta}


# ------------------------------------------------------------ the module


def test_the_module_of_a_file_by_each_rule(tmp_path: Path) -> None:
    root = _write(tmp_path, {
        "Package.swift": (
            "let package = Package(name: \"p\", targets: [\n"
            "    .target(name: \"Core\", path: \"Lib/Core\"),\n"
            "    .target(name: \"App\", dependencies: [.product(name: \"X\", package: \"x\")]),\n"
            "    .testTarget(name: \"AppTests\"),\n"
            "])\n"
        ),
        "Lib/Core/a.swift": "",
        "Sources/App/b.swift": "",
        "Tests/AppTests/c.swift": "",
        "Sources/Unlisted/d.swift": "",
        "Demo/Demo.xcodeproj/project.pbxproj": (
            "/* Begin PBXNativeTarget section */\n"
            "\t\tAAA /* Demo */ = {\n\t\t\tisa = PBXNativeTarget;\n"
            "\t\t\tbuildPhases = (\n\t\t\t);\n\t\t\tname = Demo;\n\t\t};\n"
            "\t\tBBB /* \"Demo Tests\" */ = {\n\t\t\tisa = PBXNativeTarget;\n"
            "\t\t\tname = \"Demo Tests\";\n\t\t};\n"
        ),
        "Demo/Demo/e.swift": "",
        "Demo/Other/f.swift": "",
        "Demo/g.swift": "",
        "Sources/App/Documentation.docc/Tutorials/step-01.swift": "",
    })
    modules = m._SwiftModules(root)
    for rel, module, rule in [
        ("Lib/Core/a.swift", "Core", m.MODULE_RULE_MANIFEST_PATH),
        ("Sources/App/b.swift", "App", m.MODULE_RULE_MANIFEST_TARGET),
        ("Tests/AppTests/c.swift", "AppTests", m.MODULE_RULE_MANIFEST_TARGET),
        ("Sources/Unlisted/d.swift", "Unlisted", m.MODULE_RULE_LAYOUT),
        ("Demo/Demo/e.swift", "Demo", m.MODULE_RULE_XCODE),
        # A folder no target is named after, and a file beside the project.
        ("Demo/Other/f.swift", "", m.MODULE_RULE_NONE),
        ("Demo/g.swift", "", m.MODULE_RULE_NONE),
        ("Package.swift", "", m.MODULE_RULE_NONE),
        # A documentation catalog's snapshot is compiled into no target.
        ("Sources/App/Documentation.docc/Tutorials/step-01.swift", "", m.MODULE_RULE_DOCC),
    ]:
        assert (modules.module(rel), modules.rule_of[rel]) == (module, rule), rel


def test_a_tree_inside_one_target_and_a_layout_without_a_manifest(tmp_path: Path) -> None:
    """``Alamofire/Source`` analysed from inside: no layout, one unnamed
    module. ``Sources/<T>`` at the tree's root names ``T`` with no manifest."""
    inside = m._SwiftModules(_write(tmp_path / "in", {"Core/a.swift": ""}))
    assert (inside.module("Core/a.swift"), inside.rule_of["Core/a.swift"]) == ("", m.MODULE_RULE_NONE)
    bare = m._SwiftModules(_write(tmp_path / "bare", {"Sources/Util/u.swift": ""}))
    assert bare.module("Sources/Util/u.swift") == "Util"


def test_a_manifest_target_name_in_a_string_or_a_call_is_read_whole() -> None:
    """The target call's text is read to its closing parenthesis, strings
    (with an escaped quote and a parenthesis) skipped."""
    manifest = (
        '.target(name: "A", exclude: ["x)\\"y"], path: "Src/A")\n'
        '.executableTarget(\n  name: "Tool"\n'
    )
    assert m._swiftpm_targets(manifest) == [
        ("A", ("Src/A",), m.MODULE_RULE_MANIFEST_PATH),
        ("Tool", tuple(f"{d}/Tool" for d in m._SWIFTPM_SOURCE_DIRS), m.MODULE_RULE_MANIFEST_TARGET),
    ]
    assert m._swiftpm_targets('.target(path: "x")') == []


def test_the_module_leads_every_qualified_name_and_moves_no_id(tmp_path: Path) -> None:
    files = {"Sources/App/a.swift": (
        "struct Outer {\n"
        "    struct Inner { init(x: Int) {} func go() {} }\n"
        "    var count: Int = 0\n"
        "}\n"
        "extension Outer.Inner { func more() {} }\n"
        "func free() {}\n"
        "enum E { case one }\n"
        "protocol P { func req() }\n"
    )}
    result = _analyze(tmp_path / "mod", files)
    qualified = {s.name: s.qualified_name for s in result.symbols if s.kind != "file"}
    assert qualified == {
        "Outer": "App.Outer", "Inner": "App.Outer.Inner", "Inner.init": "App.Outer.Inner.init",
        "Inner.go": "App.Outer.Inner.go", "Outer.count": "App.Outer.count",
        "Outer.Inner.more": "App.Outer.Inner.more", "free": "App.free", "E": "App.E",
        "E.one": "App.E.one", "P": "App.P", "P.req": "App.P.req",
    }
    # The same file read with no module: the same ids and stable ids.
    parser = m._analyzer._create_parser()
    source = files["Sources/App/a.swift"].encode()
    plain = m._extract_symbols_from_file(parser.parse(source), source, "Sources/App/a.swift", "r")
    assert {(s.id, s.stable_id) for s in plain.symbols} == {
        (s.id, s.stable_id) for s in result.symbols if s.kind != "file"
    }
    assert {s.name: s.qualified_name for s in plain.symbols}["Inner.go"] == "Outer.Inner.go"


def test_functions_and_methods_record_their_parameters(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.swift": (
        "func f(_ a: Int, b: String = \"\", c: Int...) {}\n"
        "class K { func m(x: Int) {} }\n"
    )})
    by_name = {s.name: s for s in result.symbols}
    assert by_name["f"].meta["parameters"] == [
        {"name": "a", "type": "Int", "default": False},
        {"name": "b", "type": "String", "default": True},
        {"name": "c", "type": "Int", "default": False, "variadic": True},
    ]
    assert by_name["K.m"].meta["parameters"] == [{"name": "x", "type": "Int", "default": False}]


# ------------------------------------------------------------- the table


def test_every_file_hands_over_its_import_table(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "Sources/App/main.swift": (
            "import Foundation\n"
            "@testable import Util\n"
            "import struct Util.Gadget\n"
            "import func Util.helper\n"
            "import Darwin.C\n"
            "import App\n"
        ),
        "Sources/App/empty.swift": "",
        "Sources/Util/u.swift": "public func helper() {}\n",
    })
    main = result.import_scopes["Sources/App/main.swift"]
    assert main.own_namespace == "App"
    assert main.library_names_screened is False
    assert main.wildcard_modules == ("Util",)
    assert (main.named("Gadget").module, main.named("Gadget").name) == ("Util", "Gadget")
    assert (main.named("helper").module, main.named("helper").name) == ("Util", "helper")
    assert main.named("C") is None and main.named("Foundation") is None
    # A file with no import still hands over a table: it has adopted the pass.
    empty = result.import_scopes["Sources/App/empty.swift"]
    assert (empty.own_namespace, empty.wildcard_modules) == ("App", ())
    assert result.import_scopes["Sources/Util/u.swift"].own_namespace == "Util"


# ------------------------------------------------- what the analyzer binds


def test_a_construction_its_position_sees_is_bound_to_the_type_and_the_init_its_labels_choose(
    tmp_path: Path,
) -> None:
    result = _analyze(tmp_path, {"Sources/App/a.swift": (
        "struct Box {\n"
        "    init(x: Int) {}\n"
        "    init(y: Int) {}\n"
        "    init(z: Int) { self.init(x: z) }\n"
        "}\n"
        "func make() { _ = Box(y: 1) }\n"
    )})
    by_id = {s.id: s for s in result.symbols}
    made = [e for e in _built(result, "make") if e.is_resolved]
    assert sorted((by_id[e.dst].span.start_line, e.resolved_by) for e in made) == [
        (1, "lexical_scope"), (3, "lexical_scope"),
    ]
    delegating = [e for e in result.edges if e.edge_type == "calls" and e.line == 4 and e.is_resolved]
    assert [(by_id[e.dst].span.start_line, e.resolved_by) for e in delegating] == [(2, "own_type")]


def test_an_extension_init_is_the_types_whose_chain_it_names(tmp_path: Path) -> None:
    """An extension is written at file scope and names its type by the whole
    chain, compared without the module (``App.Outer.Inner`` is
    ``Outer.Inner``): ``extension Outer.Inner`` adds to the nested type, while
    ``extension Inner`` extends a top-level ``Inner`` the run does not
    declare, and gives the nested one nothing."""
    result = _analyze(tmp_path, {
        "Sources/App/a.swift": (
            "struct Outer {\n"
            "    struct Inner { init(x: Int) {} }\n"
            "    func near() { _ = Inner(w: 1) }\n"
            "    func far() { _ = Inner(v: 2) }\n"
            "}\n"
        ),
        "Sources/App/ext.swift": "extension Outer.Inner { init(w: Int) { self.init(x: w) } }\n",
        "Sources/App/top.swift": "extension Inner { init(v: Int) { fatalError() } }\n",
    })
    by_id = {s.id: s for s in result.symbols}
    near = sorted((by_id[e.dst].kind, by_id[e.dst].path) for e in _built(result, "Outer.near"))
    assert near == [("constructor", "Sources/App/ext.swift"), ("struct", "Sources/App/a.swift")]
    # ``Inner(v:)``: no init of ``Outer.Inner`` takes it: the type alone.
    far = [(by_id[e.dst].kind, by_id[e.dst].path) for e in _built(result, "Outer.far")]
    assert far == [("struct", "Sources/App/a.swift")]


def test_the_edge_pass_alone_reads_every_file_as_the_unnamed_module() -> None:
    """Called with no module of any file (no tree analysed), a construction
    still finds its init: every qualified name is then its type chain."""
    from hypergumbo_core.symbol_resolution import NameResolver

    source = b"struct Box { init(x: Int) {} }\nfunc make() { _ = Box(x: 1) }\n"
    tree = m._analyzer._create_parser().parse(source)
    analysis = m._extract_symbols_from_file(tree, source, "a.swift", "run")
    initializers = {"Box": [s for s in analysis.symbols if s.kind == "constructor"]}
    edges = m._extract_edges_from_file(
        tree, source, "a.swift", analysis.symbol_by_name, {}, "run", NameResolver({}),
        file_symbols=analysis.symbols, initializers=initializers,
        type_decls={"Box": [s for s in analysis.symbols if s.kind == "struct"]},
    )
    made = sorted((e.edge_type, e.dst) for e in edges if e.edge_type in ("instantiates", "calls"))
    assert made == [
        ("calls", initializers["Box"][0].id),
        *(("instantiates", t.id) for t in analysis.symbols if t.kind == "struct"),
    ]


def test_a_library_types_extension_init_takes_only_an_exact_binding(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"Sources/App/q.swift": (
        "extension OperationQueue {\n"
        "    convenience init(name: String) { self.init() }\n"
        "    convenience init(label: String) { self.init(name: label) }\n"
        "}\n"
    )})
    by_id = {s.id: s for s in result.symbols}
    at = {e.line: e for e in result.edges if e.edge_type == "calls"}
    assert at[2].is_resolved is False
    assert by_id[at[3].dst].span.start_line == 2


def test_a_local_type_is_named_by_its_function_and_never_answers_elsewhere(
    tmp_path: Path,
) -> None:
    """A local type's qualified name holds its function (``App.shadowing.Shadow``),
    so the shared lookup from ``elsewhere`` finds the module's top-level
    ``Shadow`` alone; inside ``shadowing`` the position gives the local one."""
    from _swift_linked import analyze_and_link

    _write(tmp_path, {
        "Sources/App/m.swift": (
            "func shadowing() { struct Shadow { init(x: Int) {} }; _ = Shadow(x: 1) }\n"
            "func elsewhere() { _ = Shadow(x: 2) }\n"
        ),
        "Sources/App/top.swift": "struct Shadow { init(x: Int) {} }\n",
    })
    result = analyze_and_link(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    assert sorted(s.qualified_name for s in result.symbols if "Shadow" in s.name) == [
        "App.Shadow", "App.Shadow.init", "App.shadowing.Shadow", "App.shadowing.Shadow.init",
    ]
    elsewhere = sorted(
        (by_id[e.dst].path, by_id[e.dst].kind) for e in _built(result, "elsewhere")
        if e.is_resolved
    )
    assert elsewhere == [
        ("Sources/App/top.swift", "constructor"), ("Sources/App/top.swift", "struct"),
    ]
    own = sorted(by_id[e.dst].qualified_name for e in _built(result, "shadowing"))
    assert own == ["App.shadowing.Shadow", "App.shadowing.Shadow.init"]


# ------------------------------------------------- what the analyzer reports


def test_every_call_on_a_receiver_is_reported_with_its_facts(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"Sources/App/a.swift": (
        "class Base { func up() {} }\n"
        "class Kid: Base {\n"
        "    static func make() -> Kid { Kid() }\n"
        "    func own() {}\n"
        "    func go(g: Gadget, items: [Int], thing: Thing) {\n"
        "        g.spin(1, 2)\n"
        "        Kid.make()\n"
        "        self.own()\n"
        "        Self.make()\n"
        "        super.up()\n"
        "        items.append(3)\n"
        "        thing.frob { }\n"
        "        let v: Kid = .make()\n"
        "        own()\n"
        "    }\n"
        "}\n"
    )})
    calls = _calls(result, "Kid.go")
    assert _facts(_one(calls, "spin")) == {
        "receiver_type_hint": "Gadget", "call_construct": "method", "argument_count": 2,
    }
    made = [_facts(e) for e in calls if (e.meta or {}).get("callee_name") == "make"]
    # ``Kid.make()`` and ``Self.make()``: both calls on the type, stated alike.
    assert made.count({"qualifier": "Kid", "call_construct": "method", "argument_count": 0}) == 2
    assert {"enclosing_class": "Kid", "call_construct": "method", "argument_count": 0} not in made
    # The implicit member ``.make()``: its owner is written nowhere.
    assert {"call_construct": "method", "argument_count": 0} in made
    assert _facts(_one(calls, "up")) == {
        "enclosing_class": "Kid", "super_receiver": True, "call_construct": "method",
        "argument_count": 0,
    }
    # An array parameter is not typed (the reader takes a named type only):
    # the screen marks the library's name.
    assert "append" in _SWIFT_LIBRARY_MEMBER_NAMES
    assert _facts(_one(calls, "append")) == {
        "stdlib_member_name": True, "call_construct": "method", "argument_count": 1,
    }
    # A trailing closure is an argument.
    assert _facts(_one(calls, "frob")) == {
        "receiver_type_hint": "Thing", "call_construct": "method", "argument_count": 1,
    }
    owns = [_facts(e) for e in calls if (e.meta or {}).get("callee_name") == "own"]
    assert {"enclosing_class": "Kid", "argument_count": 0} in owns


def test_an_untyped_receiver_carries_the_screen_and_nothing_else(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.swift": (
        "func go() {\n"
        "    let a = make()\n"
        "    a.append(1)\n"
        "    a.frob()\n"
        "}\n"
    )})
    calls = _calls(result, "go")
    assert _facts(_one(calls, "append")) == {
        "stdlib_member_name": True, "call_construct": "method", "argument_count": 1,
    }
    assert _facts(_one(calls, "frob")) == {"call_construct": "method", "argument_count": 0}


def test_a_bare_call_names_its_enclosing_type_unless_it_calls_a_local_value(
    tmp_path: Path,
) -> None:
    """``{ send in send(1) }``: the closure parameter shadows every member."""
    result = _analyze(tmp_path, {"a.swift": (
        "extension Outer.Inner {\n"
        "    func go(run: (Int) -> Void) {\n"
        "        helper(1)\n"
        "        run(2)\n"
        "        let f = { (send: (Int) -> Void) in send(3) }\n"
        "    }\n"
        "}\n"
        "func top() { helper(4) }\n"
    )})
    calls = _calls(result, "Outer.Inner.go")
    assert _facts(_one(calls, "helper")) == {"enclosing_class": "Inner", "argument_count": 1}
    assert _facts(_one(calls, "run")) == {"argument_count": 1}
    assert _facts(_one(calls, "send")) == {"argument_count": 1}
    assert _facts(_one(_calls(result, "top"), "helper")) == {"argument_count": 1}


# ---------------------------------------------- through the shared pass


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _resolved(data: dict[str, Any], caller: str, callee: str) -> list[tuple[str, str]]:
    """(target's qualified name, mark) of each resolved call from ``caller``
    to a declaration whose short name is ``callee``."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]].get("qualified_name") or "", (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved")
        and e["src"] in nodes and nodes[e["src"]].get("name") == caller
        and e["dst"] in nodes and nodes[e["dst"]]["name"].rsplit(".", 1)[-1] == callee
    )


_LIBS = {
    "Sources/Util/util.swift": (
        "public func helper() {}\n"
        "public struct Gadget { public func spin() {} }\n"
        "public struct Kid { public static func make() {} }\n"
    ),
    "Sources/ADecoy/decoy.swift": (
        "public func helper() {}\n"
        "public func frob() {}\n"
        "public struct Gadget { public func spin() {} }\n"
        "public struct Kid { public static func make() {} }\n"
        "public struct Lone { public func append(_ x: Int) {} }\n"
    ),
}


def test_the_shared_pass_binds_through_the_module_and_its_imports(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_LIBS, "Sources/App/main.swift": (
        "import Util\n\n"
        "func frob() {}\n"
        "func viaImport() { helper() }\n"
        "func viaOwnModule() { frob() }\n"
        "func viaQualified() { Kid.make() }\n"
        "func viaTyped(g: Gadget) { g.spin() }\n"
        "func viaUntyped() { let x = make(); x.append(1) }\n"
    )})
    assert _resolved(data, "viaImport", "helper") == [("Util.helper", "import")]
    assert _resolved(data, "viaOwnModule", "frob") == [("App.frob", "same_module")]
    assert _resolved(data, "viaQualified", "make") == [("Util.Kid.make", "qualified")]
    assert _resolved(data, "viaTyped", "spin") == [("Util.Gadget.spin", "receiver_type")]
    # The library's ``append`` is a second holder of the name: unresolved,
    # though the tree's one ``append`` is ``ADecoy.Lone.append``.
    assert _resolved(data, "viaUntyped", "append") == []


def test_self_dot_reaches_the_type_member(tmp_path: Path) -> None:
    """WI-hinos. ``Self.wrap(x)`` is a call on the type: of a type's
    ``static func wrap(_:)`` and ``func wrap(_:)``, it runs the static one.
    Control: ``self.wrap(x)`` states only the enclosing type (``self`` is the
    type itself in a static method), so the two stay tied."""
    data = _map(tmp_path, {"Sources/App/a.swift": (
        "final class H {\n"
        "    static func wrap(_ v: Int) -> Int { v }\n"
        "    func wrap(_ v: Int) -> Int { v }\n"
        "    func onType() -> Int { Self.wrap(1) }\n"
        "    func onValue() -> Int { self.wrap(1) }\n"
        "}\n"
    )})
    nodes = {n["id"]: n for n in data["nodes"]}
    lands = {
        nodes[e["src"]]["name"]: e["dst"].split(":")[2]
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved") and e["src"] in nodes
        and nodes[e["src"]]["name"] in ("H.onType", "H.onValue")
    }
    assert lands == {"H.onType": "2-2"}


def test_a_name_nothing_imports_is_bound_to_no_namesake(tmp_path: Path) -> None:
    """Without ``import Util`` none of the tree's ``helper`` / ``Kid`` /
    ``Gadget`` is in scope: two modules declare each, neither is visible."""
    data = _map(tmp_path, {**_LIBS, "Sources/App/main.swift": (
        "func viaImport() { helper() }\n"
        "func viaQualified() { Kid.make() }\n"
        "func viaTyped(g: Gadget) { g.spin() }\n"
    )})
    assert _resolved(data, "viaImport", "helper") == []
    assert _resolved(data, "viaQualified", "make") == []
    assert _resolved(data, "viaTyped", "spin") == []


_ONE_HOLDER = {
    "Sources/App/main.swift": "func go() { let x = make(); x.twirl() }\n",
    "Sources/Far/v.swift": "struct V { func twirl() {} }\n",
}


def test_one_holder_on_an_untyped_receiver_stays_unresolved(tmp_path: Path) -> None:
    """The name step is off for Swift (``_LIBRARY_NAMES_SCREENED``; the
    owner's ruling on ADR-0064 O1): the tree's one ``twirl`` does not bind a
    call on a receiver nobody typed. Read blind, 12 of 15 such binds were
    right, which is a guess."""
    assert _resolved(_map(tmp_path, _ONE_HOLDER), "go", "twirl") == []


def test_with_the_screen_on_the_name_step_binds_one_holder_and_no_tie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What was measured ON: one holder is bound, marked ``name``; two
    holders of ``tumble`` are a tie."""
    monkeypatch.setattr(m, "_LIBRARY_NAMES_SCREENED", True)
    data = _map(tmp_path, {
        "Sources/App/main.swift": "func go() { let x = make(); x.tumble() }\n",
        "Sources/App/t.swift": "struct T { func tumble() {} }\n",
        "Sources/Far/u.swift": "struct U { func tumble() {} }\n",
        "Sources/Far/v.swift": "struct V { func twirl() {} }\n",
    })
    assert _resolved(data, "go", "tumble") == []
    assert _resolved(_map(tmp_path / "one", _ONE_HOLDER), "go", "twirl") == [("Far.V.twirl", "name")]


def test_the_screen_holds_the_methods_the_reference_documents() -> None:
    """Checked against the standard library's type pages (developer.apple.com's
    documentation of module Swift, 71 types) on 2026-11-29 (WI-dolut): the 43
    instance methods the list lacked are in it. A method documented only as a
    type's ``static func`` (``sleep``, ``detached``) is written on the type and
    is not screened."""
    assert {
        "count", "difference", "applying", "indices", "removeSubranges",
        "removingSubranges", "moveSubranges", "withCString", "withUTF8",
        "withMutableCharacters", "makeContiguousUTF8",
        "withContiguousMutableStorageIfAvailable", "isTriviallyIdentical", "trimPrefix",
        "encodeConditional", "formTruncatingRemainder", "dividingFullWidth",
        "multipliedFullWidth", "remainderReportingOverflow", "alignedUp", "alignedDown",
        "loadUnaligned", "pointer", "extracting", "initializeElement",
        "deinitializeElement", "moveElement", "initializeMemory", "moveInitializeMemory",
        "moveUpdate", "moveAssign", "assign", "getResult", "nextResult",
        "escalatePriority", "add", "async", "asyncUnlessCancelled", "spawn",
        "spawnUnlessCancelled", "addImmediateTask", "addImmediateTaskUnlessCancelled",
        "makeBorrowingIterator",
    } <= _SWIFT_LIBRARY_MEMBER_NAMES
    assert not {"sleep", "detached", "checkCancellation"} & _SWIFT_LIBRARY_MEMBER_NAMES


_NESTED = (
    "struct A {\n"
    "    func make() -> Foo { Foo() }\n"
    "    static func make() -> Foo { Foo() }\n"
    "    struct B<T> { static func make() -> Bar { Bar() } }\n"
    "    struct C<T, U> { static func make() -> Bar { Bar() } }\n"
    "    enum D { static func make() -> Bar { Bar() } }\n"
    "}\n"
    "struct Foo { func go() {} }\n"
    "struct Bar { func go() {} }\n"
    "extension A.D {\n"
    "    static func viaSelf() -> Bar { Self.make() }\n"
    "}\n"
)


def test_a_call_on_a_nested_type_states_the_whole_type(tmp_path: Path) -> None:
    """A static call on a nested type, generic or not, states the type it
    writes whole (``qualifier``), never its head ``A`` as a value's type:
    each spelling the grammar gives -- the generic re-read ``A.B<Int>``, the
    ``user_type`` ``A.C<Int, String>``, the plain path ``A.D`` -- and
    ``Self`` in an extension of ``A.D``, which states ``D`` itself. A value
    typed from such a call is typed by the nested type's member, not ``A``'s.
    """
    result = _analyze(tmp_path, {"Sources/App/a.swift": _NESTED, "Sources/App/b.swift": (
        "func g1() -> Bar { A.B<Int>.make() }\n"
        "func g2() -> Bar { A.C<Int, String>.make() }\n"
        "func g3() -> Bar { A.D.make() }\n"
        "func g4() { A.B<Int>.init() }\n"
        "func g5() { let v = A.D.make(); v.go() }\n"
        "func g6() { FileManager.default.go() }\n"
    )})
    for caller, written in (("g1", "A.B"), ("g2", "A.C"), ("g3", "A.D")):
        assert _facts(_one(_calls(result, caller), "make")) == {
            "qualifier": written, "call_construct": "method", "argument_count": 0,
        }, caller
    # ``A.B<Int>.init()`` constructs ``A.B``: an ``instantiates`` stub of
    # the whole spelling, no member call on ``A``.
    g4 = [e for e in result.edges if e.edge_type == "instantiates" and e.line == 4
          and e.src.endswith(":g4:function")]
    assert [(e.meta or {}).get("callee_name") for e in g4] == ["A.B"]
    # The run declares ``A.B``: its stub's module slot is no library type's.
    assert _one(_calls(result, "g1"), "make").dst == "swift:external:0-0:make:unresolved"
    assert _facts(_one(_calls(result, "A.D.viaSelf"), "make"))["qualifier"] == "D"
    assert _facts(_one(_calls(result, "g5"), "go"))["receiver_type_hint"] == "Bar"
    # Control: a value chain on a type head is typed by its head (INV-kotob).
    assert _facts(_one(_calls(result, "g6"), "go"))["receiver_type_hint"] == "FileManager"


def test_a_call_on_a_nested_type_binds_its_member(tmp_path: Path) -> None:
    data = _map(tmp_path, {"Sources/App/a.swift": _NESTED, "Sources/App/b.swift": (
        "func g1() -> Bar { A.B<Int>.make() }\n"
        "func g2() -> Bar { A.C<Int, String>.make() }\n"
        "func g3() -> Bar { A.D.make() }\n"
        "func g0() -> Foo { A.make() }\n"
    )})
    assert _resolved(data, "g1", "make") == [("App.A.B.make", "qualified")]
    assert _resolved(data, "g2", "make") == [("App.A.C.make", "qualified")]
    assert _resolved(data, "g3", "make") == [("App.A.D.make", "qualified")]
    assert _resolved(data, "A.D.viaSelf", "make") == [("App.A.D.make", "qualified")]
    # Control: the call on ``A`` runs ``A``'s static member.
    assert _resolved(data, "g0", "make") == [("App.A.make", "qualified")]


_BOX = (
    "class Box {\n"
    "    func build() -> Box { self }\n"
    "    static func build() -> Box { Box() }\n"
    "    static let shared = Box()\n"
    "    class var kind: Box.Type { Box.self }\n"
    "    var mine: Box.Type = Box.self\n"
    "}\n"
)
_METATYPE_CALLS = (
    "func c1() { let t = Box.self; _ = t.build() }\n"
    "func c2(b: Box) { _ = type(of: b).build() }\n"
    "func c3() { let m: Box.Type = Box.self; _ = m.build() }\n"
    "func c4() { _ = Box.kind.build() }\n"
    "func c5(p: Box.Type) { _ = p.build() }\n"
    "func c6() { _ = Box.self.build() }\n"
    "func c7(b: Box) { _ = b.mine.build() }\n"
    "func c8(p: Box.Type?) { _ = p?.build() }\n"
    "func v1(b: Box) { _ = b.build() }\n"
    "func v2() { _ = Box.shared.build() }\n"
    "func v3(b: Box?) { _ = b?.build() }\n"
)


def test_a_metatype_value_is_a_call_on_the_type(tmp_path: Path) -> None:
    """A value that IS a type -- ``Box.self`` bound to a ``let``, a
    parameter, local or property typed ``Box.Type`` (optional too), a
    static property of that type, ``Box.self`` itself -- calls the type's
    members: the stub states the type as ``Box.f()`` does (``qualifier``),
    never a ``Box`` value. ``type(of: b)`` states no receiver fact. The
    controls are calls on a ``Box`` value, ``Box.shared`` among them."""
    result = _analyze(tmp_path, {"Sources/App/a.swift": _BOX,
                                 "Sources/App/b.swift": _METATYPE_CALLS})
    on_type = {"qualifier": "Box", "call_construct": "method", "argument_count": 0}
    for caller in ("c1", "c3", "c4", "c5", "c6", "c7", "c8"):
        assert _facts(_one(_calls(result, caller), "build")) == on_type, caller
    assert _facts(_one(_calls(result, "c2"), "build")) == {
        "call_construct": "method", "argument_count": 0,
    }
    on_value = {"receiver_type_hint": "Box", "call_construct": "method", "argument_count": 0}
    for caller in ("v1", "v2", "v3"):
        assert _facts(_one(_calls(result, caller), "build")) == on_value, caller


def test_a_metatype_value_runs_the_type_member(tmp_path: Path) -> None:
    data = _map(tmp_path, {"Sources/App/a.swift": _BOX, "Sources/App/b.swift": _METATYPE_CALLS})
    nodes = {n["id"]: n for n in data["nodes"]}
    static_build = next(
        n["id"] for n in data["nodes"]
        if n["name"] == "Box.build" and (n.get("meta") or {}).get("static")
    )
    lands = {
        nodes[e["src"]]["name"]: e["dst"] == static_build
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved") and e["src"] in nodes
        and e["dst"] in nodes and nodes[e["dst"]]["name"] == "Box.build"
    }
    assert lands == {
        "c1": True, "c3": True, "c4": True, "c5": True, "c6": True, "c7": True, "c8": True,
        "v1": False, "v2": False, "v3": False,
    }


@pytest.mark.parametrize(("written", "the_type"), [
    ("Box.Type", "Box"), ("Box.Type?", "Box"), ("any P.Type", "P"),
    ("A.B.Type", "A.B"), (".Type", None), ("Box", None), (None, None),
])
def test_a_metatype_spelling_names_its_type(written: str | None, the_type: str | None) -> None:
    """The type a metatype spelling is the metatype of: an optional and an
    existential ``any`` are read through; any other spelling names none."""
    assert m._swift_metatype(written) == the_type


def test_a_parameter_of_a_nested_type_is_typed_whole(tmp_path: Path) -> None:
    """``x: A.B`` types ``x`` as ``A.B``, never as its head ``A``."""
    result = _analyze(tmp_path, {"Sources/App/a.swift": _NESTED + (
        "func p1(x: A.B<Int>, y: A) { x.go(); y.go() }\n"
    )})
    hints = sorted(
        (e.meta or {}).get("receiver_type_hint") for e in _calls(result, "p1")
    )
    assert hints == ["A", "A.B"]
