# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A construction the Swift analyzer resolves in file asks the core's chooser.

``T(..)`` and ``T.init(..)`` of a type the file declares in view draw an
``instantiates`` edge to the type and, when the core's chooser selects one
(``construction.chosen_initializer``), a ``calls`` edge to the init, marked
``call_construct="constructor"``: the candidates
``construction.initializers_by_name`` places under the type, the competitor
row with the run's tables (an extension's conformance in another file
included), the analyzer's own screen. ``Self.init(..)`` is such a
construction; ``self.init`` in an initializer and ``super.init`` run an init
without constructing and stay ``calls``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.swift import analyze_swift


def _at(tmp_path: Path, files: dict[str, str], path: str, line: int) -> list[tuple[str, str, int]]:
    """``(edge type, target name, target line)`` of each resolved call-family
    edge at ``line`` of ``path``."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (e.edge_type, by_id[e.dst].name, by_id[e.dst].span.start_line)
        for e in result.edges
        if e.edge_type in ("calls", "instantiates") and e.dst in by_id and e.line == line
        and by_id[e.src].path == path
    )


def test_an_extensions_conformance_in_another_file_refuses_in_file(tmp_path: Path) -> None:
    files = {
        "A.swift": "struct Coded {\n    init(v: Int) {}\n}\n"
                   "func use(d: Decoder) throws {\n    _ = try Coded(from: d)\n    _ = Coded(v: 1)\n}\n",
        "B.swift": "extension Coded: Decodable {}\n",
    }
    assert _at(tmp_path, files, "A.swift", 5) == [("instantiates", "Coded", 1)]
    # Control: labels the supplied ``init(from:)`` cannot take.
    assert _at(tmp_path, files, "A.swift", 6) == [
        ("calls", "Coded.init", 2), ("instantiates", "Coded", 1),
    ]


def test_two_types_of_one_chain_beside_an_extension_init_choose_nothing(tmp_path: Path) -> None:
    files = {
        "A.swift": "#if os(Linux)\nstruct Twin { init(a: Int) {} }\n#else\n"
                   "struct Twin { init(a: Int) {} }\n#endif\n"
                   "func use() {\n    _ = Twin(a: 1)\n}\n",
        "B.swift": "extension Twin { init(b: Int) { self.init(a: b) } }\n",
    }
    assert [d[:2] for d in _at(tmp_path, files, "A.swift", 7)] == [("instantiates", "Twin")]


def test_control_two_types_of_one_chain_with_no_extension_init(tmp_path: Path) -> None:
    files = {
        "A.swift": "#if os(Linux)\nstruct Twin { init(a: Int) {} }\n#else\n"
                   "struct Twin { init(a: Int) {} }\n#endif\n"
                   "func use() {\n    _ = Twin(a: 1)\n}\n",
    }
    assert [d[:2] for d in _at(tmp_path, files, "A.swift", 7)] == [
        ("calls", "Twin.init"), ("instantiates", "Twin"),
    ]


def test_an_extension_of_a_shadowed_library_type_is_not_the_nested_types(
    tmp_path: Path,
) -> None:
    # ``extension Result`` extends Swift's ``Result``; inside ``PathMonitor``
    # ``Result(z: 1)`` names the nested type, whose own init does not take it.
    files = {
        "A.swift": "enum PathMonitor {\n    struct Result {\n        init(r: Int) {}\n    }\n"
                   "    static func use() {\n        _ = Result(r: 1)\n        _ = Result(z: 1)\n"
                   "    }\n}\n",
        "B.swift": "extension Result { init(z: Int) { fatalError() } }\n",
    }
    assert _at(tmp_path, files, "A.swift", 6) == [
        ("calls", "Result.init", 3), ("instantiates", "Result", 2),
    ]
    assert _at(tmp_path, files, "A.swift", 7) == [("instantiates", "Result", 2)]


def test_self_init_in_an_initializer_runs_an_init_without_constructing(tmp_path: Path) -> None:
    """Only ``self.init`` in an initializer (and ``super.init``) delegates.
    ``Self.init(a: 1)`` constructs ``S`` as ``S(a: 1)`` does, and so does
    ``self.init`` on the metatype in a static member; this replaces a pin
    that held ``Self.init`` in a static member as a delegating ``calls``."""
    files = {"A.swift": "struct S {\n    init(a: Int) {}\n"
                        "    static func make() -> S { Self.init(a: 1) }\n"
                        "    init(b: Int) { self.init(a: b) }\n"
                        "    static func meta() -> S { self.init(a: 2) }\n"
                        "    func copy() -> S { Self.init(a: 3) }\n"
                        "    static func plain() -> S { S(a: 4) }\n}\n"
                        "class C {\n    init(a: Int) {}\n"
                        "    class func make() -> C { Self.init(a: 1) }\n}\n"}
    constructs = [("calls", "S.init", 2), ("instantiates", "S", 1)]
    for line in (3, 5, 6, 7):
        assert _at(tmp_path, files, "A.swift", line) == constructs, line
    assert _at(tmp_path, files, "A.swift", 4) == [("calls", "S.init", 2)]
    assert _at(tmp_path, files, "A.swift", 11) == [
        ("calls", "C.init", 10), ("instantiates", "C", 9),
    ]


def _tie(tmp_path: Path, files: dict[str, str], path: str, line: int) -> list[list[int]]:
    """The candidate lines of each unresolved call-family stub at ``line``."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    return [
        sorted(by_id[c].span.start_line for c in (e.meta or {}).get("candidates") or ())
        for e in result.edges
        if e.edge_type in ("calls", "instantiates") and not e.is_resolved and e.line == line
        and by_id[e.src].path == path
    ]


