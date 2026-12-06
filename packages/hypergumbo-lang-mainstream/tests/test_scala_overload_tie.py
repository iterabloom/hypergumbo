# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Scala call left among several overloads of one callable is a tie
(ADR-0064 ruling 4).

Scala chooses among a type's overloads by the types of their FIRST clause's
parameters. The analyzer states no argument types, so of the overloads it
finds by position (the type's own, an enclosing scope's, a same-file
object's an import brings in, another ``def this``) it binds one only when
the argument count leaves one. Several left: it binds none and hands the
call over with the overloads as ``meta["candidates"]``, and with the type
that declares them as ``enclosing_class`` (its id stamped) where a type
does, so that the shared pass, which judges Scala (``argument_fit.judges``),
decides or leaves the tie. Before, the analyzer and the pass kept the last
declared. A call whose count is not known (a sequence passed whole) keeps
the last declared, as before. Every case has a control decided by its
count.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.scala import analyze_scala

_SVC = """\
package app

object Outer {
  def far(a: Int): Int = a
  def far(a: String): Int = 1
  class Svc(n: Int) {
    def this(a: Int, b: Int) = this(a)
    def this(a: String, b: Int) = this(b)
    def this(a: Int, b: Int, c: Int) = this(a, b)
    def put(a: Int): Unit = ()
    def put(a: String): Unit = ()
    def only(a: Int): Unit = ()
    def pick(a: Int): Unit = ()
    def pick(a: Int, b: Int): Unit = ()
    def go(x: Any, xs: Seq[Int]): Unit = {
      put(x)
      this.put(x)
      only(1)
      pick(1, 2)
      far(x)
      put(xs: _*)
    }
  }
}

object Helpers {
  def h(a: Int): Int = a
  def h(a: String): Int = 1
  def one(a: Int): Int = a
}

class User {
  import Helpers._
  def use(x: Any): Unit = {
    h(x)
    one(1)
  }
}
"""
# Lines of the declarations, and of the calls in ``go`` and ``use``.
_FAR, _FAR_S = 4, 5
_THIS_II, _THIS_SI, _THIS_III = 7, 8, 9
_PUT, _PUT_S, _ONLY, _PICK2 = 10, 11, 12, 14
_H, _H_S, _ONE = 27, 28, 29


def _edges(tmp_path: Path, caller: str) -> tuple[list[Edge], dict[str, int], dict[str, str]]:
    (tmp_path / "app").mkdir(exist_ok=True)
    (tmp_path / "app" / "Svc.scala").write_text(_SVC)
    result = analyze_scala(tmp_path)
    src = [s.id for s in result.symbols if s.name == caller]
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    kinds = {s.id: s.name for s in result.symbols}
    return [e for e in result.edges if e.edge_type == "calls" and e.src in src], lines, kinds


def _at(edges: list[Edge], line: int) -> Edge:
    found = [e for e in edges if e.line == line]
    assert len(found) == 1, (line, [(e.line, e.dst) for e in edges])
    return found[0]


def _tied(edge: Edge, lines: dict[str, int]) -> list[int]:
    assert not edge.is_resolved, edge.dst
    return sorted(lines[c] for c in (edge.meta or {}).get("candidates", []))


def test_a_tie_in_the_types_own_body_is_handed_over_with_its_candidates(
    tmp_path: Path,
) -> None:
    edges, lines, _ = _edges(tmp_path, "Svc.go")
    bare, this = _at(edges, 16), _at(edges, 17)
    assert _tied(bare, lines) == _tied(this, lines) == [_PUT, _PUT_S]
    for stub in (bare, this):
        meta = stub.meta or {}
        assert meta["callee_name"] == "put" and meta["argument_count"] == 1
        assert meta["enclosing_class"] == "Svc"
        assert lines[meta["enclosing_class_id"]] == 6
    # Controls: one overload the count leaves is bound here.
    assert _at(edges, 18).is_resolved and lines[_at(edges, 18).dst] == _ONLY
    assert _at(edges, 19).is_resolved and lines[_at(edges, 19).dst] == _PICK2


def test_a_tie_in_an_enclosing_type_names_that_type(tmp_path: Path) -> None:
    edges, lines, _ = _edges(tmp_path, "Svc.go")
    far = _at(edges, 20)
    assert _tied(far, lines) == [_FAR, _FAR_S]
    meta = far.meta or {}
    assert meta["enclosing_class"] == "Outer" and lines[meta["enclosing_class_id"]] == 3


def test_a_call_with_no_count_keeps_the_last_declared(tmp_path: Path) -> None:
    """``put(xs: _*)`` fills a repeated parameter with any number: no count
    to tie on, so the earlier pick stands."""
    edges, lines, _ = _edges(tmp_path, "Svc.go")
    spread = _at(edges, 21)
    assert spread.is_resolved and lines[spread.dst] == _PUT_S


def test_a_tie_an_import_brings_in_names_the_object(tmp_path: Path) -> None:
    edges, lines, _ = _edges(tmp_path, "User.use")
    h = _at(edges, 35)
    assert _tied(h, lines) == [_H, _H_S]
    meta = h.meta or {}
    assert meta["enclosing_class"] == "Helpers" and lines[meta["enclosing_class_id"]] == 26
    # Control: one member of the name is bound through the import.
    one = _at(edges, 36)
    assert one.is_resolved and lines[one.dst] == _ONE and one.resolved_by == "import"


def test_another_constructor_of_the_count_twice_is_a_tie(tmp_path: Path) -> None:
    """``def this(a: Int, b: Int, c: Int) = this(a, b)``: two ``def this``
    take two arguments."""
    edges, lines, names = _edges(tmp_path, "Svc.this")
    from_single = [e for e in edges if e.line == _THIS_III]
    assert len(from_single) == 1
    assert _tied(from_single[0], lines) == [_THIS_II, _THIS_SI]
    # Control: the two-argument ones call ``this(a)``, the primary
    # constructor, which has no symbol: nothing.
    assert [e for e in edges if e.line in (_THIS_II, _THIS_SI)] == []


def test_end_to_end_the_tie_stays_unresolved_with_its_candidates(tmp_path: Path) -> None:
    """The shared pass judges Scala: it does not bind a tie the analyzer
    handed over, nor a receiver-typed call among overloads, and the
    candidates reach the map."""
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "Svc.scala").write_text(_SVC)
    (root / "app" / "Client.scala").write_text(
        "package app\n"
        "object Client {\n"
        "  def run(s: Outer.Svc, x: Any): Unit = {\n"
        "    s.put(x)\n"          # 4
        "    s.only(2)\n"         # 5
        "  }\n"
        "}\n"
    )
    out = tmp_path / "map.json"
    run_behavior_map(root, out)
    data: dict[str, Any] = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    run = next(n["id"] for n in data["nodes"] if n["name"] == "Client.run")
    go = next(n["id"] for n in data["nodes"] if n["name"] == "Svc.go")

    def lines_of(ids: list[str]) -> list[int]:
        return sorted(nodes[i]["span"]["start_line"] for i in ids)

    resolved = sorted(
        nodes[e["dst"]]["span"]["start_line"] for e in data["edges"]
        if e["src"] == run and e["type"] == "calls" and e.get("is_resolved", True)
    )
    assert resolved == [_ONLY]  # the control, by its count
    put_stubs = [e for e in data["edges"] if e["src"] in (run, go) and e["type"] == "calls"
                 and not e.get("is_resolved", True)
                 and (e.get("meta") or {}).get("callee_name") in ("put", "s.put")]
    assert put_stubs, "the tied calls stay unresolved"
    for stub in put_stubs:
        meta = stub.get("meta") or {}
        lists = [c for c in meta.get("candidates_values") or [meta.get("candidates")] if c]
        assert lists and all(lines_of(c) == [_PUT, _PUT_S] for c in lists), meta
    assert not any(
        e["src"] in (run, go) and e["type"] == "calls" and e.get("is_resolved", True)
        and nodes[e["dst"]]["span"]["start_line"] in (_PUT, _PUT_S)
        and e.get("line") != 21  # the spread keeps its pick
        for e in data["edges"]
    )
