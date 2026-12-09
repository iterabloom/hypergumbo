# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Scala receiver bound by INFERENCE takes the declared return type (WI-gokop).

A DECLARED type -- a parameter annotation, a ``val`` annotation or ``new``, a
class parameter -- is not enough to type Scala receivers. Scala code mostly
writes none of these::

    val x = mk()          <- the return type of ``mk``
    mk().getEncoding()    <- a chained receiver
    a.b.close()           <- a parameterless member (``def b: T`` / ``val b: T``)
    this.helper()         <- the enclosing type

Typed from declarations alone, every receiver among them falls to the
``external`` sentinel with no ``receiver_type_hint``. The base
``TreeSitterAnalyzer`` aggregates every file's
``FileAnalysis.method_return_types`` into ``_method_return_type_registry``
(other analyzers, such as swift and rust, fill it too); scala fills it in
Pass 1 and reads it in Pass 2.

WHAT IS DELIBERATELY NOT INFERRED, pinned below so a later change has to argue
with it:

* ``Option[T]`` / ``Future[T]`` / ``Try[T]`` / ``Either[L, R]`` are NOT unwrapped
  to ``T`` for a DIRECT receiver. ``opt().get`` and ``fut.map`` call the
  wrapper's own methods; typing that receiver ``T`` would hand
  ``Option.getOrElse`` to ``T`` and earn a hint that is wrong. (Rust unwraps
  because its ``?`` / ``.unwrap()`` project the value at the call site; Scala has
  no such operator.) Every name Scala imports implicitly is refused as an
  inferred type, as it is for a generic base (WI-pokam): it cannot qualify, so
  its only reachable effect is a short-name mis-bind.
* The NEAREST binder of a name decides. A typed ``val`` outside a lambda does
  not type the lambda's same-named parameter. When the nearest binder's type
  cannot be said, the declared map answers with what is in scope there (see
  ``_ScalaReceiverTyper``): the enclosing functions' parameters and ``val``s,
  class parameters, template ``val``s. A name declared only in another
  function is not an answer (INV-zabud).
"""

from __future__ import annotations

from typing import ClassVar

import pytest

_LIB = """package demo.lib

import java.io.FileWriter

class Holder {
  def writer: FileWriter = ???
  val named: FileWriter = ???
}

class Repo {
  def find(id: Int): Int = id
  def self: this.type = this
}

class BaseSvc {
  def out(): FileWriter = ???
}

class Box(val boxed: FileWriter, count: Int)
"""

_SOURCE = """package demo

import java.io.FileWriter
import demo.lib.{Holder, Repo, BaseSvc}

case class Point(x: Int) {
  def norm(): Int = x
}

class Svc extends BaseSvc {
  def mk(): FileWriter = new FileWriter("p")
  def opt(): Option[FileWriter] = None
  def name(): String = "n"
  def holder(): Holder = new Holder
  def repo(): Repo = new Repo
  def same[T](t: T): T = t
  def helper(): Int = 1

  def callResult(): Unit = {
    val x = mk()
    x.write("callResult")
  }

  def chained(): Unit = {
    mk().getEncoding()
  }

  def objectChained(): Unit = {
    Factory.make().flush()
  }

  def parameterless(h: Holder): Unit = {
    h.writer.close()
    h.named.append("named")
  }

  def thisReceiver(): Unit = {
    this.helper()
  }

  def projectChained(): Unit = {
    repo().find(1)
  }

  def fluent(): Unit = {
    repo().self.find(2)
  }

  def inherited(): Unit = {
    val o = out()
    o.write("inherited")
  }

  def caseClassApply(): Unit = {
    val p = Point(1)
    p.norm()
  }

  def optionNotUnwrapped(): Unit = {
    val maybe = opt()
    maybe.getOrElse(null)
  }

  def implicitRefused(): Unit = {
    name().trim()
  }

  def typeParamRefused(): Unit = {
    same(mk()).write("typeParam")
  }

  def castReceiver(a: Any): Unit = {
    a.asInstanceOf[FileWriter].flush()
  }

  def typedCase(a: Any): Unit = a match {
    case q: FileWriter => q.write("typedCase")
    case _ => ()
  }

  def lambdaShadow(xs: Seq[Int]): Unit = {
    val s = mk()
    xs.foreach(s => s.write("lambdaShadow"))
  }

  def leakSource(): Unit = {
    val leaky: FileWriter = mk()
    leaky.flush()
  }

  def leakTarget(): Unit = {
    val leaky = unknownThing()
    leaky.write("leakTarget")
  }
}

object Factory {
  def make(): FileWriter = ???
}
"""


@pytest.fixture(scope="module")
def edges(tmp_path_factory: pytest.TempPathFactory) -> list:
    from hypergumbo_lang_mainstream.scala import analyze_scala

    root = tmp_path_factory.mktemp("gokop")
    (root / "lib").mkdir()
    (root / "lib" / "Lib.scala").write_text(_LIB)
    (root / "Main.scala").write_text(_SOURCE)
    result = analyze_scala(root)
    assert not result.skipped, "scala grammar unavailable -- refusing a vacuous pass"
    calls = [e for e in result.edges if e.edge_type == "calls"]
    assert calls, "no call edges at all -- the fixture is wrong"
    return calls


def _line_of(needle: str) -> int:
    hits = [i for i, line in enumerate(_SOURCE.splitlines(), start=1) if needle in line]
    assert len(hits) == 1, f"{needle!r} must occur exactly once in the fixture, found {hits}"
    return hits[0]


def _edge(edges: list, needle: str, callee: str):
    line = _line_of(needle)
    hits = [e for e in edges if e.line == line
            and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
    assert len(hits) == 1, f"expected one {callee} edge at {needle!r}, got {[e.dst for e in hits]}"
    return hits[0]


def _hint(edge) -> "str | None":
    return (edge.meta or {}).get("receiver_type_hint")


def _slot(edge) -> str:
    return edge.dst.split(":")[1]


class TestInferredReceiverIsTyped:
    """The four shapes the module docstring names, plus the members a chain walks through."""

    def test_val_bound_to_a_call_result(self, edges: list) -> None:
        e = _edge(edges, 'x.write("callResult")', "write")
        assert _hint(e) == "java.io.FileWriter"
        assert _slot(e) == "java.io.FileWriter"

    def test_chained_receiver(self, edges: list) -> None:
        e = _edge(edges, "mk().getEncoding()", "getEncoding")
        assert _hint(e) == "java.io.FileWriter"
        assert _slot(e) == "java.io.FileWriter"

    def test_chained_through_an_object(self, edges: list) -> None:
        e = _edge(edges, "Factory.make().flush()", "flush")
        assert _slot(e) == "java.io.FileWriter"

    def test_parameterless_def_member(self, edges: list) -> None:
        e = _edge(edges, "h.writer.close()", "close")
        assert _slot(e) == "java.io.FileWriter"

    def test_typed_val_member(self, edges: list) -> None:
        e = _edge(edges, 'h.named.append("named")', "append")
        assert _slot(e) == "java.io.FileWriter"

    def test_return_type_inherited_from_a_base_class(self, edges: list) -> None:
        e = _edge(edges, 'o.write("inherited")', "write")
        assert _slot(e) == "java.io.FileWriter"

    def test_cast_receiver(self, edges: list) -> None:
        e = _edge(edges, "a.asInstanceOf[FileWriter].flush()", "flush")
        assert _slot(e) == "java.io.FileWriter"

    def test_typed_case_pattern(self, edges: list) -> None:
        e = _edge(edges, 'q.write("typedCase")', "write")
        assert _slot(e) == "java.io.FileWriter"


@pytest.fixture(scope="module")
def linked_edges(tmp_path_factory: pytest.TempPathFactory) -> list:
    """The fixture's calls after the linkers the stubs are handed to (ADR-0064)."""
    from _scala_linked import analyze_and_link

    root = tmp_path_factory.mktemp("gokop_linked")
    (root / "lib").mkdir()
    (root / "lib" / "Lib.scala").write_text(_LIB)
    (root / "Main.scala").write_text(_SOURCE)
    return [e for e in analyze_and_link(root).edges if e.edge_type == "calls"]