_DISFAVOURED = (
    "struct Del {\n"
    "    init(a: Int) {}\n"
    "    @_disfavoredOverload init(a: String) {}\n"
    "    init(z: Int) { self.init(a: z) }\n"
    "    init(y: String) { self.init(a: y) }\n"
    "}\n"
    "func use(q: Q) {\n"
    "    _ = Del(a: q)\n"
    "}\n"
)


def test_a_disfavoured_init_decides_no_delegation(tmp_path: Path) -> None:
    """``@_disfavoredOverload`` is the type checker's tie-break among
    overloads it has typed; with the argument's type unknown it does not say
    which init a delegating ``self.init`` runs: a tie, as the analyzer
    answered before constructions asked the core."""
    files = {"A.swift": _DISFAVOURED}
    for line in (4, 5):
        assert _at(tmp_path, files, "A.swift", line) == []
        assert _tie(tmp_path, files, "A.swift", line) == [[2, 3]]


def test_a_disfavoured_init_decides_no_construction(tmp_path: Path) -> None:
    files = {"A.swift": _DISFAVOURED}
    assert _at(tmp_path, files, "A.swift", 8) == [("instantiates", "Del", 1)]


def test_control_without_the_attribute_the_labels_still_tie(tmp_path: Path) -> None:
    files = {"A.swift": _DISFAVOURED.replace("@_disfavoredOverload ", "")}
    assert _tie(tmp_path, files, "A.swift", 4) == [[2, 3]]
    assert _at(tmp_path, files, "A.swift", 8) == [("instantiates", "Del", 1)]


_PACKAGE = (
    "// swift-tools-version:5.9\nimport PackageDescription\n"
    "let package = Package(name: \"Q\", targets: [\n"
    "  .target(name: \"Low\"), .target(name: \"High\", dependencies: [\"Low\"]),\n"
    "  .target(name: \"Ext\", dependencies: [\"High\"]),\n])\n"
)


