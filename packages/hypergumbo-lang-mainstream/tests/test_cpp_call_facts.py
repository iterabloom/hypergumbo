# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""What the C++ analyzer binds itself, and what it hands the shared pass (ADR-0064).

The analyzer binds a bare ``f()`` / ``this->f()`` in a member function to its
OWN class's member that the same file defines, chosen among its overloads by
the argument count (C++ looks a name up in the member function's class before
any namespace), and a call on a receiver whose class and member the tree
declares (``test_cpp_receivers.py``). Every other call is reported with the
facts the shared linkers read, and they decide through the caller's file's
import table (``AnalysisResult.import_scopes``, a table of NAMESPACES with
``own_namespace=None``: C++ namespaces nest) and the caller's declared name:

* ``receiver_type_hint``: the receiver's type AS WRITTEN (a local, a
  parameter, a field of the caller's class, a ``this->a->b`` chain);
* ``qualifier``: ``X`` of ``X::f()`` when ``X`` may be a type; a qualifier
  made only of namespaces is reported as the written name ``N::f``;
* ``enclosing_class`` for a bare call in a member function;
* ``stdlib_member_name`` on an untyped receiver's call of a name the
  standard library's classes declare (``_CPP_STL_METHODS``);
* ``instantiates`` for ``new T``, ``std::make_unique<T>``, ``T x(..)``,
  ``T{..}`` and ``T(..)`` naming a class;
* ``argument_count`` on every stub.

Every symbol carries its full declared name in ``qualified_name``
(namespaces, classes, then the member), from the scope chain; no ``name``,
id or stable id moves. A file's unnamed namespace, and a ``static`` function
or variable at namespace scope, are named for the file (internal linkage).

The first half pins what the analyzer emits; the second runs the whole
pipeline, each case with a NAMESAKE in another namespace or file that a bind
by name would reach or tie with.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream import cpp as cpp_module
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _analyze(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    return analyze_cpp(_write(tmp_path / "repo", files))


def _edges(result: AnalysisResult, caller: str, edge_type: str = "calls") -> list[Edge]:
    src = {s.id for s in result.symbols if s.name == caller}
    assert src, caller
    return [e for e in result.edges if e.edge_type == edge_type and e.src in src]


_FACTS = (
    "callee_name", "receiver_type_hint", "qualifier", "enclosing_class",
    "stdlib_member_name", "call_construct", "argument_count",
)


def _facts(edge: Edge) -> dict[str, Any]:
    assert not edge.is_resolved, edge.dst
    meta = edge.meta or {}
    return {k: meta[k] for k in _FACTS if k in meta}


def _qualified(result: AnalysisResult) -> dict[tuple[str, str], str | None]:
    return {(s.kind, s.name): s.qualified_name for s in result.symbols if s.kind != "file"}


# ------------------------------------------------------------ declared names

def test_every_kind_carries_its_full_declared_name(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "w.hpp": (
            "namespace outer { namespace inner {\n"
            "class Widget {\n"
            " public:\n"
            "  Widget(int a);\n"
            "  int size() { return v; }\n"
            "  class Part { public: void spin() {} void spin2(); };\n"
            "  enum Color { Red };\n"
            "  int v;\n"
            "  virtual void pure() = 0;\n"
            "};\n"
            "} }\n"
        ),
        "w.cpp": (
            '#include "w.hpp"\n'
            "namespace outer { namespace inner {\n"
            "Widget::Widget(int a) {}\n"
            "} }\n"
            "void outer::inner::Widget::Part::spin2() {}\n"
            "namespace a::b { void deep() {} int var = 1; }\n"
            "template <class T> struct V { void m(); };\n"
            "template <class T> void V<T>::m() {}\n"
            "class a::Fwd;\n"
            "void tick() {}\n"
            "void use() { static void (*table[])() = { tick }; }\n"
            "static void (*filed[])() = { tick };\n"
        ),
    })
    names = _qualified(result)
    assert names[("class", "Widget")] == "outer::inner::Widget"
    assert names[("method", "Widget::size")] == "outer::inner::Widget::size"
    assert names[("method", "Widget::Widget")] == "outer::inner::Widget::Widget"
    assert names[("method", "Widget::pure")] == "outer::inner::Widget::pure"
    assert names[("method", "Part::spin")] == "outer::inner::Widget::Part::spin"
    assert names[("method", "outer::inner::Widget::Part::spin2")] == (
        "outer::inner::Widget::Part::spin2"
    )
    assert names[("enum", "Color")] == "outer::inner::Widget::Color"
    assert names[("field", "Color::Red")] == "outer::inner::Widget::Color::Red"
    assert names[("field", "Widget::v")] == "outer::inner::Widget::v"
    assert names[("function", "deep")] == "a::b::deep"
    assert names[("variable", "var")] == "a::b::var"
    # A qualified name with no body declares nothing.
    assert not any(name.endswith("Fwd") for _, name in names)
    # The out-of-class member of a class template is named by the template
    # (``V::m``), as its in-class siblings are (history: WI-rosog).
    assert names[("method", "V::m")] == "V::m"
    # Dispatch tables: a function's local one, a file's static one.
    assert names[("variable", "table")] == "table"
    assert names[("variable", "filed")] == "(anonymous namespace of w.cpp)::filed"


