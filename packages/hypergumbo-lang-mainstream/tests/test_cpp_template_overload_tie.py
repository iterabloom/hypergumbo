# SPDX-License-Identifier: AGPL-3.0-or-later
"""cpp: a template beside a non-template that both take the call is a tie.

C++ [over.match.best] prefers a non-template to a function template
specialization only when the two are equally good for the call, which the
argument types decide. The analyzer does not read argument types (a
``Manager*`` argument makes only the template viable), so the count leaving
a non-template and a template, or several of either, is a tie (ADR-0064
ruling 4): the call is an unresolved stub whose ``meta["candidates"]`` are
every definition that takes it, and no edge picks one.

Reduced from sherpa-onnx's keyword-spotter-transducer-impl.h, where
``InitKeywords(is)`` with a local ``std::istringstream is`` and the template
``InitKeywords(Manager *)`` are members of one class; arity admits both.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _linked_lines(repo: Path, edge_type: str, line: int) -> list[tuple[str, int]]:
    """(kind, first line) of each resolved ``edge_type`` target at ``line``
    once the shared linkers have run (ADR-0064)."""
    out = repo.parent / f"{repo.name}.map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]]["kind"], nodes[e["dst"]]["span"]["start_line"])
        for e in data["edges"]
        if e["type"] == edge_type and e.get("is_resolved") and e.get("line") == line
        and e["dst"] in nodes
    )


def _targets(result, line: int) -> list[tuple[int, object]]:
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (by_id[e.dst].span.start_line, (e.meta or {}).get("resolution_quality"))
        for e in result.edges
        if e.edge_type == "calls" and e.line == line and e.dst in by_id
    )


SHAPE = """\
#include <istream>
#include <sstream>
struct Kws {
  void InitKeywords(std::istream &is) {}
  void InitKeywords() { std::istringstream is(buf_); InitKeywords(is); }
  template <typename Manager>
  void InitKeywords(Manager *mgr) { std::istringstream is(buf_); InitKeywords(is); }
  std::string buf_;
};
"""

# The same members with the template first.
SHAPE_TEMPLATE_FIRST = """\
#include <istream>
#include <sstream>
struct Kws {
  template <typename Manager>
  void InitKeywords(Manager *mgr) { std::istringstream is(buf_); InitKeywords(is); }
  void InitKeywords(std::istream &is) {}
  void InitKeywords() { std::istringstream is(buf_); InitKeywords(is); }
  std::string buf_;
};
"""


def _tied(result, line: int) -> list[list[int]]:
    """The candidates' start lines of each unresolved call stub at ``line``."""
    by_id = {s.id: s for s in result.symbols}
    return [
        sorted(by_id[c].span.start_line for c in (e.meta or {}).get("candidates", []))
        for e in result.edges
        if e.edge_type == "calls" and e.line == line and not e.is_resolved
    ]


def test_the_template_and_the_non_template_tie(tmp_path: Path) -> None:
    (tmp_path / "k.hpp").write_text(SHAPE)
    result = analyze_cpp(tmp_path)
    # Reach first: no edge picks one; the stub keeps both.
    assert _targets(result, 5) == []
    assert _tied(result, 5) == [[4, 7]]
    # Control, the call in the template itself: the definition a call is
    # written in is left out of its choice when another takes it (ADR-0064's
    # ``best_by_arity`` rule), so one remains and it is drawn.
    assert _targets(result, 7) == [(4, None)]
    assert _tied(result, 7) == []


def test_the_tie_does_not_depend_on_definition_order(tmp_path: Path) -> None:
    (tmp_path / "k.hpp").write_text(SHAPE_TEMPLATE_FIRST)
    result = analyze_cpp(tmp_path)
    assert _targets(result, 5) == [(6, None)]  # the template's own call
    assert _targets(result, 7) == []
    assert _tied(result, 7) == [[5, 6]]


def test_two_non_templates_and_a_template_tie(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text("""\
struct P {
  void Put(int x) {}
  void Put(const char *s) {}
  template <class T> void Put(T *t) {}
  void Go() { Put(1); }
};
""")
    result = analyze_cpp(tmp_path)
    assert _targets(result, 5) == []
    assert _tied(result, 5) == [[2, 3, 4]]


def test_a_member_of_a_class_template_ties_with_a_member_template(tmp_path: Path) -> None:
    """In ``template <class T> struct A``, ``void f(int)`` is an ordinary
    member and ``template <class U> void f(U)`` a function template; both
    take ``f(1)``."""
    (tmp_path / "a.cpp").write_text("""\
template <class T> struct A {
  void f(int x) {}
  template <class U> void f(U u) {}
  void g() { f(1); }
};
""")
    result = analyze_cpp(tmp_path)
    assert _targets(result, 4) == []
    assert _tied(result, 4) == [[2, 3]]


def test_free_functions_follow_the_same_rule(tmp_path: Path) -> None:
    """A free call is no longer chosen here: it is reported with its argument
    count (ADR-0064) and the shared lookup binds the function its name means,
    taking overloads of one declared name as one (the first by position: the
    tie-breaker for a non-template is not the shared layer's)."""
    (tmp_path / "a.cpp").write_text("""\
void put(double d) {}
template <class T> void put(T t) {}
void use() { put(1); }
""")
    result = analyze_cpp(tmp_path)
    (stub,) = [e for e in result.edges if e.edge_type == "calls" and e.line == 3]
    assert (stub.is_resolved, stub.meta["callee_name"], stub.meta["argument_count"]) == (
        False, "put", 1,
    )
    assert _linked_lines(tmp_path, "calls", 3) == [("function", 1)]


def test_an_ambiguous_constructor_choice_reaches_every_constructor(
    tmp_path: Path,
) -> None:
    """``Box b(1)`` with ``Box(int)`` and ``template <class T> Box(T*)``: the
    choice is ambiguous, so no edge goes to one constructor and the class
    edge alone stands -- from which construction.py reaches both."""
    (tmp_path / "a.cpp").write_text("""\
struct Box {
  explicit Box(int x) {}
  template <class T> explicit Box(T *p) {}
};
void build() { Box b(1); }
""")
    assert _linked_lines(tmp_path, "instantiates", 5) == [("struct", 1)]