def _bound_edge(edges: list, needle: str, callee: str):
    """The one RESOLVED edge at ``needle`` to a ``callee`` (its stub stays beside it)."""
    line = _line_of(needle)
    hits = [e for e in edges if e.line == line and e.is_resolved
            and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
    assert len(hits) == 1, f"expected one bound {callee} at {needle!r}, got {[e.dst for e in hits]}"
    return hits[0]


class TestProjectReceiverResolves:
    """A PROJECT return type types the receiver, and the call binds the
    method: the analyzer binds ``this.helper()`` (the type's own member, by
    position); the others it hands over with ``receiver_type_hint``, and the
    shared linker binds them (ADR-0064)."""

    def test_this_receiver_binds_the_enclosing_method(self, edges: list) -> None:
        e = _edge(edges, "this.helper()", "helper")
        assert e.is_resolved and e.dst.endswith(":Svc.helper:method"), e.dst

    def test_chained_project_type(self, edges: list, linked_edges: list) -> None:
        assert _hint(_edge(edges, "repo().find(1)", "find")) == "demo.lib.Repo"
        e = _bound_edge(linked_edges, "repo().find(1)", "find")
        assert e.dst.endswith(":Repo.find:method"), e.dst

    def test_this_type_return_is_the_owner(self, edges: list, linked_edges: list) -> None:
        assert _hint(_edge(edges, "repo().self.find(2)", "find")) == "demo.lib.Repo"
        e = _bound_edge(linked_edges, "repo().self.find(2)", "find")
        assert e.dst.endswith(":Repo.find:method"), e.dst

    def test_case_class_apply_types_the_val(self, edges: list, linked_edges: list) -> None:
        assert _hint(_edge(edges, "p.norm()", "norm")) == "Point"
        e = _bound_edge(linked_edges, "p.norm()", "norm")
        assert e.dst.endswith(":Point.norm:method"), e.dst


class TestDeliberatelyNotInferred:
    def test_option_is_not_unwrapped(self, edges: list) -> None:
        e = _edge(edges, "maybe.getOrElse(null)", "getOrElse")
        assert _hint(e) is None and _slot(e) == "external"

    def test_implicitly_imported_return_type_is_refused(self, edges: list) -> None:
        e = _edge(edges, "name().trim()", "trim")
        assert _hint(e) is None and _slot(e) == "external"

    def test_type_parameter_return_is_refused(self, edges: list) -> None:
        e = _edge(edges, 'same(mk()).write("typeParam")', "write")
        assert _hint(e) is None and _slot(e) == "external"

    def test_lambda_parameter_shadows_an_outer_val(self, edges: list) -> None:
        e = _edge(edges, 's => s.write("lambdaShadow")', "write")
        assert _hint(e) is None and _slot(e) == "external"

    def test_an_untyped_val_is_not_typed_by_another_function(self, edges: list) -> None:
        """``leaky`` in ``leakTarget`` is an inferred val whose type cannot be
        said. ``leakSource`` annotates a ``leaky`` of its own, and that types
        ``leakSource``'s call only: a file-wide map would answer for both
        (history: INV-zabud)."""
        control = _edge(edges, "leaky.flush()", "flush")
        assert _hint(control) == "FileWriter"
        e = _edge(edges, 'leaky.write("leakTarget")', "write")
        assert _hint(e) is None and _slot(e) == "external"


class TestNestedTypeReference:
    """A return type written as a TYPE MEMBER of a project object
    (``Outer.Inner``) is the type ``Inner``: its members are looked up by the
    leaf. Kept whole, a return type such as ``NetworkClient.Arguments`` leaves
    ``parseArgs(..).withBaseDirectory(..)`` unresolved, and re-typing a
    parameter declared ``Arguments`` to it loses that parameter's bind."""

    _FILES: ClassVar[dict[str, str]] = {
        "lib/Lib.scala": (
            "package demo.lib\n\n"
            "object Outer {\n"
            "  class Inner {\n"
            "    def ping(): Int = 1\n"
            "  }\n"
            "  def make(): Outer.Inner = new Inner\n"
            "}\n"
        ),
        "lib/File.scala": (
            "package demo.lib\n\n"
            "class File {\n"
            "  def exists(): Boolean = true\n"
            "}\n"
        ),
        "Main.scala": (
            "package demo\n\n"
            "import demo.lib.Outer\n\n"
            "object Use {\n"
            "  def nestedType(): Unit = {\n"
            "    Outer.make().ping()\n"
            "  }\n"
            "  def jdk(f: java.io.File): Unit = {\n"
            "    f.exists()\n"
            "  }\n"
            "}\n"
        ),
    }

    @pytest.fixture(scope="class")
    def nested_edges(self, tmp_path_factory: pytest.TempPathFactory) -> list:
        from _scala_linked import analyze_and_link

        root = tmp_path_factory.mktemp("gokop_nested")
        for rel, text in self._FILES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        result = analyze_and_link(root)
        assert not result.skipped
        return [e for e in result.edges if e.edge_type == "calls"]

    def test_a_type_member_binds_through_its_leaf(self, nested_edges: list) -> None:
        """The stub says the type its declaring file means (``Outer.Inner``,
        written there as a member of its own package: ``demo.lib.Outer.Inner``),
        and the linker binds the call on it (ADR-0064)."""
        pings = [e for e in nested_edges if e.dst.split(":")[3].endswith("ping")]
        stub, = [e for e in pings if not e.is_resolved]
        assert _hint(stub) == "demo.lib.Outer.Inner", stub.meta
        bound = [e for e in pings if e.is_resolved]
        assert len(bound) == 1 and bound[0].dst.endswith(":Inner.ping:method"), [e.dst for e in pings]

    def test_a_library_path_ending_in_a_project_type_name_stays_the_library(
        self, nested_edges: list,
    ) -> None:
        """``java.io.File`` is not the project's ``demo.lib.File``: neither a
        project package nor rooted at a project type, so it keeps its path."""
        hits = [e for e in nested_edges if e.dst.split(":")[3].endswith("exists")]
        assert len(hits) == 1, [e.dst for e in nested_edges]
        assert not hits[0].is_resolved
        assert hits[0].dst == "scala:java.io.File:0-0:exists:unresolved"
        assert _hint(hits[0]) == "java.io.File"


class TestImplicitNameCollider:
    """A project type NESTED in an object, which shares a name Scala imports
    implicitly, does not capture the standard library's: outside that object
    and with no import, ``Map(pairs*)`` is ``scala.Predef.Map``.

    Reading ``val m = Map(..)`` or ``Map[K, V](..)`` as a project case class
    ``SessionVar.Map`` (one with a ``get``) through its ``apply`` would bind
    the standard map's ``.get`` calls to that case class -- the same
    implicit-name collision WI-pokam guards for generic bases. The
    companion-style owner path (``List.empty``) is refused by the same rule.
    """

    _SRC = """package demo

class Box {
  def get(k: Int): Int = k
}

object SessionVar {
  case class Map(n: Int) {
    def get(k: Int): Int = n
  }
  object List {
    def empty: Box = new Box
  }
}

object Use {
  def viaApply(): Unit = {
    val m = Map(1 -> 2)
    m.get(1)
  }

  def viaTypedApply(): Unit = {
    val t = Map[Int, Int](1 -> 2)
    t.get(1)
  }

  def viaOwner(): Unit = {
    List.empty.get(1)
  }
}
"""

    @pytest.fixture(scope="class")
    def collider_edges(self, tmp_path_factory: pytest.TempPathFactory) -> list:
        from hypergumbo_lang_mainstream.scala import analyze_scala

        root = tmp_path_factory.mktemp("gokop_collider")
        (root / "Use.scala").write_text(self._SRC)
        result = analyze_scala(root)
        assert not result.skipped
        lines = self._SRC.splitlines()
        targets = {lines.index(f"    {s}") + 1
                   for s in ("m.get(1)", "t.get(1)", "List.empty.get(1)")}
        found = [e for e in result.edges if e.edge_type == "calls" and e.line in targets
                 and e.dst.split(":")[3].rsplit(".", 1)[-1] == "get"]
        assert len(found) == 3, [e.dst for e in result.edges]
        return found

    def test_get_on_the_standard_library_does_not_bind_the_project_type(
        self, collider_edges: list,
    ) -> None:
        for e in collider_edges:
            assert not e.is_resolved, e.dst
            assert _hint(e) is None, e.dst


class TestSameNamedTypesInTwoPackages:
    """A qualified type decides WHICH same-named type a bind may land on.

    Members are looked up by the SIMPLE name and the resolver keeps one
    ``Env.version``, so when several packages each declare a class ``Env``, a
    call typed ``lila.tournament.Env`` through the registry could bind to
    ``lila.challenge.Env.version``. The qualified path has to agree with the
    symbol (the WI-tipoh check), so a call binds into its own package or stays
    unresolved -- never across.
    """

    _FILES: ClassVar[dict[str, str]] = {
        "challenge/Env.scala": "package lila.challenge\n\nclass Env {\n  def version(): Int = 1\n}\n",
        "tournament/Env.scala": "package lila.tournament\n\nclass Env {\n  def version(): Int = 2\n}\n",
        "app/Root.scala": (
            "package lila.app\n\n"
            "class Root {\n"
            "  val tournament: lila.tournament.Env = ???\n"
            "  val challenge: lila.challenge.Env = ???\n"
            "}\n\n"
            "class Ctl(root: Root) {\n"
            "  def tour(): Unit = root.tournament.version()\n"
            "  def chal(): Unit = root.challenge.version()\n"
            "}\n"
        ),
    }

    def test_a_bind_never_crosses_into_another_package(
        self, tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        """The stub carries the qualified type, and the linker binds each call
        into its own package (ADR-0064). A resolver that keeps ONE
        ``Env.version`` per simple name could bind only one of the two calls."""
        from _scala_linked import analyze_and_link

        root = tmp_path_factory.mktemp("gokop_env")
        for rel, text in self._FILES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        result = analyze_and_link(root)
        assert not result.skipped
        calls = [e for e in result.edges
                 if e.edge_type == "calls" and e.dst.split(":")[3].endswith("version")]
        hints = {e.src.split(":")[3]: _hint(e) for e in calls if not e.is_resolved}
        assert hints == {"Ctl.tour": "lila.tournament.Env", "Ctl.chal": "lila.challenge.Env"}
        bound = {e.src.split(":")[3]: e.dst.split(":")[1] for e in calls if e.is_resolved}
        assert bound == {"Ctl.tour": "tournament/Env.scala", "Ctl.chal": "challenge/Env.scala"}


class TestPassOneRegistry:
    """The producer side, read straight off ``FileAnalysis.method_return_types``."""

    @pytest.fixture(scope="class")
    def registry(self) -> dict:
        import tree_sitter
        import tree_sitter_scala

        from hypergumbo_lang_mainstream.scala import _extract_symbols_from_file

        parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_scala.language()))
        out: dict = {}
        for name, text in (("Lib.scala", _LIB), ("Main.scala", _SOURCE)):
            src = text.encode()
            analysis = _extract_symbols_from_file(parser.parse(src), src, name, "run")
            out.update(analysis.method_return_types)
        return out

    def test_library_type_is_qualified_through_the_declaring_files_import(
        self, registry: dict,
    ) -> None:
        assert registry["Svc.mk"] == "java.io.FileWriter"
        assert registry["Holder.writer"] == "java.io.FileWriter"

    def test_typed_member_val_and_class_parameter_register(self, registry: dict) -> None:
        assert registry["Holder.named"] == "java.io.FileWriter"
        assert registry["Box.boxed"] == "java.io.FileWriter"

    def test_project_type_registers(self, registry: dict) -> None:
        assert registry["Svc.repo"] == "demo.lib.Repo"

    def test_this_type_registers_the_owner(self, registry: dict) -> None:
        assert registry["Repo.self"] == "Repo"

    @pytest.mark.parametrize(
        "key", ["Svc.opt", "Svc.name", "Svc.same", "Svc.helper", "Box.count", "Point.x"])
    def test_refused_return_types_are_absent(self, registry: dict, key: str) -> None:
        assert key not in registry