def test_internal_linkage_is_named_for_its_file(tmp_path: Path) -> None:
    """An unnamed namespace's members and a namespace-scope ``static`` are the
    file's own; a header's are every includer's, and named as written."""
    result = _analyze(tmp_path, {
        "a.cpp": (
            "namespace n { namespace { void hidden() {} } }\n"
            "static int helper() { return 1; }\n"
            "static int counter = 0;\n"
        ),
        "shim.hpp": "static inline void shim() {}\nnamespace { void anon() {} }\n",
    })
    names = _qualified(result)
    assert names[("function", "hidden")] == "n::(anonymous namespace of a.cpp)::hidden"
    assert names[("function", "helper")] == "(anonymous namespace of a.cpp)::helper"
    assert names[("variable", "counter")] == "(anonymous namespace of a.cpp)::counter"
    assert names[("function", "shim")] == "shim"
    assert names[("function", "anon")] == "anon"


def test_prototype_defaults_reach_the_definition_through_guards_and_misparses(
    tmp_path: Path,
) -> None:
    """A default written only on a header's prototype, inside its include
    guard or a region tree-sitter could not parse, is the definition's."""
    result = _analyze(tmp_path, {
        "u.hpp": (
            "#ifndef U_HPP\n#define U_HPP\nvoid setup(int timeout = 60);\n#endif\n"
            "class X { BROKEN( };\nvoid other(int n = 1);\n"
        ),
        "u.cpp": '#include "u.hpp"\nvoid setup(int timeout) {}\nvoid other(int n) {}\n',
    })
    params = {s.name: s.meta["parameters"] for s in result.symbols if s.kind == "function"}
    assert params["setup"][0]["default"] is True
    assert params["other"][0]["default"] is True


# ------------------------------------------------------------------ the table

def test_every_file_hands_over_a_table_of_namespaces(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "a.cpp": (
            "using namespace std;\n"
            "using namespace ::lib::io;\n"
            "using lib::Reader;\n"
            "namespace fs = lib::files;\n"
            "namespace one = lib;\n"
            "using Conn = db::Connection;\n"
            "class K : B { using B::m; };\n"
            "namespace { void a() {} }\n"
            "static void s() {}\n"
        ),
        "empty.cpp": "int x;\n",
        "h.hpp": "namespace { void h() {} }\nstatic void t() {}\n",
    })
    scopes = {Path(p).name: scope for p, scope in result.import_scopes.items()}
    assert set(scopes) == {"a.cpp", "empty.cpp", "h.hpp"}
    table = scopes["a.cpp"]
    assert table.own_namespace is None and not table.library_names_screened
    assert table.wildcard_modules == ("std", "lib::io", "(anonymous namespace of a.cpp)")
    assert (table.named("Reader").module, table.named("Reader").name) == ("lib", "Reader")
    assert (table.named("fs").module, table.named("fs").name) == ("lib", "files")
    assert (table.named("one").module, table.named("one").name) == ("", "lib")
    assert table.named("m") is None and table.named("Conn") is None
    assert scopes["empty.cpp"].wildcard_modules == ()
    assert scopes["h.hpp"].wildcard_modules == ()


