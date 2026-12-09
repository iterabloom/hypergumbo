# SPDX-License-Identifier: AGPL-3.0-or-later
"""cpp: a call among overloads that include a TEMPLATE binds by arity.

The defect (reduced from sherpa-onnx's keyword-spotter-transducer-impl.h): a
zero-argument ``Init()`` in an in-class constructor bound the one-parameter
member template ``Init(M *m)``. Both were free ``function``s with bare names
while the zero-argument overload was the method ``Impl::Init``, so the name
lookup found the template and the arity choice (WI-hilum) had nothing to
choose among: ``callables_by_name["Init"]`` held the template alone. With the
constructor and the template named as members of ``Impl`` the call has its
whole overload set.

Every fixture puts the WRONG overload last, where a name-keyed view (which
keeps the last same-named definition) would pick it, and the order test runs
the same set in both orders.

Since ADR-0064 a construction and a free function's call are reported with
their argument count and bound by the shared linkers, which bind a
construction to its CLASS and choose no constructor (the batch's results
report the constructor edges this removes); the analyzer still chooses among
its own class's members (``own_member``).
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _linked(repo: Path, line: int, edge_type: str) -> list[tuple[str, str, int]]:
    """(kind, name, start line) per resolved ``edge_type`` target at ``line``
    once the shared linkers have run."""
    out = repo.parent / f"{repo.name}.map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]]["kind"], nodes[e["dst"]]["name"], nodes[e["dst"]]["span"]["start_line"])
        for e in data["edges"]
        if e["type"] == edge_type and e.get("is_resolved") and e.get("line") == line
        and e["dst"] in nodes
    )


def _counts(result) -> dict[int, object]:
    """The argument count each ``instantiates`` stub states, by line."""
    return {
        e.line: (e.meta or {}).get("argument_count")
        for e in result.edges if e.edge_type == "instantiates" and not e.is_resolved
    }


def _targets(result, line: int, edge_type: str = "calls") -> list[tuple[str, int, object]]:
    """(dst name, dst start line, resolution_quality) per edge at ``line``."""
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (by_id[e.dst].name, by_id[e.dst].span.start_line,
         (e.meta or {}).get("resolution_quality"))
        for e in result.edges
        if e.edge_type == edge_type and e.line == line and e.dst in by_id
        and by_id[e.dst].kind in ("function", "method")
    )


def test_the_items_repro_binds_the_zero_argument_overload(tmp_path: Path) -> None:
    (tmp_path / "a.hpp").write_text("""\
struct Mgr {};
struct Impl {
  Impl() { Init(); }
  void Init() { helper(); }
  template <typename M>
  void Init(M *m) { helper(); }
  void helper() {}
};
""")
    result = analyze_cpp(tmp_path)
    assert _targets(result, 3) == [("Impl::Init", 4, None)]


def test_the_choice_does_not_depend_on_definition_order(tmp_path: Path) -> None:
    """The template first, then last: the zero- and one-argument calls bind
    the same overloads either way."""
    first = """\
struct Impl {
  template <typename M> void Init(M *m) {}
  void Init() {}
  Impl() { Init(); }
  explicit Impl(int *p) { Init(p); }
};
"""
    last = """\
