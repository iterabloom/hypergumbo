# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-sogof: a Swift initialiser, deinitialiser and property observer is its own call source.

The analyzer emitted NO symbol for ``init`` / ``convenience init`` / ``required
init`` or ``deinit``, and a ``willSet`` / ``didSet`` observer was not in the set
of declarations a call is anchored on. So every call in those bodies was
credited to the enclosing TYPE (INV-bamij's fallback), and a constructor call
``T(...)`` could not land on the initialiser it runs: it landed on the type.

Now:

* an ``init_declaration`` is ``kind="constructor"`` named ``Type.init``, with its
  argument labels (``meta["arg_labels"]``) and its parameters
  (``meta["parameters"]``, ADR-0058's arity home, defaults and variadics
  marked); a protocol's ``init`` requirement is one too;
* a ``deinit_declaration`` is ``kind="method"`` named ``Type.deinit`` (the C# /
  C++ destructor precedent; the registry has no destructor kind);
* a call in an observer is credited to the stored property that owns it, as a
  computed property's accessor calls already were -- but a call in the
  property's INITIALISER stays on the type (INV-bamij);
* a construction of a type this file declares in view -- ``T(...)``,
  ``T.init(...)`` -- is an ``instantiates`` edge to the type, and a ``calls``
  edge, same caller and line, marked ``call_construct="constructor"``, to the
  ``init`` the core's chooser selects
  (``construction.chosen_initializer``: the competitor row, the labels'
  screen, an exact binding before one that needs defaults where the facts
  show it, Swift's own ranking). A closure is no value of a type the run
  declares as a class, struct or enum. Several that admit, or none, or an
  initializer the source does not declare that may run instead (a struct's
  memberwise one, an inherited one, a library protocol's), leave the type
  edge alone; no init is picked by position;
* ``self.init(...)``, ``Self.init(...)`` and ``super.init(...)`` run an init
  without constructing: a ``calls`` edge to the one the labels choose, else a
  reported call.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.swift import analyze_swift

_NODE = """\
func helper() -> Int { return 1 }
func helper2() -> Int { return 2 }

class Node {
    var key: Int
    init(key: Int) {
        self.key = key
        _ = helper()
    }
    convenience init() {
        self.init(key: 0)
    }
    required init?(coder: Int, extra: String = "") {
        self.key = coder
    }
    deinit {
        _ = helper2()
    }
    var watched: Int = helper() {
        willSet { _ = helper() }
        didSet { _ = helper2() }
    }
}

struct Plain {
    var a: Int
}

class Sub: Node {
    override init(key: Int) {
        super.init(key: key)
    }
}

func make() {
    let n = Node(key: 3)
    let m = Node()
    let p = Plain(a: 1)
    let q = Node.init(key: 4)
    let r = Node(coder: 1)
    let s = Node(coder: 1, extra: "x")
    _ = (n, m, p, q, r, s)
}

protocol Maker {
    init(seed: Int)
}
"""


def _analyze(tmp_path: Path, files: dict[str, str]):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    return result, {s.id: s for s in result.symbols}


def _calls(result, by_id) -> list[tuple[int, str, str, int | None]]:
    """``(line, src name, dst name, dst start line)`` for every ``calls`` edge
    but a construction's marked one (``_built`` lists those)."""
    out = []
    for e in result.edges:
        if e.edge_type != "calls" or (e.meta or {}).get("call_construct") == "constructor":
            continue
        src = by_id.get(e.src)
        dst = by_id.get(e.dst)
        out.append((
            e.line,
            src.name if src else e.src,
            dst.name if dst else e.dst,
            dst.span.start_line if dst else None,
        ))
    return sorted(out)


def _built(result, by_id) -> list[tuple[int, str, str, int | None]]:
    """``(line, src name, dst name, dst start line)`` for every construction
    edge: an ``instantiates`` edge to the type, or the ``calls`` edge marked
    ``call_construct="constructor"`` to the init chosen. The shape is asserted
    on the way: no ``instantiates`` edge lands on an init, every marked
    ``calls`` edge does."""
    out = []
    for e in result.edges:
        marked = (e.meta or {}).get("call_construct") == "constructor"
        if not (e.edge_type == "instantiates" or (e.edge_type == "calls" and marked)):
            continue
        src, dst = by_id[e.src], by_id[e.dst]
        assert (dst.kind == "constructor") == (e.edge_type == "calls"), (e.edge_type, dst.name)
        out.append((e.line, src.name, dst.name, dst.span.start_line))
    return sorted(out)


def _stub(name: str) -> str:
    """The dst of the stub a reported call to ``name`` makes."""
    return f"swift:external:0-0:{name}:unresolved"


def _at(calls, line: int) -> list[tuple[int, str, str, int | None]]:
    return [c for c in calls if c[0] == line]


class TestInitialiserSymbols:
    def test_each_init_is_a_constructor_symbol(self, tmp_path: Path) -> None:
        result, _ = _analyze(tmp_path, {"A.swift": _NODE})
        inits = sorted(
            (s.span.start_line, s.name, s.kind, s.meta["arg_labels"])
            for s in result.symbols if s.name.endswith(".init")
        )
        assert inits == [
            (6, "Node.init", "constructor", ["key"]),
            (10, "Node.init", "constructor", []),
            (13, "Node.init", "constructor", ["coder", "extra"]),
            (30, "Sub.init", "constructor", ["key"]),
            (46, "Maker.init", "constructor", ["seed"]),
        ]

    def test_parameters_record_defaults(self, tmp_path: Path) -> None:
        result, _ = _analyze(tmp_path, {"A.swift": _NODE})
        required = next(
            s for s in result.symbols
            if s.name == "Node.init" and s.span.start_line == 13
        )
        assert required.meta["parameters"] == [
            {"name": "coder", "type": "Int", "default": False},
            {"name": "extra", "type": "String", "default": True},
        ]
        assert "required" in required.modifiers
        assert required.qualified_name == "Node.init"
        assert required.signature == "(coder: Int, extra: String)"
        assert required.stable_id

    def test_modifiers_and_exports(self, tmp_path: Path) -> None:
        result, _ = _analyze(tmp_path, {"A.swift": _NODE})
        by_line = {s.span.start_line: s for s in result.symbols if s.kind == "constructor"}
        assert "convenience" in by_line[10].modifiers
        assert "override" in by_line[30].modifiers
        assert by_line[6].is_exported is False
        # A protocol requirement is as reachable as its protocol.
        assert by_line[46].is_exported is True

    def test_deinit_is_a_method_symbol(self, tmp_path: Path) -> None:
        result, _ = _analyze(tmp_path, {"A.swift": _NODE})
        deinit = [s for s in result.symbols if s.name == "Node.deinit"]
        assert len(deinit) == 1
        assert deinit[0].kind == "method"
        assert (deinit[0].span.start_line, deinit[0].span.end_line) == (16, 18)

    def test_variadic_parameter_is_marked(self, tmp_path: Path) -> None:
        result, _ = _analyze(tmp_path, {"A.swift": """\
struct V {
    init(_ items: Int..., label: String = "x") {}
}
"""})
        init = next(s for s in result.symbols if s.kind == "constructor")
        assert init.meta["arg_labels"] == [None, "label"]
        assert init.meta["parameters"] == [
            {"name": "items", "type": "Int", "default": False, "variadic": True},
            {"name": "label", "type": "String", "default": True},
        ]


class TestBodiesAnchorOnTheirDeclaration:
    def test_init_deinit_and_observer_calls(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": _NODE})
        calls = _calls(result, by_id)
        # ADR-0064 (batch 5d): a bare call is reported (the shared linkers
        # bind it to the module's function); what is pinned here is its SOURCE.
        assert _at(calls, 8) == [(8, "Node.init", _stub("helper"), None)]
        assert _at(calls, 17) == [(17, "Node.deinit", _stub("helper2"), None)]
        assert _at(calls, 20) == [(20, "Node.watched", _stub("helper"), None)]
        assert _at(calls, 21) == [(21, "Node.watched", _stub("helper2"), None)]
        # INV-bamij's choice stands for the property's INITIALISER.
        assert _at(calls, 19) == [(19, "Node", _stub("helper"), None)]
        # And the source really holds the call (INV-midag): containment.
        for e in result.edges:
            if e.edge_type == "calls" and e.src in by_id:
                span = by_id[e.src].span
                assert span.start_line <= e.line <= span.end_line, e

    def test_no_call_is_anchored_on_the_class(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": _NODE})
        on_class = [c for c in _calls(result, by_id) if c[1] in ("Node", "Sub")]
        assert on_class == [(19, "Node", _stub("helper"), None)]

    def test_top_level_observer_anchors_on_the_variable(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
func ping() {}
var level: Int = 0 {
    didSet { ping() }
}
"""})
        assert _at(_calls(result, by_id), 3) == [(3, "level", _stub("ping"), None)]


class TestConstructionLandsOnTheInit:
    def test_constructions_choose_the_init_by_labels(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": _NODE})
        calls = _calls(result, by_id)
        assert _at(calls, 11) == [(11, "Node.init", "Node.init", 6)]   # self.init(key:)
        assert _at(calls, 31) == [(31, "Sub.init", "Node.init", 6)]    # super.init(key:)
        built = _built(result, by_id)
        # A construction: the type, and the init the labels choose.
        assert _at(built, 36) == [(36, "make", "Node", 4), (36, "make", "Node.init", 6)]
        assert _at(built, 37) == [(37, "make", "Node", 4), (37, "make", "Node.init", 10)]
        assert _at(built, 39) == [(39, "make", "Node", 4), (39, "make", "Node.init", 6)]
        # A default omitted.
        assert _at(built, 40) == [(40, "make", "Node", 4), (40, "make", "Node.init", 13)]
        assert _at(built, 41) == [(41, "make", "Node", 4), (41, "make", "Node.init", 13)]
        # None of them is a ``calls`` edge any more.
        assert [c for c in calls if 36 <= c[0] <= 41] == []

    def test_a_type_with_no_init_keeps_the_type(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": _NODE})
        assert _at(_built(result, by_id), 38) == [(38, "make", "Plain", 25)]

    def test_no_init_admits_keeps_the_type(self, tmp_path: Path) -> None:
        # The struct's memberwise initialiser survives an init declared in an
        # extension; ``S(a:)`` is that one, which has no symbol. It competes
        # with every declared init (the competitor row knows no property's
        # name), so ``S(text:)`` too is left on the type.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct S {
    var a: Int
}
extension S {
    init(text: String) { self.a = 0 }
}
func use() {
    _ = S(a: 1)
    _ = S(text: "x")
}
"""})
        built = _built(result, by_id)
        assert _at(built, 8) == [(8, "use", "S", 1)]
        assert _at(built, 9) == [(9, "use", "S", 1)]

    def test_control_an_init_in_the_body_takes_the_memberwise_away(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct S {
    var a: Int
    init(a: Int) { self.a = a }
}
extension S {
    init(text: String) { self.a = 0 }
}
func use() {
    _ = S(a: 1)
    _ = S(text: "x")
}
"""})
        built = _built(result, by_id)
        assert _at(built, 9) == [(9, "use", "S", 1), (9, "use", "S.init", 3)]
        assert _at(built, 10) == [(10, "use", "S", 1), (10, "use", "S.init", 6)]

    def test_cross_file_construction(self, tmp_path: Path) -> None:
        # A type of another file is no position's: the call is reported, and
        # the shared pass binds it to the type (``instantiates``) and to the
        # init it chooses (``calls`` marked ``call_construct="constructor"``),
        # by the same chooser.
        from _swift_linked import analyze_and_link

        for name, text in {
            "A.swift": "class Store {\n    init(path: String) {}\n    init(url: Int) {}\n}\n",
            "B.swift": "func open() {\n    _ = Store(url: 1)\n}\n",
        }.items():
            (tmp_path / name).write_text(text)
        result = analyze_and_link(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        hits = [
            (e.edge_type, by_id[e.src].name, by_id[e.dst].name, by_id[e.dst].span.start_line,
             e.resolved_by, (e.meta or {}).get("call_construct"))
            for e in result.edges
            if e.edge_type in ("instantiates", "calls") and e.dst in by_id and e.line == 2
            and by_id[e.src].path == "B.swift"
        ]
        assert sorted(hits) == [
            ("calls", "open", "Store.init", 3, "same_module", "constructor"),
            ("instantiates", "open", "Store", 1, "same_module", None),
        ]

    def test_trailing_closure_and_variadic(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct V {
    init(_ items: Int...) {}
    init(count: Int = 0, body: () -> Void) {}
}
func use() {
    _ = V(1, 2, 3)
    _ = V { }
    _ = V(count: 2) { }
}
"""})
        built = _built(result, by_id)
        assert _at(built, 6) == [(6, "use", "V", 1), (6, "use", "V.init", 2)]
        assert _at(built, 7) == [(7, "use", "V", 1), (7, "use", "V.init", 3)]
        assert _at(built, 8) == [(8, "use", "V", 1), (8, "use", "V.init", 3)]

    def test_a_labelled_further_trailing_closure_and_a_label_after_a_variadic(
        self, tmp_path: Path,
    ) -> None:
        # ``V(x: 1) { } other: { }``: the second closure carries its label, so
        # only the init that has ``other`` takes it. ``W(1, 2, label: 3)``: the
        # variadic absorbs 1 and 2, then ``label`` binds the next parameter.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct V {
    init(x: Int, body: () -> Void, other: () -> Void) {}
    init(x: Int, body: () -> Void) {}
}
struct W {
    init(_ items: Int..., label: Int) {}
    init(_ items: Int...) {}
}
func use() {
    _ = V(x: 1) { } other: { }
    _ = W(1, 2, label: 3)
}
"""})
        built = _built(result, by_id)
        assert _at(built, 10) == [(10, "use", "V", 1), (10, "use", "V.init", 2)]
        assert _at(built, 11) == [(11, "use", "W", 5), (11, "use", "W.init", 6)]

    def test_an_explicit_init_call_left_with_several_is_on_the_type(
        self, tmp_path: Path,
    ) -> None:
        # ``T.init(1)`` of a type this file declares is a construction, as
        # ``T(1)`` is: two admit an unlabelled argument and nothing says
        # which, so the type edge stands alone and no init is picked by
        # position (ADR-0064); nothing is reported.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct T {
    init(_ a: Int) {}
    init(_ b: String) {}
}
func use() {
    _ = T.init(1)
}
"""})
        assert [e for e in result.edges if e.edge_type == "calls" and e.line == 6] == []
        assert _at(_built(result, by_id), 6) == [(6, "use", "T", 1)]

    def test_an_explicit_init_call_one_init_takes_reaches_it(self, tmp_path: Path) -> None:
        # Control: ``T.init(z: 1)`` binds no init of ``T``: the type alone;
        # one that one init takes reaches it too.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct T {
    init(_ a: Int) {}
    init(_ b: String) {}
    init(named: String) {}
}
func use() {
    _ = T.init(z: 1)
    _ = T.init(named: "x")
}
"""})
        built = _built(result, by_id)
        assert _at(built, 7) == [(7, "use", "T", 1)]
        assert _at(built, 8) == [(8, "use", "T", 1), (8, "use", "T.init", 4)]

    def test_a_trailing_closure_never_binds_an_opaque_or_existential_parameter(
        self, tmp_path: Path,
    ) -> None:
        # TCA's ``Reduce { state, action in ... }`` beside ``init(_ r: some
        # Reducer)``: ``some P`` / ``any P`` / ``P & Q`` are read as types, so
        # only the function-typed init admits the closure, with no ambiguity.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct R {
    init(_ reducer: some P) {}
    init(_ other: any P) {}
    init(_ both: P & Q) {}
    init(_ reduce: @escaping (Int) -> Int) {}
}
func use() {
    _ = R { x in x }
}
"""})
        hits = [
            e for e in result.edges
            if e.edge_type in ("instantiates", "calls") and e.line == 8
        ]
        assert sorted((e.edge_type, by_id[e.dst].name, by_id[e.dst].span.start_line) for e in hits) == [
            ("calls", "R.init", 5), ("instantiates", "R", 1),
        ]
        assert all("resolution_quality" not in e.meta for e in hits)

    def test_several_that_admit_leave_the_construction_on_the_type(self, tmp_path: Path) -> None:
        # Two inits admit ``T(1)`` and nothing says which runs: the
        # construction lands on the type, as one no init admits does, and no
        # init is picked by position (ADR-0064 rulings 3, 4).
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct T {
    init(_ a: Int) {}
    init(_ b: String) {}
    init(named: String) {}
}
func use() {
    _ = T(1)
    _ = T(named: "x")
}
"""})
        built = _built(result, by_id)
        assert _at(built, 7) == [(7, "use", "T", 1)]
        assert _at(built, 8) == [(8, "use", "T", 1), (8, "use", "T.init", 4)]
        assert all(
            "resolution_quality" not in e.meta for e in result.edges if e.line in (7, 8)
        )

    def test_a_closure_is_no_value_of_a_declared_type(self, tmp_path: Path) -> None:
        # ``Foo { Value() }``: ``Value`` is a struct this run declares, which
        # a closure is not; only the function-typed init takes it, trailing
        # or in parentheses.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct Value {}
struct Foo {
    init(_ v: Value) {}
    init(_ build: () -> Value) {}
}
func use() {
    _ = Foo { Value() }
    _ = Foo({ Value() })
    _ = Foo(Value())
}
"""})
        built = _built(result, by_id)
        assert [c for c in _at(built, 7) if c[2] == "Foo.init"] == [(7, "use", "Foo.init", 4)]
        assert [c for c in _at(built, 8) if c[2] == "Foo.init"] == [(8, "use", "Foo.init", 4)]
        # Control: a value in parentheses may be either: left on the type.
        assert [c[2] for c in _at(built, 9) if c[2] != "Value"] == ["Foo"]

    def test_a_name_the_run_does_not_declare_as_a_value_type_may_take_a_closure(
        self, tmp_path: Path,
    ) -> None:
        # A generic parameter (the type's, the init's), a protocol, a
        # typealias (declared in ANOTHER file, and naming a function type,
        # though a struct nested elsewhere shares its name) and a type the
        # run does not declare may each be a closure's type: the closure
        # binds the lone init, which is chosen. Each name is also a struct of
        # the run, in another file: the generic parameter and the typealias
        # are what the parameter means. Control: a struct the run declares
        # (``Solid``) takes no closure, and the construction stays on the type.
        result, by_id = _analyze(tmp_path, {
            "B.swift": "typealias Alias = () -> Int\n",
            "C.swift": "enum Nested {\n    struct Alias {}\n    struct Value {}\n"
                       "    struct V {}\n}\n",
            "A.swift": """\
protocol P {}
struct G<Value> {
    init(_ v: Value) {}
}
struct H {
    init<V>(_ v: V) {}
}
struct K {
    init(_ v: P) {}
}
struct L {
    init(_ v: Alias) {}
}
struct M {
    init(_ v: Library) {}
}
struct Solid {}
struct N {
    init(_ v: Solid) {}
}
func use() {
    _ = G { 1 }
    _ = H { 1 }
    _ = K { 1 }
    _ = L { 1 }
    _ = M { 1 }
    _ = N { 1 }
}
"""})
        built = _built(result, by_id)
        for line, owner in ((22, "G"), (23, "H"), (24, "K"), (25, "L"), (26, "M")):
            assert [c[2] for c in _at(built, line)] == [owner, f"{owner}.init"], (line, built)
        assert [c[2] for c in _at(built, 27)] == ["N"]

    def test_a_construction_in_another_file_is_reported_with_its_count(
        self, tmp_path: Path,
    ) -> None:
        # The type lives in another file: no position of this file gives it,
        # so no init is chosen here (two admit ``T(1)`` by labels); the call
        # is a bare stub, which the shared lookup binds to the type.
        result, by_id = _analyze(tmp_path, {
            "B.swift": """\
struct T {
    init(_ a: Int) {}
    init(_ b: String) {}
}
""",
            "A.swift": """\
func use() {
    _ = T(1)
}
""",
        })
        (stub,) = [
            e for e in result.edges
            if e.edge_type == "calls" and e.line == 2
            and by_id.get(e.src) is not None and by_id[e.src].name == "use"
        ]
        assert stub.is_resolved is False
        assert stub.meta == {"callee_name": "T", "argument_count": 1, "arguments": [{}]}

    def test_an_unknown_super_keeps_the_old_edge(self, tmp_path: Path) -> None:
        # An EXTERNAL superclass: nothing to land on, the edge stays unresolved.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