# ------------------------------------------------------------- the analyzer

_OWN = (
    "namespace outer { namespace inner {\n"
    "class Widget {\n"
    " public:\n"
    "  void draw(int x);\n"
    "  void draw();\n"
    "  void run();\n"
    "  void go();\n"
    "};\n"
    "void Widget::draw(int x) {}\n"
    "} }\n"
    "void outer::inner::Widget::draw() {}\n"
    "void outer::inner::Widget::run() { draw(); this->draw(1); missing(); this->absent(); }\n"
)


def test_an_own_member_is_bound_among_overloads_keyed_by_the_declared_name(
    tmp_path: Path,
) -> None:
    """``draw()`` and ``draw(int)`` are spelled ``outer::inner::Widget::draw``
    and ``Widget::draw``: one overload set by their declared name, and the
    argument count chooses among it (history: WI-hilum)."""
    result = _analyze(tmp_path, {"w.cpp": _OWN})
    by_id = {s.id: s for s in result.symbols}
    bound = sorted(
        (by_id[e.dst].span.start_line, e.meta["call_construct"], e.resolved_by)
        for e in _edges(result, "outer::inner::Widget::run") if e.is_resolved
    )
    assert bound == [(9, "method", "own_type"), (11, "function", "own_type")]
    stubs = sorted(
        (e.meta["callee_name"], e.meta.get("call_construct"), e.meta["enclosing_class"])
        for e in _edges(result, "outer::inner::Widget::run") if not e.is_resolved
    )
    assert stubs == [("absent", "method", "Widget"), ("missing", None, "Widget")]


def test_own_member_choices_when_the_count_does_not_decide(tmp_path: Path) -> None:
    """One definition no overload count admits stands (a default the analyzer
    did not read); ``#if`` alternatives are one function; two overloads the
    count cannot separate are a tie, an unresolved stub that keeps both
    (ADR-0064 ruling 4); several none admits are not chosen among."""
    result = _analyze(tmp_path, {"k.cpp": (
        "struct K {\n"
        "  void one(int a, int b) {}\n"
        "#if A\n"
        "  void alt(int a) {}\n"
        "#else\n"
        "  void alt(int a) {}\n"
        "#endif\n"
        "  void amb(int a) {}\n"
        "  void amb(double a) {}\n"
        "  void two(int a, int b) {}\n"
        "  void two(int a, int b, int c) {}\n"
        "  void go() { one(1); alt(1); amb(1); two(1); }\n"
        "};\n"
    )})
    by_id = {s.id: s for s in result.symbols}
    bound = {
        by_id[e.dst].name.split("::")[-1]: (e.meta.get("resolution_quality"), e.confidence < 0.85)
        for e in _edges(result, "K::go") if e.is_resolved
    }
    assert bound == {"one": (None, False), "alt": (None, False)}
    stubs = {
        e.meta["callee_name"]: (
            e.meta["argument_count"], e.meta.get("enclosing_class"),
            sorted(by_id[c].span.start_line for c in e.meta.get("candidates", [])),
        )
        for e in _edges(result, "K::go") if not e.is_resolved
    }
    assert stubs == {"amb": (1, "K", [8, 9]), "two": (1, "K", [])}


