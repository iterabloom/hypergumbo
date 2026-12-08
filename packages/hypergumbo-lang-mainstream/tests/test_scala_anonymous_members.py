# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
"""A member of an anonymous class is not a member of the type around it.

``new T { def m = .. }`` written in a ``def`` of ``trait T`` (or of its
companion) declares an ``m`` of an anonymous subclass of ``T``. Named
``T.m``, as the nearest named type would name it, it would share its name
with ``T``'s own ``m``, and a call on a receiver typed ``T`` would bind the
override (http4s ``QueryParamDecoder[T].decode`` would reach the instance
``emapValidatedNel`` returns, cats ``Semigroup[A].combine`` the one
``reverse`` returns). The member is named by the chain from the nearest named
type down to the instance, the instance labelled ``new`` and the types it
instantiates (the Java analyzer's label for an anonymous class), so a call
typed ``T`` finds ``T``'s own declaration.

The instance is a ``class`` node of that name (``meta["anonymous"]``, the
types it instantiates as ``base_classes``, no qualified name), so the
linkers contain the member in it, draw ``implements`` to ``T`` and
``dispatches_to T.m -> m``, and ``dead-code-maybe`` reaches the override
from a reached ``T.m``: the tests after the linkers run the whole map.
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
  val empty = new Named {}
  val onlyVals = new Named { val x: Int = 1 }
  val viaVal = new Named { val y: Int = { def inner: Int = 1; inner } }
  val withInner = new Named { class Inner { def own: Int = 1 } }
  def two(): Int = {
    val a = new Sg[Int] { def combine(x: Int, y: Int): Int = 1 }
    val b = new Sg[Int] { def combine(x: Int, y: Int): Int = 2 }
    a.combine(1, 1) + b.combine(2, 2)
  }
  def twoOnALine(): Int = { val c = new Sg[Int] { def combine(x: Int, y: Int): Int = 3 }; val d = new Sg[Int] { def combine(x: Int, y: Int): Int = 4 }; c.combine(1, 1) + d.combine(2, 2) }
}
class Holder {
  def run(): Unit = { }
  val r = new Runnable { def run(): Unit = println("x") }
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
object Main {
  def main(args: Array[String]): Unit = {
    new Use().go()
    new Holder().run()
  }
}
"""
_PATH = "anon/Anon.scala"
#: An instance of ``Dec`` in another file: its parent is bound across files.
_OTHER = """package anon

object Other {
  val o = new Dec[Int] { def decode(v: Int): Int = 0 }
}
"""
_OTHER_PATH = "anon/Other.scala"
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
    (root / _OTHER_PATH).write_text(_OTHER)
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

    @pytest.mark.parametrize("needle,qualified", [
        ("override def decode(v: Int): U", "anon.Dec.emap.decode"),
        ("def decode(v: Int): T = t", "anon.Dec.const.decode"),
        ("def decode(v: Int): Int = v }", "anon.Impls.decode"),
        # a ``def`` local to a member: the member's chain, then its name
        ("def half(n: Int): Plain", "anon.Impls.decode.half"),
    ])
    def test_a_member_keeps_the_names_only_chain(self, result, needle: str, qualified: str) -> None:
        """A member of an anonymous class keeps the qualified name every
        ``def`` has: the names of the scopes around it, the instance left
        out. The shared call pass takes a caller's lexical, package and
        import scope from its qualified name, so without one every call
        written in the member is unscoped and loses the binds its scope
        gives. The chain can equal a named member's
        (``anon.Dec.decode`` for an instance a ``val`` of ``object Dec``
        holds): a stated collision, which ``Symbol.name`` does not share."""
        assert _declared_at(result, needle).qualified_name == qualified
        assert _declared_at(result, _DEC_DECODE).qualified_name == "anon.Dec.decode"

    def test_the_anonymous_type_has_no_qualified_name(self, result) -> None:
        """No reference can name the anonymous class itself (ADR-0032)."""
        types = _anonymous_types(result.symbols)
        assert types
        assert {t.qualified_name for t in types} == {None}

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
        # member (its own, then an ancestor's), the same one a method named
        # under that type binds
        ("sum() + helper(x)", "def sum(): Int = 1"),
        ("sum() + helper(x)", "def helper(v: Int): Int = v"),
        # a receiver a local ``def`` or a sibling member of the anonymous
        # class returns: typed through the instance's own registry entries
        ("half(v).grow()", "def grow(): Int = n + 1"),
        ("mk().grow()", "def grow(): Int = n + 1"),
        # the instance a ``val`` of a class holds is not that class: ``run``
        # typed ``Holder`` is ``Holder``'s own, not the ``Runnable``'s
        ("new Holder().run()", "def run(): Unit = { }"),
    ])
    def test_binds_the_declaration(self, linked: list, needle: str, target: str) -> None:
        line = _line(needle)
        callee = target.split("def ", 1)[1].split("(", 1)[0]
        hits = [e for e in linked if e.line == line and e.src.split(":")[1] == _PATH
                and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
        assert len(hits) == 1, f"expected one bound {callee} at {needle!r}, got {[e.dst for e in hits]}"
        assert int(hits[0].dst.split(":")[2].split("-")[0]) == _line(target)


# ------------------------------------------------------- the anonymous type

_TWO = ("val a = new Sg[Int]", "val b = new Sg[Int]")
_ON_A_LINE = "def twoOnALine(): Int"


def _anonymous_types(symbols) -> list:
    return [s for s in symbols if s.kind == "class" and (s.meta or {}).get("anonymous")]


def _instance_column(needle: str, occurrence: int = 0) -> int:
    """The column of the ``occurrence``-th ``new`` on the line of ``needle``."""
    text = _ANON.splitlines()[_line(needle) - 1]
    column = -1
    for _ in range(occurrence + 1):
        column = text.index("new ", column + 1)
    return column


class TestAnonymousTypeNode:
    """``new T { def m = .. }`` declares a class: one ``class`` node per
    instance whose body declares a ``def``, named as its members' owner."""

    @pytest.mark.parametrize("needle,name,bases", [
        ("def emap[U]", "Dec.emap.new Dec", ["Dec"]),
        ("def const[T]", "Dec.const.new Dec", ["Dec"]),
        ("val shown", "Impls.new Dec with Named", ["Dec", "Named"]),
        ("def decode(v: Int): Int = new Sg", "Impls.nested.new Dec.decode.new Sg", ["Sg"]),
        # a written path is kept in the base, as a named class's is
        ("val qualified", "Impls.new Dec", ["anon.Dec"]),
        ("val bare", "Impls.new", None),
        ("val r = new Runnable", "Holder.new Runnable", ["Runnable"]),
    ])
    def test_the_node(self, result, needle: str, name: str, bases) -> None:
        line = _line(needle)
        hits = [s for s in _anonymous_types(result.symbols) if s.span.start_line == line]
        assert len(hits) == 1, f"expected one anonymous type at {needle!r}, got {hits}"
        node = hits[0]
        assert node.name == name
        assert node.qualified_name is None
        assert node.is_exported is False
        assert (node.meta or {}).get("base_classes") == bases
        assert node.span.start_col == _instance_column(needle)

    def test_spans_the_instance(self, result) -> None:
        node = next(s for s in _anonymous_types(result.symbols) if s.name == "Dec.emap.new Dec")
        assert node.span.end_line == _line("override def decode(v: Int): U") + 1

    @pytest.mark.parametrize("needle", [
        "val plain = new Plain(1)",   # no body
        "val empty = new Named {}",   # a body without a ``def``
        "val onlyVals",               # a body of ``val``s only
        "val withInner",              # its only ``def`` is a named class's
    ])
    def test_no_node_without_a_def(self, result, needle: str) -> None:
        line = _line(needle)
        assert [s for s in _anonymous_types(result.symbols) if s.span.start_line == line] == []

    def test_a_named_class_in_the_instance_owns_its_members(self, result) -> None:
        sym = _declared_at(result, "def own: Int = 1")
        assert (sym.name, sym.qualified_name) == ("Inner.own", "anon.Impls.Inner.own")

    def test_a_def_local_to_a_val_makes_the_instance_its_owner(self, result) -> None:
        """``inner`` is named under the instance (a local ``def`` is named as
        a member of its nearest type), so the instance is a node: every
        member's owner is a node."""
        line = _line("val viaVal")
        assert [s.name for s in _anonymous_types(result.symbols)
                if s.span.start_line == line] == ["Impls.new Named"]

    def test_every_member_owner_is_one_enclosing_node(self, result) -> None:
        from hypergumbo_core.member_names import split_member_name

        types = _anonymous_types(result.symbols)
        # a member's owner ends in a label: ``new`` and the types it names
        members = [s for s in result.symbols if s.kind == "method"
                   and split_member_name(s.name)[0].rsplit(".", 1)[-1].split(" ")[0] == "new"]
        assert members
        for member in members:
            owner, _ = split_member_name(member.name)
            enclosing = [t for t in types if t.name == owner and _encloses(t, member)]
            assert len(enclosing) == 1, (member.name, member.span)
        # and every node owns a member
        for node in types:
            assert any(split_member_name(m.name)[0] == node.name and _encloses(node, m)
                       for m in members), node.name

    def test_two_instances_in_one_def(self, result) -> None:
        nodes = [next(s for s in _anonymous_types(result.symbols)
                      if s.span.start_line == _line(needle)) for needle in _TWO]
        assert [n.name for n in nodes] == ["Impls.two.new Sg", "Impls.two.new Sg"]
        assert nodes[0].id != nodes[1].id

    def test_two_instances_on_one_line(self, result) -> None:
        """One label, one scope, one line: the second's label takes its
        column, so its name, its id and its members' names differ from the
        first's (``scala._scala_anonymous_label``)."""
        line = _line(_ON_A_LINE)
        nodes = sorted((s for s in _anonymous_types(result.symbols) if s.span.start_line == line),
                       key=lambda s: s.span.start_col)
        second = _instance_column(_ON_A_LINE, 1)
        assert [n.name for n in nodes] == [
            "Impls.twoOnALine.new Sg", f"Impls.twoOnALine.new Sg@{second}"]
        assert [n.span.start_col for n in nodes] == [_instance_column(_ON_A_LINE, 0), second]
        assert nodes[0].id != nodes[1].id
        members = {s.name for s in result.symbols if s.span.start_line == line and s.kind == "method"}
        assert {"Impls.twoOnALine.new Sg.combine",
                f"Impls.twoOnALine.new Sg@{second}.combine"} <= members


def _encloses(outer, inner) -> bool:
    return outer.path == inner.path and ((outer.span.start_line, outer.span.start_col) <= (inner.span.start_line, inner.span.start_col)
            and (inner.span.end_line, inner.span.end_col) <= (outer.span.end_line, outer.span.end_col))


# --------------------------------------------- after the linkers, in the map

@pytest.fixture(scope="module")
def mapped(tmp_path_factory: pytest.TempPathFactory):
    import json

    from hypergumbo_core.cli import run_behavior_map

    root = _root(tmp_path_factory, "anon_map")
    out = root.parent / f"{root.name}.json"
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False)
    return root, out, json.loads(out.read_text())