def test_a_delegation_runs_only_an_extension_init_both_files_see(tmp_path: Path) -> None:
    """An init an extension declares is a delegation's candidate when the
    extension sees the type AND the call's file sees the extension.
    ``High`` imports ``Low``, whose ``extension Result`` extends Swift's
    ``Result`` (it cannot see ``High.Result``); ``Ext`` extends ``High.U``,
    and ``High`` does not import ``Ext``. Neither is run by ``High``."""
    (tmp_path / "Package.swift").write_text(_PACKAGE)
    files = {
        "Low/L.swift": "extension Result { public init(x: Int) { fatalError() } }\n",
        "High/H.swift": "import Low\n"
                        "public enum Result { case ok }\n"
                        "extension Result { init(y: Int) { self.init(x: y) } }\n"
                        "public struct U {\n    init(a: Int) {}\n"
                        "    init(z: Int) { self.init(b: z) }\n"
                        "    init(w: Int) { self.init(own: w) }\n}\n"
                        "extension U { init(own: Int) { self.init(a: own) } }\n",
        "Ext/E.swift": "import High\nextension U { public init(b: Int) { fatalError() } }\n",
    }
    for rel, text in files.items():
        (tmp_path / "Sources" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "Sources" / rel).write_text(text)
    result = analyze_swift(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    resolved = {
        e.line: by_id[e.dst].span.start_line for e in result.edges
        if e.edge_type == "calls" and e.dst in by_id and by_id[e.src].path == "Sources/High/H.swift"
    }
    assert 3 not in resolved and 6 not in resolved
    # Control: an extension of the same module, which the call sees.
    assert resolved[7] == 9


def _stubs(tmp_path: Path, files: dict[str, str], path: str, line: int) -> list[tuple[str, str]]:
    """``(edge type, callee name)`` of each unresolved call-family stub at
    ``line`` of ``path`` (a top-level statement's is the file anchor's)."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (e.edge_type, e.dst.split(":")[-2])
        for e in result.edges
        if e.edge_type in ("calls", "instantiates") and not e.is_resolved and e.line == line
        and (by_id[e.src].path == path if e.src in by_id else e.src == f"swift:{path}:1-1:file:file")
    )


_SYNTACTIC = (
    "struct Box<V> { init(v: V) {} }\n"
    "struct Plain { init(a: Int) {} }\n"
    "enum Outer { struct In<V> { init() {} } }\n"
    "protocol P { init(a: Int) }\n"
    "extension P { static func mk() -> Self { Self(a: 1) } }\n"
    "func use() {\n"
    "    _ = Box<Int>(v: 1)\n"
    "    let p: Plain = .init(a: 3)\n"
    "    let q: Plain? = .init(a: 4)\n"
    "    _ = Outer.In<Int>()\n"
    "    let r: Outer.In<Int> = .init()\n"
    "    _ = Array<Int>(repeating: 0, count: 1)\n"
    "    let u: URL = .init(string: \"\")\n"
    "}\n"
    "func takes(_ p: Plain) -> Plain { .init(a: 6) }\n"
    "struct Q { var p: Plain = .init(a: 5)\n"
    "    static func m() -> Q { Self() }\n    init() {} }\n"
)


def test_a_construction_the_syntax_shows(tmp_path: Path) -> None:
    """``T<X>(..)`` (Swift writes no type arguments on a function call),
    ``Self(..)``, and ``.init(..)`` initializing a declaration with a written
    type construct the type."""
    files = {"A.swift": _SYNTACTIC}
    box = [("calls", "Box.init", 1), ("instantiates", "Box", 1)]
    plain = [("calls", "Plain.init", 2), ("instantiates", "Plain", 2)]
    inner = [("calls", "In.init", 3), ("instantiates", "In", 3)]
    assert _at(tmp_path, files, "A.swift", 7) == box
    assert _at(tmp_path, files, "A.swift", 8) == plain
    assert _at(tmp_path, files, "A.swift", 10) == inner
    assert _at(tmp_path, files, "A.swift", 11) == inner
    assert _at(tmp_path, files, "A.swift", 16) == plain  # a property's value
    assert _at(tmp_path, files, "A.swift", 17) == [("calls", "Q.init", 18), ("instantiates", "Q", 16)]
    # A library type's: an ``instantiates`` stub of its name.
    assert _stubs(tmp_path, files, "A.swift", 12) == [("instantiates", "Array")]
    assert _stubs(tmp_path, files, "A.swift", 13) == [("instantiates", "URL")]
    # Controls: an optional's ``.init`` may be ``Optional``'s; one in return
    # position states no type; ``Self`` in a protocol's extension is the
    # conforming type, which nothing names. Each is reported as before.
    for line in (9, 15):
        assert _at(tmp_path, files, "A.swift", line) == [], line
        assert _stubs(tmp_path, files, "A.swift", line) == [("calls", "init")], line
    assert _stubs(tmp_path, files, "A.swift", 5) == [("calls", "Self")]


def test_a_written_type_is_read_through_try_and_await(tmp_path: Path) -> None:
    """``let p: Plain = try .init(a: 1)`` and ``try await .init(..)``: the
    declaration's written type is the one constructed, ``try`` and ``await``
    in front of the call looked through."""
    files = {"A.swift": (
        "struct Plain { init(a: Int) throws {} }\n"
        "func f() async throws {\n"
        "    let p: Plain = try .init(a: 1)\n"
        "    _ = p\n"
        "    let q: Plain = try await .init(a: 2)\n"
        "    _ = q\n"
        "}\n"
    )}
    plain = [("calls", "Plain.init", 1), ("instantiates", "Plain", 1)]
    assert _at(tmp_path, files, "A.swift", 3) == plain
    assert _at(tmp_path, files, "A.swift", 5) == plain


def test_a_member_a_local_type_does_not_declare_constructs_nothing(tmp_path: Path) -> None:
    """``let m: Outer.Missing = .init(x: 2)`` where ``Outer`` is a type local
    to the function: no extension can add a member to a local type, so the
    spelling names no type, and nothing is drawn or reported -- not the
    top-level ``Missing``, and no stub."""
    files = {"A.swift": (
        "struct Missing { init(x: Int) {} }\n"
        "func f() {\n"
        "    struct Outer {\n"
        "        init(x: Int) {}\n"
        "    }\n"
        "    let m: Outer.Missing = .init(x: 2)\n"
        "    _ = m\n"
        "    let o: Missing = .init(x: 3)\n"
        "    _ = o\n"
        "}\n"
    )}
    assert _at(tmp_path, files, "A.swift", 6) == []
    assert _stubs(tmp_path, files, "A.swift", 6) == []
    # Control: a written type the file declares is constructed.
    assert _at(tmp_path, files, "A.swift", 8) == [
        ("calls", "Missing.init", 1), ("instantiates", "Missing", 1),
    ]


_UNREAD_WHERE = (
    "public struct Each<S, A, Data: Collection, ID: Hashable, Content: View>: View {\n"
    "  let content: Content\n"
    "  public init<E>(\n"
    "    _ store: Store<Data, (id: ID, action: A)>\n"
    "  )\n"
    "  where\n"
    "    Data == Array<S>,\n"
    "    Content == WithViewStore<\n"
    "      Array<S>, (id: ID, action: A),\n"
    "      ForEach<Array<S>, ID, E>\n"
    "    >\n"
    "  {\n"
    "    self.content = 1\n"
    "  }\n"
    "}\n"
    "let global = Holder<Int>(v: 1)\n"
)


def test_a_where_clause_the_grammar_misreads_constructs_nothing(tmp_path: Path) -> None:
    """swift-composable-architecture's ``Deprecations.swift`` shape: the
    grammar does not take the multi-line ``where`` clause and recovers
    ``ForEach<..>`` and the init's body as a top-level construction with a
    trailing closure. A top-level statement it could not read draws no
    construction."""
    files = {"A.swift": _UNREAD_WHERE}
    assert _stubs(tmp_path, files, "A.swift", 10) == []
    # Control: a top-level construction the grammar reads.
    assert _stubs(tmp_path, files, "A.swift", 16) == [("instantiates", "Holder")]



_GENERIC = (
    "protocol Initable { init() }\n"
    "struct Value: Initable {\n    init() {}\n    init(v: Int) {}\n}\n"
    "func make<Value: Initable>(_ t: Value.Type) -> Value {\n"
    "    let a = Value.init()\n"
    "    let b: Value = .init()\n"
    "    let c = Value()\n"
    "    _ = (b, c)\n"
    "    return a\n}\n"
    "struct Cache<Value: Initable> {\n"
    "    func fresh() -> Value { Value.init() }\n}\n"
    "extension Cache {\n"
    "    func fresh2() -> Value { Value() }\n}\n"
    "func plain() -> Value { Value.init() }\n"
)


def _every(tmp_path: Path, files: dict[str, str], path: str, line: int) -> list[tuple[str, str]]:
    """``(edge type, target name)`` of every call-family edge at ``line`` of
    ``path``, resolved or a stub."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (e.edge_type, by_id[e.dst].name if e.dst in by_id else e.dst.split(":")[-2])
        for e in result.edges
        if e.edge_type in ("calls", "instantiates") and e.line == line
        and e.src in by_id and by_id[e.src].path == path
    )