class View: NSObject {
    override init() {
        super.init()
    }
}
"""})
        hits = [e for e in result.edges if e.edge_type == "calls" and e.line == 3]
        assert len(hits) == 1
        assert hits[0].dst.endswith(":init:unresolved")
        assert by_id[hits[0].src].name == "View.init"

    def test_an_exact_binding_outranks_a_defaulted_one(self, tmp_path: Path) -> None:
        # Alamofire's HTTPHeaders: ``HTTPHeaders()`` is ``init()``, not the
        # variadic ``init(dictionaryLiteral:)`` that also admits no argument.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct H {
    init(dictionaryLiteral elements: (String, String)...) {}
    init(x: Int = 0) {}
    init() {}
}
func use() {
    _ = H()
    _ = H(x: 1)
}
"""})
        built = _built(result, by_id)
        assert _at(built, 7) == [(7, "use", "H", 1), (7, "use", "H.init", 4)]
        assert _at(built, 8) == [(8, "use", "H", 1), (8, "use", "H.init", 3)]

    def test_an_exact_binding_outranks_only_what_the_facts_show(self, tmp_path: Path) -> None:
        # ``A(x)``: ``init(_: Int)`` binds exactly, ``init(_: String, b:)``
        # only with its default; nothing says ``x`` is an ``Int``, so the
        # rank is a guess and the construction stays on the type. Controls:
        # the same written type in both (``B``), and a closure shown to fit
        # its function type (``C``).
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct A {
    init(_ a: Int) {}
    init(_ s: String, b: Int = 0) {}
}
struct B {
    init(_ a: Int) {}
    init(_ a: Int, b: Int = 0) {}
}
struct C {
    init(_ f: () -> Void) {}
    init(_ f: (() -> Void)?, b: Int = 0) {}
}
func use(x: Int) {
    _ = A(x)
    _ = B(x)
    _ = C({ })
}
"""})
        built = _built(result, by_id)
        assert _at(built, 14) == [(14, "use", "A", 1)]
        assert _at(built, 15) == [(15, "use", "B", 5), (15, "use", "B.init", 6)]
        assert _at(built, 16) == [(16, "use", "C", 9), (16, "use", "C.init", 10)]

    def test_a_delegation_ranks_an_exact_binding_where_the_facts_show_it(
        self, tmp_path: Path,
    ) -> None:
        # ``self.init(a: z)``: ``init(a:)`` binds exactly and ``init(a:b:)``
        # only with its default. In ``S`` both write ``a: Int``, so Swift's
        # rank holds (``_swift_not_outranked``) and the delegation runs
        # ``init(a:)``. In ``T`` the defaulted one writes ``a: String``, and
        # nothing states ``z``'s type: the rank is a guess, so the defaulted
        # one stays beside the exact one and the call is reported.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct S {
    init(a: Int) {}
    init(a: Int, b: Int = 0) {}
    init(z: Int) { self.init(a: z) }
}
struct T {
    init(a: Int) {}
    init(a: String, b: Int = 0) {}
    init(z: Int) { self.init(a: z) }
}
"""})
        calls = _calls(result, by_id)
        assert _at(calls, 4) == [(4, "S.init", "S.init", 2)]
        assert _at(calls, 9) and not [c for c in _at(calls, 9) if c[3] is not None]

    def test_a_delegation_whose_exact_binding_is_shown_takes_it(self, tmp_path: Path) -> None:
        # ``self.init({ })``: the closure is shown to fit ``init(_ f: () ->
        # Void)``, so Swift's rank holds over ``init(_:b:)``, which needs its
        # default and writes another type: the delegation runs the exact one.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct C {
    init(_ f: () -> Void) {}
    init(_ f: (() -> Void)?, b: Int = 0) {}
    init(z: Int) { self.init({ }) }
}
"""})
        calls = _calls(result, by_id)
        assert _at(calls, 4) == [(4, "C.init", "C.init", 2)]

    def test_a_key_path_fit_is_no_ground_for_the_rank(self, tmp_path: Path) -> None:
        # ``P(\\.a)``: ``init(_: KeyPath<R, Int>)`` binds exactly and the
        # literal's fit for it is read from the type's NAME, which may only
        # keep a candidate in: it does not show the exact one takes the
        # call, so the defaulted one stays beside it and the construction
        # stays on the type, as with nothing stated (``Q(x)``).
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct P {
    init(_ p: KeyPath<R, Int>) {}
    init(_ v: V, b: Int = 0) {}
}
func use(x: Int) {
    _ = P(\\.a)
    _ = P(x)
}
"""})
        built = _built(result, by_id)
        assert _at(built, 6) == [(6, "use", "P", 1)]
        assert _at(built, 7) == [(7, "use", "P", 1)]

    def test_an_undeclared_type_takes_only_an_exact_binding(self, tmp_path: Path) -> None:
        # Alamofire's ``extension OperationQueue``: the all-defaulted
        # convenience init's ``self.init()`` is Foundation's ``init()``, which
        # the run cannot see -- not the extension's init, and not itself.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