def _map_node(data, needle: str, kind: str, occurrence: int = 0) -> dict:
    line = _line(needle)
    hits = sorted((n for n in data["nodes"] if n["kind"] == kind and n["span"]["start_line"] == line
                   and n["path"].endswith(_PATH)), key=lambda n: n["span"]["start_col"])
    assert hits, f"no {kind} at {needle!r}"
    return hits[occurrence]


def _edges(data, edge_type: str) -> list[tuple[str, str]]:
    return [(e["src"], e["dst"]) for e in data["edges"] if e["type"] == edge_type]


class TestAnonymousTypeInTheMap:
    @pytest.mark.parametrize("member,container", [
        ("override def decode(v: Int): U", "def emap[U]"),
        ("def combine(x: Int, y: Int): Int = x", "def decode(v: Int): Int = new Sg"),
        ("def decode(v: Int): Int = v }", "val shown"),
        ("def run(): Unit = println", "val r = new Runnable"),
    ])
    def test_member_is_contained_by_the_anonymous_type(
        self, mapped, member: str, container: str,
    ) -> None:
        _, _, data = mapped
        member_id = _map_node(data, member, "method")["id"]
        assert [src for src, dst in _edges(data, "contains") if dst == member_id] == [
            _map_node(data, container, "class")["id"]]

    def test_two_instances_on_one_line_have_two_stable_ids(self, mapped) -> None:
        """One scope and one label: the stable ids are split by occurrence."""
        _, _, data = mapped
        types = [_map_node(data, _ON_A_LINE, "class", i) for i in (0, 1)]
        assert types[0]["stable_id"] != types[1]["stable_id"]

    def test_two_instances_each_contain_their_own_member(self, mapped) -> None:
        _, _, data = mapped
        types = [_map_node(data, needle, "class") for needle in _TWO]
        members = [_map_node(data, needle, "method") for needle in _TWO]
        assert types[0]["stable_id"] != types[1]["stable_id"]
        contains = _edges(data, "contains")
        for node, member in zip(types, members, strict=True):
            assert [src for src, dst in contains if dst == member["id"]] == [node["id"]]

    def test_the_anonymous_type_is_contained(self, mapped) -> None:
        _, _, data = mapped
        node_id = _map_node(data, "val shown", "class")["id"]
        assert [src for src, dst in _edges(data, "contains") if dst == node_id] == [
            _map_node(data, "object Impls", "object")["id"]]

    @pytest.mark.parametrize("needle", ["def const[T]", "def emap[U]"])
    def test_implements_the_trait_not_its_companion(self, mapped, needle: str) -> None:
        _, _, data = mapped
        node_id = _map_node(data, needle, "class")["id"]
        targets = [dst for e in ("extends", "implements") for src, dst in _edges(data, e)
                   if src == node_id]
        assert targets == [_map_node(data, "trait Dec[T]", "trait")["id"]]

    @pytest.mark.parametrize("declaration,override", [
        (_DEC_DECODE, "override def decode(v: Int): U"),
        (_DEC_DECODE, "def decode(v: Int): T = t"),
        (_DEC_DECODE, "def decode(v: Int): Int = v }"),
        (_SG_COMBINE, "def combine(x: A, y: A): A = Sg.this"),
        (_SG_COMBINE, "def combine(x: Int, y: Int): Int = sum()"),
    ])
    def test_dispatches_to_the_override(self, mapped, declaration: str, override: str) -> None:
        _, _, data = mapped
        pair = (_map_node(data, declaration, "method")["id"], _map_node(data, override, "method")["id"])
        assert pair in _edges(data, "dispatches_to")

    def test_a_parent_in_another_file(self, mapped) -> None:
        _, _, data = mapped
        by_name = {n["name"]: n["id"] for n in data["nodes"] if n["path"].endswith(_OTHER_PATH)}
        node, member = by_name["Other.new Dec"], by_name["Other.new Dec.decode"]
        trait = _map_node(data, "trait Dec[T]", "trait")["id"]
        assert (node, trait) in _edges(data, "implements")
        assert (_map_node(data, _DEC_DECODE, "method")["id"], member) in _edges(data, "dispatches_to")

    @pytest.mark.parametrize("seeds", ["entrypoints", "exports"])
    def test_an_override_of_a_reached_declaration_is_not_dead(
        self, mapped, seeds: str, capsys: pytest.CaptureFixture[str],
    ) -> None:
        import argparse
        import json

        from hypergumbo_core.cli import cmd_dead_code_maybe

        root, out, _ = mapped
        capsys.readouterr()
        args = argparse.Namespace(
            path=str(root), input=str(out), format="json",
            seeds=seeds, min_confidence=0.0,
        )
        assert cmd_dead_code_maybe(args) == 0
        dead = {c["name"] for c in json.loads(capsys.readouterr().out)["dead_candidates"]}
        overrides = {"Dec.emap.new Dec.decode", "Dec.const.new Dec.decode",
                     "Impls.new Dec with Named.decode", "Sg.reverse.new Sg.combine",
                     "AddG.additive.new Sg.combine", "Impls.two.new Sg.combine",
                     "Impls.twoOnALine.new Sg.combine", "Other.new Dec.decode"}
        assert not (overrides & dead), sorted(overrides & dead)
