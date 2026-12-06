# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
"""A member of an anonymous class is not a member of the type around it.

``new T { def m = .. }`` written in a ``def`` of ``trait T`` (or of its
companion) declares an ``m`` of an anonymous subclass of ``T``. Named
``T.m``, as the nearest named type would name it, it shared its name with
``T``'s own ``m``, and a call on a receiver typed ``T`` bound the override:
http4s ``QueryParamDecoder[T].decode`` reached the instance
``emapValidatedNel`` returns, cats ``Semigroup[A].combine`` the one
``reverse`` returns. The member is named by the chain from the nearest named
type down to the instance, the instance labelled ``new`` and the types it
instantiates (the Java analyzer's label for an anonymous class), so no type
is named as its owner and a call typed ``T`` finds ``T``'s own declaration.
"""
from __future__ import annotations

import pytest

_ANON = """package anon

trait Dec[T] {
  def decode(v: Int): T
  def describe(v: Int): T = decode(v)
  def emap[U](f: T => U): Dec[U] = new Dec[U] {
    override def decode(v: Int): U = f(Dec.this.decode(v))
  }
}
object Dec {
  def apply[T](implicit d: Dec[T]): Dec[T] = d
  def const[T](t: T): Dec[T] = new Dec[T] {
    def decode(v: Int): T = t
  }
}
trait Sg[A] {
  def combine(x: A, y: A): A
  def reverse: Sg[A] = new Sg[A] {
    def combine(x: A, y: A): A = Sg.this.combine(y, x)
  }
}
object Sg { def apply[A](implicit s: Sg[A]): Sg[A] = s }
trait Named
trait Base { def sum(): Int = 1 }
trait AddG extends Base {
  def helper(v: Int): Int = v
  def additive: Sg[Int] = new Sg[Int] {
    def combine(x: Int, y: Int): Int = sum() + helper(x)
  }
}
object Impls {
  val shown = new Dec[Int] with Named { def decode(v: Int): Int = v }
  def nested: Dec[Int] = new Dec[Int] {
    def decode(v: Int): Int = new Sg[Int] {
      def combine(x: Int, y: Int): Int = x
    }.combine(v, v)
  }
  val bare = new { def k: Int = 3 }
  val qualified = new anon.Dec[Int] { def decode(v: Int): Int = v + 1 }
  val plain = new Plain(1)
  val local = new Dec[Int] {
    def mk(): Plain = new Plain(2)
    def decode(v: Int): Int = {
      def half(n: Int): Plain = new Plain(n / 2)
      half(v).grow()
    }
    def twice(v: Int): Int = mk().grow()
  }
}
class Plain(n: Int) {
  def size: Int = n
  def grow(): Int = n + 1
}
class Use {
  def go(): Unit = {
    Dec[Int].decode(1)
    Sg[Int].combine(1, 2)
  }
}
"""
_PATH = "anon/Anon.scala"
#: The two abstract declarations, each a whole line of its own.
_DEC_DECODE = "def decode(v: Int): T"
_SG_COMBINE = "def combine(x: A, y: A): A"


def _line(needle: str) -> int:
    """The one line of the fixture that holds ``needle``, or IS it (a whole
    line, for a declaration another line begins the same way)."""
    lines = [i for i, line in enumerate(_ANON.splitlines(), start=1) if line.strip() == needle]
    lines = lines or [i for i, line in enumerate(_ANON.splitlines(), start=1) if needle in line]
    assert len(lines) == 1, f"{needle!r} must occur exactly once, found {lines}"
    return lines[0]


def _root(tmp_path_factory: pytest.TempPathFactory, name: str):
    root = tmp_path_factory.mktemp(name)
    (root / "anon").mkdir()
    (root / _PATH).write_text(_ANON)
    return root


@pytest.fixture(scope="module")
def result(tmp_path_factory: pytest.TempPathFactory):
    from hypergumbo_lang_mainstream.scala import analyze_scala

    res = analyze_scala(_root(tmp_path_factory, "anon"))
    assert not res.skipped, "scala grammar unavailable -- refusing a vacuous pass"
    return res


@pytest.fixture(scope="module")
def linked(tmp_path_factory: pytest.TempPathFactory) -> list:
    from _scala_linked import analyze_and_link

    return [e for e in analyze_and_link(_root(tmp_path_factory, "anon_linked")).edges
            if e.edge_type == "calls" and e.is_resolved]