class TestElementRegistry:
    """The element registry's producer side, read off ``element_types``."""

    @pytest.fixture(scope="class")
    def produced(self) -> "tuple[dict, dict]":
        import tree_sitter
        import tree_sitter_scala

        from hypergumbo_lang_mainstream.scala import _extract_symbols_from_file

        parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_scala.language()))
        types: dict = {}
        elements: dict = {}
        src = _EDGES.encode()
        analysis = _extract_symbols_from_file(
            parser.parse(src), src, "Edges.scala", "run", element_types=elements)
        types.update(analysis.method_return_types)
        return types, elements

    def test_a_container_return_registers_its_element(self, produced: "tuple[dict, dict]") -> None:
        types, elements = produced
        assert "Edges.many" not in types  # ``Seq`` is implicit: no TYPE
        assert elements["Edges.many"] == "java.io.FileWriter"

    @pytest.mark.parametrize("key", ["Edges.single", "Edges.table"])
    def test_a_singleton_or_a_map_registers_nothing(
        self, produced: "tuple[dict, dict]", key: str,
    ) -> None:
        """``Maker.type`` is a singleton of a VALUE, not ``this``; a ``Map`` hands
        out pairs, so it has no single element."""
        types, elements = produced
        assert key not in types and key not in elements


# --- ELEMENT TYPES: the for-binder and lambda-parameter half -----------------