def test_a_generic_parameter_named_like_a_type_constructs_nothing(tmp_path: Path) -> None:
    """Inside ``func make<Value: Initable>``, a generic type's body and an
    extension of that type, ``Value`` is the parameter, not the file's
    ``struct Value``: ``Value.init()``, ``let b: Value = .init()`` and
    ``Value()`` construct no repository type and report no stub."""
    files = {"G.swift": _GENERIC}
    for line in (7, 8, 9, 14, 17):
        assert _every(tmp_path / str(line), files, "G.swift", line) == [], line
    # Control: where no parameter of that name is in scope, the struct.
    assert _every(tmp_path / "control", files, "G.swift", 19) == [
        ("calls", "Value.init"), ("instantiates", "Value"),
    ]


def test_the_chosen_init_is_a_marked_call_beside_the_type_edge(tmp_path: Path) -> None:
    """One ``instantiates`` edge per construction, to the type; the init the
    core's chooser selects is a ``calls`` edge from the same caller at the
    same line, marked ``call_construct="constructor"``. No ``instantiates``
    edge lands on an init."""
    (tmp_path / "A.swift").write_text(
        "struct Box {\n    init(a: Int) {}\n    init(b: Int) {}\n}\n"
        "func use() {\n    _ = Box(a: 1)\n    _ = Box.init(b: 2)\n    _ = Box(c: 3)\n}\n"
    )
    result = analyze_swift(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    use = next(s for s in result.symbols if s.name == "use")
    at = {
        line: sorted(
            (e.edge_type, by_id[e.dst].name, by_id[e.dst].kind, (e.meta or {}).get("call_construct"))
            for e in result.edges
            if e.src == use.id and e.line == line and e.dst in by_id
            and e.edge_type in ("calls", "instantiates")
        )
        for line in (6, 7, 8)
    }
    # Reach: each chosen init is reached by a marked call.
    for line in (6, 7):
        assert at[line] == [
            ("calls", "Box.init", "constructor", "constructor"),
            ("instantiates", "Box", "struct", "function"),
        ], line
    # Control: labels no init takes choose none, and the type edge stands alone.
    assert at[8] == [("instantiates", "Box", "struct", "function")]
    assert not any(
        e.edge_type == "instantiates" and e.dst in by_id and by_id[e.dst].kind == "constructor"
        for e in result.edges
    )