def test_a_typed_receiver_is_reported_with_its_type_as_written(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"r.cpp": (
        "#include <memory>\n"
        "namespace db { class Conn;\n"
        "struct Holder {\n"
        "  std::unique_ptr<Conn> conn_;\n"
        "  Holder* next_;\n"
        "  void go() { conn_->run(); this->next_->go(); }\n"
        "};\n"
        "}\n"
        "void f(db::Conn& c, std::unique_ptr<db::Conn> p, Box<int> b, auto a) {\n"
        "  c.run(); p->run(); p.reset(); b.size(); a.run();\n"
        "}\n"
    )})
    holder = sorted((e.meta["callee_name"], e.meta.get("receiver_type_hint"))
                    for e in _edges(result, "Holder::go") if not e.is_resolved)
    # ``next_->go()`` is ``Holder::go``, which the tree declares: bound.
    assert holder == [("run", "Conn")]
    assert [_facts(e) for e in _edges(result, "f")] == [
        {"callee_name": "run", "receiver_type_hint": "db::Conn", "call_construct": "method",
         "argument_count": 0},
        {"callee_name": "run", "receiver_type_hint": "db::Conn", "call_construct": "method",
         "argument_count": 0},
        {"callee_name": "reset", "receiver_type_hint": "std::unique_ptr<db::Conn>",
         "call_construct": "method", "argument_count": 0},
        {"callee_name": "size", "receiver_type_hint": "Box<int>", "call_construct": "method",
         "argument_count": 0},
        {"callee_name": "run", "call_construct": "method", "argument_count": 0},
    ]


def test_a_field_and_a_parameter_keep_the_type_as_written(tmp_path: Path) -> None:
    """A field declared ``zmq::counter_t`` and a parameter declared with an
    elaborated ``class zmq::sock_t *`` are hinted with the namespace; a
    two-hop chain walks the written field types."""
    result = _analyze(tmp_path, {"f.cpp": (
        "namespace zmq { class counter_t; class sock_t; }\n"
        "struct Inner { zmq::counter_t c_; };\n"
        "struct Holder {\n"
        "  zmq::counter_t events_;\n"
        "  Inner* inner_;\n"
        "  void go() { events_.add(1); this->inner_->c_->add(2); }\n"
        "};\n"
        "int use(class zmq::sock_t *s) { return s->send(0); }\n"
    )})
    assert sorted(e.meta["receiver_type_hint"] for e in _edges(result, "Holder::go")) == [
        "zmq::counter_t", "zmq::counter_t",
    ]
    assert [e.meta["receiver_type_hint"] for e in _edges(result, "use")] == ["zmq::sock_t"]


def test_a_field_chain_through_an_unknown_class_types_nothing(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"c.cpp": (
        "struct Outer {\n"
        "  Inner* inner_;\n"
        "  void go() { this->inner_->db_->query(); }\n"
        "};\n"
    )})
    assert [_facts(e) for e in _edges(result, "Outer::go")] == [
        {"callee_name": "query", "call_construct": "method", "argument_count": 0},
    ]


def test_an_untyped_receiver_says_when_the_library_holds_the_name(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"u.cpp": (
        "void f() { make().push_back(1); make().drain(); }\n"
    )})
    facts = {e.meta["callee_name"]: _facts(e) for e in _edges(result, "f")}
    assert facts["push_back"] == {
        "callee_name": "push_back", "stdlib_member_name": True,
        "call_construct": "method", "argument_count": 1,
    }
    assert facts["drain"] == {
        "callee_name": "drain", "call_construct": "method", "argument_count": 0,
    }


def test_the_screen_is_the_union_of_its_families() -> None:
    families = cpp_module._CPP_STL_METHODS_BY_FAMILY
    assert set(families) == {
        "containers", "strings", "streams", "smart_pointers", "utilities", "concurrency",
    }
    assert cpp_module._CPP_STL_METHODS == frozenset().union(*families.values())
    assert {"push_back", "c_str", "getline", "reset", "value_or", "join"} <= (
        cpp_module._CPP_STL_METHODS
    )


def test_the_screen_holds_the_public_members_the_reference_lists() -> None:
    """The screen holds the public member functions cppreference's class pages
    list, each in the family of its class (the 26 below are pinned; history:
    WI-dolut); a protected member of a stream buffer (``setg``,
    ``underflow``) is called from a derived class, never on an untyped
    receiver, and is not screened."""
    families = cpp_module._CPP_STL_METHODS_BY_FAMILY
    assert {
        "iword", "pword", "register_callback", "xalloc", "sync_with_stdio", "pubimbue",
        "stossc",
    } <= families["streams"]
    assert "subview" in families["strings"]
    assert {
        "owner_equal", "owner_hash", "address", "construct", "destroy", "allocate_at_least",
    } <= families["smart_pointers"]
    assert {"before", "zero", "min", "max", "visit"} <= families["utilities"]
    assert {
        "hardware_concurrency", "set_value_at_thread_exit", "set_exception_at_thread_exit",
        "try_lock_shared_for", "try_lock_shared_until", "fetch_max", "fetch_min",
    } <= families["concurrency"]
    assert not {"setg", "underflow", "pbump"} & cpp_module._CPP_STL_METHODS