_ELEMS = """package demo

import java.io.FileWriter
import scala.concurrent.Future

class Elems {
  def writers(): Seq[FileWriter] = ???
  def maybe(): Option[FileWriter] = ???
  def later(): Future[FileWriter] = ???
  def either(): Either[String, FileWriter] = ???

  def forGenerator(ws: List[FileWriter]): Unit = {
    for (w <- ws) w.write("forGenerator")
  }

  def forOverCall(): Unit = {
    for (w <- writers()) w.append("forOverCall")
  }

  def lambdaParam(ws: Seq[FileWriter]): Unit = {
    ws.foreach(w => w.write("lambdaParam"))
  }

  def braceLambda(): Unit = {
    writers().map { w => w.getEncoding() }
  }

  def caseBlock(): Unit = {
    writers().foreach { case w => w.write("caseBlock") }
  }

  def placeholder(): Unit = {
    writers().foreach(_.write("placeholder"))
  }

  def preserved(): Unit = {
    writers().filter(_ != null).foreach(_.write("preserved"))
  }

  def projection(): Unit = {
    maybe().get.append("projection")
  }

  def getOrElseProjection(): Unit = {
    val m = maybe()
    m.getOrElse(null).append("getOrElse")
  }

  def futureMap(): Unit = {
    later().map(w => w.write("futureMap"))
  }

  def futureItself(): Unit = {
    later().onComplete(println)
  }

  def eitherRight(): Unit = {
    either().map(w => w.write("eitherRight"))
  }

  def localVal(): Unit = {
    val ws = writers()
    ws.foreach(w => w.write("localVal"))
  }

  def twoParams(ws: Seq[FileWriter]): Unit = {
    ws.foldLeft(0)((acc, w) => { w.write("foldLeft"); acc })
  }

  def matchIsNotAnElement(a: Any): Unit = a match {
    case w => w.write("matchIsNot")
  }

  def tupleIsNotAnElement(ps: Seq[(FileWriter, Int)]): Unit = {
    for ((w, i) <- ps) w.write("tupleIsNot")
  }
}
"""


@pytest.fixture(scope="module")
def element_edges(tmp_path_factory: pytest.TempPathFactory) -> list:
    from hypergumbo_lang_mainstream.scala import analyze_scala

    root = tmp_path_factory.mktemp("gokop_elems")
    (root / "Elems.scala").write_text(_ELEMS)
    result = analyze_scala(root)
    assert not result.skipped, "scala grammar unavailable -- refusing a vacuous pass"
    return [e for e in result.edges if e.edge_type == "calls"]


