# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which Scala ``def`` s can take a call's argument count (ADR-0064 rulings
3 and 4).

A ``def`` takes every count from its required parameters to all of them (a
default fills the rest), and with a repeated parameter any count from there
up; a ``def`` whose parameters are not stated (its first clause is
``implicit`` / ``using``) can take any. The count prefers none of them: Scala
drops an alternative that needs a default only when one that needs none is
APPLICABLE, and applicability is the argument types', which the analyzer
does not read. So ``k(1)`` among ``k(a: Int, b: Int = 0)`` and
``k(a: String)`` is a tie, not ``k(String)``. One function answers the
question (``scala._scala_taking``) wherever a count is compared: the
analyzer's own binds, ``this(..)``, and the typer's readings of a call's
result (a bare call, a companion's ``apply``, a curried call). A named
argument is one argument: ``k(b = 2, a = 1)`` writes two. Every case has a
control that the count decides.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.scala import analyze_scala

_SRC = """\
package app

class Foo { def show(): Int = 1 }
class Bar { def show(): Int = 2 }

class A(x: Int, y: Int, z: Int) {
  def this(a: Int, b: Int = 0) = this(a, b, 0)
  def this(s: String) = this(1, 2, 3)
  def this(p: Double, q: Double) = this(1)
  def k(a: Int, b: Int = 0): Int = 1
  def k(a: String): Int = 2
  def v(a: Int*): Int = 3
  def v(a: String): Int = 4
  def make(a: Int, b: Int = 0): Foo = new Foo
  def make(a: String): Bar = new Bar
  def cur(a: Int, b: Int = 0)(c: Int): Foo = new Foo
  def cur(a: String)(c: Int): Bar = new Bar
  def go(): Unit = {
    k(1)
    k(1, 2)
    k(b = 2, a = 1)
    v(1)
    v(1, 2, 3)
    make(1).show()
    make(1, 2).show()
    cur(1)(2).show()
    cur(1, 2)(3).show()
    Mk(1).show()
    Mk(1, 2).show()
  }
}

class Mk
object Mk {
  def apply(a: Int, b: Int = 0): Foo = new Foo
  def apply(a: String): Bar = new Bar
}

class U {
  def u(a: A): Unit = {
    a.make(1).show()
    a.make(1, 2).show()
  }
}
"""
_THIS_II, _THIS_S = 7, 8
_K, _K_S, _V, _V_S = 10, 11, 12, 13
_FOO_SHOW, _BAR_SHOW = 3, 4


def _go(tmp_path: Path, caller: str = "A.go") -> tuple[list[Edge], dict[str, int]]:
    (tmp_path / "app").mkdir(exist_ok=True)
    (tmp_path / "app" / "A.scala").write_text(_SRC)
    result = analyze_scala(tmp_path)
    src = {s.id for s in result.symbols if s.name == caller}
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    return [e for e in result.edges if e.edge_type == "calls" and e.src in src], lines


def _on(edges: list[Edge], line: int, callee: str) -> Edge:
    found = [e for e in edges if e.line == line and (
        (e.meta or {}).get("callee_name") == callee or e.dst.split(":")[-2].endswith(callee))]
    assert len(found) == 1, (line, callee, [(e.line, e.dst, e.meta) for e in edges])
    return found[0]


def _tied(edge: Edge, lines: dict[str, int]) -> list[int]:
    assert not edge.is_resolved, edge.dst
    return sorted(lines[c] for c in (edge.meta or {}).get("candidates", []))


def test_a_default_does_not_prefer_the_overload_that_needs_none(tmp_path: Path) -> None:
    edges, lines = _go(tmp_path)
    assert _tied(_on(edges, 19, "k"), lines) == [_K, _K_S]
    # Control: only ``k(a, b = 0)`` takes two.
    two = _on(edges, 20, "k")
    assert two.is_resolved and lines[two.dst] == _K


def test_named_arguments_are_counted_one_each(tmp_path: Path) -> None:
    edges, lines = _go(tmp_path)
    named = _on(edges, 21, "k")
    assert named.is_resolved and lines[named.dst] == _K


def test_a_repeated_parameter_takes_any_count_from_its_required_ones(tmp_path: Path) -> None:
    edges, lines = _go(tmp_path)
    assert _tied(_on(edges, 22, "v"), lines) == [_V, _V_S]
    three = _on(edges, 23, "v")
    assert three.is_resolved and lines[three.dst] == _V


def _shows(edges: list[Edge], lines: dict[str, int], line: int) -> list[int]:
    """Where the ``.show()`` of ``line`` is bound or typed to: the
    declaration line of a resolved edge, or of the class its stub's hint
    names (3 ``Foo``, 4 ``Bar``)."""
    out = []
    for e in edges:
        if e.line != line or not (
            e.dst.endswith(".show:method") or (e.meta or {}).get("callee_name") == "show"
        ):
            continue
        if e.is_resolved:
            out.append(lines[e.dst])
        elif (hint := (e.meta or {}).get("receiver_type_hint")) is not None:
            out.append({"Foo": _FOO_SHOW, "Bar": _BAR_SHOW}[hint.rsplit(".", 1)[-1]])
    return out


def test_a_result_the_count_leaves_two_overloads_of_types_nothing(tmp_path: Path) -> None:
    """``make(1)``, ``cur(1)(2)`` and the companion's ``Mk(1)``: the
    overloads that take one argument return ``Foo`` and ``Bar``, so the
    result is no one type; their two-argument controls are ``Foo``."""
    edges, lines = _go(tmp_path)
    for line in (24, 26, 28):
        assert _shows(edges, lines, line) == [], line
    for line in (25, 27, 29):
        assert _shows(edges, lines, line) == [_FOO_SHOW], line
    # The same on a typed receiver: ``a.make(1)`` and its control.
    edges, lines = _go(tmp_path, "U.u")
    assert _shows(edges, lines, 41) == []
    assert _shows(edges, lines, 42) == [_FOO_SHOW]


def test_another_constructor_with_a_default_ties_too(tmp_path: Path) -> None:
    """``this(1)`` in ``def this(p, q)``: ``this(a, b = 0)`` and
    ``this(s: String)`` both take one argument."""
    edges, lines = _go(tmp_path, "A.this")
    (call,) = [e for e in edges if e.line == 9]
    assert _tied(call, lines) == [_THIS_II, _THIS_S]