def test_a_qualified_call_names_a_namespace_or_a_type(tmp_path: Path) -> None:
    """``N::f()`` whose qualifier is made of namespaces (this file's, an
    alias, the run's) is the written name; ``X::f()`` naming a class, or a
    name that is neither, goes out with ``qualifier``; ``std::`` too."""
    result = _analyze(tmp_path, {
        "lib.cpp": "namespace far { void g() {} }\nclass Tool { public: static void h() {} };\n",
        "use.cpp": (
            "#include <cstdio>\n"
            "namespace near { void k() {} }\n"
            "namespace f2 = far;\n"
            "namespace far { class Tool; }\n"
            "void use() {\n"
            "  near::k(); far::g(); f2::g(); Tool::h(); far::Tool::h(); Ext::m(); std::puts(\"\");\n"
            "}\n"
        ),
    })
    got = sorted((e.meta["callee_name"], e.meta.get("qualifier")) for e in _edges(result, "use"))
    assert got == [
        ("f2::g", None), ("far::g", None), ("h", "Tool"), ("h", "far::Tool"),
        ("m", "Ext"), ("near::k", None), ("puts", "std"),
    ]


def test_a_local_value_called_is_not_reported(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"l.cpp": (
        "void handler() {}\n"
        "void f(void (*cb)()) { auto l = []() {}; cb(); l(); handler(); }\n"
    )})
    assert [e.meta["callee_name"] for e in _edges(result, "f")] == ["handler"]


def test_constructions_are_reported_as_instantiates_stubs(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"c.cpp": (
        "#include <memory>\n"
        "namespace ns { struct W { W() {} W(int a) {} }; }\n"
        "void f() {\n"
        "  new ns::W(1);\n"
        "  auto p = std::make_unique<ns::W>(1, 2);\n"
        "  ns::W w(3);\n"
        "  ns::W* q = nullptr;\n"
        "  auto r = ns::W{};\n"
        "  W(4);\n"
        "  int n(5);\n"
        "}\n"
    )})
    got = sorted(
        (e.line, e.meta["callee_name"], e.meta.get("argument_count"))
        for e in _edges(result, "f", "instantiates")
    )
    assert got == [
        (4, "ns::W", 1), (5, "ns::W", 2), (6, "ns::W", 1), (8, "ns::W", 0), (9, "W", 1),
    ]


def test_a_declaration_constructs_only_when_it_is_the_object(tmp_path: Path) -> None:
    """``T x(a, b);`` (whose identifier arguments tree-sitter reads as a
    function declarator's parameters), ``const ns::T x(1, b);``, ``T x{..}``
    and ``T x;`` construct a ``T`` and are reported with their argument
    count. Not reported: a pointer or a reference (constructs nothing),
    copy-initialisation ``T x = make();`` / ``T x = y;`` (the expression's own
    call is the construction, if any), an array, and ``T x();`` / ``T f(int);``
    (function declarations)."""
    result = _analyze(tmp_path, {"d.cpp": (
        "namespace ns { struct T { T() {} T(int a, int b) {} T(int a) {} }; }\n"
        "using ns::T;\n"
        "T make();\n"
        "void f(int a, int b, T& y) {\n"
        "  T x1(a, b);\n"
        "  const ns::T x2(1, b);\n"
        "  T x3{a, b};\n"
        "  T x4;\n"
        "  T* p = &y;\n"
        "  T& r = y;\n"
        "  T x5 = make();\n"
        "  T x6 = y;\n"
        "  T arr[3];\n"
        "  T x7();\n"
        "  T x8(int);\n"
        "}\n"
    )})
    got = sorted(
        (e.line, e.meta["callee_name"], e.meta.get("argument_count"))
        for e in _edges(result, "f", "instantiates")
    )
    assert got == [(5, "T", 2), (6, "ns::T", 2), (7, "T", 2), (8, "T", 0)]