def _elem_edge(edges: list, needle: str, callee: str):
    hits = [i for i, line in enumerate(_ELEMS.splitlines(), start=1) if needle in line]
    assert len(hits) == 1, f"{needle!r} must occur exactly once in _ELEMS, found {hits}"
    found = [e for e in edges if e.line == hits[0]
             and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
    assert len(found) == 1, f"expected one {callee} edge at {needle!r}, got {[e.dst for e in found]}"
    return found[0]


class TestElementTypedBinders:
    """A binder that receives ONE ELEMENT of a container whose element type is
    declared -- on a parameter, or on the return type of the call that built the
    container -- takes that element type."""

    @pytest.mark.parametrize("needle,callee", [
        ('w.write("forGenerator")', "write"),
        ('w.append("forOverCall")', "append"),
        ('w.write("lambdaParam")', "write"),
        ("w.getEncoding()", "getEncoding"),
        ('w.write("caseBlock")', "write"),
        ('_.write("placeholder")', "write"),
        ('_.write("preserved")', "write"),
        ('w.write("eitherRight")', "write"),
        ('w.write("localVal")', "write"),
        ('w.write("futureMap")', "write"),
    ])
    def test_binder_takes_the_element_type(
        self, element_edges: list, needle: str, callee: str,
    ) -> None:
        e = _elem_edge(element_edges, needle, callee)
        assert _slot(e) == "java.io.FileWriter", e.dst

    @pytest.mark.parametrize("needle,callee", [
        ('maybe().get.append("projection")', "append"),
        ('m.getOrElse(null).append("getOrElse")', "append"),
    ])
    def test_projection_unwraps_at_the_call_site(
        self, element_edges: list, needle: str, callee: str,
    ) -> None:
        e = _elem_edge(element_edges, needle, callee)
        assert _slot(e) == "java.io.FileWriter", e.dst

    def test_the_wrapper_itself_keeps_its_own_type(self, element_edges: list) -> None:
        """``Future``'s own methods are called on a ``Future``: the registry
        records the wrapper, qualified through the declaring file's import."""
        e = _elem_edge(element_edges, "later().onComplete(println)", "onComplete")
        assert _hint(e) == "scala.concurrent.Future"

    @pytest.mark.parametrize("needle", [
        'w.write("foldLeft")', 'w.write("matchIsNot")', 'w.write("tupleIsNot")',
    ])
    def test_not_an_element_binder(self, element_edges: list, needle: str) -> None:
        """Two-parameter lambda, a ``match`` case, a tuple pattern: none of them
        binds ONE element, so the receiver stays untyped."""
        e = _elem_edge(element_edges, needle, "write")
        assert _hint(e) is None and _slot(e) == "external"


# --- The shapes at the edge of each rule, typed or refused -------------------

_EDGES = """package demo

import java.io.FileWriter

object Maker {
  def apply(): FileWriter = ???
}

trait Plain

class Edges extends Plain {
  def mk(): FileWriter = ???
  def pair(): (FileWriter, Int) = ???
  def many(): Seq[FileWriter] = ???
  def single: Maker.type = Maker
  def table(): Map[String, FileWriter] = ???

  def forValueCollection(): Unit = {
    for { a <- Seq(1); ws = many(); w <- ws } yield w.write("forValueCollection")
  }

  def nestedLambda(xss: Seq[Seq[FileWriter]]): Unit = {
    xss.foreach(ys => ys.foreach(y => y.write("nestedLambda")))
  }

  def diamond(): Unit = {
    new Diamond().nothing().write("diamond")
  }

  def constantPattern(a: Any): Unit = a match {
    case Maker => Maker().flush()
  }

  def nestedPattern(a: Option[FileWriter]): Unit = a match {
    case Some(x) => x.write("nestedPattern")
  }

  def typedLambda(ws: Seq[Any]): Unit = {
    ws.foreach((w: FileWriter) => w.write("typedLambda"))
  }

  def notPassing(ws: Seq[FileWriter]): Unit = {
    ws.zipWith(w => w.write("notPassing"))
  }

  def bareHolder(): Unit = {
    run(w => w.write("bareHolder"))
  }

  def valLambda(): Unit = {
    val f = w => w.write("valLambda")
  }

  def generatorCall(): Unit = {
    for (w <- mk().items()) w.flush()
  }

  def forValue(): Unit = {
    for { a <- Seq(1); w = mk() } yield w.write("forValue")
  }

  def laterVal(lw: FileWriter): Unit = {
    lw.write("laterVal")
    val lw = 3
  }

  def ownInit(ow: FileWriter): Unit = {
    val ow = ow.append("ownInit")
  }

  def memoTwice(): Unit = {
    val m = mk()
    m.write("memoOne")
    m.write("memoTwo")
  }

  val cycA = cycB
  val cycB = cycA
  def cycle(): Unit = {
    cycA.write("cycle")
  }

  def destructured(): Unit = {
    val (d, n) = pair()
    d.write("destructured")
  }

  def refusedAnnotation(): Unit = {
    val r: Map[String, Int] = mk()
    r.write("refusedAnnotation")
  }

  def anonymous(): Unit = {
    new Plain { def g(): Unit = this.write("anonymous") }
  }

  def anonymousOwner(): Unit = {
    new Edges { def g(): Unit = mk().write("anonymousOwner") }
  }

  def placeholderNowhere(): Unit = {
    val g = _.write("placeholderNowhere")
  }

  def placeholderNotPassing(): Unit = {
    run(_.write("placeholderNotPassing"))
  }

  def placeholderInLambda(ws: Seq[FileWriter]): Unit = {
    ws.map(x => _.write("placeholderInLambda"))
  }

  def placeholderBlock(ws: Seq[FileWriter]): Unit = {
    ws.foreach { _.write("placeholderBlock") }
  }

  def parenthesised(): Unit = {
    (mk()).write("parenthesised")
  }

  def constructed(): Unit = {
    new FileWriter("p").write("constructed")
  }

  def genericNotCast(): Unit = {
    mk[Int].write("genericNotCast")
  }

  def curried(): Unit = {
    mk()(1).write("curried")
  }

  def literal(): Unit = {
    "s".write("literal")
  }

  def valueCall(): Unit = {
    val f = mk
    f().write("valueCall")
  }

  def applyCall(): Unit = {
    Maker().write("applyCall")
  }

  def traitCall(): Unit = {
    Plain().write("traitCall")
  }

  def lowerUnbound(): Unit = {
    nothing.thing().write("lowerUnbound")
  }

  def elementOfThis(): Unit = {
    this.foreach(w => w.write("elementOfThis"))
  }

  def elementOfParen(ws: Seq[FileWriter]): Unit = {
    (ws).foreach(w => w.write("elementOfParen"))
  }

  def elementOfUnbound(): Unit = {
    nobody.foreach(w => w.write("elementOfUnbound"))
  }

  def elementOfApply(): Unit = {
    Maker().foreach(w => w.write("elementOfApply"))
  }

  def elementOfLiteral(): Unit = {
    "ab".foreach(w => w.write("elementOfLiteral"))
  }

  def elementNotPreserved(ws: Seq[FileWriter]): Unit = {
    ws.grouped(2).foreach(w => w.write("elementNotPreserved"))
  }

  def elementOfCurried(): Unit = {
    mk()(1).foreach(w => w.write("elementOfCurried"))
  }

  def indentedMatch(a: Any): Unit =
    a match
      case w => w.write("indentedMatch")

  def elementOfValue(): Unit = {
    val p = pair()
    p.foreach(w => w.write("elementOfValue"))
  }
}

def topLevel(): FileWriter = ???

trait DBase
trait DLeft extends DBase
trait DRight extends DBase
class Diamond extends DLeft with DRight

def useTop(): Unit = {
  topLevel().write("useTop")
  this.write("topThis")
}

enum Color {
  case Red
  def f(): Unit = this.write("enumThis")
}
"""


@pytest.fixture(scope="module")
def edge_case_edges(tmp_path_factory: pytest.TempPathFactory) -> list:
    from hypergumbo_lang_mainstream.scala import analyze_scala

    root = tmp_path_factory.mktemp("gokop_edges")
    (root / "Edges.scala").write_text(_EDGES)
    result = analyze_scala(root)
    assert not result.skipped, "scala grammar unavailable -- refusing a vacuous pass"
    return [e for e in result.edges if e.edge_type == "calls"]


def _edge_case(edges: list, needle: str, callee: str):
    hits = [i for i, line in enumerate(_EDGES.splitlines(), start=1) if needle in line]
    assert len(hits) == 1, f"{needle!r} must occur exactly once in _EDGES, found {hits}"
    found = [e for e in edges if e.line == hits[0]
             and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
    assert len(found) == 1, f"expected one {callee} edge at {needle!r}, got {[e.dst for e in found]}"
    return found[0]


class TestRuleBoundaries:
    """Each rule's boundary, both sides. TYPED: the rule applies. UNTYPED: a
    pattern compares rather than binds, an annotation is authoritative, or the
    expression names no single type. No name in this fixture is in the declared
    map at a site asserted UNTYPED, so each such assertion tests the
    rule and not the map's fallback."""

    @pytest.mark.parametrize("needle,callee", [
        ("case Maker => Maker().flush()", "flush"),          # capitalised pattern binds nothing
        ('ws.foreach((w: FileWriter) => w.write("typedLambda"))', "write"),
        ("for (w <- mk().items()) w.flush()", "items"),      # call inside an enumerator
        ('yield w.write("forValue")', "write"),              # for { w = expr }
        ('lw.write("laterVal")', "write"),                   # a later val is not yet in scope
        ('val ow = ow.append("ownInit")', "append"),         # nor is the val being defined
        ('m.write("memoOne")', "write"),
        ('m.write("memoTwo")', "write"),
        ('mk().write("anonymousOwner")', "write"),           # anonymous class's parent owns mk
        ('(mk()).write("parenthesised")', "write"),
        ('new FileWriter("p").write("constructed")', "write"),
        ('Maker().write("applyCall")', "write"),             # object apply's return type
        ('ws.foreach { _.write("placeholderBlock") }', "write"),
        ('(ws).foreach(w => w.write("elementOfParen"))', "write"),
        ('topLevel().write("useTop")', "write"),             # a top-level def
        ('yield w.write("forValueCollection")', "write"),    # element of a for { ws = .. }
    ])
    def test_typed(self, edge_case_edges: list, needle: str, callee: str) -> None:
        e = _edge_case(edge_case_edges, needle, callee)
        assert _slot(e) == "java.io.FileWriter", e.dst

    @pytest.mark.parametrize("needle,callee", [
        ('case Some(x) => x.write("nestedPattern")', "write"),
        ('ws.zipWith(w => w.write("notPassing"))', "write"),
        ('run(w => w.write("bareHolder"))', "write"),
        ('val f = w => w.write("valLambda")', "write"),
        ("for (w <- mk().items()) w.flush()", "flush"),
        ('cycA.write("cycle")', "write"),
        ('d.write("destructured")', "write"),
        ('r.write("refusedAnnotation")', "write"),
        ('this.write("anonymous")', "write"),
        ('val g = _.write("placeholderNowhere")', "write"),
        ('run(_.write("placeholderNotPassing"))', "write"),
        ('ws.map(x => _.write("placeholderInLambda"))', "write"),
        # ``mk`` is a class's ``def``, not an object whose ``apply`` takes no
        # explicit clause: no summoner (``TestSummoner`` has the typed shape)
        ('mk[Int].write("genericNotCast")', "write"),
        # ``mk`` declares one clause and the call writes two: ``.apply(1)`` on
        # its result, not a curried call (``TestCurriedCall`` has the typed shape)
        ('mk()(1).write("curried")', "write"),
        ('"s".write("literal")', "write"),
        ('f().write("valueCall")', "write"),
        ('Plain().write("traitCall")', "write"),
        ('nothing.thing().write("lowerUnbound")', "write"),
        ('this.foreach(w => w.write("elementOfThis"))', "write"),
        ('nobody.foreach(w => w.write("elementOfUnbound"))', "write"),
        ('Maker().foreach(w => w.write("elementOfApply"))', "write"),
        ('"ab".foreach(w => w.write("elementOfLiteral"))', "write"),
        ('ws.grouped(2).foreach(w => w.write("elementNotPreserved"))', "write"),
        ('mk()(1).foreach(w => w.write("elementOfCurried"))', "write"),
        ('case w => w.write("indentedMatch")', "write"),
        ('p.foreach(w => w.write("elementOfValue"))', "write"),
        ('this.write("topThis")', "write"),
        ('this.write("enumThis")', "write"),
        ('y => y.write("nestedLambda")', "write"),           # an element's element
        ('new Diamond().nothing().write("diamond")', "write"),  # base walk visits DBase once
    ])
    def test_untyped(self, edge_case_edges: list, needle: str, callee: str) -> None:
        e = _edge_case(edge_case_edges, needle, callee)
        assert _hint(e) is None and _slot(e) == "external", e.dst

    def test_this_receiver_of_an_element_call_is_typed(self, edge_case_edges: list) -> None:
        """``this`` is a type for the call ON it, though it has no element: a
        ``this.m()`` the type does not declare is handed over with the type it
        is written in (``enclosing_class``, ADR-0064)."""
        e = _edge_case(edge_case_edges, 'this.foreach(w => w.write("elementOfThis"))', "foreach")
        assert (e.meta or {}).get("enclosing_class") == "Edges"


# The three gaps the typer closes for a CALL a receiver is the result of: a
# case class beside its companion object, a summoner (``Show[Int]``) and a
# curried call. Two packages, so a companion is never the only same-named
# object of the run.
_GAPS = """package gaps

class Built { def run(): Int = 1 }
class Other { def run(): Int = 2 }

final case class Uri(path: String = "") { def withQ(v: Int): Uri = this }
object Uri { def unsafe(s: String): Uri = Uri(s) }

final case class Tpl(q: String) { def expand(): Int = 1 }
object Tpl {
  def apply(a: Int, b: Int): Built = ???
}

object Twice {
  def apply(a: Int): Built = ???
  def apply(a: String): Other = ???
}

object Lone { def unsafe(): Int = 1 }

object Pair { def apply(a: Int): Other = ??? }

final case class Coded(c: Int) { def code(): Int = c }
object Coded { def apply(s: String): Option[Coded] = ??? }

trait Show[A] { def show(a: A): String }
object Show { def apply[A](implicit ev: Show[A]): Show[A] = ev }
trait Ord[A] { def compare(a: A, b: A): Int }
object Ord { def apply[A](using o: Ord[A]): Ord[A] = o }
trait Eqv[A] { def eqv(a: A, b: A): Boolean }
object Eqv { def apply[A](x: Int): Eqv[A] = ??? }
object Ident { def apply[A](implicit a: A): A = a }
object NoRet { def apply[A](implicit s: Show[A]) = s }
trait Lacks[A] { def lack(): Int }
class Picker { def pick[A]: Built = ??? }
object Inner {
  val inst = new Picker { def apply: Other = ??? }
  def make(): Unit = { def apply: Other = ??? }
}

trait Client[F[_]] { def status(r: Int): Int; def expect(r: Int): Int }
object Retry {
  def apply[F[_]](policy: Int, redact: Boolean = false)(client: Client[F])(implicit n: Int): Client[F] = client
}
class Wrapper { def wrap(a: Int)(c: Client[Int]): Client[Int] = c }
class SubWrapper extends Wrapper
class File extends Wrapper
def curriedTop(a: Int)(c: Client[Int]): Client[Int] = c

class UseC(c: Client[Int], w: Wrapper, sw: SubWrapper) {
  val fld = Retry[Int](1)(c)
  def own(a: Int)(b: Int): Built = ???
  def fn(a: Int): Client[Int] => Client[Int] = x => x
  def run(): Unit = {
    Retry[Int](1)(c).status(1)
    val r = Retry[Int](1, true)(c); r.status(2)
    fld.expect(3)
    w.wrap(1)(c).status(4)
    sw.wrap(2)(c).expect(5)
    own(1)(2).run()
    curriedTop(1)(c).status(6)
    Retry[Int](1)(c)(7).status(8)
    fn(1)(c).status(9)
    Retry[Int](1).status(10)
    Retry[Int](1)(c)(7)(8).status(12)
    Retry[Int](1, true, 3)(c).status(13)
  }
  def applied(g: Int => Client[Int]): Unit = {
    g(1)(c).status(14)
  }
  def shadowed(xs: Seq[Int => Int => Built]): Unit = {
    xs.foreach(own => own(2)(3).run())
    new java.io.File("x").wrap(1)(c).status(16)
    (own)(3)(4).run()
    nobody(1)(2).run()
    (fn)(1).status(18)
  }
  def linkedWrap(): Unit = {
    sw.wrap(3)(c).status(15)
  }
}

class UseB {
  val fieldShow = Show[Int]
  def run(): Unit = {
    Show[Int].show(1)
    val s = Show[Long]; s.show(2)
    fieldShow.show(3)
    Ord[Int].compare(1, 2)
    Eqv[Int].eqv(1, 2)
    Ident[Built].run()
    NoRet[Int].show(4)
    Lacks[Int].lack()
    Inner[Int].run()
  }
  def shadowed(xs: Seq[Int]): Unit = {
    xs.foreach(Show => Show[Int].show(5))
  }
  def picked(p: Picker): Unit = {
    p.pick[Int].run()
  }
}

class UseA {
  def run(): Unit = {
    Uri().withQ(1)
    Tpl(1, 2).run()
    Tpl("q").expand()
    Twice(3).run()
    Lone().run()
    Coded("x").code()
    Pair(2).run()
  }
}
"""

_GAPS_OTHER = """package other

class Built { def run(): Int = 3 }

object Tpl {
  def apply(a: Int): Built = ???
}

object Pair { def apply(a: Int): Built = ??? }
"""

# No package: a name it does not import is placed by no package of its own.
_GAPS_LOOSE = """import other.Pair

final case class Loose(a: Int) { def tighten(): Int = a }
object Loose { def apply(a: Int, b: Int): Int = a }

class UseLoose {
  def run(): Unit = {
    Pair(1).run()
    Loose(1).tighten()
  }
}
"""


def _gaps_root(tmp_path_factory: pytest.TempPathFactory, name: str):
    root = tmp_path_factory.mktemp(name)
    (root / "gaps").mkdir()
    (root / "gaps" / "Gaps.scala").write_text(_GAPS)
    (root / "other").mkdir()
    (root / "other" / "Other.scala").write_text(_GAPS_OTHER)
    (root / "Loose.scala").write_text(_GAPS_LOOSE)
    return root


@pytest.fixture(scope="module")
def gap_edges(tmp_path_factory: pytest.TempPathFactory) -> list:
    from hypergumbo_lang_mainstream.scala import analyze_scala

    result = analyze_scala(_gaps_root(tmp_path_factory, "gaps"))
    assert not result.skipped, "scala grammar unavailable -- refusing a vacuous pass"
    return [e for e in result.edges if e.edge_type == "calls"]


@pytest.fixture(scope="module")
def linked_gap_edges(tmp_path_factory: pytest.TempPathFactory) -> list:
    from _scala_linked import analyze_and_link

    return [e for e in analyze_and_link(_gaps_root(tmp_path_factory, "gaps_linked")).edges
            if e.edge_type == "calls"]


_GAP_FILES = {"gaps/Gaps.scala": _GAPS, "Loose.scala": _GAPS_LOOSE}


def _gap_edge(
    edges: list, needle: str, callee: str, *, bound: bool = False, path: str = "gaps/Gaps.scala",
):
    """The one ``callee`` stub at ``needle`` of ``path`` (the one bound edge
    with ``bound``): the reach assertion every test below makes before it
    reads the edge."""
    lines = [i for i, line in enumerate(_GAP_FILES[path].splitlines(), start=1) if needle in line]
    assert len(lines) == 1, f"{needle!r} must occur exactly once in {path}, found {lines}"
    hits = [e for e in edges if e.line == lines[0] and e.is_resolved == bound
            and e.src.split(":")[1] == path
            and e.dst.split(":")[3].rsplit(".", 1)[-1] == callee]
    assert len(hits) == 1, f"expected one {callee} edge at {needle!r}, got {[e.dst for e in hits]}"
    return hits[0]


class TestCompanionApply:
    """``Name(..)`` where a case class ``Name`` has a companion ``object Name``.
    The run's one-per-name table holds whichever was written last, so read
    alone, with the object below the class, it types the call by neither. The
    type is what the companion's ``apply`` the call can be returns (by
    argument count), else the case class its synthesised ``apply`` constructs."""

    @pytest.mark.parametrize("needle,callee,hint", [
        ("Uri().withQ(1)", "withQ", "Uri"),               # companion, no apply: the case class
        ("Tpl(1, 2).run()", "run", "gaps.Built"),         # the apply two arguments fit
        ('Tpl("q").expand()', "expand", "Tpl"),           # no apply fits: the synthesised one
        ("Pair(2).run()", "run", "gaps.Other"),          # this package's Pair, not other.Pair
    ])
    def test_typed(self, gap_edges: list, needle: str, callee: str, hint: str) -> None:
        assert _hint(_gap_edge(gap_edges, needle, callee)) == hint

    def test_an_imported_companion_is_the_one_asked(self, gap_edges: list) -> None:
        """``other.Pair``'s ``apply``, which the file imports, not ``gaps.Pair``'s:
        both take one argument, and return different types."""
        e = _gap_edge(gap_edges, "Pair(1).run()", "run", path="Loose.scala")
        assert _hint(e) == "other.Built"

    def test_a_name_no_package_places_asks_every_declaration(self, gap_edges: list) -> None:
        """No package and no import says which ``Loose``: the declarations of the
        name are asked, and no ``apply`` takes one argument."""
        assert _hint(_gap_edge(gap_edges, "Loose(1).tighten()", "tighten", path="Loose.scala")) == "Loose"

    @pytest.mark.parametrize("needle,callee", [
        ("Twice(3).run()", "run"),            # two applies take one argument: a tie
        ("Lone().run()", "run"),              # an object with no class and no apply
        ('Coded("x").code()', "code"),        # the apply that fits returns Option: not the class
    ])
    def test_untyped(self, gap_edges: list, needle: str, callee: str) -> None:
        e = _gap_edge(gap_edges, needle, callee)
        assert _hint(e) is None and _slot(e) == "external", e.dst

    @pytest.mark.parametrize("needle,callee,owner", [
        ("Uri().withQ(1)", "withQ", "Uri"),
        ("Tpl(1, 2).run()", "run", "Built"),
        ('Tpl("q").expand()', "expand", "Tpl"),
    ])
    def test_the_call_binds_the_typed_member(
        self, linked_gap_edges: list, needle: str, callee: str, owner: str,
    ) -> None:
        e = _gap_edge(linked_gap_edges, needle, callee, bound=True)
        assert e.dst.startswith("scala:gaps/") and e.dst.endswith(f":{owner}.{callee}:method"), e.dst


class TestSummoner:
    """``Name[T]`` with no argument list as a receiver is ``Name.apply[T]``
    with its implicit arguments: typed by what the ``apply`` of ``object
    Name`` with no explicit parameter clause returns."""

    @pytest.mark.parametrize("needle,callee,hint", [
        ("Show[Int].show(1)", "show", "gaps.Show"),        # implicit clause
        ("s.show(2)", "show", "gaps.Show"),                 # a local bound to a summoner
        ("fieldShow.show(3)", "show", "gaps.Show"),         # a field bound to a summoner
        ("Ord[Int].compare(1, 2)", "compare", "gaps.Ord"),  # a Scala 3 ``using`` clause
    ])
    def test_typed(self, gap_edges: list, needle: str, callee: str, hint: str) -> None:
        assert _hint(_gap_edge(gap_edges, needle, callee)) == hint

    @pytest.mark.parametrize("needle,callee", [
        ("Eqv[Int].eqv(1, 2)", "eqv"),        # the apply has an explicit clause
        ("Ident[Built].run()", "run"),        # it returns its own type parameter
        ("NoRet[Int].show(4)", "show"),       # its return type is not written
        ("Lacks[Int].lack()", "lack"),        # no companion object
        ("Show[Int].show(5)", "show"),        # ``Show`` is a lambda's parameter there
        ("p.pick[Int].run()", "run"),         # a member with type arguments is no summoner
        ("Inner[Int].run()", "run"),          # an anonymous class's and a local apply are not the object's
    ])
    def test_untyped(self, gap_edges: list, needle: str, callee: str) -> None:
        e = _gap_edge(gap_edges, needle, callee)
        assert _hint(e) is None and _slot(e) == "external", e.dst

    def test_the_call_binds_the_type_class_member(self, linked_gap_edges: list) -> None:
        e = _gap_edge(linked_gap_edges, "Show[Int].show(1)", "show", bound=True)
        assert e.dst.startswith("scala:gaps/") and e.dst.endswith(":Show.show:method"), e.dst


class TestCurriedCall:
    """``f(a)(b)`` as a receiver or a bound value is the result of applying
    every clause it writes: typed by what the ``def`` that takes them all
    returns (implicit clauses filled by the compiler or passed by hand)."""

    @pytest.mark.parametrize("needle,callee,hint", [
        ("Retry[Int](1)(c).status(1)", "status", "gaps.Client"),     # a companion's apply
        ("r.status(2)", "status", "gaps.Client"),                    # a local bound to it
        ("fld.expect(3)", "expect", "gaps.Client"),                  # a field bound to it
        ("w.wrap(1)(c).status(4)", "status", "gaps.Client"),         # a typed receiver's def
        ("sw.wrap(2)(c).expect(5)", "expect", "gaps.Client"),        # inherited from its base
        ("own(1)(2).run()", "run", "gaps.Built"),                    # the enclosing class's def
        ("curriedTop(1)(c).status(6)", "status", "gaps.Client"),     # a top-level def
        ("Retry[Int](1)(c)(7).status(8)", "status", "gaps.Client"),  # the implicit passed by hand
    ])
    def test_typed(self, gap_edges: list, needle: str, callee: str, hint: str) -> None:
        assert _hint(_gap_edge(gap_edges, needle, callee)) == hint

    @pytest.mark.parametrize("needle,callee", [
        ("fn(1)(c).status(9)", "status"),                  # one clause, a function returned
        ("Retry[Int](1).status(10)", "status"),            # partially applied
        ("Retry[Int](1)(c)(7)(8).status(12)", "status"),   # more clauses than declared
        ("Retry[Int](1, true, 3)(c).status(13)", "status"),  # no apply takes three arguments
        ("g(1)(c).status(14)", "status"),                  # a value's apply
        ("own => own(2)(3).run()", "run"),                 # a lambda's parameter hides the def
        ('new java.io.File("x").wrap(1)(c).status(16)', "status"),  # a library type, not gaps.File
        ("(own)(3)(4).run()", "run"),                      # the callee is not a name
        ("nobody(1)(2).run()", "run"),                    # a name nothing declares
        ("(fn)(1).status(18)", "status"),                  # one clause, the callee not a name
    ])
    def test_untyped(self, gap_edges: list, needle: str, callee: str) -> None:
        e = _gap_edge(gap_edges, needle, callee)
        assert _hint(e) is None and _slot(e) == "external", e.dst

    @pytest.mark.parametrize("needle,callee,owner", [
        ("Retry[Int](1)(c).status(1)", "status", "Client"),
        ("sw.wrap(3)(c).status(15)", "status", "Client"),  # one bound edge per caller and target
        ("own(1)(2).run()", "run", "Built"),
    ])
    def test_the_call_binds_the_typed_member(
        self, linked_gap_edges: list, needle: str, callee: str, owner: str,
    ) -> None:
        e = _gap_edge(linked_gap_edges, needle, callee, bound=True)
        assert e.dst.startswith("scala:gaps/") and e.dst.endswith(f":{owner}.{callee}:method"), e.dst