extension OperationQueue {
    convenience init(name: String? = nil) {
        self.init()
    }
    convenience init(label: String) {
        self.init(name: label)
    }
    convenience init(flag: Bool = false) {
        self.init(label: "x")
    }
}
"""})
        calls = _calls(result, by_id)
        # ``init(flag:)`` admits ``()`` only through its default: not evidence.
        assert _at(calls, 3)[0][2].endswith(":init:unresolved")
        assert _at(calls, 6) == [(6, "OperationQueue.init", "OperationQueue.init", 2)]

    def test_an_undeclared_types_extension_init_needs_every_argument_labelled(
        self, tmp_path: Path,
    ) -> None:
        # The review's shape: ``String.init(n)`` runs the standard library's
        # ``init(_:)``, which the run cannot see, not the extension's
        # ``init(_ f: Foo)``; ``Self.init(0)`` in ``extension Int`` likewise.
        # An unlabelled argument, or none, proves nothing of a library type.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct Foo {}
extension String {
    init(_ f: Foo) { self = "foo" }
    init(foo: Foo) { self = "x" }
}
extension Int {
    init(_ f: Foo) { self = 0 }
    static func zero() -> Int { Self.init(0) }
}
func use(n: Int, f: Foo) {
    _ = String.init(n)
    _ = String.init(foo: f)
    _ = String.init()
}
"""})
        calls = _calls(result, by_id)
        for line in (8, 11, 13):
            assert not [c for c in _at(calls, line) if c[3] is not None], line
        # Control: every argument labelled, as the extension's init writes it.
        assert _at(calls, 12) == [(12, "use", "String.init", 4)]

    def test_a_library_types_call_of_no_argument_proves_nothing(self, tmp_path: Path) -> None:
        # ``String.init()`` / ``Self.init()``: an extension's ``init()`` binds
        # exactly, but the library type's own inits (``String``'s ``init()``)
        # are unseen: a call of no argument labels none, and chooses nothing.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