def test_a_brace_construction_at_file_scope_is_reported(tmp_path: Path) -> None:
    """``R{a, b}`` in a file-scope initialiser constructs an ``R``; it is
    drawn from the file, as a call at file scope is."""
    result = _analyze(tmp_path, {"t.cpp": (
        "struct R { int a; int b; };\n"
        "static R table[] = { R{1, 2}, R{3, 4} };\n"
    )})
    stubs = [e for e in result.edges if e.edge_type == "instantiates"]
    assert sorted((e.line, e.meta["callee_name"], e.meta["argument_count"]) for e in stubs) == [
        (2, "R", 2), (2, "R", 2),
    ]


def test_a_direct_initialisation_binds_the_class_its_name_means(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "a/ctx.hpp": "namespace a { class Ctx { public: Ctx(int c) {} }; }\n",
        "b/ctx.cpp": "namespace b { class Ctx { public: Ctx(int c) {} }; }\n",
        "main.cpp": (
            '#include "a/ctx.hpp"\n'
            "namespace a { void use(int context) { Ctx ctx(context); } }\n"
        ),
    })
    assert _resolved(data, "use", "instantiates") == [("a::Ctx", "same_module")]


def test_a_callback_is_reported_only_when_it_names_a_function(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"cb.cpp": (
        "void worker() {}\n"
        "void run(int count) { start(worker, count); start(run); }\n"
    )})
    names = sorted(e.meta["callee_name"] for e in _edges(result, "run"))
    assert names == ["start", "start", "worker"]


# ------------------------------------------------------------- the pipeline

def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _resolved(data: dict[str, Any], caller: str, edge_type: str = "calls") -> list[tuple[str, str]]:
    """(target's declared name, mark) of each resolved edge from ``caller``."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]].get("qualified_name") or nodes[e["dst"]]["name"],
         (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == edge_type and e.get("is_resolved")
        and nodes.get(e["src"], {}).get("name") == caller and e["dst"] in nodes
    )


_NAMESAKES = {
    "a/store.hpp": (
        "namespace a {\n"
        "int helper();\n"
        "class Store { public: void put(); int size(); };\n"
        "}\n"
    ),
    "a/store.cpp": (
        '#include "store.hpp"\n'
        "namespace a {\n"
        "int helper() { return 1; }\n"
        "void Store::put() {}\n"
        "int Store::size() { return 0; }\n"
        "}\n"
    ),
    "b/store.cpp": (
        "namespace b {\n"
        "int helper() { return 2; }\n"
        "class Store { public: void put() {} };\n"
        "}\n"
    ),
}


def test_a_call_through_a_using_directive(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": (
        '#include "a/store.hpp"\nusing namespace a;\nvoid via_import() { helper(); }\n'
    )})
    assert _resolved(data, "via_import") == [("a::helper", "import")]


def test_a_qualified_call(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": "void via_qual() { b::helper(); }\n"})
    assert _resolved(data, "via_qual") == [("b::helper", "qualified")]


def test_a_typed_receiver_whose_type_is_imported(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": (
        '#include "a/store.hpp"\nusing a::Store;\n'
        "void via_type() { Store s; s.put(); }\n"
    )})
    assert _resolved(data, "via_type") == [("a::Store::put", "receiver_type")]
    assert _resolved(data, "via_type", "instantiates") == [("a::Store", "import")]


def test_a_call_of_the_callers_own_namespace(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": (
        "namespace b { void via_own() { helper(); } }\n"
    )})
    assert _resolved(data, "via_own") == [("b::helper", "same_module")]


def test_an_untyped_receiver_with_two_holders_stays_unresolved(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": "void via_untyped() { get().put(); }\n"})
    assert _resolved(data, "via_untyped") == []


def test_an_untyped_receiver_with_one_holder_stays_unresolved(tmp_path: Path) -> None:
    """The name step is off for C++ (``LIBRARY_NAMES_SCREENED``): one holder
    of ``drain`` in the tree does not bind an untyped receiver's call."""
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": "void via_one() { get().drain(); }\n",
                           "c/q.cpp": "class Queue { public: void drain() {} };\n"})
    assert _resolved(data, "via_one") == []