struct Impl {
  Impl() { Init(); }
  explicit Impl(int *p) { Init(p); }
  void Init() {}
  template <typename M> void Init(M *m) {}
};
"""
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    (tmp_path / "one" / "a.cpp").write_text(first)
    (tmp_path / "two" / "a.cpp").write_text(last)
    one = analyze_cpp(tmp_path / "one")
    two = analyze_cpp(tmp_path / "two")
    assert _targets(one, 4) == [("Impl::Init", 3, None)]
    assert _targets(one, 5) == [("Impl::Init", 2, None)]
    assert _targets(two, 2) == [("Impl::Init", 4, None)]
    assert _targets(two, 3) == [("Impl::Init", 5, None)]


ARITIES = """\
struct Def {
  Def() { Go(); Go(1); Go(1, 2); }
  void Go(int a, int b) {}
  template <typename T>
  void Go(T t = T()) {}
};
struct Var {
  Var() { Run(); Run(1, 2, 3); }
  Var(int) { Run(1); }
  void Run(int a) {}
  template <typename... Ts>
  void Run(Ts... ts) {}
};
"""


def test_default_arguments_and_variadic_templates(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(ARITIES)
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    go = sorted(
        by_id[e.dst].span.start_line for e in result.edges
        if e.edge_type == "calls" and e.line == 2 and e.dst in by_id
    )
    # Go() and Go(1): the template, whose one parameter has a default;
    # Go(1, 2): the two-parameter overload. One edge per (caller, callee).
    assert set(go) == {3, 5}
    # Run() and Run(1, 2, 3): only the variadic template takes them.
    assert set(_targets(result, 8)) == {("Var::Run", 12, None)}
    # Run(1): both take one argument. Argument types are unread, so the
    # non-template Run(int) and the variadic template tie: no edge, and
    # the stub keeps both (ADR-0064 ruling 4).
    assert _targets(result, 9) == []
    (stub,) = [
        e for e in result.edges
        if e.edge_type == "calls" and e.line == 9 and not e.is_resolved
    ]
    assert sorted(by_id[c].span.start_line for c in stub.meta["candidates"]) == [10, 12]


def test_free_function_and_free_template_choose_by_arity(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text("""\
void g() {}
template <class T> void g(T t) {}
void use() { g(); }
""")
    assert _linked(tmp_path, 3, "calls") == [("function", "g", 1)]


NEWS = """\
struct Tc {
  Tc() {}
  template <typename T> Tc(T* a, T* b) {}
  Tc(int x) {}
};
void user() {
  Tc* a = new Tc(1);
  Tc* b = new Tc;
  Tc* c = new Tc(nullptr, nullptr);
  Tc* d = new Tc{};
  Tc* e = new Tc[3];
}
"""


def test_new_lands_on_the_constructor_its_arguments_select(tmp_path: Path) -> None:
    """``new Tc(..)`` is reported with the argument count that would choose
    its constructor (``new Tc`` and ``new Tc[3]`` default-construct, ``new
    Tc{}`` passes none); the shared linkers bind the class."""
    (tmp_path / "a.cpp").write_text(NEWS)
    assert _counts(analyze_cpp(tmp_path)) == {7: 1, 8: 0, 9: 2, 10: 0, 11: 0}
    # One edge per caller and class (the shared linkers draw one): the first.
    assert _linked(tmp_path, 7, "instantiates") == [("struct", "Tc", 1)]


TWO_ORDERS = (
    "  Two(int x) {}\n  template <typename T> Two(T* p) {}\n",
    "  template <typename T> Two(T* p) {}\n  Two(int x) {}\n",
)


def test_new_among_same_arity_constructors_lands_on_the_class(tmp_path: Path) -> None:
    """``Two(int)`` and ``template <class T> Two(T*)`` both take one argument:
    ``new Two(1)`` cannot be told apart by arity. The construction is
    certainly of ``Two``, so the edge lands on the class, from which the walk
    reaches both constructors -- in either definition order, and although
    the non-template is the pick."""
    for n, body in enumerate(TWO_ORDERS):
        root = tmp_path / str(n)
        root.mkdir()
        (root / "a.cpp").write_text(
            "struct Two {\n" + body + "};\nvoid user() { Two* t = new Two(1); }\n"
        )
        assert _linked(root, 5, "instantiates") == [("struct", "Two", 1)], n


def test_an_ambiguous_new_of_a_class_without_a_symbol_stays_ambiguous(
    tmp_path: Path,
) -> None:
    """The class is defined in a header outside the tree; only its
    out-of-line constructors are. A construction names a TYPE, and no
    declaration of ``Two`` is in the tree: the shared lookup binds nothing
    (this analyzer drew an ambiguous edge to a constructor it found by the
    name; a constructor is not the type)."""
    lines = (
        "Two::Two(int x) {}\ntemplate <typename T> Two::Two(T* p) {}\n",
        "template <typename T> Two::Two(T* p) {}\nTwo::Two(int x) {}\n",
    )
    for n, body in enumerate(lines):
        root = tmp_path / str(n)
        root.mkdir()
        (root / "a.cpp").write_text(
            '#include "two.h"\n' + body + "void use() { Two* t = new Two(1); }\n"
        )
        assert _counts(analyze_cpp(root)) == {4: 1}, n
        assert _linked(root, 4, "instantiates") == [], n


CONSTRUCTIONS = """\
#include <memory>
struct Box {
  Box() {}
  explicit Box(int x) {}
  Box(int x, int y) {}
  ~Box() {}
};
void build() {
  Box a;
  Box b(1);
  Box c{1, 2};
  Box d(1), *e;
  auto f = std::make_unique<Box>(1, 2);
  auto g = Box{};
}
"""


def test_each_construction_also_lands_on_the_constructor_it_calls(tmp_path: Path) -> None:
    """Every form of construction is reported with the argument count its
    constructor is chosen by, and bound to the class (consumers key on it);
    the shared linkers draw a ``calls`` edge, marked
    ``call_construct="constructor"``, to the one constructor that takes the
    count. One argument chooses none: it may be a copy."""
    (tmp_path / "a.cpp").write_text(CONSTRUCTIONS)
    # ``Box d(1), *e``: the first declarator's count; the pointer constructs
    # nothing. std::make_unique<Box>(1, 2) constructs Box(1, 2).
    assert _counts(analyze_cpp(tmp_path)) == {9: 0, 10: 1, 11: 2, 12: 1, 13: 2, 14: 0}
    # The folded edges keep the first site's line: the class, ``Box()`` (line
    # 9, also ``Box{}`` at 14) and ``Box(int, int)`` (line 11, also the
    # ``make_unique`` at 13). ``Box b(1)`` and ``Box d(1)`` choose nothing.
    assert _linked(tmp_path, 9, "instantiates") == [("struct", "Box", 2)]
    assert _linked(tmp_path, 9, "calls") == [("method", "Box::Box", 3)]
    assert _linked(tmp_path, 11, "calls") == [("method", "Box::Box", 5)]
    assert _linked(tmp_path, 10, "calls") == []
    data = json.loads((tmp_path.parent / f"{tmp_path.name}.map.json").read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    lines = {
        (e["type"], (e.get("meta") or {}).get("call_construct"), nodes[e["dst"]]["span"]["start_line"]):
            (e.get("meta") or {}).get("call_lines")
        for e in data["edges"]
        if e["type"] in ("instantiates", "calls") and e.get("is_resolved") and e["dst"] in nodes
        and nodes[e["src"]]["name"] == "build"
    }
    assert lines == {
        ("instantiates", None, 2): [9, 10, 11, 12, 13, 14],
        ("calls", "constructor", 3): [9, 14],
        ("calls", "constructor", 5): [11, 13],
    }


def test_a_make_function_with_no_type_argument_constructs_nothing(tmp_path: Path) -> None:
    """``make_unique<5>()`` names no type; ``other::make_unique<Box>()`` is
    not the standard factory; neither is a construction."""
    (tmp_path / "a.cpp").write_text("""\
struct Box { Box() {} };
void build() {
  auto a = std::make_unique<5>();
  auto b = other::make_unique<Box>();
}
""")
    result = analyze_cpp(tmp_path)
    assert [e for e in result.edges if e.edge_type == "instantiates"] == []