extension String {
    init() { self = "s" }
    static func make() -> String { Self.init() }
}
func use() {
    _ = String.init()
}
"""})
        calls = _calls(result, by_id)
        for line in (3, 6):
            assert not [c for c in _at(calls, line) if c[3] is not None], line

    def test_a_declared_types_unlabelled_delegation_is_chosen(self, tmp_path: Path) -> None:
        # The labelling rule is a library type's only: a type the run
        # declares runs ``init(_ v:)`` for ``self.init(1)`` and ``Self.init(2)``.
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct Repo {
    init(_ v: Int) {}
    init(s: String) { self.init(1) }
}
extension Repo {
    init(t: String) { self.init(2) }
}
"""})
        calls = _calls(result, by_id)
        assert _at(calls, 3) == [(3, "Repo.init", "Repo.init", 2)]
        assert _at(calls, 6) == [(6, "Repo.init", "Repo.init", 2)]

    def test_self_init_does_not_delegate_to_itself(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
class Q {
    init(x: Int = 0) {}
    convenience init(y: Int = 0) {
        self.init()
    }
}
"""})
        assert _at(_calls(result, by_id), 4) == [(4, "Q.init", "Q.init", 2)]
        # Not a pick between two: the init it is in was never a candidate.
        edge = next(e for e in result.edges if e.edge_type == "calls" and e.line == 4)
        assert "resolution_quality" not in edge.meta

    def test_same_named_types_keep_their_own_inits(self, tmp_path: Path) -> None:
        # vapor declares a ``Storage`` class per ``Application`` extension.
        result, by_id = _analyze(tmp_path, {
            "A.swift": """\
struct Box {
    init() {}
}
func a() {
    _ = Box()
}
""",
            "B.swift": """\
struct Box {
    init() {}
}
func b() {
    _ = Box()
}
""",
        })
        hits = sorted(
            (e.edge_type, by_id[e.src].path, by_id[e.dst].kind, by_id[e.dst].path,
             e.meta.get("resolution_quality"))
            for e in result.edges
            if e.edge_type in ("instantiates", "calls") and e.line == 5 and e.dst in by_id
        )
        assert hits == [
            ("calls", "A.swift", "constructor", "A.swift", None),
            ("calls", "B.swift", "constructor", "B.swift", None),
            ("instantiates", "A.swift", "struct", "A.swift", None),
            ("instantiates", "B.swift", "struct", "B.swift", None),
        ]


class TestExplicitInitReceivers:
    def test_nested_type_init_and_Self_init(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
enum Outer {
    struct Inner {
        init(a: Int) {}
        static func make() -> Inner { Self.init(a: 2) }
    }
}
enum Other {
    struct Inner {
        init(a: Int) {}
    }
}
func use() {
    _ = Outer.Inner.init(a: 1)
}
"""})
        # ``Self.init(a: 2)`` in a static member constructs ``Inner``.
        assert _at(_built(result, by_id), 4) == [
            (4, "Inner.make", "Inner", 2), (4, "Inner.make", "Inner.init", 3),
        ]
        # ``Other.Inner.init(a:)`` admits the labels too but is another type's.
        assert _at(_built(result, by_id), 13) == [
            (13, "use", "Inner", 2), (13, "use", "Inner.init", 3),
        ]

    def test_receivers_that_name_no_type_stay_unresolved(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
class Base {
    init() {}
}
class Orphan {
    init() {
        super.init()
    }
}
func use(b: Base) {
    _ = type(of: b).init()
}
"""})
        calls = _calls(result, by_id)
        assert _at(calls, 6)[0][2].endswith(":init:unresolved")   # no superclass
        assert any(c[2].endswith(":init:unresolved") for c in _at(calls, 10))

    def test_a_capitalised_variable_is_not_a_type(self, tmp_path: Path) -> None:
        result, by_id = _analyze(tmp_path, {"A.swift": """\
struct Kind {
    init() {}
}
func use() {
    let Kind2 = Kind.self
    _ = Kind2.init()
}
"""})
        calls = _calls(result, by_id)
        assert all(not c[2] == "Kind.init" for c in _at(calls, 6)), calls

    def test_an_init_outside_any_type_is_not_emitted(self, tmp_path: Path) -> None:
        result, _ = _analyze(tmp_path, {"A.swift": "init(x: Int) { }\n"})
        assert [s for s in result.symbols if s.kind == "constructor"] == []
