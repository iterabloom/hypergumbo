# SPDX-License-Identifier: AGPL-3.0-or-later
"""A case class's synthesised ``apply`` competes with the ``apply`` s its
companion declares (ADR-0064 rulings 3 and 4).

``Foo(1)``, with ``case class Foo(x: Int)`` and ``object Foo { def
apply(s: String): Bar }``, can be either: both take one argument, and which
one is meant is the argument's type, which the analyzer does not judge. The
call is a tie (its candidates the declared ``apply`` and the class), and its
result types nothing, so ``Foo(1).show()`` binds neither ``Bar.show`` nor
``Foo.show``. Where only one of them takes the count, that one is meant:
``Three(1, 2)`` the class, ``Three("s")`` the declared ``apply``; a
default in the case class's parameters takes a count too (``Two(1)``). A companion
``apply`` with the case class's own parameters (a redefinition) is a tie as
well, whose two members return the same type.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.scala import analyze_scala

_SRC = """\
package p
class Bar { def show(): Int = 1 }
case class Foo(x: Int) { def show(): Int = 2 }
object Foo { def apply(s: String): Bar = new Bar }
case class Two(a: Int, b: Int = 0)(implicit q: Int) { def show(): Int = 3 }
object Two { def apply(s: String): Bar = new Bar }
case class Three(a: Int, b: Int) { def show(): Int = 5 }
object Three { def apply(s: String): Bar = new Bar }
case class Re(x: Int) { def show(): Int = 4 }
object Re { def apply(x: Int): Re = new Re(x + 1) }
object Use {
  def u1(): Int = Foo(1).show()
  def u2(): Int = Three(1, 2).show()
  def u3(): Int = Three("s").show()
  def u4(): Int = Re(1).show()
  def u5(): Int = Two(1).show()
}
"""


def _calls(tmp_path: Path) -> tuple[dict[str, list[Edge]], dict[str, str]]:
    (tmp_path / "p").mkdir(exist_ok=True)
    (tmp_path / "p" / "A.scala").write_text(_SRC)
    result = analyze_scala(tmp_path)
    names = {s.id: f"{s.name}:{s.kind}" for s in result.symbols}
    out: dict[str, list[Edge]] = {}
    for e in result.edges:
        if e.edge_type == "calls" and e.src in names:
            out.setdefault(names[e.src].split(":")[0], []).append(e)
    return out, names


def _show(edges: list[Edge]) -> "str | None":
    """The type the ``.show()`` call is bound or hinted to, or None."""
    (show,) = [e for e in edges if e.dst.endswith(".show:method")
               or (e.meta or {}).get("callee_name") == "show"]
    if show.is_resolved:
        return show.dst.split(":")[-2].split(".")[0]
    hint = (show.meta or {}).get("receiver_type_hint")
    return hint.rsplit(".", 1)[-1] if hint else None


def _constructor(edges: list[Edge], name: str) -> Edge:
    (call,) = [e for e in edges if (e.meta or {}).get("callee_name") == name]
    return call


def test_the_synthesised_apply_and_a_declared_one_of_one_count_tie(tmp_path: Path) -> None:
    calls, names = _calls(tmp_path)
    assert _show(calls["Use.u1"]) is None
    tie = _constructor(calls["Use.u1"], "Foo")
    assert sorted(names[c] for c in tie.meta["candidates"]) == ["Foo.apply:method", "Foo:class"]


def test_where_one_takes_the_count_it_is_meant(tmp_path: Path) -> None:
    calls, _ = _calls(tmp_path)
    assert _show(calls["Use.u2"]) == "Three"  # only the class takes two
    assert _show(calls["Use.u3"]) == "Bar"  # ... and only the declared ``apply`` a String
    for caller in ("Use.u2", "Use.u3"):
        assert "candidates" not in (_constructor(calls[caller], "Three").meta or {}), caller


def test_a_default_in_the_case_class_takes_the_count_too(tmp_path: Path) -> None:
    calls, names = _calls(tmp_path)
    assert _show(calls["Use.u5"]) is None
    tie = _constructor(calls["Use.u5"], "Two")
    assert sorted(names[c] for c in tie.meta["candidates"]) == ["Two.apply:method", "Two:class"]


def test_a_redefinition_is_a_tie_of_one_result(tmp_path: Path) -> None:
    calls, names = _calls(tmp_path)
    assert _show(calls["Use.u4"]) == "Re"
    tie = _constructor(calls["Use.u4"], "Re")
    assert sorted(names[c] for c in tie.meta["candidates"]) == ["Re.apply:method", "Re:class"]