def _declared_at(result, needle: str):
    """The one method declared on the line of ``needle`` (the reach assertion)."""
    line = _line(needle)
    hits = [s for s in result.symbols
            if s.kind == "method" and s.span.start_line == line and s.path.endswith(_PATH)]
    assert len(hits) == 1, f"expected one method at {needle!r}, got {[s.name for s in hits]}"
    return hits[0]


class TestAnonymousMemberName:
    @pytest.mark.parametrize("needle,name", [
        ("override def decode(v: Int): U", "Dec.emap.new Dec.decode"),
        ("def decode(v: Int): T = t", "Dec.const.new Dec.decode"),
        ("def combine(x: A, y: A): A = Sg.this", "Sg.reverse.new Sg.combine"),
        # a ``val`` is no part of the chain (as it is no part of a qualified name)
        ("def decode(v: Int): Int = v }", "Impls.new Dec with Named.decode"),
        # nested: each ``def`` and each instance between the member and the type
        ("def combine(x: Int, y: Int): Int = x",
         "Impls.nested.new Dec.decode.new Sg.combine"),
        ("def decode(v: Int): Int = new Sg", "Impls.nested.new Dec.decode"),
        ("def k: Int = 3", "Impls.new.k"),
        ("def combine(x: Int, y: Int): Int = sum()", "AddG.additive.new Sg.combine"),
        # a qualified type by its last segment: the name holds no ``.`` of its own
        ("def decode(v: Int): Int = v + 1", "Impls.new Dec.decode"),
    ])
    def test_named_under_the_instance(self, result, needle: str, name: str) -> None:
        sym = _declared_at(result, needle)
        assert sym.name == name

    def test_qualified_name_keeps_names_only(self, result) -> None:
        """The qualified name holds the scopes' names, not the label
        (``test_scala_local_scope_ids``: no label in a qualified name); the
        ``def`` the instance is written in still tells it from the type's own."""
        sym = _declared_at(result, "override def decode(v: Int): U")
        assert sym.qualified_name == "anon.Dec.emap.decode"
        assert _declared_at(result, _DEC_DECODE).qualified_name == "anon.Dec.decode"

    @pytest.mark.parametrize("needle,name", [
        (_DEC_DECODE, "Dec.decode"),
        (_SG_COMBINE, "Sg.combine"),
        ("def describe(v: Int)", "Dec.describe"),
        ("def size: Int = n", "Plain.size"),
    ])
    def test_named_type_members_keep_their_names(self, result, needle: str, name: str) -> None:
        assert _declared_at(result, needle).name == name

    @pytest.mark.parametrize("name,needle", [("Dec.decode", _DEC_DECODE), ("Sg.combine", _SG_COMBINE)])
    def test_the_type_name_names_its_own_declaration_only(
        self, result, name: str, needle: str,
    ) -> None:
        assert [s.span.start_line for s in result.symbols if s.name == name] == [_line(needle)]


class TestCallTypedTheTypeFindsItsOwnDeclaration:
    @pytest.mark.parametrize("needle,target", [
        ("Dec[Int].decode(1)", _DEC_DECODE),
        ("Sg[Int].combine(1, 2)", _SG_COMBINE),
        # a bare call in the trait: the trait's own member
        ("def describe(v: Int): T = decode(v)", _DEC_DECODE),
        # a bare call in an anonymous class's method: still the named type's
        # member (its own, then an ancestor's), as when the method was named
        # under that type
        ("sum() + helper(x)", "def sum(): Int = 1"),
        ("sum() + helper(x)", "def helper(v: Int): Int = v"),
        # a receiver a local ``def`` or a sibling member of the anonymous
        # class returns: typed through the instance's own registry entries
        ("half(v).grow()", "def grow(): Int = n + 1"),
        ("mk().grow()", "def grow(): Int = n + 1"),
    ])
    def test_binds_the_declaration(self, linked: list, needle: str, target: str) -> None:
        line = _line(needle)
        callee = target.split("def ", 1)[1].split("(", 1)[0]
        hits = [e for e in linked if e.line == line and e.src.split(":")[1] == _PATH
                and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
        assert len(hits) == 1, f"expected one bound {callee} at {needle!r}, got {[e.dst for e in hits]}"
        assert int(hits[0].dst.split(":")[2].split("-")[0]) == _line(target)