def test_with_the_screen_on_the_name_step_binds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control: with the library-name screen on (``LIBRARY_NAMES_SCREENED``),
    the name step binds the one holder, marked ``name``."""
    monkeypatch.setattr(cpp_module, "LIBRARY_NAMES_SCREENED", True)
    data = _map(tmp_path, {**_NAMESAKES, "main.cpp": "void via_one() { get().drain(); }\n",
                           "c/q.cpp": "class Queue { public: void drain() {} };\n"})
    assert _resolved(data, "via_one") == [("Queue::drain", "name")]


def test_a_library_call_whose_name_the_tree_also_declares(tmp_path: Path) -> None:
    """``size`` and ``push_back`` have one holder in the tree each, and the
    standard library declares both: the untyped and the library-typed
    receiver stay unresolved."""
    data = _map(tmp_path, {**_NAMESAKES,
                           "c/v.cpp": "class Vec { public: void push_back(int x) {} };\n",
                           "main.cpp": (
                               "#include <vector>\n"
                               "void via_lib() { std::vector<int> v; v.push_back(1); get().size(); }\n"
                           )})
    assert _resolved(data, "via_lib") == []


def test_new_through_an_alias_lands_on_the_class_and_its_no_argument_constructor(
    tmp_path: Path,
) -> None:
    """``new oi::Widget()``: the two constructors are spelled
    ``outer::inner::Widget::Widget`` and ``Widget::Widget``. The name means
    the class through the file's alias, and of the class's two constructors,
    however each is spelled, the one that takes no argument gets the marked
    ``calls`` edge beside the class's ``instantiates``, never ``Widget(int)``."""
    data = _map(tmp_path, {
        "w.hpp": "namespace outer { namespace inner { class Widget { public: Widget(); Widget(int a); }; } }\n",
        "w.cpp": (
            '#include "w.hpp"\n'
            "outer::inner::Widget::Widget() {}\n"
            "namespace outer { namespace inner { Widget::Widget(int a) {} } }\n"
        ),
        "main.cpp": (
            '#include "w.hpp"\nnamespace oi = outer::inner;\n'
            "void make() { new oi::Widget(); }\n"
        ),
    })
    assert _resolved(data, "make", "instantiates") == [("outer::inner::Widget", "import")]
    assert _resolved(data, "make") == [("outer::inner::Widget::Widget", "import")]
    nodes = {n["id"]: n for n in data["nodes"]}
    (chosen,) = [
        nodes[e["dst"]] for e in data["edges"]
        if e["type"] == "calls" and nodes.get(e["dst"], {}).get("kind") == "method"
        and (e.get("meta") or {}).get("call_construct") == "constructor"
    ]
    assert (chosen["name"], chosen["span"]["start_line"]) == ("outer::inner::Widget::Widget", 2)


def test_a_static_function_is_its_own_files(tmp_path: Path) -> None:
    """The decoy's ``static int helper()`` is visible in its own file only:
    ``main.cpp`` reaches util.cpp's, the decoy's own caller its own."""
    data = _map(tmp_path, {
        "util.h": "int helper();\n",
        "util.cpp": '#include "util.h"\nint helper() { return 1; }\n',
        "a_decoy.cpp": "static int helper() { return 2; }\nint decoy_user() { return helper(); }\n",
        "main.cpp": '#include "util.h"\nvoid via_import() { helper(); }\n',
    })
    assert _resolved(data, "via_import") == [("helper", "same_module")]
    assert _resolved(data, "decoy_user") == [
        ("(anonymous namespace of a_decoy.cpp)::helper", "lexical_scope"),
    ]


@pytest.mark.parametrize("screened", [True, False])
def test_the_table_says_whether_the_names_are_screened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, screened: bool,
) -> None:
    monkeypatch.setattr(cpp_module, "LIBRARY_NAMES_SCREENED", screened)
    result = _analyze(tmp_path, {"a.cpp": "int x;\n"})
    assert [s.library_names_screened for s in result.import_scopes.values()] == [screened]
